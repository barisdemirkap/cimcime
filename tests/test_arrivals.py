"""Inbound messages are logged when they reach the session, once, whichever side logs first."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from cimcime import arrivals, memory, session_start, watchdog
from cimcime.message_log import Direction, MessageLog

NOW = datetime.now(timezone.utc)


def record(mid, text="merhaba", at=NOW, op="enqueue", extra="", source="plugin:telegram:telegram"):
    ts = at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return json.dumps({"type": "queue-operation", "operation": op, "timestamp": ts, "content":
                       f'<channel source="{source}" chat_id="42" message_id="{mid}" user="u" user_id="42" '
                       f'ts="{ts}"{extra}>\n{text}\n</channel>'}, ensure_ascii=False) + "\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "transcripts"
    root.mkdir()
    db = tmp_path / "log" / "messages.db"
    monkeypatch.setenv("CIMCIME_TRANSCRIPT_DIR", str(root))
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(db))
    arrivals.ingest()  # baseline over an empty directory
    return root / "s.jsonl", db


def add(path, text):
    with path.open("a", encoding="utf-8") as f:
        f.write(text)


def rows(db):
    return [(m.message_id, m.direction.value, m.text) for m in MessageLog(db).recent("42", 100)]


def test_logged_once_on_arrival(env):
    path, db = env
    add(path, record(1) + record(1, op="remove") + record(2, "iki\nsatır"))
    assert arrivals.ingest() == 2
    assert arrivals.ingest() == 0
    assert rows(db) == [("1", "inbound", "merhaba"), ("2", "inbound", "iki\nsatır")]


def test_later_log_message_replaces_the_raw_text_once(env):
    path, db = env
    add(path, record(1))
    arrivals.ingest()
    log = MessageLog(db)
    assert log.log("42", Direction.INBOUND, "hello", "1") is not None
    assert log.log("42", Direction.INBOUND, "again", "1") is None
    assert rows(db) == [("1", "inbound", "hello")]


def test_log_message_first_then_ingest_keeps_the_english_text(env):
    path, db = env
    MessageLog(db).log("42", Direction.INBOUND, "hello", "1")
    add(path, record(1))
    assert arrivals.ingest() == 0
    assert rows(db) == [("1", "inbound", "hello")]


def test_first_run_does_not_log_history(tmp_path):
    (tmp_path / "old.jsonl").write_text(record(1), encoding="utf-8")
    db = tmp_path / "log" / "m.db"
    assert arrivals.ingest(tmp_path, db) == 0
    add(tmp_path / "old.jsonl", record(2))
    (tmp_path / "new.jsonl").write_text(record(3), encoding="utf-8")
    assert arrivals.ingest(tmp_path, db) == 2


def test_half_written_line_waits(env):
    path, db = env
    line = record(1)
    add(path, line[:60])
    assert arrivals.ingest() == 0
    add(path, line[60:])
    assert arrivals.ingest() == 1


def test_old_records_copied_into_a_resumed_session_are_not_revived(env):
    path, _ = env
    add(path, record(1, at=NOW - timedelta(days=8)) + record(2))
    assert arrivals.ingest() == 1


def test_only_a_real_telegram_arrival_counts(env):
    path, db = env
    quoted = 'look: <channel source="plugin:telegram:telegram" chat_id="9" message_id="7">\nx\n</channel>'
    user = json.dumps({"type": "user", "message": {"content": json.loads(record(5))["content"]}}) + "\n"
    add(path, record(1, source="other") + user + "not json plugin:telegram:telegram\n" + record(2, quoted))
    assert arrivals.ingest() == 1
    assert rows(db) == [("2", "inbound", quoted)]


def test_attachment_without_text(env):
    path, db = env
    add(path, record(1, "", extra=' image_path="/x/a.jpg"') + record(2, "", extra=' attachment_kind="voice"'))
    arrivals.ingest()
    assert [t for _, _, t in rows(db)] == ["[image]", "[voice]"]


def test_a_locked_log_is_retried(env, monkeypatch):
    path, db = env
    add(path, record(1))

    def locked(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as m:
        m.setattr(MessageLog, "log", locked)
        assert arrivals.ingest_quietly() == " arrivals=error:OperationalError"
    assert arrivals.ingest_quietly() == " arrivals=1"


def test_watchdog_and_session_start_log_arrivals(env, tmp_path, monkeypatch):
    path, _ = env
    monkeypatch.setenv("CIMCIME_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(watchdog.service, "is_running", lambda: True)
    monkeypatch.setattr(watchdog, "owner_chat_id", lambda: None)
    add(path, record(1))
    assert watchdog.run_once().endswith("arrivals=1")
    add(path, record(2))
    assert [m["message_id"] for m in session_start._unanswered("42", 50)["messages"]] == ["1", "2"]


def test_memory_index_waits_for_the_english_text(env, tmp_path):
    path, db = env
    add(path, record(1))
    arrivals.ingest()
    mem = tmp_path / "memory.db"
    memory.feed(mem, db)
    assert memory.index_lag(mem, db).rows_behind == 0

    def indexed():
        with sqlite3.connect(mem) as con:
            return [r[0] for r in con.execute("SELECT text FROM chunks WHERE source_table = 'messages'")]

    assert indexed() == []
    MessageLog(db).log("42", Direction.INBOUND, "hello", "1")
    memory.feed(mem, db)
    assert indexed() == ["hello"]
