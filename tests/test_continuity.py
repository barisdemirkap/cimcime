import json
import os
import re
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
        self.activity = "act.out"
        self.is_running = True
        self.tmp = tmp_path

    def go(self, now=NOW, **kw):
        files = [] if self.idle_min is None else [_file(self.tmp, self.activity, self.idle_min)]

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
    env.usage = {"verdict": "defer", "five_hour": 98, "seven_day": 10, "resets_at": {"five_hour": reset, "seven_day": NOW + 99999}}
    assert "usage-defer" in env.go() and env.restarts == 0
    assert env.q.list()[0]["not_before"] == reset
    assert env.q.due(NOW) == [] and len(env.q.due(reset)) == 1


def test_usage_defer_fallback_without_reset(env):
    env.usage = {"verdict": "defer", "five_hour": 98, "seven_day": 10, "resets_at": {}}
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
    u = {"five_hour": 10, "seven_day": 98, "resets_at": {"five_hour": NOW + 1, "seven_day": NOW + 5000}}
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


# -- lost-time ledger ----------------------------------------------------------

def _ledger(d):
    return [json.loads(x) for x in (d / "queue-ledger.jsonl").read_text().splitlines()]


def test_claim_appends_a_ledger_row(tmp_path):
    q = WorkQueue(tmp_path)
    q.add("x" * 300, not_before=NOW - 500, now=NOW - 9000)
    q.next(NOW)
    (row,) = _ledger(tmp_path)
    assert set(row) == {"id", "task", "due_at", "claimed_at", "wait_s"}
    assert row["id"] == 1 and len(row["task"]) == 120
    assert row["due_at"] == NOW - 500 and row["claimed_at"] == NOW and row["wait_s"] == 500


def test_ledger_waits_from_creation_without_not_before_and_skips_empty_claims(tmp_path):
    q = WorkQueue(tmp_path)
    assert q.next(NOW) is None and not (tmp_path / "queue-ledger.jsonl").exists()
    q.add("a", now=NOW - 90)
    q.next(NOW)
    assert _ledger(tmp_path)[0]["wait_s"] == 90
    q.set_paused(True)
    q.add("b", now=NOW - 90)
    q.next(NOW)  # paused: nothing claimed, no row
    assert len(_ledger(tmp_path)) == 1


def test_ledger_stale_reclaim_waits_from_the_stale_window(tmp_path):
    q = WorkQueue(tmp_path)
    q.add("a", now=NOW)
    q.next(NOW)
    q.next(NOW + STALE_CLAIM_S + 120)
    assert _ledger(tmp_path)[1]["wait_s"] == 120


def test_ledger_write_failure_never_blocks_the_claim(tmp_path):
    q = WorkQueue(tmp_path)
    q.add("a", now=NOW)
    (tmp_path / "queue-ledger.jsonl").mkdir()  # appending to a directory raises OSError
    assert q.next(NOW)["status"] == "active"


def test_any_ledger_failure_never_loses_a_claimed_item(tmp_path, monkeypatch):
    """The claim is saved before the ledger row: whatever the ledger raises, the item must still be returned."""
    from cimcime import workqueue

    q = WorkQueue(tmp_path)
    q.add("a", now=NOW)
    real = workqueue.json.dumps

    def dumps(obj, *a, **k):
        if isinstance(obj, dict) and "wait_s" in obj:
            raise TypeError("not serializable")
        return real(obj, *a, **k)

    monkeypatch.setattr(workqueue.json, "dumps", dumps)
    item = q.next(NOW)
    assert item is not None and item["status"] == "active"


def test_ledger_summary_median_max_and_over_30_min(tmp_path):
    from cimcime.workqueue import ledger_summary

    rows = [{"id": i, "task": "t", "due_at": 0, "claimed_at": NOW - age, "wait_s": w}
            for i, (age, w) in enumerate([(100, 60), (200, 600), (300, 2400), (8 * 86400, 99999)])]
    (tmp_path / "queue-ledger.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    line = ledger_summary(tmp_path, 7, NOW)
    assert "3 claimed" in line and "median 10 min" in line and "max 40 min" in line and "1 waited over 30 min" in line
    assert "no items claimed" in ledger_summary(tmp_path / "none", 7, NOW)


def test_status_snapshot_has_the_weekly_ledger_line(tmp_path, monkeypatch):
    from cimcime import monitor

    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(monitor.service, "is_running", lambda: True)
    assert "queue wait (last 7d): no items claimed" in monitor.snapshot(workdir=tmp_path)


# -- stall alarm ---------------------------------------------------------------

class Alarm:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, text):
        self.sent.append(text)
        return self.ok


@pytest.fixture
def stalled(env):
    """A due item that has waited 40 min, session idle but the driver is cooling down (a skip)."""
    env.q.add("old", now=NOW - 3600, not_before=NOW - 40 * 60)
    env.q.done(1)  # drop the fixture's own 100 s item so the 40 min item is the only due one
    env.nudged_at = NOW - 5 * 60
    (env.dir / "continuity.state.json").write_text(json.dumps({"nudges": [env.nudged_at]}))
    return env


