"""Follow-ups of the review of PR #264: a gap in the message ids is told and woken for once, never blocks work, and
the watchdog's own notices are no gap."""
import http.client
import io
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from cimcime import continuity, missed, watchdog
from cimcime.message_log import Direction, MessageLog
from cimcime.workqueue import WorkQueue

send_alert = watchdog.send_alert  # conftest replaces it for every other test
API_OK = watchdog.api_ok
NOW = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)


def _ts(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()


@pytest.fixture
def db(tmp_path, monkeypatch):
    """Ids up to 10 are known; the log is the one the sender writes to."""
    path = tmp_path / "messages.db"
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(path))
    MessageLog(path).log("1", Direction.OUTBOUND, "a", "10", _ts(600))
    assert missed.check(path) == []
    return path


def _telegram(monkeypatch, body):
    def urlopen(url, data=None, timeout=None):
        if isinstance(body, Exception):
            raise body
        return io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())

    monkeypatch.setattr(watchdog.urllib.request, "urlopen", urlopen)


# -- S1: the watchdog's own notices ----------------------------------------------------------------------

def test_own_notice_is_not_a_gap(db, monkeypatch):
    _telegram(monkeypatch, {"ok": True, "result": {"message_id": 11}})
    assert send_alert("t", "1", "notice") is True
    MessageLog(db).log("1", Direction.INBOUND, "next", "12", _ts(5))
    assert missed.check(db) == []


def test_own_notice_does_not_answer_a_waiting_message(db, monkeypatch):
    MessageLog(db).log("1", Direction.INBOUND, "hello?", "11", _ts(40))
    _telegram(monkeypatch, {"ok": True, "result": {"message_id": 12}})
    send_alert("t", "1", "not answered yet")
    un = watchdog.oldest_unanswered(db, NOW)
    assert un.age_min == 40 and not watchdog.is_gap(un)


@pytest.mark.parametrize("body", [b"not json", b"", [], {"ok": True}, {"result": None}, {"result": {"message_id": None}}])
def test_a_sent_notice_counts_as_sent_whatever_the_answer_says(db, monkeypatch, body):
    _telegram(monkeypatch, body)
    assert send_alert("t", "1", "notice") is True


def test_a_sent_notice_counts_as_sent_when_the_log_cannot_be_written(tmp_path, monkeypatch):
    broken = tmp_path / "broken.db"
    broken.write_text("not a database")
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(broken))
    _telegram(monkeypatch, {"ok": True, "result": {"message_id": 11}})
    assert send_alert("t", "1", "notice") is True


def test_a_notice_never_creates_the_message_log(tmp_path, monkeypatch):
    """An empty new log would read as "no message is waiting"."""
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(tmp_path / "none.db"))
    _telegram(monkeypatch, {"ok": True, "result": {"message_id": 11}})
    assert send_alert("t", "1", "notice") is True and not (tmp_path / "none.db").exists()


def test_a_failed_send_is_not_sent(db, monkeypatch):
    _telegram(monkeypatch, OSError("offline"))
    assert send_alert("t", "1", "notice") is False


# -- S1: once per gap ------------------------------------------------------------------------------------

class Passes:
    """Driver passes on an idle session, 30 minutes apart, against the real message log."""

    def __init__(self, db, tmp_path):
        self.db, self.dir, self.act, self.restarts, self.n = db, tmp_path / "state", tmp_path / "act.out", 0, 0
        self.act.write_text("x")

    def go(self, dry_run=False):
        import os

        now = NOW + timedelta(minutes=30 * self.n)
        self.n += 1
        os.utime(self.act, (now.timestamp() - 7200,) * 2)

        def restart():
            self.restarts += 1
            return True

        return continuity.run_once(
            self.dir, now.timestamp(), dry_run=dry_run, unanswered=lambda: watchdog.oldest_unanswered(self.db, now),
            activity_files=lambda: [self.act], usage=lambda: {"verdict": "normal"}, running=lambda: True,
            restart=restart, refresh=lambda: "x", rotation_check=lambda dry: ("x", False), blocker=lambda: None)


@pytest.fixture
def passes(db, tmp_path):
    return Passes(db, tmp_path)


def test_an_unacknowledged_gap_wakes_the_session_once(passes, db):
    MessageLog(db).log("1", Direction.OUTBOUND, "r", "14", _ts(60))
    assert "reason=dry-run" in passes.go(dry_run=True) and passes.restarts == 0  # a dry run leaves no mark
    lines = [passes.go() for _ in range(6)]
    assert passes.restarts == 1 and "decision=nudge" in lines[0]
    assert all("reason=no-due-items" in line for line in lines[1:])


def test_a_later_gap_wakes_it_again_although_the_first_is_still_open(passes, db):
    MessageLog(db).log("1", Direction.OUTBOUND, "r", "14", _ts(60))
    passes.go(), passes.go()
    MessageLog(db).log("1", Direction.OUTBOUND, "r", "20", _ts(-20))
    for _ in range(4):
        passes.go()
    assert passes.restarts == 2


