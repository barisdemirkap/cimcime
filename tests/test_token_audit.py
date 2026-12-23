"""Token audit 2026-12-07 routine items: quiet CLI output, open-decisions --compact, session-start,
and the model-pick log. Temp paths only."""
import json

import pytest

from cimcime import followthrough, monitor, session_start, worker_meter
from cimcime.cli import _local_command, run, validate_args
from cimcime.decision_log import DecisionLog
from cimcime.message_log import Direction, MessageLog, default_path
from cimcime.state_store import InMemoryStore
from cimcime.workqueue import WorkQueue

NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(tmp_path / "messages.db"))
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CIMCIME_PICK_LOG", str(tmp_path / "picks.jsonl"))
    return tmp_path


def _local(argv, capsys):
    code = _local_command(argv)
    out = capsys.readouterr().out
    return code, out


# -- item 2: quiet output -----------------------------------------------------------------------------

def test_log_message_quiet_prints_ok_and_row_id_and_default_is_unchanged():
    store = InMemoryStore()
    assert json.loads(run(["log-message", "7", "inbound", "hi", "--message-id", "1"], store)) == {"logged": True}
    assert json.loads(run(["log-message", "7", "inbound", "ho", "--message-id", "2", "-q"], store)) == {"ok": True, "id": 2}
    # the same Telegram message again is ignored (idempotent): no new row
    assert json.loads(run(["log-message", "7", "inbound", "ho", "--message-id", "2", "--quiet"], store)) == {"ok": True, "id": None}


def test_stage_english_quiet_still_stages():
    from cimcime import telegram_reply_hook

    assert json.loads(run(["stage-english", "7", "hello", "-q"], InMemoryStore())) == {"ok": True}
    assert telegram_reply_hook._stage_file("7").is_file()


def test_queue_writes_quiet(capsys):
    code, out = _local(["queue", "add", "a long task text", "-q"], capsys)
    assert code == 0 and json.loads(out) == {"ok": True, "id": 1, "status": "pending"}
    code, out = _local(["queue", "defer", "1", "--until", "2999-01-01T00:00:00Z", "--note", "n", "-q"], capsys)
    assert code == 0 and json.loads(out) == {"ok": True, "id": 1, "status": "pending"}
    code, out = _local(["queue", "done", "1", "--note", "x", "--quiet"], capsys)
    assert json.loads(out) == {"ok": True, "id": 1, "status": "done"}
    # without -q the whole item is printed, as before
    _local(["queue", "add", "b"], capsys)
    code, out = _local(["queue", "defer", "2", "--until", "2999-01-01T00:00:00Z"], capsys)
    assert json.loads(out)["task"] == "b"
    assert validate_args(["queue", "defer", "2", "--until", "1", "-q"]) == ("accepted", "")


def test_queue_done_quiet_reports_the_linked_decision(capsys):
    followthrough.log_decision(DecisionLog(), WorkQueue(), "p", "d", action="task")
    code, out = _local(["queue", "done", "1", "--note", "shipped", "-q"], capsys)
    assert json.loads(out) == {"ok": True, "id": 1, "status": "done", "decision": {"id": 1, "status": "done"}}


def test_model_select_quiet_and_refusal_stays_full(capsys):
    code, out = _local(["model-select", "edit", "--verdict", "normal", "-q"], capsys)
    assert code == 0 and json.loads(out) == {"model": "sonnet"}
    code, out = _local(["model-select", "edit", "--complexity", "high", "--verdict", "defer", "-q"], capsys)
    full = json.loads(out)
    assert code == 1 and full["refused"] and "reason" in full


# -- item 6: queue list, open-decisions --compact, session-start ---------------------------------------

def test_queue_list_shows_an_awaiting_item_once(capsys):
    _local(["queue", "add", "a"], capsys)
    _local(["queue", "add", "b"], capsys)
    _local(["queue", "await", "1", "--note", "owner"], capsys)
    for argv in (["queue", "list"], ["queue", "list", "--all"]):
        out = json.loads(_local(argv, capsys)[1])
        ids = [i["id"] for i in out["items"]] + [i["id"] for i in out["awaiting_owner"]]
        assert sorted(ids) == [1, 2] and len(ids) == 2


def _decisions():
    log, q = DecisionLog(), WorkQueue()
    followthrough.log_decision(log, q, "p", "x" * 300, rationale="r" * 500, action="task a")  # 1 consistent
    log.log("p", "no queue item here", status="open")                                         # 2 inconsistent


def test_open_decisions_compact(capsys):
    _decisions()
    out = json.loads(_local(["open-decisions", "--compact"], capsys)[1])
    first, second = out["decisions"]
    assert out["inconsistent"] == 1
    assert first == {"id": 1, "project": "p", "queue_state": "pending", "decision": "x" * 100 + "..."}
    assert second["inconsistent"] and second["issue"] == "no queue item" and "rationale" in second
    full = json.loads(_local(["open-decisions"], capsys)[1])
    assert full["decisions"][0]["rationale"] == "r" * 500  # default output unchanged