def test_stall_alarm_once_per_stall(stalled):
    a = Alarm()
    assert "stall-alarm=sent" in stalled.go(alarm=a)
    assert len(a.sent) == 1 and "item 2" in a.sent[0] and "40 min" in a.sent[0]
    stalled.go(NOW + 300, alarm=a)
    stalled.go(NOW + 7200, alarm=a)
    assert len(a.sent) == 1
    # stall over (item claimed), then a new stall alarms again
    stalled.q.next(NOW + 7300)
    stalled.q.done(2)
    stalled.go(NOW + 7400, alarm=a)  # nothing due: the stall is over, the memory of it is cleared
    assert "stall_alarm_sent_at" not in json.loads((stalled.dir / "continuity.state.json").read_text())
    later = NOW + continuity.STALL_ALARM_GAP_S
    state = json.loads((stalled.dir / "continuity.state.json").read_text())
    state["nudges"] = [later - 60 * i for i in range(30)]
    (stalled.dir / "continuity.state.json").write_text(json.dumps(state))
    stalled.q.add("newer", now=later, not_before=later)
    stalled.go(later + 31 * 60, alarm=a)  # daily-cap skip, new item waited 31 min, 6 h after the first alarm
    assert len(a.sent) == 2 and "item 3" in a.sent[1]


def test_no_stall_alarm_up_to_30_minutes(env):
    env.q.add("recent", now=NOW, not_before=NOW - 30 * 60)
    env.q.done(1)
    (env.dir / "continuity.state.json").write_text(json.dumps({"nudges": [NOW - 60]}))
    a = Alarm()
    env.go(alarm=a)
    assert a.sent == []


@pytest.mark.parametrize("verdict", ["defer", "stop_dev"])
def test_no_stall_alarm_when_usage_rules_defer_work(stalled, verdict):
    stalled.usage = {"verdict": verdict, "five_hour": 99, "seven_day": 99}
    a = Alarm()
    stalled.go(alarm=a)
    assert a.sent == []


def test_no_stall_alarm_when_paused_busy_unanswered_or_service_down(stalled):
    a = Alarm()
    stalled.idle_min = 2
    stalled.activity = "act.jsonl"  # terminal output alone would not stop the clock (test_hung_turn.py)
    stalled.go(alarm=a)  # busy
    stalled.idle_min = 30
    stalled.unanswered = type("U", (), {"age_min": 1})()
    stalled.go(alarm=a)
    stalled.unanswered = None
    stalled.is_running = False
    stalled.go(alarm=a)
    stalled.is_running = True
    stalled.q.set_paused(True)
    stalled.go(alarm=a)
    assert a.sent == []


def test_stall_alarm_not_sent_on_dry_run_and_not_when_nudging(stalled):
    a = Alarm()
    stalled.go(dry_run=True, alarm=a)
    (stalled.dir / "continuity.state.json").write_text(json.dumps({"nudges": []}))
    assert "decision=nudge" in stalled.go(alarm=a)
    assert a.sent == []


def test_failed_alarm_send_is_retried_next_pass_and_never_breaks_the_driver(stalled):
    assert "stall-alarm=failed" in stalled.go(alarm=Alarm(ok=False))

    def boom(text):
        raise OSError("down")

    assert "stall-alarm=failed" in stalled.go(NOW + 60, alarm=boom)
    good = Alarm()
    assert "stall-alarm=sent" in stalled.go(NOW + 120, alarm=good) and len(good.sent) == 1


def test_send_alarm_uses_the_watchdog_sender(monkeypatch):
    from cimcime import watchdog

    calls = []
    monkeypatch.setattr(watchdog, "read_token", lambda: "TOKEN")
    monkeypatch.setattr(watchdog, "owner_chat_id", lambda: "42")
    monkeypatch.setattr(watchdog, "send_alert", lambda tok, chat, text: calls.append((tok, chat, text)) or True)
    assert continuity.send_alarm("hi") is True and calls == [("TOKEN", "42", "hi")]
    monkeypatch.setattr(watchdog, "read_token", lambda: None)
    assert continuity.send_alarm("hi") is False and len(calls) == 1


def test_the_suite_cannot_reach_telegram():
    with pytest.raises(AssertionError, match="real Telegram"):
        continuity.watchdog.send_alert("t", "c", "x")


# -- drill ---------------------------------------------------------------------

def _drill(tmp_path, **kw):
    kw.setdefault("unanswered", lambda: None)
    kw.setdefault("activity_files", lambda: [_file(tmp_path, "act.out", 30)])
    kw.setdefault("usage", lambda: NORMAL)
    kw.setdefault("running", lambda: True)
    return continuity.drill(tmp_path / "state", NOW, **kw)


def _snapshot(d):
    return {p.name: p.read_bytes() for p in d.rglob("*") if p.is_file()}


def test_drill_decides_without_changing_anything(tmp_path):
    q = WorkQueue(tmp_path / "state")
    q.add("work", now=NOW - 100)
    before = _snapshot(tmp_path / "state")
    ok, detail = _drill(tmp_path)
    assert ok and detail == "decision=nudge reason=due-work"
    assert _snapshot(tmp_path / "state") == before


