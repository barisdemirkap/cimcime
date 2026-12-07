"""Memory index feed and freshness (memory plan section 1.2, phase 0 repair).

The index decayed because nothing ran `memory-index` after 2026-11-23 and nothing checked it. Now the
continuity driver feeds it every pass, freshness is measured as LAG (age of the oldest source row not yet
indexed, so a quiet day never alarms), `status` and `doctor` show it, and the driver alarms once a day when
lag passes two hours. `index stale` is its own result, never shown as an empty-but-fine index.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from cimcime import continuity, doctor, memory
from cimcime.decision_log import DecisionLog
from cimcime.message_log import MessageLog
from cimcime.workqueue import WorkQueue

T0 = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def _log(path: Path, texts: list[tuple[str, datetime]]) -> None:
    con = sqlite3.connect(path)
    MessageLog(path)  # creates the schema
    for i, (text, at) in enumerate(texts):
        con.execute(
            "INSERT INTO messages(chat_id, direction, message_id, text, sent_at) VALUES (?,?,?,?,?)",
            ("1", "inbound", str(i), text, at.isoformat()),
        )
    con.commit()
    con.close()


@pytest.fixture()
def paths(tmp_path: Path) -> tuple[Path, Path]:
    return tmp_path / "messages.db", tmp_path / "memory.db"


def test_lag_counts_rows_not_yet_indexed_and_their_age(paths) -> None:
    src, mem_path = paths
    _log(src, [("first", T0 - timedelta(hours=5)), ("second", T0 - timedelta(hours=3))])
    lag = memory.index_lag(mem_path, src, now=T0)
    assert lag.state == "missing"  # no index file yet
    m = memory.Memory(mem_path, now=lambda: T0)
    m.close()
    lag = memory.index_lag(mem_path, src, now=T0)
    assert lag.rows_behind == 2
    assert lag.lag_s == pytest.approx(5 * 3600)
    assert lag.state == "stale" or lag.state == "warn"
    assert lag.last_fed_at is None


def test_feed_brings_lag_to_zero_and_records_when(paths) -> None:
    src, mem_path = paths
    _log(src, [("first", T0 - timedelta(hours=30))])
    out = memory.feed(mem_path, src, now=lambda: T0)
    assert out["added"] == 1
    lag = memory.index_lag(mem_path, src, now=T0 + timedelta(minutes=2))
    assert (lag.rows_behind, lag.lag_s, lag.state) == (0, 0, "fresh")
    assert lag.last_fed_at == T0.isoformat()
    assert memory.feed(mem_path, src, now=lambda: T0)["added"] == 0  # idempotent


def test_a_quiet_day_is_not_stale(paths) -> None:
    """Lag, not age: nothing new for two days is fresh as long as everything is indexed."""
    src, mem_path = paths
    _log(src, [("old news", T0 - timedelta(days=2))])
    memory.feed(mem_path, src, now=lambda: T0 - timedelta(days=2))
    assert memory.index_lag(mem_path, src, now=T0).state == "fresh"


def test_decisions_count_too(paths) -> None:
    src, mem_path = paths
    _log(src, [])
    memory.feed(mem_path, src, now=lambda: T0)
    DecisionLog(src).log("cimcime", "use lag not age", "quiet days")
    assert memory.index_lag(mem_path, src, now=datetime.now(timezone.utc)).rows_behind == 1


def test_empty_and_expired_rows_are_not_behind(paths) -> None:
    """index() skips blank texts and rows past retention, so lag must too or it never reaches zero."""
    src, mem_path = paths
    _log(src, [("   ", T0 - timedelta(hours=1)), ("ancient", T0 - timedelta(days=memory.RETENTION_DAYS + 3))])
    memory.feed(mem_path, src, now=lambda: T0)
    assert memory.index_lag(mem_path, src, now=T0).rows_behind == 0


@pytest.mark.parametrize("hours,state", [(0.25, "fresh"), (1, "warn"), (3, "warn"), (25, "stale")])
def test_classification(hours, state) -> None:
    assert memory.lag_state(hours * 3600) == state


def test_status_line_says_stale_with_rows_and_last_feed(paths) -> None:
    src, mem_path = paths
    _log(src, [("a", T0 - timedelta(days=2))])
    memory.feed(mem_path, src, now=lambda: T0 - timedelta(days=2))
    _log_more = sqlite3.connect(src)
    _log_more.execute("INSERT INTO messages(chat_id, direction, message_id, text, sent_at) "
                      "VALUES ('1','inbound','99','b',?)", ((T0 - timedelta(hours=26)).isoformat(),))
    _log_more.commit()
    _log_more.close()
    line = memory.status_line(memory.index_lag(mem_path, src, now=T0), now=T0)
    assert line.startswith("memory index STALE: 1 rows behind")
    assert "last fed 2026-12-05" in line
    memory.feed(mem_path, src, now=lambda: T0)
    line = memory.status_line(memory.index_lag(mem_path, src, now=T0 + timedelta(minutes=2)), now=T0 + timedelta(minutes=2))
    assert line == "memory index: 0 rows behind, fed 2 min ago"


# --- doctor -------------------------------------------------------------------------------------


def test_doctor_fails_over_24h_with_index_stale(paths) -> None:
    src, mem_path = paths
    _log(src, [("x", T0 - timedelta(hours=30))])
    memory.Memory(mem_path).close()
    c = doctor.memory_index_check(mem_path, src, now=T0)
    assert c.name == "memory index fresh"
    assert (c.ok, c.required) == (False, True)
    assert c.detail.startswith("index stale:")


def test_doctor_warns_between_30_min_and_24h(paths) -> None:
    src, mem_path = paths
    _log(src, [("x", T0 - timedelta(hours=2))])
    memory.Memory(mem_path).close()
    c = doctor.memory_index_check(mem_path, src, now=T0)
    assert (c.ok, c.required) == (False, False)
    assert c.detail.startswith("index stale:")


def test_doctor_ok_when_fed(paths) -> None:
    src, mem_path = paths
    _log(src, [("x", T0 - timedelta(hours=2))])
    memory.feed(mem_path, src, now=lambda: T0)
    c = doctor.memory_index_check(mem_path, src, now=T0)
    assert c.ok and c.required


def test_doctor_missing_index_warns_in_legacy_and_fails_otherwise(paths) -> None:
    src, mem_path = paths
    _log(src, [("x", T0)])
    c = doctor.memory_index_check(mem_path, src, now=T0, mode="legacy")
    assert (c.ok, c.required) == (False, False) and "missing" in c.detail
    c = doctor.memory_index_check(mem_path, src, now=T0, mode="compact")
    assert (c.ok, c.required) == (False, True)


# --- continuity driver ----------------------------------------------------------------------------

NOW = T0.timestamp()


def _drive(tmp_path, feed, alarms, now=NOW, lag=None):
    d = tmp_path / "state"
    WorkQueue(d)
    return continuity.run_once(
        d, now, unanswered=lambda: None, activity_files=lambda: [], usage=lambda: {"verdict": "normal"},
        running=lambda: True, restart=lambda: True, refresh=lambda: "", rotation_check=lambda dry: ("off", False),
        alarm=lambda text: alarms.append(text) or True, feed=feed, lag=lag)


def test_driver_feeds_the_index_every_pass(tmp_path) -> None:
    calls = []
    line = _drive(tmp_path, lambda: calls.append(1) or {"added": 3}, [],
                  lag=lambda: memory.IndexLag("fresh", 0, 0.0, None, None))
    assert calls == [1]
    assert " index=+3" in line


def test_driver_feed_failure_never_breaks_the_pass(tmp_path) -> None:
    def boom():
        raise RuntimeError("locked")

    line = _drive(tmp_path, boom, [], lag=lambda: memory.IndexLag("fresh", 0, 0.0, None, None))
    assert "decision=" in line and "index=error RuntimeError" in line


def test_driver_alarms_once_a_day_when_lag_over_two_hours(tmp_path) -> None:
    alarms: list[str] = []
    stale = lambda: memory.IndexLag("warn", 12, 3 * 3600.0, None, "2026-11-23T20:02:00+00:00")  # noqa: E731
    _drive(tmp_path, lambda: {"added": 0}, alarms, lag=stale)
    _drive(tmp_path, lambda: {"added": 0}, alarms, now=NOW + 3600, lag=stale)
    assert len(alarms) == 1
    assert "memory index stale" in alarms[0] and "12 rows" in alarms[0]
    _drive(tmp_path, lambda: {"added": 0}, alarms, now=NOW + 86400 + 60, lag=stale)
    assert len(alarms) == 2


def test_driver_does_not_alarm_under_two_hours(tmp_path) -> None:
    alarms: list[str] = []
    _drive(tmp_path, lambda: {"added": 0}, alarms,
           lag=lambda: memory.IndexLag("warn", 2, 3600.0, None, None))
    assert alarms == []


def test_dry_run_does_not_feed(tmp_path) -> None:
    calls = []
    d = tmp_path / "state"
    WorkQueue(d)
    continuity.run_once(d, NOW, dry_run=True, unanswered=lambda: None, activity_files=lambda: [],
                        usage=lambda: {"verdict": "normal"}, running=lambda: True, refresh=lambda: "",
                        rotation_check=lambda dry: ("off", False), feed=lambda: calls.append(1) or {"added": 0})
    assert calls == []


# --- [memory] mode --------------------------------------------------------------------------------


def test_memory_mode_defaults_to_legacy_and_rejects_unknown(monkeypatch, tmp_path) -> None:
    from cimcime.config import memory_mode

    monkeypatch.delenv("CIMCIME_MEMORY_MODE", raising=False)
    cfg = tmp_path / "c.toml"
    cfg.write_text("[memory]\nmode = \"compact\"\n")
    monkeypatch.setenv("CIMCIME_CONFIG", str(cfg))
    monkeypatch.chdir(tmp_path)
    assert memory_mode() == ("compact", None)
    cfg.write_text("[memory]\nmode = \"turbo\"\n")
    mode, warning = memory_mode()
    assert mode == "legacy" and "turbo" in warning
    cfg.write_text("repo = \"a/b\"\n")
    assert memory_mode() == ("legacy", None)
    monkeypatch.setenv("CIMCIME_MEMORY_MODE", "budget")
    assert memory_mode() == ("budget", None)


# --- review fixes on PR #208 ---------------------------------------------------------------------


def test_feed_without_prune_never_deletes_old_rows(paths) -> None:
    src, mem_path = paths
    m = memory.Memory(mem_path, now=lambda: T0)
    old = (T0 - timedelta(days=memory.RETENTION_DAYS + 5)).isoformat()
    m.add_row("general", "messages", "old", old, "ancient note", "owner")
    m.close()
    _log(src, [("fresh", T0 - timedelta(hours=1))])
    out = memory.feed(mem_path, src, now=lambda: T0, prune=False)
    assert out["pruned"] == 0
    m = memory.Memory(mem_path, now=lambda: T0)
    assert m._conn.execute("SELECT COUNT(*) FROM chunks WHERE source_id = 'old'").fetchone()[0] == 1
    m.close()
    memory.feed(mem_path, src, now=lambda: T0)  # the manual path keeps pruning
    m = memory.Memory(mem_path, now=lambda: T0)
    assert m._conn.execute("SELECT COUNT(*) FROM chunks WHERE source_id = 'old'").fetchone()[0] == 0
    m.close()


def test_driver_default_feed_does_not_prune(paths, monkeypatch) -> None:
    src, mem_path = paths
    m = memory.Memory(mem_path)
    m.add_row("general", "messages", "old", (datetime.now(timezone.utc) - timedelta(days=memory.RETENTION_DAYS + 5)).isoformat(),
              "ancient note", "owner")
    m.close()
    _log(src, [("fresh", datetime.now(timezone.utc))])
    monkeypatch.setattr(memory, "default_path", lambda: mem_path)
    monkeypatch.setattr(continuity, "default_path", lambda: src)
    continuity._default_feed()
    m = memory.Memory(mem_path)
    assert m._conn.execute("SELECT COUNT(*) FROM chunks WHERE source_id = 'old'").fetchone()[0] == 1
    m.close()


def test_feed_reports_busy_when_database_is_locked(paths) -> None:
    src, mem_path = paths
    _log(src, [("x", T0)])
    memory.Memory(mem_path).close()
    blocker = sqlite3.connect(mem_path)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        import time

        t = time.monotonic()
        out = memory.feed(mem_path, src, now=lambda: T0, busy_timeout_ms=200)
        assert time.monotonic() - t < 5
        assert out.get("busy") is True and out["added"] == 0
    finally:
        blocker.rollback()
        blocker.close()


def test_driver_logs_index_busy(tmp_path) -> None:
    state = {}
    out = continuity._feed_index(lambda: {"added": 0, "busy": True}, lambda: memory.IndexLag("fresh", 0, 0.0, None, None),
                                 state, NOW_TS, lambda t: True)
    assert "index=busy" in out


NOW_TS = T0.timestamp()


def test_doctor_missing_message_log_is_not_a_required_failure(tmp_path) -> None:
    c = doctor.memory_index_check(tmp_path / "memory.db", tmp_path / "nope.db", now=T0, mode="compact")
    assert c.ok and not c.required
    assert "no message log yet" in c.detail


def test_doctor_unreadable_existing_log_still_fails_required(tmp_path) -> None:
    bad = tmp_path / "messages.db"
    bad.write_bytes(b"not a database" * 100)
    c = doctor.memory_index_check(tmp_path / "memory.db", bad, now=T0, mode="compact")
    assert (c.ok, c.required) == (False, True)
