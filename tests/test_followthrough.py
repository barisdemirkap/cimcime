"""Decision follow-through (ADR-0019). Every test runs against temp paths only: the autouse fixture
points the decision log and the queue at tmp_path, so the live databases are never opened."""
import json
import sqlite3

import pytest

from cimcime import followthrough
from cimcime.cli import _local_command, run
from cimcime.decision_log import Decision, DecisionLog
from cimcime.state_store import InMemoryStore
from cimcime.workqueue import WorkQueue

NOW = 1_800_000_000.0

OLD_SCHEMA = """
CREATE TABLE decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    decided_at TEXT NOT NULL,
    project TEXT NOT NULL,
    decision TEXT NOT NULL,
    rationale TEXT NOT NULL DEFAULT ''
)
"""


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    db = tmp_path / "messages.db"
    state = tmp_path / "state"
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(db))
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(state))
    return {"db": db, "state": state}


def _cli(argv, capsys):
    """Run a command the way main() routes it and return its parsed JSON."""
    code = _local_command(argv)
    if code is None:
        out = run(argv, InMemoryStore())
        capsys.readouterr()
        return 0, json.loads(out)
    captured = capsys.readouterr()
    return code, (json.loads(captured.out) if captured.out.strip() else None)


# -- migration ------------------------------------------------------------

def test_old_shape_database_migrates_additively_and_idempotently(env):
    conn = sqlite3.connect(env["db"])
    conn.execute(OLD_SCHEMA)
    conn.execute("INSERT INTO decisions (decided_at, project, decision, rationale) VALUES ('2026-01-01', 'p', 'old', 'r')")
    conn.commit()
    conn.close()

    DecisionLog(env["db"])
    DecisionLog(env["db"])  # second open must be a no-op
    log = DecisionLog(env["db"])

    cols = [r[1] for r in sqlite3.connect(env["db"]).execute("PRAGMA table_info(decisions)")]
    assert cols == ["id", "decided_at", "project", "decision", "rationale", "status", "queue_id", "evidence", "closed_at"]
    assert log.recent() == [Decision("2026-01-01", "p", "old", "r", 1, "noted", None, None, None)]
    # Old code's query (the original four columns) still works on the migrated file.
    old = sqlite3.connect(env["db"]).execute("SELECT decided_at, project, decision, rationale FROM decisions").fetchall()
    assert old == [("2026-01-01", "p", "old", "r")]
    # Old code's insert (no status) still works and gets the default.
    c = sqlite3.connect(env["db"])
    c.execute("INSERT INTO decisions (decided_at, project, decision, rationale) VALUES ('2026-01-02', 'p', 'new-by-old-code', '')")
    c.commit()
    assert log.recent()[-1].status == "noted"


def test_migration_tolerates_a_concurrent_opener_adding_the_column_first(env):
    conn = sqlite3.connect(env["db"])
    conn.execute(OLD_SCHEMA)
    conn.execute("ALTER TABLE decisions ADD COLUMN status TEXT NOT NULL DEFAULT 'noted'")
    conn.commit()
    DecisionLog(env["db"])
    assert "closed_at" in [r[1] for r in sqlite3.connect(env["db"]).execute("PRAGMA table_info(decisions)")]


# -- log-decision ---------------------------------------------------------

def test_log_decision_without_action_is_unchanged(env, capsys):
    code, out = _cli(["log-decision", "p", "use sqlite", "--rationale", "m1"], capsys)
    assert out == {"logged": True}
    d = DecisionLog().recent()[0]
    assert d.status == "noted" and d.queue_id is None
    assert not (env["state"] / "queue.json").exists()  # no queue item, queue untouched


def test_log_decision_with_action_creates_both_sides_linked(capsys):
    code, out = _cli(["log-decision", "p", "ship X", "--rationale", "owner:m9", "--action", "build X",
                      "--priority", "4", "--not-before", "2999-01-01T00:00:00Z"], capsys)
    assert out == {"logged": True, "decision_id": 1, "queue_id": 1, "status": "open"}
    d = DecisionLog().get(1)
    assert d.status == "open" and d.queue_id == 1
    item = WorkQueue().get(1)
    assert item["task"] == "build X" and item["decision_id"] == 1 and item["priority"] == 4
    assert item["project"] == "p" and item["source"] == "decision:1" and item["not_before"] > NOW


def test_recent_decisions_keeps_old_keys_and_adds_new_ones(capsys):
    _cli(["log-decision", "p", "a", "--decided-at", "2026-01-01"], capsys)
    _, out = _cli(["recent-decisions"], capsys)
    row = out["decisions"][0]
    assert {k: row[k] for k in ("decided_at", "project", "decision", "rationale")} == {
        "decided_at": "2026-01-01", "project": "p", "decision": "a", "rationale": ""}
    assert row["status"] == "noted" and row["queue_id"] is None and row["evidence"] is None and row["id"] == 1


# -- closing the loop ------------------------------------------------------

def test_queue_done_closes_the_linked_decision_with_the_note_as_evidence(capsys):
    _cli(["log-decision", "p", "ship X", "--action", "build X"], capsys)
    code, out = _cli(["queue", "done", "1", "--note", "commit abc123"], capsys)
    assert code == 0 and out["status"] == "done"
    assert out["decision"]["status"] == "done" and out["decision"]["evidence"] == "commit abc123"
    d = DecisionLog().get(1)
    assert d.status == "done" and d.evidence == "commit abc123" and d.closed_at
    assert _cli(["open-decisions"], capsys)[1] == {"decisions": [], "inconsistent": 0}