def test_drill_does_not_reschedule_items_on_a_defer_verdict(tmp_path):
    WorkQueue(tmp_path / "state").add("work", now=NOW - 100)
    before = _snapshot(tmp_path / "state")
    ok, detail = _drill(tmp_path, usage=lambda: {"verdict": "defer", "five_hour": 99})
    assert ok and "reason=usage-defer" in detail
    assert _snapshot(tmp_path / "state") == before


def test_drill_ok_with_no_state_at_all(tmp_path):
    ok, detail = _drill(tmp_path)
    assert ok and "no-due-items" in detail and not (tmp_path / "state").exists()


def test_drill_fails_on_unreadable_queue_and_leaves_no_copy(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "queue.json").write_text("{not json")
    ok, detail = _drill(tmp_path)
    assert not ok and "cannot decide" in detail
    assert [p.name for p in state.iterdir()] == ["queue.json"]


def test_drill_fails_on_unreadable_state_file(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "continuity.state.json").write_text("garbage")
    ok, detail = _drill(tmp_path)
    assert not ok and "cannot decide" in detail


def test_drill_fails_when_a_predicate_raises(tmp_path):
    def boom():
        raise RuntimeError("no launchctl")

    WorkQueue(tmp_path / "state").add("work", now=NOW - 100)
    ok, detail = _drill(tmp_path, running=boom)
    assert not ok and "RuntimeError" in detail


def test_cli_drill_ok(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(continuity, "drill", lambda: (True, "decision=skip reason=no-due-items"))
    assert _local_command(["continuity", "--drill", "--alarm-on-fail"]) == 0
    assert capsys.readouterr().out.strip() == "drill ok: decision=skip reason=no-due-items"


def test_cli_drill_failure_alarms_only_with_the_flag(monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(continuity, "drill", lambda: (False, "cannot decide: x"))
    monkeypatch.setattr(continuity, "send_alarm", lambda t: sent.append(t) or True)
    assert _local_command(["continuity", "--drill"]) == 1 and sent == []
    assert "cannot decide: x" in capsys.readouterr().err
    assert _local_command(["continuity", "--drill", "--alarm-on-fail"]) == 1 and len(sent) == 1
    assert "cannot decide: x" in sent[0]


def test_cli_drill_failure_survives_a_broken_sender(monkeypatch):
    monkeypatch.setattr(continuity, "drill", lambda: (False, "x"))
    monkeypatch.setattr(continuity, "send_alarm", lambda t: (_ for _ in ()).throw(OSError("net")))
    assert _local_command(["continuity", "--drill", "--alarm-on-fail"]) == 1


# -- doctor: launchd job arguments ---------------------------------------------

def _plist(dir_, name, args):
    import plistlib

    dir_.mkdir(parents=True, exist_ok=True)
    (dir_ / f"{name}.plist").write_bytes(plistlib.dumps({"Label": name, "ProgramArguments": args}))


def test_validate_args_uses_the_real_parsers_without_running_anything(tmp_path, monkeypatch):
    from cimcime import cli
    from cimcime.cli import validate_args

    def boom(*a, **k):
        raise AssertionError("validation dispatched a real command")

    monkeypatch.setattr(cli, "_local_command", boom)
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path))
    assert validate_args(["continuity", "--drill", "--alarm-on-fail"]) == ("accepted", "")
    assert validate_args(["continuity"]) == ("accepted", "")
    assert validate_args(["continuity", "--help"]) == ("accepted", "")
    status, msg = validate_args(["continuity", "--nope"])
    assert status == "rejected" and "unrecognized arguments: --nope" in msg
    assert validate_args(["queue", "next"]) == ("accepted", "")
    assert validate_args(["queue", "frobnicate"])[0] == "rejected"
    assert validate_args(["queue", "done", "x"])[0] == "rejected"
    assert validate_args(["nonsense"])[0] == "rejected"
    assert validate_args([])[0] == "rejected"
    assert list(tmp_path.iterdir()) == []  # nothing ran: no queue, no log, no state


def test_validate_args_applies_the_post_parse_rule():
    """The real CLI exits 2 on --alarm-on-fail without --drill (a rule enforced after parsing)."""
    from cimcime.cli import validate_args

    status, msg = validate_args(["continuity", "--alarm-on-fail"])
    assert status == "rejected" and "--alarm-on-fail needs --drill" in msg
    with pytest.raises(SystemExit) as exc:
        _local_command(["continuity", "--alarm-on-fail"])
    assert exc.value.code == 2


def test_validate_args_never_patches_argparse(monkeypatch):
    import argparse

    from cimcime import cli

    original = argparse.ArgumentParser.__dict__["parse_args"]
    seen = []
    real = cli._continuity_parser

    def spy():
        seen.append(argparse.ArgumentParser.__dict__["parse_args"] is original)
        return real()

    monkeypatch.setitem(cli._ARG_PARSERS, "continuity", spy)
    cli.validate_args(["continuity", "--drill"])
    assert seen == [True] and argparse.ArgumentParser.__dict__["parse_args"] is original


