import json

from cimcime.cli import run
from cimcime.message_log import Direction, MessageLog
from cimcime.state_store import InMemoryStore


def test_recent_returns_the_conversation_oldest_first(tmp_path):
    log = MessageLog(tmp_path / "messages.db")
    log.log("1", Direction.INBOUND, "onay veriyorum", message_id="28")
    log.log("1", Direction.OUTBOUND, "Neyi onayladin?", message_id="29")

    texts = [m.text for m in log.recent("1")]

    assert texts == ["onay veriyorum", "Neyi onayladin?"]


def test_logging_the_same_telegram_message_twice_keeps_one_row(tmp_path):
    log = MessageLog(tmp_path / "messages.db")
    log.log("1", Direction.INBOUND, "hello", message_id="28")
    log.log("1", Direction.INBOUND, "hello", message_id="28")

    assert len(log.recent("1")) == 1


def test_log_survives_reopening_the_database(tmp_path):
    MessageLog(tmp_path / "messages.db").log("1", Direction.INBOUND, "kalici", message_id="1")

    assert [m.text for m in MessageLog(tmp_path / "messages.db").recent("1")] == ["kalici"]


def test_recent_limit_keeps_only_the_latest_messages(tmp_path):
    log = MessageLog(tmp_path / "messages.db")
    for i in range(5):
        log.log("1", Direction.INBOUND, f"m{i}", message_id=str(i))

    assert [m.text for m in log.recent("1", limit=2)] == ["m3", "m4"]


def test_cli_log_then_recent_round_trips(tmp_path, monkeypatch):
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(tmp_path / "messages.db"))
    store = InMemoryStore()

    run(["log-message", "1", "inbound", "hmm bu bir bug", "--message-id", "30"], store)
    result = json.loads(run(["recent-messages", "1"], store))

    assert [m["text"] for m in result["messages"]] == ["hmm bu bir bug"]


# --- unanswered (usage-limit recovery) ----------------------------------------------

def test_unanswered_is_empty_when_the_last_message_was_outbound(tmp_path):
    log = MessageLog(tmp_path / "messages.db")
    log.log("1", Direction.INBOUND, "soru", message_id="1")
    log.log("1", Direction.OUTBOUND, "cevap", message_id="2")

    assert log.unanswered("1") == []


def test_unanswered_returns_everything_since_the_last_reply(tmp_path):
    log = MessageLog(tmp_path / "messages.db")
    log.log("1", Direction.INBOUND, "eski soru", message_id="1")
    log.log("1", Direction.OUTBOUND, "eski cevap", message_id="2")
    log.log("1", Direction.INBOUND, "yeni soru 1", message_id="3")
    log.log("1", Direction.INBOUND, "yeni soru 2", message_id="4")

    assert [m.text for m in log.unanswered("1")] == ["yeni soru 1", "yeni soru 2"]


def test_unanswered_is_empty_for_a_chat_with_no_messages(tmp_path):
    assert MessageLog(tmp_path / "messages.db").unanswered("unknown-chat") == []


def test_cli_unanswered_messages_round_trips(tmp_path, monkeypatch):
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(tmp_path / "messages.db"))
    store = InMemoryStore()
    run(["log-message", "1", "inbound", "token bitmisken gelen mesaj", "--message-id", "1"], store)

    result = json.loads(run(["unanswered-messages", "1"], store))

    assert [m["text"] for m in result["messages"]] == ["token bitmisken gelen mesaj"]


# --- send order vs insertion order (backfilled rows) --------------------------------

def _log(log, direction, text, sent_at, message_id=None):
    log.log("1", direction, text, message_id=message_id or text, sent_at=sent_at)


def test_backfilled_old_inbound_is_not_unanswered(tmp_path):
    log = MessageLog(tmp_path / "messages.db")
    _log(log, Direction.OUTBOUND, "reply", "2026-12-15T13:00:00+00:00")
    _log(log, Direction.INBOUND, "backfilled", "2026-12-10T09:00:00Z")

    assert log.unanswered("1") == []


def test_backfill_does_not_hide_what_is_really_waiting(tmp_path):
    log = MessageLog(tmp_path / "messages.db")
    _log(log, Direction.OUTBOUND, "reply", "2026-12-15T13:00:00+00:00")
    _log(log, Direction.INBOUND, "new", "2026-12-15T13:05:00Z")
    _log(log, Direction.INBOUND, "backfilled", "2026-12-10T09:00:00Z")

    assert [m.text for m in log.unanswered("1", limit=1)] == ["new"]


def test_new_inbound_sent_just_before_an_unrelated_reply_was_logged_stays_unanswered(tmp_path):
    log = MessageLog(tmp_path / "messages.db")
    _log(log, Direction.OUTBOUND, "reply to earlier", "2026-12-15T13:43:00.613634+00:00")
    _log(log, Direction.INBOUND, "arrived mid turn", "2026-12-15T13:42:02Z")

    assert [m.text for m in log.unanswered("1")] == ["arrived mid turn"]


def test_inbound_logged_hours_late_stays_unanswered(tmp_path):
    log = MessageLog(tmp_path / "messages.db")
    _log(log, Direction.OUTBOUND, "reply", "2026-12-15T23:00:00+00:00")
    _log(log, Direction.INBOUND, "logged late", "2026-12-15T13:00:00Z")

    assert [m.text for m in log.unanswered("1")] == ["logged late"]


def test_old_inbound_with_no_later_outbound_stays_unanswered(tmp_path):
    log = MessageLog(tmp_path / "messages.db")
    _log(log, Direction.OUTBOUND, "reply", "2026-12-01T13:00:00+00:00")
    _log(log, Direction.INBOUND, "waited for days", "2026-12-02T09:00:00Z")
    _log(log, Direction.INBOUND, "no time", "not a time")

    assert [m.text for m in log.unanswered("1")] == ["waited for days", "no time"]


def test_recent_returns_send_order_across_timestamp_formats(tmp_path):
    log = MessageLog(tmp_path / "messages.db")
    _log(log, Direction.OUTBOUND, "third", "2026-12-15T13:43:00.613634+00:00")
    _log(log, Direction.INBOUND, "second", "2026-12-15T13:43:00Z")  # text order would put it last
    _log(log, Direction.INBOUND, "first", "2026-12-15T16:42:02+03:00")

    assert [m.text for m in log.recent("1")] == ["first", "second", "third"]
    assert [m.text for m in log.recent("1", limit=2)] == ["second", "third"]


def test_recent_keeps_id_order_for_equal_or_unparsable_times(tmp_path):
    log = MessageLog(tmp_path / "messages.db")
    _log(log, Direction.INBOUND, "a", "not a time")
    _log(log, Direction.INBOUND, "b", "2026-12-15T13:00:00Z")
    _log(log, Direction.INBOUND, "c", "2026-12-15T13:00:00+00:00")
    _log(log, Direction.INBOUND, "d", "not a time")
    _log(log, Direction.INBOUND, "e", "2026-12-15T14:00:00Z")
    log._conn.execute("UPDATE messages SET sent_at = '' WHERE text = 'd'")

    assert [m.text for m in log.recent("1")] == ["a", "b", "c", "d", "e"]
