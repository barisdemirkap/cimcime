import json
import os
import xml.dom.minidom as md
from pathlib import Path

import pytest

from cimcime import continuity, doctor, service
from cimcime.cli import _local_command
from cimcime.workqueue import STALE_CLAIM_S, WorkQueue, parse_when

NOW = 1_800_000_000.0
NORMAL = {"verdict": "normal"}


def _file(tmp_path, name, age_min):
    f = tmp_path / name
    f.write_text("x")
    t = NOW - age_min * 60
    os.utime(f, (t, t))
    return f


class Env:
    """Drives continuity.run_once with fakes; records restarts."""

    def __init__(self, tmp_path):
        self.dir = tmp_path / "state"
        self.q = WorkQueue(self.dir)
        self.restarts = 0
        self.unanswered = None
        self.usage = NORMAL
        self.idle_min = 30
        self.is_running = True
        self.tmp = tmp_path

    def go(self, now=NOW, **kw):
        files = [] if self.idle_min is None else [_file(self.tmp, "act.out", self.idle_min)]

        def restart():
            self.restarts += 1
            return True

        return continuity.run_once(
            self.dir, now, unanswered=lambda: self.unanswered, activity_files=lambda: files,
            usage=lambda: self.usage, running=lambda: self.is_running, restart=restart, **kw)


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    e.q.add("do the thing", now=NOW - 100)
    return e


def test_nudges_when_idle_and_due(env):
    line = env.go()
    assert "decision=nudge" in line and env.restarts == 1
    assert "decision=nudge" in (env.dir / "continuity.log").read_text()


def test_dry_run_does_not_restart(env):
    assert "reason=dry-run" in env.go(dry_run=True) and env.restarts == 0


def test_busy_never_restarts(env):
    env.idle_min = 9
    assert "busy" in env.go() and env.restarts == 0
    env.idle_min = 10
    assert "decision=nudge" in env.go()


def test_no_activity_data_no_nudge(env):
    env.idle_min = None
    assert "no-activity-data" in env.go() and env.restarts == 0


def test_no_due_items(tmp_path):
    e = Env(tmp_path)
    assert "no-due-items" in e.go() and e.restarts == 0
    e.q.add("later", not_before=NOW + 60)
    assert "no-due-items" in e.go() and e.restarts == 0


def test_pause_switch(env):
    env.q.set_paused(True)
    assert "paused" in env.go() and env.restarts == 0
    env.q.set_paused(False)
    assert "decision=nudge" in env.go()


def test_unanswered_owner_message_blocks(env):
    env.unanswered = object()
    assert "unanswered-owner-message" in env.go() and env.restarts == 0


def test_service_down_is_watchdog_business(env):
    env.is_running = False
    assert "service-not-running" in env.go() and env.restarts == 0


@pytest.mark.parametrize("verdict", ["stop_dev"])
def test_stop_dev_blocks(env, verdict):
    env.usage = {"verdict": verdict}
    assert f"usage-{verdict}" in env.go() and env.restarts == 0
    assert len(env.q.due(NOW)) == 1  # not deferred, simply untouched


def test_usage_watch_allows(env):
    env.usage = {"verdict": "watch"}
    assert "decision=nudge" in env.go()


def test_usage_defer_sets_not_before_from_reset(env):
    reset = NOW + 7200
    env.usage = {"verdict": "defer", "five_hour": 95, "seven_day": 10, "resets_at": {"five_hour": reset, "seven_day": NOW + 99999}}
    assert "usage-defer" in env.go() and env.restarts == 0
    assert env.q.list()[0]["not_before"] == reset
    assert env.q.due(NOW) == [] and len(env.q.due(reset)) == 1


def test_usage_defer_fallback_without_reset(env):
    env.usage = {"verdict": "defer", "five_hour": 95, "seven_day": 10, "resets_at": {}}
    env.go()
    assert env.q.list()[0]["not_before"] == NOW + continuity.DEFER_FALLBACK_S


def test_cooldown_20_min(env):
    env.idle_min = 600  # session silent for hours before and after
    env.go()
    assert "cooldown-20m" in env.go(now=NOW + 15 * 60) and env.restarts == 1
    assert "decision=nudge" in env.go(now=NOW + 31 * 60) and env.restarts == 2


def test_new_session_grace_if_no_activity_since_nudge(env):
    env.go()
    # activity older than the nudge, only 5 minutes after it
    assert "awaiting-session-start" in env.go(now=NOW + 5 * 60) and env.restarts == 1


def test_daily_cap(env):
    env.idle_min = 100000
    for i in range(continuity.DAILY_MAX):
        assert "decision=nudge" in env.go(now=NOW + i * 31 * 60)
    assert "daily-cap" in env.go(now=NOW + continuity.DAILY_MAX * 31 * 60) and env.restarts == continuity.DAILY_MAX
    # old nudges age out of the 24h window
    assert "decision=nudge" in env.go(now=NOW + 86400 + 31 * 60)


def test_restart_failure_is_logged_not_counted(env):
    line = continuity.run_once(env.dir, NOW, unanswered=lambda: None, activity_files=lambda: [_file(env.tmp, "a", 60)],
                               usage=lambda: NORMAL, running=lambda: True, restart=lambda: False)
    assert "restart-failed" in line
    assert json.loads((env.dir / "continuity.state.json").read_text())["nudges"] == []


# -- queue ---------------------------------------------------------------

def test_next_orders_by_priority_then_id_and_claims(tmp_path):
    q = WorkQueue(tmp_path)
    a = q.add("a", priority=1, now=NOW)
    b = q.add("b", priority=5, now=NOW)
    c = q.add("c", priority=5, now=NOW)
    assert q.next(NOW)["id"] == b["id"]
    got = q.next(NOW)
    assert got["id"] == c["id"] and got["status"] == "active" and got["claimed_at"] == NOW
    assert q.next(NOW)["id"] == a["id"]
    assert q.next(NOW) is None