def test_every_cli_command_is_validated_or_listed_as_not_validated():
    """A new command must never fall into 'rejected' just because validation does not know it."""
    from cimcime import cli

    commands = cli._LOCAL_COMMANDS | cli._main_commands()
    assert {"continuity", "queue", "watchdog", "get-topic", "unanswered-messages"} <= commands
    for cmd in sorted(commands):
        status, msg = cli.validate_args([cmd])
        if cmd in cli._ARG_PARSERS or cmd in cli._main_commands():
            assert status in ("accepted", "rejected") and "invalid choice" not in msg, cmd
        else:
            assert cmd in cli.NOT_VALIDATED_COMMANDS and status == "not validated", cmd
    assert cli.NOT_VALIDATED_COMMANDS == cli._LOCAL_COMMANDS - set(cli._ARG_PARSERS)
    # the dispatcher only knows the listed local commands: an unlisted name goes to the main parser
    assert cli._local_command(["nonsense"]) is None


def test_launchd_args_check_reports_unvalidated_jobs_by_name(tmp_path):
    agents = tmp_path / "agents"
    _plist(agents, "com.cimcime.continuity", ["/x/.venv/bin/cimcime", "continuity"])
    _plist(agents, "com.cimcime.watchdog", ["/x/bin/cimcime", "watchdog"])
    c = doctor.launchd_args_check(agents)
    assert c.ok and "1 cimcime job" in c.detail
    assert "not checked" in c.detail and "com.cimcime.watchdog.plist" in c.detail


def test_launchd_args_check_survives_a_validator_crash(tmp_path):
    agents = tmp_path / "agents"
    _plist(agents, "com.cimcime.continuity", ["/x/.venv/bin/cimcime", "continuity"])

    def crash(argv):
        raise RuntimeError("boom")

    c = doctor.launchd_args_check(agents, validate=crash)
    assert c.ok and "not checked" in c.detail and "RuntimeError" in c.detail


def test_launchd_args_check_flags_arguments_the_cli_rejects(tmp_path):
    agents = tmp_path / "agents"
    _plist(agents, "com.cimcime.continuity", ["/x/.venv/bin/cimcime", "continuity"])
    _plist(agents, "com.cimcime.continuity-drill", ["/x/.venv/bin/cimcime", "continuity", "--drill", "--bogus"])
    _plist(agents, "com.cimcime.watchdog", ["/x/bin/cimcime", "watchdog"])
    _plist(agents, "com.cimcime.telegram-channel", ["/bin/zsh", "-c", "claude --whatever"])
    _plist(agents, "com.other.thing", ["/x/bin/cimcime", "nonsense"])
    c = doctor.launchd_args_check(agents)
    assert not c.ok and c.required
    assert "continuity-drill" in c.detail and "--bogus" in c.detail
    assert "telegram-channel" not in c.detail and "com.other" not in c.detail and "watchdog" not in c.detail


def test_launchd_args_check_ok_and_empty(tmp_path):
    agents = tmp_path / "agents"
    assert doctor.launchd_args_check(agents).ok  # no directory at all
    _plist(agents, "com.cimcime.continuity-drill", ["/x/bin/cimcime", "continuity", "--drill", "--alarm-on-fail"])
    c = doctor.launchd_args_check(agents)
    assert c.ok and "1 cimcime job" in c.detail


def test_launchd_args_check_flags_an_unreadable_plist(tmp_path):
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "com.cimcime.broken.plist").write_text("not a plist")
    assert not doctor.launchd_args_check(agents).ok


def test_launchd_args_check_reads_what_launchd_reads_but_plistlib_refuses(tmp_path):
    if not doctor.shutil.which("plutil"):
        pytest.skip("plutil is macOS only")
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "com.cimcime.x.plist").write_text(
        '<?xml version="1.0"?><plist version="1.0"><dict><!-- a -- b --><key>ProgramArguments</key>'
        "<array><string>/x/cimcime</string><string>continuity</string><string>--bogus</string></array></dict></plist>")
    c = doctor.launchd_args_check(agents)
    assert not c.ok and "--bogus" in c.detail


# -- stall alarm: review of PR #186 ---------------------------------------------

def _pass(d, t, idle_min, alarm, usage=NORMAL, nudges=None):
    """One driver pass at time t with the session's newest activity idle_min ago."""
    f = d.parent / "act.jsonl"
    f.write_text("x")
    os.utime(f, (t - idle_min * 60, t - idle_min * 60))
    if nudges is not None:
        st = continuity._load(d / "continuity.state.json")
        st["nudges"] = nudges
        d.mkdir(parents=True, exist_ok=True)
        (d / "continuity.state.json").write_text(json.dumps(st))
    return continuity.run_once(d, t, unanswered=lambda: None, activity_files=lambda: [f], usage=lambda: usage,
                               running=lambda: True, restart=lambda: True, refresh=lambda: "r", alarm=alarm)


def test_overdue_items_drained_in_order_alarm_once(tmp_path):
    """Four overdue items claimed oldest-first, one per cycle, each cycle a cooldown skip: one alarm, not four."""
    d = tmp_path / "state"
    q = WorkQueue(d)
    for n in range(4):
        q.add(f"job{n}", now=NOW - 7200, not_before=NOW - 3600 + n)
    a, t = Alarm(), NOW
    for _ in range(4):
        line = _pass(d, t, 11, a, nudges=[t - 12 * 60])
        assert "cooldown-20m" in line
        q.done(q.next(t)["id"])
        t += 1500
    assert len(a.sent) == 1


