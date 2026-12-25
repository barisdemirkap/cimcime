import json
import sqlite3
import time
from contextlib import closing

import pytest

from cimcime import usage_guard, usage_history

R5, R7 = 20_000, 90_000


@pytest.fixture(autouse=True)
def _own_state_dir(monkeypatch):
    monkeypatch.delenv(usage_history.HISTORY_ENV, raising=False)  # the readings go next to the files under test


def _statusline(d, t, five, seven, r5=R5, r7=R7):
    (d / "statusline.json").write_text(json.dumps({"captured_at": t, "data": {"rate_limits": {
        "five_hour": {"used_percentage": five, "resets_at": r5}, "seven_day": {"used_percentage": seven, "resets_at": r7}}}}))


def _rows(d):
    return [tuple(r.values()) for r in usage_history.load(d)]


def test_check_records_the_fresh_reading_with_both_reset_times(tmp_path):
    _statusline(tmp_path, 1000, 4, 16)
    usage_guard.check(tmp_path, now=1010)
    assert _rows(tmp_path) == [(1000, 1000, 4, 16, R5, R7, "statusline")]


def test_same_reading_seen_again_is_not_added(tmp_path):
    _statusline(tmp_path, 1000, 4, 16)
    for now in (1010, 1020, 1030):
        usage_guard.check(tmp_path, now=now)
    assert len(_rows(tmp_path)) == 1


def test_unchanged_values_extend_the_row_and_a_change_adds_one(tmp_path):
    for t, five in ((1000, 4), (1300, 4), (1600, 5)):
        _statusline(tmp_path, t, five, 16)
        usage_guard.check(tmp_path, now=t)
    assert [r[:3] for r in _rows(tmp_path)] == [(1000, 1300, 4), (1600, 1600, 5)]


def test_same_percentages_in_a_new_window_are_a_new_reading(tmp_path):
    _statusline(tmp_path, 1000, 0, 16)
    usage_guard.check(tmp_path, now=1000)
    _statusline(tmp_path, 1300, 0, 16, r5=R5 + 18_000)
    usage_guard.check(tmp_path, now=1300)
    assert [r[4] for r in _rows(tmp_path)] == [R5, R5 + 18_000]


def test_stale_future_and_expired_window_readings_are_not_recorded(tmp_path):
    _statusline(tmp_path, 1000, 4, 16)
    usage_guard.check(tmp_path, now=1000 + usage_guard.MAX_AGE_S + 1)  # stale
    usage_guard.check(tmp_path, now=100)                               # captured in the future
    _statusline(tmp_path, R5 + 5, 90, 16)                              # the five-hour window had already ended
    usage_guard.check(tmp_path, now=R5 + 10)
    assert _rows(tmp_path) == []


def test_monitor_copy_without_reset_times_does_not_hide_the_reading_behind_it(tmp_path):
    _statusline(tmp_path, 1000, 4, 16)
    (tmp_path / "usage.json").write_text(json.dumps(
        {"checked_at": 1000.5, "data_age_s": 0, "percent": {"five_hour": 4, "seven_day": 16}}))
    assert usage_guard.check(tmp_path, now=1010)["source"] == "usage.json"
    assert _rows(tmp_path) == [(1000, 1000, 4, 16, R5, R7, "statusline")]


def test_missing_reset_time_is_unknown_not_zero(tmp_path):
    _statusline(tmp_path, 1000, 4, 16, r5=None)
    usage_guard.check(tmp_path, now=1000)
    assert _rows(tmp_path)[0][4] is None


def test_probe_is_recorded_when_it_is_taken(tmp_path):
    out = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
        "five_hour": {"utilization": 0.123, "resetsAt": R5}, "seven_day": {"utilization": 0.16, "resetsAt": R7}}}})
    assert usage_guard.refresh_if_stale(tmp_path, now=1000, spawn=lambda: out) == "refresh-ok"
    assert _rows(tmp_path) == [(1000, 1000, 12.3, 16, R5, R7, "probe")]


def test_history_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(usage_history, "MAX_ROWS", 3)
    for i in range(6):
        _statusline(tmp_path, 1000 + i, i, 16)
        usage_guard.check(tmp_path, now=1000 + i)
    assert [r[2] for r in _rows(tmp_path)] == [3, 4, 5]


@pytest.mark.parametrize("damage", ["directory", "garbage", "locked"])
def test_a_write_failure_never_changes_the_verdict(tmp_path, damage):
    _statusline(tmp_path, 1000, 4, 16)
    target = tmp_path / usage_history.HISTORY_FILE
    lock = None
    if damage == "directory":
        target.mkdir()
    elif damage == "garbage":
        target.write_text("not a database, but long enough to be read as a broken header " * 5)
    else:
        lock = sqlite3.connect(target, isolation_level=None)
        lock.execute("BEGIN EXCLUSIVE")
    try:
        got = usage_guard.check(tmp_path, now=1010)
    finally:
        if lock:
            lock.close()
    assert (got["verdict"], got["five_hour"], got["resets_at"]["five_hour"]) == ("normal", 4, R5)


def test_a_held_lock_never_holds_up_the_verdict(tmp_path, monkeypatch):
    """What SQLite is told decides, not the clock: no lock wait, and one attempt instead of one per statement."""
    _statusline(tmp_path, 1000, 4, 16)
    waits, statements = [], []

    class Counting(sqlite3.Connection):
        def execute(self, sql, *args):
            statements.append(sql)
            return super().execute(sql, *args)

    real = sqlite3.connect

    def connect(path, timeout=5.0, **kw):  # 5 s is SQLite's own default in Python
        waits.append(timeout)
        return real(path, timeout=timeout, factory=Counting, **kw)

    with closing(real(tmp_path / usage_history.HISTORY_FILE, isolation_level=None)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        monkeypatch.setattr(sqlite3, "connect", connect)
        start = time.monotonic()
        assert usage_guard.check(tmp_path, now=1010)["verdict"] == "normal"
        took = time.monotonic() - start
    assert waits == [0] and len(statements) == 1
    assert took < 4  # generous for a loaded machine, and still under that default wait
    usage_guard.check(tmp_path, now=1020)  # the lock is gone: the next check stores the skipped reading
    assert [r[:3] for r in _rows(tmp_path)] == [(1000, 1000, 4)]


def test_reading_a_missing_history_creates_nothing(tmp_path):
    assert usage_history.load(tmp_path) == []
    assert list(tmp_path.iterdir()) == []