def test_a_gap_that_shrinks_is_not_a_new_one(passes, db):
    MessageLog(db).log("1", Direction.OUTBOUND, "r", "20", _ts(60))
    passes.go()
    MessageLog(db).mark_seen("1", ["15"])
    passes.go(), passes.go()
    assert passes.restarts == 1


def test_due_work_still_wakes_the_session_after_the_gap_did(passes, db):
    MessageLog(db).log("1", Direction.OUTBOUND, "r", "14", _ts(60))
    passes.go()
    WorkQueue(passes.dir).add("work", now=NOW.timestamp())
    assert "reason=due-work" in passes.go() and passes.restarts == 2


def test_a_gap_counts_again_when_no_session_came_up(passes, db):
    """The transcript is older than the nudge: the session that should look at the gap never started."""
    MessageLog(db).log("1", Direction.OUTBOUND, "r", "14", _ts(60))
    passes.act = passes.act.with_name("main.jsonl")
    passes.act.write_text("")
    passes.go(), passes.go()
    assert passes.restarts == 2


def test_the_owner_hears_of_a_gap_once_even_after_another_alert():
    state = {}
    gap = watchdog.Unanswered("1", "gap:1:11-13", 60)
    assert watchdog.gap_is_new(gap, state, "told")
    watchdog.note_gap(gap, state, "told")
    state["notified"] = "7"  # a real message was alerted in between
    assert not watchdog.gap_is_new(gap, state, "told")
    assert watchdog.gap_is_new(gap, state, "woken")  # the two services keep their own marks
    assert watchdog.gap_is_new(watchdog.Unanswered("1", "gap:1:15-15", 60), state, "told")
    assert watchdog.gap_is_new(watchdog.Unanswered("-2", "gap:-2:11-13", 60), state, "told")