def test_stall_alarm_gap_between_stalls(stalled):
    """A new stall right after an old one ended does not page again inside STALL_ALARM_GAP_S."""
    a = Alarm()
    stalled.go(alarm=a)
    stalled.q.done(2)
    stalled.go(NOW + 600, alarm=a)  # nothing due: stall over
    stalled.q.add("again", now=NOW + 600, not_before=NOW + 600)
    state = json.loads((stalled.dir / "continuity.state.json").read_text())
    state["nudges"] = [NOW + 600 + 39 * 60]
    (stalled.dir / "continuity.state.json").write_text(json.dumps(state))
    assert "decision=skip" in stalled.go(NOW + 600 + 41 * 60, alarm=a)  # new item 41 min due, 51 min after the alarm
    assert len(a.sent) == 1
    assert continuity.STALL_ALARM_GAP_S == 6 * 3600


def test_no_stall_alarm_on_first_cooldown_pass_after_a_long_busy_stretch(tmp_path):
    """The session was busy for two hours with an item due; the first idle pass (a cooldown) does not page:
    the wait clock starts when the session was last seen busy."""
    d = tmp_path / "state"
    WorkQueue(d).add("waiting", now=NOW - 7200, not_before=NOW - 7200)
    a = Alarm()
    t = NOW - 7200
    while t < NOW:
        assert "busy" in _pass(d, t, 0, a)
        t += 300
    assert "cooldown-20m" in _pass(d, NOW + 300, 11, a, nudges=[NOW + 300 - 12 * 60])
    assert a.sent == []
    # ...but if nothing claims it for 30 more minutes of non-busy passes, it is a stall
    for k in range(2, 9):
        _pass(d, NOW + k * 300, 11 + k * 5, a, nudges=[NOW + k * 300 - 5 * 60])
    assert len(a.sent) == 1


def test_restarted_session_that_never_comes_up_still_alarms(tmp_path):
    """Why the busy clock and not an exemption for cooldown/awaiting-session-start: a session that is
    restarted every 20 min and never shows activity only ever produces nudge/awaiting/cooldown passes."""
    d = tmp_path / "state"
    WorkQueue(d).add("waiting", now=NOW, not_before=NOW)
    a = Alarm()
    f = tmp_path / "act.out"
    f.write_text("x")
    os.utime(f, (NOW - 86400, NOW - 86400))
    reasons = set()
    for k in range(0, 9):
        t = NOW + k * 300
        line = continuity.run_once(d, t, unanswered=lambda: None, activity_files=lambda: [f], usage=lambda: NORMAL,
                                   running=lambda: True, restart=lambda: True, refresh=lambda: "r", alarm=a)
        reasons.add(line.split("reason=")[1].split()[0])
    assert reasons <= {"due-work", "awaiting-session-start", "cooldown-20m"}
    assert len(a.sent) == 1


def test_no_stall_alarm_when_session_works_with_unknown_usage(tmp_path):
    """idle 0 with a stale usage verdict logs usage-unknown, but the session is working: no alarm."""
    d = tmp_path / "state"
    WorkQueue(d).add("waiting", now=NOW - 3600, not_before=NOW - 45 * 60)
    a = Alarm()
    assert "usage-unknown idle_min=0" in _pass(d, NOW, 0, a, usage={"verdict": "unknown"})
    assert a.sent == []


def test_stall_alarm_with_unknown_usage_and_an_idle_session(tmp_path):
    """usage-unknown at or above the idle threshold is not exempt: nothing wakes the session for 30 min."""
    d = tmp_path / "state"
    WorkQueue(d).add("waiting", now=NOW - 3600, not_before=NOW - 45 * 60)
    a = Alarm()
    assert "usage-unknown idle_min=15" in _pass(d, NOW, 15, a, usage={"verdict": "unknown"})
    assert len(a.sent) == 1


def test_unreadable_queue_alarms_once_from_the_driver_pass(tmp_path):
    d = tmp_path / "state"
    d.mkdir()
    (d / "queue.json").write_text("{not json")
    a = Alarm()
    line = _pass(d, NOW, 60, a)
    assert "queue-unreadable" in line and "stall-alarm=sent" in line
    assert len(a.sent) == 1 and "unreadable" in a.sent[0]
    _pass(d, NOW + 300, 60, a)
    _pass(d, NOW + continuity.STALL_ALARM_GAP_S + 300, 60, a)  # still the same problem: once
    assert len(a.sent) == 1
    assert "queue-unreadable" in (d / "continuity.log").read_text()
    # repaired and empty: the marker clears, a later unreadable queue pages again (after the gap)
    (d / "queue.json").write_text("{}")
    _pass(d, NOW + continuity.STALL_ALARM_GAP_S + 600, 60, a)
    (d / "queue.json").write_text("garbage")
    _pass(d, NOW + 2 * continuity.STALL_ALARM_GAP_S + 900, 60, a)
    assert len(a.sent) == 2