def test_not_before_respected(tmp_path):
    q = WorkQueue(tmp_path)
    q.add("later", not_before=NOW + 10)
    assert q.next(NOW) is None
    assert q.next(NOW + 10)["task"] == "later"


def test_stale_claim_recovery(tmp_path):
    q = WorkQueue(tmp_path)
    q.add("x")
    q.next(NOW)
    assert q.due(NOW + STALE_CLAIM_S - 1) == []
    assert len(q.due(NOW + STALE_CLAIM_S)) == 1
    assert q.next(NOW + STALE_CLAIM_S)["claimed_at"] == NOW + STALE_CLAIM_S


def test_done_defer_and_pause(tmp_path):
    q = WorkQueue(tmp_path)
    i = q.add("x")["id"]
    q.next(NOW)
    q.defer(i, NOW + 500, note="state so far")
    item = q.list()[0]
    assert item["status"] == "pending" and item["not_before"] == NOW + 500 and item["note"] == "state so far"
    q.next(NOW + 500)
    q.done(i, note="finished")
    assert q.list() == [] and q.list(include_done=True)[0]["note"] == "finished"
    q.add("y")
    q.set_paused(True)
    assert q.next(NOW) is None and q.paused()
    with pytest.raises(KeyError):
        q.done(99)


def test_parse_when():
    assert parse_when("1800000000") == 1800000000.0
    assert parse_when("2026-01-01T00:00:00Z") == parse_when("2026-01-01T00:00:00")
    with pytest.raises(ValueError):
        parse_when("tomorrow-ish")


def test_defer_until_from_picks_blocking_window():
    u = {"five_hour": 10, "seven_day": 95, "resets_at": {"five_hour": NOW + 1, "seven_day": NOW + 5000}}
    assert continuity.defer_until_from(u, NOW) == NOW + 5000


# -- cli -----------------------------------------------------------------

def test_cli_queue_roundtrip(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path))
    assert _local_command(["queue", "add", "ship it", "--priority", "3", "--project", "p"]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == 1
    assert _local_command(["queue", "list"]) == 0
    assert json.loads(capsys.readouterr().out)["items"][0]["task"] == "ship it"
    _local_command(["queue", "next"])
    assert json.loads(capsys.readouterr().out)["status"] == "active"
    _local_command(["queue", "defer", "1", "--until", "2999-01-01T00:00:00Z"])
    capsys.readouterr()
    _local_command(["queue", "next"])
    assert json.loads(capsys.readouterr().out)["item"] is None
    _local_command(["queue", "pause"])
    assert json.loads(capsys.readouterr().out) == {"paused": True}
    assert _local_command(["queue", "done", "1", "--note", "n"]) == 0
    assert _local_command(["queue", "done", "42"]) == 1


def test_cli_continuity_dry_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path))
    assert _local_command(["continuity", "--dry-run"]) == 0
    assert "decision=skip" in capsys.readouterr().out


# -- service rendering + doctor ----------------------------------------------

def _spec():
    return service.Spec(Path("/work"), "/bin/claude", "/bin/cimcime", "/bin:/usr/bin", Path("/logs"))


def test_launchd_continuity_plist():
    text = service.render_launchd_continuity(_spec())
    md.parseString(text)
    assert "com.cimcime.continuity" in text and "<integer>300</integer>" in text and "<string>continuity</string>" in text


def test_systemd_continuity_units():
    assert "ExecStart=/bin/cimcime continuity" in service.render_systemd_continuity_service(_spec())
    assert "OnUnitActiveSec=5min" in service.render_systemd_continuity_timer()


def test_doctor_warns_due_items_without_driver():
    c = doctor.continuity_check(due=2, installed=False)
    assert not c.ok and not c.required and "service install" in c.detail
    assert doctor.continuity_check(due=2, installed=True).ok
    assert doctor.continuity_check(due=0, installed=False).ok


def test_usage_unknown_wakes_only_a_long_idle_session(env):
    env.usage = {"verdict": "unknown"}
    env.idle_min = 20
    assert "usage-unknown" in env.go() and env.restarts == 0
    env.idle_min = 31
    assert "decision=nudge" in env.go() and env.restarts == 1


def test_corrupt_queue_fails_loud_and_keeps_a_copy(tmp_path):
    from cimcime.workqueue import QueueCorrupt, WorkQueue
    (tmp_path / "queue.json").write_text("{not json", encoding="utf-8")
    q = WorkQueue(tmp_path)
    with pytest.raises(QueueCorrupt):
        q.due(NOW)
    assert (tmp_path / "queue.json").read_text(encoding="utf-8") == "{not json"
    assert list(tmp_path.glob("queue.json.corrupt-*"))


def test_run_once_logs_refresh_and_survives_errors(tmp_path):
    def boom():
        raise RuntimeError("x")

    line = continuity.run_once(tmp_path, NOW, unanswered=lambda: None, activity_files=lambda: [],
                               usage=lambda: {"verdict": "normal"}, running=lambda: True, refresh=boom)
    assert "refresh-error RuntimeError" in line


def test_continuity_log_line_shows_all_predicates(tmp_path):
    from cimcime.continuity import run_once

    (tmp_path / "queue.json").write_text("{}")
    line = run_once(
        tmp_path, now=1_000_000.0, dry_run=True,
        unanswered=lambda: None, activity_files=lambda: [], usage=lambda: {"verdict": "unknown"},
        running=lambda: True, refresh=lambda: "r",
    )
    assert "preds[" in line and "paused=" in line