def test_a_gap_notice_that_was_not_sent_is_tried_again_later(db, tmp_path, monkeypatch):
    """Telegram is down: not told, so not marked as told, and no attempt every minute either."""
    from cimcime import rotation

    monkeypatch.setenv("CIMCIME_DATA_DIR", str(tmp_path / "data"))
    MessageLog(db).log("1", Direction.OUTBOUND, "r", "14", (datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat())
    attempts, clock, online = [], [NOW.timestamp()], [False]
    monkeypatch.setattr(watchdog.time, "time", lambda: clock[0])
    monkeypatch.setattr(watchdog.service, "is_running", lambda: True)
    monkeypatch.setattr(watchdog, "read_token", lambda: "t")
    monkeypatch.setattr(watchdog, "owner_chat_id", lambda: "1")
    monkeypatch.setattr(watchdog, "activity_files", lambda outs: [])
    monkeypatch.setattr(rotation, "terminal_logs", lambda: [])
    monkeypatch.setattr(watchdog, "send_alert", lambda *a: attempts.append(clock[0]) or online[0])

    def minutes(n):
        lines = []
        for _ in range(n):
            clock[0] += 60
            lines.append(watchdog.run_once().split("stuck=")[1].split()[0])
        return lines

    assert minutes(1) == ["gap-alert-failed"]
    assert minutes(9) == ["none"] * 9 and len(attempts) == 1
    assert minutes(21).count("gap-alert-failed") == 3 and len(attempts) == 4
    online[0] = True
    lines = minutes(30)
    assert lines.count("alerted-gap") == 1 and set(lines) == {"alerted-gap", "none"} and len(attempts) == 5


# -- S2: a gap without a time ----------------------------------------------------------------------------

def test_a_gap_before_an_own_notice_gets_older(db, monkeypatch):
    """The first known id after the gap is the watchdog's notice: it has no message row."""
    _telegram(monkeypatch, {"ok": True, "result": {"message_id": 14}})
    send_alert("t", "1", "notice")
    later = datetime.now(timezone.utc) + timedelta(minutes=30)
    un = watchdog.oldest_unanswered(db, later)
    assert un.key == "gap:1:11-13" and 29 <= un.age_min <= 31


def _old_seen_ids(db, *ids):
    """Rows from before seen_ids had a time."""
    conn = sqlite3.connect(db)
    conn.execute("DROP TABLE seen_ids")
    conn.execute("CREATE TABLE seen_ids (chat_id TEXT NOT NULL, message_id TEXT NOT NULL, PRIMARY KEY (chat_id, message_id))")
    conn.executemany("INSERT INTO seen_ids VALUES ('1', ?)", [(i,) for i in ids])
    conn.commit()
    conn.close()


def test_a_gap_without_a_time_takes_the_next_known_time(db):
    MessageLog(db).log("1", Direction.OUTBOUND, "r", "16", _ts(45))
    _old_seen_ids(db, "14", "15")
    assert [missed.age_min(g, NOW) for g in missed.check(db)] == [45]


def test_a_gap_without_any_later_time_takes_the_one_before(db):
    _old_seen_ids(db, "14")
    assert [missed.age_min(g, NOW) for g in missed.check(db)] == [600]


def test_an_old_log_takes_new_notices(db):
    _old_seen_ids(db, "11")
    MessageLog(db).mark_seen("1", ["12"])
    MessageLog(db).log("1", Direction.INBOUND, "r", "13", _ts(1))
    assert missed.check(db) == []


@pytest.mark.parametrize("age", [0, 5])
def test_a_fresh_gap_never_blocks_due_work(tmp_path, passes, age):
    passes.dir.mkdir()
    WorkQueue(passes.dir).add("work", now=NOW.timestamp() - 3600)
    gap = watchdog.Unanswered("1", "gap:1:11-13", age)
    line = continuity.run_once(
        passes.dir, NOW.timestamp(), unanswered=lambda: gap, activity_files=lambda: [_idle(tmp_path)],
        usage=lambda: {"verdict": "normal"}, running=lambda: True, restart=lambda: True, refresh=lambda: "x",
        rotation_check=lambda dry: ("x", False), blocker=lambda: None)
    assert "decision=nudge reason=due-work" in line


def _idle(tmp_path):
    import os

    f = tmp_path / "idle.out"
    f.write_text("x")
    os.utime(f, (NOW.timestamp() - 7200,) * 2)
    return f


# -- an answer that breaks off, and two chats ------------------------------------------------------------

class _Breaks(io.BytesIO):
    def __init__(self, error):
        super().__init__()
        self.error = error

    def read(self, *a):
        raise self.error


@pytest.mark.parametrize("error", [http.client.IncompleteRead(b"{"), TimeoutError()], ids=["incomplete", "timeout"])
def test_a_notice_whose_answer_breaks_off_is_sent(db, monkeypatch, error):
    """The status line said Telegram took it: a second notice would repeat it."""
    monkeypatch.setattr(watchdog.urllib.request, "urlopen", lambda *a, **k: _Breaks(error))
    assert send_alert("t", "1", "notice") is True


def test_a_send_that_gets_no_http_answer_is_not_sent(db, monkeypatch):
    _telegram(monkeypatch, http.client.BadStatusLine("x"))
    assert send_alert("t", "1", "notice") is False


def test_a_getme_answer_that_breaks_off_is_a_failed_check(monkeypatch):
    monkeypatch.setattr(watchdog.urllib.request, "urlopen", lambda *a, **k: _Breaks(http.client.IncompleteRead(b"{")))
    assert API_OK("t") is False


def _watchdog(tmp_path, monkeypatch, send):
    """run_once on a healthy service with no activity; returns a function: one pass a minute, its `stuck=`."""
    from cimcime import rotation

    monkeypatch.setenv("CIMCIME_DATA_DIR", str(tmp_path / "data"))
    clock = [NOW.timestamp()]
    monkeypatch.setattr(watchdog.time, "time", lambda: clock[0])
    monkeypatch.setattr(watchdog.service, "is_running", lambda: True)
    monkeypatch.setattr(watchdog, "read_token", lambda: "t")
    monkeypatch.setattr(watchdog, "owner_chat_id", lambda: "1")
    monkeypatch.setattr(watchdog, "activity_files", lambda outs: [])
    monkeypatch.setattr(rotation, "terminal_logs", lambda: [])
    monkeypatch.setattr(watchdog, "send_alert", send)

    def go():
        clock[0] += 60
        return watchdog.run_once().split("stuck=")[1].split()[0]

    return go


def test_a_delivered_gap_notice_with_a_broken_answer_is_not_repeated(db, tmp_path, monkeypatch):
    MessageLog(db).log("1", Direction.OUTBOUND, "r", "14", (datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat())
    posts = []

    def urlopen(url, data=None, timeout=None):
        posts.append(url)
        return _Breaks(http.client.IncompleteRead(b"{"))

    monkeypatch.setattr(watchdog.urllib.request, "urlopen", urlopen)
    go = _watchdog(tmp_path, monkeypatch, send_alert)
    lines = [go() for _ in range(30)]
    assert len(posts) == 1 and lines == ["alerted-gap"] + ["none"] * 29


def test_gaps_in_two_chats_are_each_told_once(db, tmp_path, monkeypatch):
    old = (datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat()
    log = MessageLog(db)
    missed.check(db)
    log.log("2", Direction.OUTBOUND, "r", "10", old)
    missed.check(db)
    log.log("1", Direction.OUTBOUND, "r", "14", old)
    log.log("2", Direction.OUTBOUND, "r", "14", old)
    told, down = [], {"1"}
    go = _watchdog(tmp_path, monkeypatch, lambda token, chat, text: chat not in down and not told.append(chat))
    assert go() == "gap-alert-failed" and told == ["2"]  # one chat failing does not stop the other
    down.clear()
    for _ in range(25):
        go()
    assert sorted(told) == ["1", "2"]