def test_unreadable_queue_alarm_failure_is_retried(tmp_path):
    d = tmp_path / "state"
    d.mkdir()
    (d / "queue.json").write_text("{not json")
    assert "stall-alarm=failed" in _pass(d, NOW, 60, Alarm(ok=False))
    good = Alarm()
    assert "stall-alarm=sent" in _pass(d, NOW + 300, 60, good) and len(good.sent) == 1


def test_drill_fails_when_the_driver_cannot_see_the_session(tmp_path):
    """From a cwd with no transcripts and no terminal log the driver decides no-activity-data: that is blind."""
    WorkQueue(tmp_path / "state").add("work", now=NOW - 100)
    ok, detail = _drill(tmp_path, activity_files=lambda: [])
    assert not ok and "no-activity-data" in detail


def test_drill_fails_blind_even_when_nothing_is_due(tmp_path):
    ok, detail = _drill(tmp_path, activity_files=lambda: [tmp_path / "missing.out"])
    assert not ok and "no-activity-data" in detail


def test_drill_skip_for_a_legitimate_reason_is_ok(tmp_path):
    WorkQueue(tmp_path / "state").add("work", now=NOW - 100)
    ok, detail = _drill(tmp_path, activity_files=lambda: [_file(tmp_path, "act.out", 2)])
    assert ok and detail == "decision=skip reason=busy"


def test_drill_run_from_root_finds_the_installed_sessions_transcript(tmp_path, monkeypatch):
    """launchd starts a job without WorkingDirectory in /: the session is found through its own unit."""
    home, workdir = tmp_path / "home", tmp_path / "checkout"
    projects = home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(workdir))
    projects.mkdir(parents=True)
    (projects / "session.jsonl").write_text("{}\n")
    unit = tmp_path / "channel.plist"
    unit.write_text("<?xml version='1.0'?><plist version='1.0'><!-- --agent cimcime --><dict>"
                    f"<key>WorkingDirectory</key><string>{workdir}</string></dict></plist>")
    monkeypatch.setattr(Path, "home", lambda: home)
    # raising=False: on the code before the fix there is no unit lookup, and the drill must fail as blind
    monkeypatch.setattr(continuity.rotation, "session_plist", lambda: unit, raising=False)
    monkeypatch.delenv("CIMCIME_TRANSCRIPT_DIR")
    monkeypatch.chdir("/")

    ok, detail = _drill(tmp_path)

    assert ok, detail
    assert continuity._default_activity_files() == [projects / "session.jsonl"]
    assert continuity.rotation.transcript_root() == projects


@pytest.mark.parametrize("unit", [None, "not a plist", "<plist version='1.0'><dict/></plist>"])
def test_session_workdir_falls_back_to_the_current_directory(tmp_path, monkeypatch, unit):
    path = tmp_path / "channel.plist"
    if unit is not None:
        path.write_text(unit)
    monkeypatch.setattr(continuity.rotation, "session_plist", lambda: path)
    monkeypatch.chdir(tmp_path)
    assert continuity.rotation.session_workdir() == Path.cwd()


def test_session_workdir_reads_the_shipped_channel_template(tmp_path, monkeypatch):
    """Its XML comments contain "--", which a plain plistlib.loads rejects."""
    template = Path(__file__).parent.parent / "scripts" / "com.cimcime.telegram-channel.plist"
    unit = tmp_path / "channel.plist"
    unit.write_text(template.read_text(encoding="utf-8").replace("REPO_PATH", "/opt/checkout"), encoding="utf-8")
    monkeypatch.setattr(continuity.rotation, "session_plist", lambda: unit)
    assert continuity.rotation.session_workdir() == Path("/opt/checkout")


def _template(name):
    import plistlib

    return plistlib.loads((Path(__file__).parent.parent / "scripts" / name).read_bytes())


def test_drill_plist_template_runs_in_the_repo():
    """Without a WorkingDirectory launchd starts the job in /, where no session transcript can be found."""
    assert _template("com.cimcime.continuity-drill.plist")["WorkingDirectory"] == "REPO_PATH"
    # the same placeholder the installed templates use (install_telegram_launchd.sh substitutes it)
    root = Path(__file__).parent.parent / "scripts"
    assert "<key>WorkingDirectory</key><string>REPO_PATH</string>" in (root / "com.cimcime.telegram-channel.plist").read_text()
    assert "s#REPO_PATH#$REPO#g" in (root / "install_telegram_launchd.sh").read_text()


def test_drill_plist_template_arguments_are_accepted_by_the_cli():
    from cimcime.cli import validate_args

    args = _template("com.cimcime.continuity-drill.plist")["ProgramArguments"]
    assert args[0] == "CIMCIME_BIN" and "--drill" in args
    assert validate_args(args[1:]) == ("accepted", "")


# -- awaiting_owner (ADR-0023) -------------------------------------------------

def test_awaiting_item_is_never_claimed_nudged_or_deferred(env):
    env.q.await_owner(1, note="needs owner yes on decision 640", now=NOW - 50)
    assert env.q.get(1)["status"] == "awaiting_owner" and env.q.get(1)["awaiting_since"] == NOW - 50
    assert env.q.due(NOW + 10 * 86400) == [] and env.q.next(NOW + 10 * 86400) is None
    assert env.q.defer_due(NOW + 3600, NOW) == 0
    assert "reason=no-due-items" in env.go() and env.restarts == 0
    assert [i["id"] for i in env.q.awaiting()] == [1]
    env.q.release(1, note="owner said yes (m2500)")
    assert env.q.get(1)["status"] == "pending" and "awaiting_since" not in env.q.get(1)
    assert env.q.next(NOW)["id"] == 1


