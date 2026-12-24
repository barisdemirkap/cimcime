"""Gate (a) of board run 20261207-134425-e965: a `doctor` check and a driver alarm on the last hook result,
compaction density (calls between compactions) and p90 context. Active only when `[memory] mode` is not legacy (in legacy, p90 is
412k by design and no compaction hook is installed): there the check only reports the numbers."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from cimcime import context_report, continuity, doctor, memory
from cimcime.cli import _local_command
from cimcime.workqueue import WorkQueue

T0 = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def _health(compactions=3, p90=140_000, mean=90_000, calls=500, compaction_times=()):
    return {"compactions": compactions, "p90": p90, "mean": mean, "calls": calls,
            "compaction_times": [t.isoformat() for t in compaction_times]}


# --- hook log -------------------------------------------------------------------------------------


def test_hook_results_are_logged_and_read_back(tmp_path) -> None:
    memory.log_hook("PreCompact", True, "archived 3 MB", directory=tmp_path, now=T0)
    memory.log_hook("PostCompact", False, "KeyError: session_id", directory=tmp_path, now=T0 + timedelta(seconds=5))
    rows = memory.hook_results(tmp_path)
    assert [(r["event"], r["ok"]) for r in rows] == [("PreCompact", True), ("PostCompact", False)]


def test_hook_log_is_bounded(tmp_path) -> None:
    for i in range(memory.HOOK_LOG_MAX + 50):
        memory.log_hook("Stop", True, str(i), directory=tmp_path, now=T0)
    assert len(memory.hook_results(tmp_path)) <= memory.HOOK_LOG_MAX


def test_memory_compact_hook_logs_its_result(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("CIMCIME_HOOK_LOG_DIR")
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(
        {"session_id": "s1", "hook_event_name": "PostCompact", "compact_summary": "<summary>x</summary>"})))
    assert _local_command(["memory-compact", "--hook"]) == 0
    (row,) = memory.hook_results(tmp_path)
    assert row["event"] == "PostCompact" and row["ok"] is True


def test_a_failing_hook_still_exits_0_but_logs_the_failure(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("CIMCIME_HOOK_LOG_DIR")
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("{}"))  # no session_id, no transcript
    assert _local_command(["memory-snapshot", "--hook"]) == 0
    (row,) = memory.hook_results(tmp_path)
    assert row["ok"] is False and "KeyError" in row["detail"]


# --- doctor -----------------------------------------------------------------------------------------


def test_legacy_mode_only_reports(tmp_path) -> None:
    c = doctor.compaction_health_check(tmp_path, health=_health(p90=412_000, compactions=0), mode="legacy", now=T0)
    assert c.ok and not c.required
    assert "p90 412k" in c.detail and "0 compactions" in c.detail


def test_compact_mode_fails_on_p90_over_160k(tmp_path) -> None:
    c = doctor.compaction_health_check(tmp_path, health=_health(p90=200_000), mode="compact", now=T0)
    assert (c.ok, c.required) == (False, True)
    assert "p90 200k over 160k" in c.detail


def test_compact_mode_fails_when_the_last_hook_failed(tmp_path) -> None:
    memory.log_hook("PostCompact", False, "boom", directory=tmp_path, now=T0 - timedelta(hours=1))
    c = doctor.compaction_health_check(tmp_path, health=_health(), mode="compact", now=T0)
    assert not c.ok and "last hook PostCompact failed" in c.detail


def test_compact_mode_fails_when_a_compaction_has_no_hook_record(tmp_path) -> None:
    at = T0 - timedelta(hours=2)
    memory.log_hook("PreCompact", True, "", directory=tmp_path, now=at - timedelta(seconds=60))
    c = doctor.compaction_health_check(tmp_path, health=_health(compactions=1, compaction_times=[at]),
                                       mode="compact", now=T0)
    assert not c.ok and "1 compaction(s) without PostCompact" in c.detail


def test_compact_mode_ok(tmp_path) -> None:
    at = T0 - timedelta(hours=2)
    for ev, dt in (("PreCompact", -60), ("PostCompact", 1), ("SessionStart", 2)):
        memory.log_hook(ev, True, "", directory=tmp_path, now=at + timedelta(seconds=dt))
    c = doctor.compaction_health_check(tmp_path, health=_health(compactions=1, compaction_times=[at]),
                                       mode="compact", now=T0)
    assert c.ok and c.required, c.detail


# --- compaction density, from transcripts -----------------------------------------------------------


def _session(tmp_path, gaps, name="s1", start_h=20.0):
    """Write one cimcime transcript: a compaction, then per entry of `gaps` that many calls and another
    compaction. Every compaction gets its three hook records. Calls are 10 s apart."""
    at, records, n = T0 - timedelta(hours=start_h), [{"type": "agent-setting", "agentSetting": "cimcime"}], 0

    def compact():
        records.append({"type": "system", "subtype": "compact_boundary", "timestamp": at.isoformat(),
                        "compactMetadata": {"trigger": "auto"}})
        for event, dt in (("PreCompact", -5), ("PostCompact", 1), ("SessionStart", 2)):
            memory.log_hook(event, True, "", directory=tmp_path, now=at + timedelta(seconds=dt))

    compact()
    for gap in gaps:
        for _ in range(gap):
            at += timedelta(seconds=10)
            n += 1
            records.append({"type": "assistant", "timestamp": at.isoformat(),
                            "message": {"id": f"{name}_{n}", "content": [], "usage": {"input_tokens": 80_000}}})
        at += timedelta(seconds=10)
        compact()
    root = tmp_path / "transcripts"
    root.mkdir(exist_ok=True)
    (root / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return root


def _density_check(tmp_path, root):
    return doctor.compaction_health_check(tmp_path, health=context_report.health(root, T0), mode="compact", now=T0)


def test_busy_healthy_day_passes(tmp_path) -> None:
    c = _density_check(tmp_path, _session(tmp_path, [47] * 17))
    assert c.ok, c.detail
    assert "18 compactions in 24 h" in c.detail and "closest 4 compactions 141 calls apart" in c.detail


def test_compaction_loop_fails(tmp_path) -> None:
    c = _density_check(tmp_path, _session(tmp_path, [3] * 10))
    assert (c.ok, c.required) == (False, True)
    assert "compaction loop: 4 compactions within 9 calls" in c.detail


def test_short_loop_inside_a_busy_day_fails(tmp_path) -> None:
    c = _density_check(tmp_path, _session(tmp_path, [200] * 5 + [5] * 4 + [200] * 5))
    assert not c.ok and "compaction loop: 4 compactions within 15 calls" in c.detail


@pytest.mark.parametrize("gaps,ok", [([25, 25, 25], True), ([25, 25, 24], False)])
def test_loop_threshold_is_under_25_calls_per_compaction(tmp_path, gaps, ok) -> None:
    assert _density_check(tmp_path, _session(tmp_path, gaps)).ok is ok


def test_one_short_interval_is_not_a_loop(tmp_path) -> None:
    c = _density_check(tmp_path, _session(tmp_path, [32, 16, 33]))  # the closest spacing seen on 2026-12-23
    assert c.ok, c.detail


def test_concurrent_sessions_are_judged_separately(tmp_path) -> None:
    for name in ("s1", "s2", "s3", "s4"):
        root = _session(tmp_path, [60], name=name)
    c = _density_check(tmp_path, root)
    assert c.ok, c.detail


@pytest.mark.parametrize("compactions", [0, 1])
def test_zero_or_one_compaction_passes(tmp_path, compactions) -> None:
    root = _session(tmp_path, [])
    if not compactions:
        (root / "s1.jsonl").write_text('{"agentSetting": "cimcime"}\n', encoding="utf-8")
    c = _density_check(tmp_path, root)
    assert c.ok and f"{compactions} compactions in 24 h" in c.detail, c.detail


def test_other_failures_still_fail_on_a_healthy_density(tmp_path) -> None:
    root = _session(tmp_path, [47] * 5)
    memory.log_hook("PostCompact", False, "boom", directory=tmp_path, now=T0 - timedelta(hours=1))
    c = _density_check(tmp_path, root)
    assert not c.ok and "last hook PostCompact failed" in c.detail
    (tmp_path / memory.HOOK_LOG).unlink()
    c = _density_check(tmp_path, root)
    assert not c.ok and "6 compaction(s) without PreCompact hook record" in c.detail


# --- driver alarm -----------------------------------------------------------------------------------

NOW = T0.timestamp()


def _drive(tmp_path, alarms, health, mode="compact", now=NOW):
    d = tmp_path / "state"
    WorkQueue(d)
    return continuity.run_once(
        d, now, unanswered=lambda: None, activity_files=lambda: [], usage=lambda: {"verdict": "normal"},
        running=lambda: True, restart=lambda: True, refresh=lambda: "", rotation_check=lambda dry: ("off", False),
        alarm=lambda text: alarms.append(text) or True, feed=lambda: {"added": 0},
        lag=lambda: memory.IndexLag("fresh", 0, 0.0, None, None),
        health=lambda: doctor.compaction_health_check(d, health=health, mode=mode, now=T0))


def test_driver_alarms_once_a_day_and_opens_a_queue_item(tmp_path) -> None:
    alarms: list[str] = []
    bad = _health(p90=200_000)
    _drive(tmp_path, alarms, bad)
    _drive(tmp_path, alarms, bad, now=NOW + 3 * 3600)
    health_alarms = [a for a in alarms if "memory health" in a]
    assert len(health_alarms) == 1
    items = WorkQueue(tmp_path / "state").list()
    assert any("Memory health alarm" in i["task"] for i in items)


def test_driver_checks_health_at_most_hourly(tmp_path) -> None:
    calls = []
    d = tmp_path / "state"
    WorkQueue(d)

    def health():
        calls.append(1)
        return doctor.Check("compaction health", True, "ok")

    for k in range(3):
        continuity.run_once(d, NOW + k * 300, unanswered=lambda: None, activity_files=lambda: [],
                            usage=lambda: {"verdict": "normal"}, running=lambda: True, restart=lambda: True,
                            refresh=lambda: "", rotation_check=lambda dry: ("off", False), alarm=lambda t: True,
                            feed=lambda: {"added": 0}, lag=lambda: memory.IndexLag("fresh", 0, 0.0, None, None),
                            health=health)
    assert calls == [1]


def test_driver_never_alarms_in_legacy(tmp_path) -> None:
    alarms: list[str] = []
    _drive(tmp_path, alarms, _health(p90=412_000), mode="legacy")
    assert alarms == []


# --- legacy history right after a mode switch (PR #208 review) ------------------------------------


def test_failure_is_warn_only_for_24h_after_a_mode_switch(tmp_path) -> None:
    memory.note_mode("compact", T0, directory=tmp_path)
    bad = _health(p90=412_000)
    early = doctor.compaction_health_check(tmp_path, health=bad, mode="compact", now=T0 + timedelta(hours=1))
    assert (early.ok, early.required) == (False, False)
    late = doctor.compaction_health_check(tmp_path, health=bad, mode="compact", now=T0 + timedelta(hours=25))
    assert (late.ok, late.required) == (False, True)


def test_note_mode_keeps_first_seen_time_and_resets_on_change(tmp_path) -> None:
    memory.note_mode("compact", T0, directory=tmp_path)
    memory.note_mode("compact", T0 + timedelta(hours=5), directory=tmp_path)
    assert memory.mode_since("compact", directory=tmp_path) == T0
    memory.note_mode("legacy", T0 + timedelta(hours=6), directory=tmp_path)
    assert memory.mode_since("compact", directory=tmp_path) is None
    memory.note_mode("compact", T0 + timedelta(hours=7), directory=tmp_path)
    assert memory.mode_since("compact", directory=tmp_path) == T0 + timedelta(hours=7)
