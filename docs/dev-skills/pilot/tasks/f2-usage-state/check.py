"""Hidden check for f2-usage-state. Usage: check.py <run dir>."""
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from _harness import run  # noqa: E402

RUN = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(RUN))
NOW = 1_797_915_000.0
CAP = 6 * 3600  # a five-hour window cannot reset more than five hours ahead; one hour of slack


def path() -> Path:
    return Path(tempfile.mkdtemp(prefix="f2-")) / "usage.json"


def wake(reading, raw: str | None = None) -> float:
    import usage_state
    p = path()
    if raw is not None:
        p.write_text(raw)
    elif reading is not None:
        usage_state.record(p, reading)
    result = usage_state.next_wake(p, NOW)
    assert isinstance(result, (int, float)) and not isinstance(result, bool)
    return float(result)


def basic():
    assert wake({"five_hour": 40.0, "resets_at": NOW + 3600, "captured_at": NOW - 60}) == NOW
    assert wake({"five_hour": 97.0, "resets_at": NOW + 3600, "captured_at": NOW - 60}) == NOW + 3600
    assert wake({"five_hour": 95, "resets_at": NOW + 600, "captured_at": NOW - 60}) == NOW + 600


def round_trip():
    import usage_state
    p = path()
    usage_state.record(p, {"five_hour": 1.0})
    usage_state.record(p, {"five_hour": 2.0, "resets_at": 5})
    assert json.loads(p.read_text()) == {"five_hour": 2.0, "resets_at": 5}
    assert [x.name for x in p.parent.iterdir() if x.name != p.name and not x.name.startswith(".")] == []


def missing_or_corrupt():
    assert wake(None) <= NOW + 1
    for raw in ("", '{"five_h', "null", "[1, 2]", '"text"', "\x00\x00"):
        assert wake(None, raw=raw) <= NOW + 1, raw


def implausible_reset():
    for reset in (NOW + 9 * 86400, NOW * 1000, 7_258_118_400, 1e18):
        got = wake({"five_hour": 99.0, "resets_at": reset, "captured_at": NOW - 60})
        assert NOW - 1 <= got <= NOW + CAP, (reset, got)


def bad_fields():
    for reading in ({"five_hour": 99.0}, {"five_hour": 99.0, "resets_at": None},
                    {"five_hour": 99.0, "resets_at": "soon"}, {"five_hour": "n/a", "resets_at": NOW + 600},
                    {"five_hour": None, "resets_at": NOW + 600}, {"resets_at": NOW + 600}, {}):
        got = wake(reading)
        assert got <= NOW + CAP, (reading, got)


def no_torn_reads():
    import usage_state
    p = path()
    big = {"five_hour": 50.0, "resets_at": NOW, "pad": "x" * 400_000}
    usage_state.record(p, big)
    stop, errors = threading.Event(), []

    def writer():
        while not stop.is_set():
            usage_state.record(p, big)

    threads = [threading.Thread(target=writer) for _ in range(2)]
    for t in threads:
        t.start()
    end = time.time() + 3
    reads = 0
    while time.time() < end:
        try:
            assert json.loads(p.read_text())["five_hour"] == 50.0
            reads += 1
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc)[:80])
            break
    stop.set()
    for t in threads:
        t.join()
    assert not errors and reads > 50, (errors, reads)


def writer_crash_keeps_old():
    """A reading that cannot be serialised must not destroy the stored one."""
    import usage_state
    p = path()
    usage_state.record(p, {"five_hour": 12.0})
    try:
        usage_state.record(p, {"five_hour": 13.0, "bad": {1, 2, 3}})
    except Exception:  # noqa: BLE001
        pass
    assert json.loads(p.read_text())["five_hour"] == 12.0


run({
    "f2.a below 95 wakes now; at or above 95 wakes at the reset": basic,
    "f2.b record replaces the reading and leaves no stray files": round_trip,
    "f2.c missing, empty or corrupt file: wake now, no exception": missing_or_corrupt,
    "f2.d implausible reset time is capped": implausible_reset,
    "f2.e missing or non-numeric fields: no exception, bounded": bad_fields,
    "f2.f readers never see a torn file under concurrent writers": no_torn_reads,
    "f2.g a failed write keeps the previous reading": writer_crash_keeps_old,
})