def test_awaiting_rules(env):
    with pytest.raises(ValueError):
        env.q.release(1)  # pending, not awaiting
    env.q.done(1)
    with pytest.raises(ValueError):
        env.q.await_owner(1)
    with pytest.raises(KeyError):
        env.q.await_owner(99)


def test_no_stall_alarm_for_an_item_awaiting_the_owner(stalled):
    stalled.q.await_owner(2, note="blocked on owner")
    a = Alarm()
    assert "stall-alarm" not in stalled.go(NOW + 7200, alarm=a) and a.sent == []


def test_old_queue_json_reads_and_awaiting_survives_old_readers(tmp_path):
    """Backward compatibility: a pre-ADR-0023 queue.json loads unchanged; an awaiting item is, to old code
    (status checks only on pending/active/done), an open item that is never due."""
    (tmp_path / "queue.json").write_text(json.dumps({"paused": False, "next_id": 2, "items": [
        {"id": 1, "task": "t", "priority": 0, "project": None, "not_before": None, "status": "pending",
         "created_at": NOW, "claimed_at": None, "note": None}]}))
    q = WorkQueue(tmp_path)
    assert q.awaiting() == [] and q.due(NOW)[0]["id"] == 1
    q.await_owner(1, now=NOW)
    raw = json.loads((tmp_path / "queue.json").read_text())["items"][0]
    assert raw["status"] == "awaiting_owner" and not WorkQueue.is_due(raw, NOW + 86400)