def test_session_start_runs_all_four_steps_and_claims_the_item(capsys):
    log = MessageLog(default_path())
    log.log("7", Direction.OUTBOUND, "done", message_id="1")
    log.log("7", Direction.INBOUND, "hello there", message_id="2")
    _decisions()
    code, out = _local(["session-start", "7"], capsys)
    assert code == 0
    order = [out.index(h) for h in ("== unanswered messages (chat 7): 1", "== handoff brief (handoff --latest)",
                                    "== open decisions: 2 (1 inconsistent", "== queue next: CLAIMED")]
    assert order == sorted(order)
    assert "m2 [" in out and "hello there" in out and "No handoff brief stored yet" in out
    assert "#1 [p] (pending) " + "x" * 100 + "..." in out and "INCONSISTENT {" in out
    assert WorkQueue().get(1)["status"] == "active"  # claimed exactly as `queue next` does
    code, out = _local(["session-start", "7"], capsys)
    assert "== queue next: nothing claimed (no item due)" in out


def test_session_start_json_and_paused_queue(capsys):
    WorkQueue().add("t")
    WorkQueue().set_paused(True)
    code, out = _local(["session-start", "7", "--json"], capsys)
    data = json.loads(out)
    assert code == 0 and data["queue_next"] == {"claimed": False, "item": None, "paused": True}
    assert data["unanswered"] == {"chat_id": "7", "messages": [], "missed": []}


def test_session_start_without_chat_uses_owner_chat_and_reports_a_missing_one(monkeypatch, tmp_path, capsys):
    from cimcime import watchdog

    access = tmp_path / "access.json"
    access.write_text("{}")  # Telegram is set up, but no chat is allowlisted
    monkeypatch.setattr(watchdog, "ACCESS_FILE", access)
    monkeypatch.setattr(watchdog, "owner_chat_id", lambda: None)
    code, out = _local(["session-start"], capsys)
    assert code == 1 and "unanswered messages: unavailable" in out and "== queue next:" in out
    monkeypatch.setattr(watchdog, "owner_chat_id", lambda: "9")
    assert "(chat 9)" in _local(["session-start"], capsys)[1]


def test_session_start_without_telegram_is_not_a_failure(monkeypatch, tmp_path, capsys):
    from cimcime import watchdog

    monkeypatch.setattr(watchdog, "ACCESS_FILE", tmp_path / "absent" / "access.json")
    code, out = _local(["session-start", "--full"], capsys)
    assert code == 0
    assert "== unanswered messages: skipped (Telegram is not set up)" in out
    assert "== recent messages: skipped (Telegram is not set up)" in out


def test_session_start_keeps_going_when_one_section_fails(monkeypatch):
    def boom():
        raise RuntimeError("db gone")

    monkeypatch.setattr(session_start, "_decisions", boom)
    out, ok = session_start.gather("7")
    assert not ok and out["open_decisions"] == {"error": "RuntimeError: db gone"}
    assert "open decisions: unavailable (RuntimeError: db gone)" in session_start.render(out)
    assert out["queue_next"]["claimed"] is False


# -- item 8: model picks -----------------------------------------------------------------------------

def test_model_select_logs_every_pick(env, capsys):
    _local(["model-select", "edit", "--complexity", "high", "--verdict", "normal"], capsys)
    _local(["model-select", "lookup", "--verdict", "normal", "-q"], capsys)
    _local(["model-select", "edit", "--complexity", "high", "--verdict", "defer"], capsys)
    rows = [json.loads(line) for line in (env / "picks.jsonl").read_text().splitlines()]
    assert [(r["kind"], r["complexity"], r["model"], r["refused"]) for r in rows] == [
        ("edit", "high", "opus", False), ("lookup", "med", "haiku", False), ("edit", "high", None, True)]
    s = worker_meter.pick_summary(7)
    assert s["picks"] == 3 and s["refused"] == 1 and s["opus_share"] == 0.5 and s["opus_by"] == {"edit/high": 1}
    line = worker_meter.pick_line(s)
    assert "opus share 50%" in line and "edit/high 1" in line


def test_pick_summary_window_and_bad_lines(env):
    path = env / "picks.jsonl"
    worker_meter.log_pick("edit", "med", "low", "normal", "sonnet", False, now=NOW - 10 * 86400)
    worker_meter.log_pick("review", "med", "low", "normal", "opus", False, now=NOW, built_by="sonnet")
    with path.open("a") as fh:
        fh.write("not json\n{}\n")
    s = worker_meter.pick_summary(7, now=NOW)
    assert s["picks"] == 1 and s["by_model"] == {"opus": 1} and s["opus_share"] == 1.0
    assert worker_meter.pick_summary(7, now=NOW, path=env / "missing.jsonl")["picks"] == 0
    assert worker_meter.pick_line(worker_meter.pick_summary(7, path=env / "missing.jsonl")) == "model picks (7d): none logged"


def test_log_pick_never_raises(tmp_path):
    worker_meter.log_pick("edit", "med", "low", "normal", "sonnet", False, path=tmp_path)  # a directory


def test_worker_meter_picks_cli_and_status_line(capsys):
    worker_meter.log_pick("edit", "high", "low", "normal", "opus", False)
    assert worker_meter.run(["--picks", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["opus_share"] == 1.0
    assert "model picks (7d): 1" in monitor.snapshot()
