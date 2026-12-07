"""Gate (a) of board run 20261207-134425-e965: a `doctor` check and a driver alarm on the last hook result,
compactions per day and p90 context. Active only when `[memory] mode` is not legacy (in legacy, p90 is
412k by design and no compaction hook is installed): there the check only reports the numbers."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from cimcime import continuity, doctor, memory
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


def test_compact_mode_fails_on_too_many_compactions(tmp_path) -> None:
    c = doctor.compaction_health_check(tmp_path, health=_health(compactions=13), mode="compact", now=T0)
    assert not c.ok and "13 compactions in 24 h" in c.detail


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