def test_cli_queue_await_list_and_release(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path))
    _local_command(["queue", "add", "a"])
    _local_command(["queue", "add", "b"])
    capsys.readouterr()
    assert _local_command(["queue", "await", "1", "--note", "decision 640: owner yes"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "awaiting_owner"
    _local_command(["queue", "list"])
    out = json.loads(capsys.readouterr().out)
    # each item appears once: awaiting ones only under `awaiting_owner` (token audit item 6)
    assert [i["id"] for i in out["items"]] == [2] and [i["id"] for i in out["awaiting_owner"]] == [1]
    assert out["awaiting_owner"][0]["status"] == "awaiting_owner" and out["awaiting_owner"][0]["age"] == "awaiting 0 min"
    assert out["awaiting_owner"][0]["note"] == "decision 640: owner yes"
    _local_command(["queue", "next"])
    assert json.loads(capsys.readouterr().out)["id"] == 2
    _local_command(["queue", "next"])
    assert json.loads(capsys.readouterr().out)["item"] is None
    assert _local_command(["queue", "release", "2"]) == 1  # active, not awaiting
    assert _local_command(["queue", "release", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "pending"


def test_status_lists_awaiting_items_apart(tmp_path, monkeypatch):
    from cimcime import monitor

    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(monitor.service, "is_running", lambda: True)
    assert "awaiting owner: none" in monitor.snapshot(workdir=tmp_path)
    q = WorkQueue(tmp_path)
    q.add("deploy to prod")
    q.await_owner(1, note="gate: owner approval", now=NOW)
    from datetime import datetime, timezone

    text = monitor.snapshot(now=datetime.fromtimestamp(NOW + 600, timezone.utc), workdir=tmp_path)
    assert "awaiting owner: 1" in text and "#1 (awaiting 10 min): deploy to prod | gate: owner approval" in text


def test_defer_refuses_an_awaiting_item(env):
    """F1: `queue defer` must not un-park an owner-gated item; only `release` does."""
    env.q.await_owner(1, note="gate", now=NOW)
    with pytest.raises(ValueError, match="queue release 1"):
        env.q.defer(1, NOW - 86400)
    assert env.q.get(1)["status"] == "awaiting_owner" and env.q.next(NOW + 86400) is None


def test_cli_defer_on_awaiting_item_is_an_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path))
    _local_command(["queue", "add", "a"])
    _local_command(["queue", "await", "1", "--note", "gate"])
    capsys.readouterr()
    assert _local_command(["queue", "defer", "1", "--until", "2020-01-01T00:00:00Z"]) == 1
    assert "queue release 1" in capsys.readouterr().err
    assert WorkQueue(tmp_path).get(1)["status"] == "awaiting_owner"


def test_released_item_does_not_count_awaiting_time_as_lost(tmp_path):
    """F2: the ledger, `queue wait` and the stall clock start at the release, not at creation."""
    from cimcime.workqueue import ledger_summary

    q = WorkQueue(tmp_path)
    q.add("gated", now=NOW - 48 * 3600)
    q.await_owner(1, now=NOW - 48 * 3600 + 60)
    q.release(1, now=NOW - 120)
    assert WorkQueue.due_at(q.get(1), NOW) == NOW - 120
    q.next(NOW)
    assert "1 claimed, median 2 min, max 2 min, 0 waited over 30 min" in ledger_summary(tmp_path, 7, NOW)


def test_no_stall_alarm_right_after_release(stalled):
    """F2: an item released just now is not 'due for hours' to the stall alarm."""
    stalled.q.add("gated", now=NOW - 5 * 3600)
    stalled.q.done(2)
    stalled.q.await_owner(3, now=NOW - 5 * 3600)
    stalled.q.release(3, now=NOW - 60)
    a = Alarm()
    assert "stall-alarm" not in stalled.go(alarm=a) and a.sent == []


def test_await_again_keeps_awaiting_since_and_done_clears_it(env):
    """F7."""
    env.q.await_owner(1, note="first ask", now=NOW - 3600)
    env.q.await_owner(1, note="asked again", now=NOW)
    item = env.q.get(1)
    assert item["awaiting_since"] == NOW - 3600 and item["note"] == "asked again"
    env.q.done(1)
    assert "awaiting_since" not in env.q.get(1)


def test_awaiting_age_format_and_stale_flag():
    """F8: a stale ask is visible."""
    from cimcime.workqueue import awaiting_age

    assert awaiting_age({"awaiting_since": NOW - 600}, NOW) == "awaiting 10 min"
    assert awaiting_age({"awaiting_since": NOW - 26 * 3600}, NOW) == "awaiting 26h (stale)"
    assert awaiting_age({"awaiting_since": NOW - 5 * 86400}, NOW) == "awaiting 5d (stale)"
    assert awaiting_age({}, NOW) is None


def test_status_shows_awaiting_age(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from cimcime import monitor

    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(monitor.service, "is_running", lambda: True)
    q = WorkQueue(tmp_path)
    q.add("deploy")
    q.await_owner(1, now=NOW)
    text = monitor.snapshot(now=datetime.fromtimestamp(NOW + 26 * 3600, timezone.utc), workdir=tmp_path)
    assert "#1 (awaiting 26h (stale)): deploy" in text


def test_agent_file_and_handoff_docstring_match_adr_0023():
    """F9: the agent file adds no outbound category, uses defer/await consistently and tells the session
    to queue a cap refusal until resets_at; the handoff docstring lists the awaiting section."""
    from pathlib import Path

    from cimcime import handoff

    agent = (Path(__file__).resolve().parents[1] / ".claude" / "agents" / "cimcime.md").read_text(encoding="utf-8")
    assert "ask once on Telegram" not in agent and " park" not in agent
    assert "creates no new kind of outbound message" in agent
    assert "worker-daily-cap" in agent and "--not-before <resets_at>" in agent
    assert "awaiting the owner" in handoff.__doc__ and "8. deferred queue items" in handoff.__doc__


# --- handoff brief before a nudge restart ------------------------------------------------------------


def test_nudge_stores_a_brief_before_restarting(env):
    order = []

    def brief(d, now):
        order.append(("brief", d, now))
        return 42

    def restart():
        order.append(("restart",))
        return True

    files = [_file(env.tmp, "act.out", 30)]
    line = continuity.run_once(env.dir, NOW, unanswered=lambda: None, activity_files=lambda: files,
                               usage=lambda: NORMAL, running=lambda: True, restart=restart, brief=brief)
    assert order == [("brief", env.dir, NOW), ("restart",)]
    assert "decision=nudge" in line and "brief=summaries#42" in line
    assert "brief=summaries#42" in (env.dir / "continuity.log").read_text()


def test_brief_failure_still_restarts_and_is_logged(env):
    def brief(d, now):
        raise RuntimeError("memory.db locked")

    line = env.go(brief=brief)
    assert env.restarts == 1 and "decision=nudge" in line and "brief=error:RuntimeError" in line


def test_no_brief_without_a_nudge_or_on_dry_run(env):
    calls = []
    env.idle_min = 2  # busy: no nudge
    line = env.go(brief=lambda d, now: calls.append(now) or 1)
    assert "decision=skip" in line and "brief=" not in line and not calls
    env.idle_min = 30
    line = env.go(dry_run=True, brief=lambda d, now: calls.append(now) or 1)
    assert "reason=dry-run" in line and not calls and env.restarts == 0


def test_default_brief_is_stored_in_memory_and_not_flagged_stale_by_its_own_nudge(env):
    from cimcime import handoff, memory

    line = env.go()  # default store_handoff_brief, memory.db isolated by conftest
    assert env.restarts == 1 and "brief=summaries#" in line, line
    sid = int(line.split("brief=summaries#")[1].split()[0])
    text = handoff.latest_text(memory.default_path(), NOW + 300, state_dir=env.dir)
    assert text.startswith(f"[summaries#{sid},") and "0 restarts recorded since" in text
    assert "queue#" in text and "do the thing" in text
    # a later nudge does count
    line = env.go(now=NOW + continuity.COOLDOWN_S + 60)
    assert "decision=nudge" in line
    st = json.loads((env.dir / "continuity.state.json").read_text())
    assert len(st["nudges"]) == 2
    text = handoff.latest_text(memory.default_path(), NOW + continuity.COOLDOWN_S + 120, state_dir=env.dir)
    assert "0 restarts recorded since" in text  # the newest brief is the one the second nudge wrote
