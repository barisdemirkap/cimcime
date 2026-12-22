import json
from datetime import datetime, timedelta, timezone

from cimcime import missed, session_start, telegram_reply_hook, watchdog
from cimcime.message_log import Direction, MessageLog

NOW = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)


def _ts(h):
    return (NOW - timedelta(hours=h)).isoformat()


def _db(tmp_path):
    return tmp_path / "messages.db"


def test_first_look_sets_baseline_no_alarm(tmp_path):
    db = _db(tmp_path)
    log = MessageLog(db)
    log.log("1", Direction.OUTBOUND, "a", "10", _ts(5))
    log.log("1", Direction.INBOUND, "b", "20", _ts(4))  # old history gap 11-19
    assert missed.check(db) == []
    assert json.loads((tmp_path / "missed-ack.json").read_text()) == {"1": 20}


def test_id_jump_after_baseline_is_reported_until_acked(tmp_path):
    db = _db(tmp_path)
    log = MessageLog(db)
    log.log("1", Direction.OUTBOUND, "a", "4689", _ts(30))
    assert missed.check(db) == []
    log.log("1", Direction.INBOUND, "nav", "4702", _ts(12))
    log.log("1", Direction.INBOUND, "nav2", "4703", _ts(12))
    (g,) = missed.check(db)
    assert (g.start, g.end, g.count) == (4690, 4701, 12)
    assert missed.age_min(g, NOW) == 12 * 60
    missed.acknowledge(db)
    assert missed.check(db) == []


def test_reply_part_ids_are_not_gaps(tmp_path):
    db = _db(tmp_path)
    log = MessageLog(db)
    log.log("1", Direction.OUTBOUND, "a", "100", _ts(3))
    missed.check(db)
    payload = {"tool_name": telegram_reply_hook.REPLY_TOOL, "tool_input": {"chat_id": "1", "text": "long"},
               "tool_response": "sent 3 parts (ids: 101, 102, 103)"}
    telegram_reply_hook.handle(payload, log)
    log.log("1", Direction.INBOUND, "next", "104", _ts(1))
    assert missed.check(db) == []


def test_unreadable_log_strict_raises_lenient_empty(tmp_path):
    import pytest

    db = _db(tmp_path)
    db.write_text("not a database")
    assert missed.check(db) == []
    with pytest.raises(watchdog.MessageLogUnreadable):
        missed.check(db, strict=True)


def test_watchdog_treats_gap_as_unanswered_when_nothing_else_is(tmp_path):
    db = _db(tmp_path)
    log = MessageLog(db)
    log.log("1", Direction.INBOUND, "q", "1", _ts(9))
    log.log("1", Direction.OUTBOUND, "r", "2", _ts(8))
    assert watchdog.oldest_unanswered(db, NOW) is None
    log.log("1", Direction.OUTBOUND, "r2", "9", _ts(2))  # ids 3-8 unseen
    un = watchdog.oldest_unanswered(db, NOW)
    assert un and un.key == "gap:1:3-8" and un.age_min == 120
    assert watchdog.oldest_unanswered_checked(db, NOW).key == "gap:1:3-8"
    missed.acknowledge(db)
    assert watchdog.oldest_unanswered(db, NOW) is None


def test_real_unanswered_message_wins_over_gap(tmp_path):
    db = _db(tmp_path)
    log = MessageLog(db)
    log.log("1", Direction.OUTBOUND, "r", "2", _ts(8))
    watchdog.oldest_unanswered(db, NOW)
    log.log("1", Direction.INBOUND, "q", "9", _ts(1))
    assert watchdog.oldest_unanswered(db, NOW).key.isdigit()  # the real message, not a gap


def test_session_start_surfaces_gap(tmp_path, monkeypatch):
    db = _db(tmp_path)
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(db))
    log = MessageLog(db)
    log.log("1", Direction.OUTBOUND, "a", "4689", _ts(30))
    missed.check(db)
    log.log("1", Direction.INBOUND, "nav", "4702", _ts(12))
    out = session_start._unanswered("1", 50)
    assert out["missed"][0]["start"] == 4690
    text = session_start.render({**out_stub(), "unanswered": out})
    assert "possible unseen" in text and "4690-4701" in text


def out_stub():
    return {"handoff": "h", "open_decisions": {"decisions": [], "inconsistent": 0},
            "queue_next": {"claimed": False, "item": None, "paused": False}}


def test_continuity_wakes_session_for_gap_with_empty_queue(tmp_path):
    from cimcime import continuity

    un = watchdog.Unanswered("1", "gap:1:3-8", 60)
    restarts = []
    line = continuity.run_once(tmp_path / "state", NOW.timestamp(), unanswered=lambda: un,
                               activity_files=lambda: [_stale(tmp_path)], usage=lambda: {"verdict": "normal"},
                               running=lambda: True, restart=lambda: restarts.append(1) or True,
                               refresh=lambda: "x", rotation_check=lambda dry: ("x", False))
    assert "decision=nudge reason=owner-message" in line and restarts


def _stale(tmp_path):
    import os

    f = tmp_path / "act.out"
    f.write_text("x")
    t = NOW.timestamp() - 3 * 3600
    os.utime(f, (t, t))
    return f


def test_cli_ack_missed(tmp_path, monkeypatch, capsys):
    from cimcime import cli

    db = _db(tmp_path)
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(db))
    log = MessageLog(db)
    log.log("1", Direction.OUTBOUND, "a", "5", _ts(3))
    missed.check(db)
    log.log("1", Direction.INBOUND, "b", "9", _ts(1))
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path / "s"))
    assert json.loads(cli.run(["unanswered-messages", "1"], None))["missed"][0]["count"] == 3
    cli.run(["ack-missed"], None)
    assert json.loads(cli.run(["unanswered-messages", "1"], None))["missed"] == []