def test_queue_done_on_unlinked_item_keeps_old_shape_and_never_opens_the_decision_log(env, capsys):
    _cli(["queue", "add", "x"], capsys)
    code, out = _cli(["queue", "done", "1", "--note", "n"], capsys)
    assert code == 0 and "decision" not in out and out["note"] == "n"
    assert not env["db"].exists()


def test_defer_keeps_the_decision_open(capsys):
    _cli(["log-decision", "p", "ship X", "--action", "build X"], capsys)
    _cli(["queue", "next"], capsys)
    _cli(["queue", "defer", "1", "--until", "2999-01-01T00:00:00Z", "--note", "half done"], capsys)
    assert DecisionLog().get(1).status == "open"
    rows = _cli(["open-decisions"], capsys)[1]["decisions"]
    assert rows[0]["queue_state"] == "deferred" and rows[0]["inconsistent"] is False


def test_drop_closes_the_queue_item(capsys):
    _cli(["log-decision", "p", "ship X", "--action", "build X"], capsys)
    code, out = _cli(["decision", "drop", "1", "--reason", "owner changed mind m12"], capsys)
    assert code == 0
    assert out["decision"]["status"] == "dropped" and out["decision"]["evidence"] == "owner changed mind m12"
    item = WorkQueue().get(1)
    assert item["status"] == "done" and item["dropped"] is True and "m12" in item["note"]
    assert _cli(["queue", "next"], capsys)[1]["item"] is None
    # A second close of the same decision is refused, not silently rewritten.
    assert _cli(["decision", "close", "1", "--evidence", "x"], capsys)[0] == 1


def test_close_by_other_means_closes_the_pending_queue_item(capsys):
    _cli(["log-decision", "p", "ship X", "--action", "build X"], capsys)
    code, out = _cli(["decision", "close", "1", "--evidence", "done by hand, commit def"], capsys)
    assert code == 0 and out["decision"]["status"] == "done"
    assert out["queue_item"]["status"] == "done" and "dropped" not in out["queue_item"]


def test_close_rejects_unknown_and_noted_decisions(capsys):
    _cli(["log-decision", "p", "just a fact"], capsys)
    assert _cli(["decision", "close", "1", "--evidence", "x"], capsys)[0] == 1
    assert _cli(["decision", "drop", "99", "--reason", "x"], capsys)[0] == 1


# -- seeing what is owed ---------------------------------------------------

def test_open_decisions_flags_missing_and_done_queue_items(env, capsys):
    log, q = DecisionLog(), WorkQueue()
    followthrough.log_decision(log, q, "p", "a", action="task a")             # 1 -> q1, consistent
    followthrough.log_decision(log, q, "p", "b", action="task b")             # 2 -> q2, done behind its back
    log.log("other", "c", status="open")                                      # 3, open with no queue item
    followthrough.log_decision(log, q, "p", "d", action="task d")             # 4 -> q3, queue file entry removed
    q.done(2, note="done without closing")  # direct store call: no hook, simulates the old gap
    data = json.loads(q.path.read_text())
    data["items"] = [i for i in data["items"] if i["id"] != 3]
    q.path.write_text(json.dumps(data))

    _, out = _cli(["open-decisions"], capsys)
    rows = {r["id"]: r for r in out["decisions"]}
    assert [r["id"] for r in out["decisions"]] == [1, 2, 3, 4]  # oldest first
    assert rows[1]["queue_state"] == "pending" and not rows[1]["inconsistent"] and rows[1]["queue_task"] == "task a"
    assert rows[2]["queue_state"] == "done" and rows[2]["inconsistent"]
    assert rows[3]["queue_state"] == "missing" and rows[3]["inconsistent"] and rows[3]["issue"] == "no queue item"
    assert rows[4]["queue_state"] == "missing" and rows[4]["inconsistent"] and "not found" in rows[4]["issue"]
    assert out["inconsistent"] == 3
    assert [r["id"] for r in _cli(["open-decisions", "--project", "other"], capsys)[1]["decisions"]] == [3]


def test_queue_state_active():
    assert followthrough.queue_state({"status": "active", "not_before": None}, NOW) == "active"
    assert followthrough.queue_state({"status": "pending", "not_before": NOW - 1}, NOW) == "pending"


# -- source on queue items -------------------------------------------------

def test_queue_source_default_and_round_trip(capsys):
    _, a = _cli(["queue", "add", "no source"], capsys)
    _, b = _cli(["queue", "add", "owner task", "--source", "owner:m2309", "--priority", "1"], capsys)
    assert a["source"] == "unknown" and b["source"] == "owner:m2309"
    listed = {i["id"]: i["source"] for i in _cli(["queue", "list"], capsys)[1]["items"]}
    assert listed == {1: "unknown", 2: "owner:m2309"}
    assert _cli(["queue", "next"], capsys)[1]["source"] == "owner:m2309"


def test_old_queue_items_read_with_source_unknown(env, capsys):
    env["state"].mkdir()
    old_item = {"id": 1, "task": "old", "priority": 0, "project": None, "not_before": None, "status": "pending",
                "created_at": NOW, "claimed_at": None, "note": None}
    (env["state"] / "queue.json").write_text(json.dumps({"paused": False, "next_id": 2, "items": [old_item]}))
    item = _cli(["queue", "list"], capsys)[1]["items"][0]
    assert item == {**old_item, "source": "unknown", "decision_id": None}
    assert _cli(["queue", "done", "1"], capsys)[1]["status"] == "done"  # unlinked: no decision key
