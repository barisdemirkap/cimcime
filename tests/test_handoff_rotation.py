"""Handoff brief and session rotation (plan WP2, ADR-0022). Synthetic data only: no real transcript,
message, name or chat id."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from cimcime import continuity, doctor, handoff, monitor, rotation, service
from cimcime.decision_log import DecisionLog
from cimcime.memory import Memory
from cimcime.message_log import Direction, MessageLog
from cimcime.rotation import Inputs, Settings, decide
from cimcime.workqueue import WorkQueue

NOW = 1_800_000_000.0
S = Settings()


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


# -- synthetic transcript ------------------------------------------------------------------------

def rec(kind, content=None, ts=NOW - 600, usage=None, **extra):
    msg = {"role": kind, "content": content or []}
    if usage:
        msg["usage"] = usage
    return {"type": kind, "timestamp": iso(ts).replace("+00:00", "Z"), "message": msg, **extra}


def usage(inp, create, read, out=50):
    return {"input_tokens": inp, "cache_creation_input_tokens": create, "cache_read_input_tokens": read, "output_tokens": out}


def tool_use(uid, name, inp):
    return {"type": "tool_use", "id": uid, "name": name, "input": inp}


def tool_result(uid):
    return {"type": "tool_result", "tool_use_id": uid, "content": "ok"}


def notification(task, status="completed", uid=None):
    tid = f"<tool-use-id>{uid}</tool-use-id>" if uid else ""
    return {"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "task-notification",
            "prompt": f"<task-notification>\n<task-id>{task}</task-id>{tid}\n<status>{status}</status>\n</task-notification>"}}


def write_transcript(path: Path, records: list, agent=True) -> Path:
    lines = [{"type": "agent-setting", "agentSetting": "cimcime", "sessionId": path.stem}] if agent else []
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in lines + records) + "\nnot json\n", encoding="utf-8")
    return path


def busy_transcript(path: Path, ctx=(10, 2_000, 160_000)) -> Path:
    """A session at about 162k context with one background agent still running, one finished, one
    background Bash finished by notification, and one foreground call answered."""
    return write_transcript(path, [
        rec("user", [{"type": "text", "text": "synthetic request"}]),
        rec("assistant", [tool_use("u1", "Agent", {"subagent_type": "general-purpose", "description": "build the widget"})],
            usage=usage(*ctx)),
        rec("user", [tool_result("u1")], toolUseResult={"isAsync": True, "agentId": "agent-live", "status": "async_launched"}),
        rec("assistant", [tool_use("u2", "Agent", {"subagent_type": "board", "description": "audit"})]),
        rec("user", [tool_result("u2")], toolUseResult={"isAsync": True, "agentId": "agent-done"}),
        notification("agent-done"),
        rec("assistant", [tool_use("u3", "Bash", {"command": "sleep 100", "run_in_background": True})]),
        rec("user", [tool_result("u3")], toolUseResult={"backgroundTaskId": "bash-1", "stdout": ""}),
        notification("bash-1", "killed", "u3"),
        rec("assistant", [tool_use("u4", "Bash", {"command": "ls"})]),
        rec("user", [tool_result("u4")], toolUseResult={"stdout": "x"}),
        rec("assistant", [{"type": "text", "text": "done for now"}], usage=usage(*ctx)),
        rec("assistant", [{"type": "text", "text": "subagent"}], usage=usage(1, 1, 900_000), isSidechain=True),
    ])


# -- context tokens ------------------------------------------------------------------------------

def test_context_tokens_reads_latest_main_thread_usage(tmp_path):
    t = busy_transcript(tmp_path / "s1.jsonl")
    assert rotation.context_tokens(t) == 162_010  # input + cache creation + cache read; output and sidechain ignored


def test_context_tokens_after_compaction_and_on_fresh_session(tmp_path):
    t = write_transcript(tmp_path / "s.jsonl", [
        rec("assistant", [], usage=usage(5, 5, 300_000)),
        {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"preTokens": 300_010, "postTokens": 12_000}},
    ])
    assert rotation.context_tokens(t) == 12_000
    assert rotation.context_tokens(write_transcript(tmp_path / "fresh.jsonl", [rec("user", [])])) is None
    assert rotation.context_tokens(tmp_path / "missing.jsonl") is None


def test_main_transcript_prefers_the_cimcime_agent_session(tmp_path):
    main = write_transcript(tmp_path / "main.jsonl", [])
    other = write_transcript(tmp_path / "other.jsonl", [], agent=False)  # e.g. a CLI session in the same dir
    sub = write_transcript(tmp_path / "main" / "subagents" / "agent-x.jsonl", [])
    os.utime(main, (NOW - 60, NOW - 60))
    os.utime(other, (NOW, NOW))
    os.utime(sub, (NOW + 5, NOW + 5))
    assert rotation.main_transcript(tmp_path) == main
    main.unlink()
    assert rotation.main_transcript(tmp_path) is None  # no marked transcript: no fallback to another session
    assert rotation.main_transcript(tmp_path / "nothing") is None


def test_session_work_lists_unfinished_background_and_in_flight(tmp_path):
    t = busy_transcript(tmp_path / "s.jsonl")
    work = monitor.session_work(t)
    assert [(d, task) for _, d, task in work["background"]] == [("Agent general-purpose: build the widget", "agent-live")]
    assert work["in_flight"] == []
    with t.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec("assistant", [tool_use("u9", "Bash", {"command": "make test"})])) + "\n")
        f.write(json.dumps(notification("agent-live", "running")) + "\n")  # a live status does not end it
    work = monitor.session_work(t)
    assert [d for _, d in work["in_flight"]] == ["Bash make test"] and len(work["background"]) == 1


# -- fixture state -------------------------------------------------------------------------------

@pytest.fixture
def world(tmp_path):
    """Queue, decision log, message log and transcript in temp dirs."""
    state, db = tmp_path / "state", tmp_path / "messages.db"
    q = WorkQueue(state)
    q.add("old pending", now=NOW - 3 * 86400)  # 1: due, created long ago
    q.add("ship feature A", priority=5, now=NOW - 7200)  # 2: will be active
    q.next(NOW - 3600)
    q.defer(2, NOW - 3600, note="branch feat/a pushed, PR open, waiting for CI")  # back to pending ...
    q.next(NOW - 3000)  # ... and claimed again: active with a note
    q.add("write the report", not_before=NOW + 7200, now=NOW - 600)  # 3: deferred, recent
    q.add("done today", now=NOW - 500)  # 4
    q.done(4, note="finished")
    log = DecisionLog(db)
    did = log.log("demo", "Adopt plan X", "owner msg 1", status="open")
    log.link(did, 2)
    log.log("demo", "Noted fact", "owner msg 2")
    ml = MessageLog(db)
    ml.log("100", Direction.OUTBOUND, "I will send the report tonight", "o1", iso(NOW - 4000))
    ml.log("100", Direction.OUTBOUND, "Working on it", "o2", iso(NOW - 3500))
    ml.log("100", Direction.INBOUND, "any news?", "i1", iso(NOW - 1800))
    tr = busy_transcript(tmp_path / "proj" / "sess-1.jsonl")
    return {"state": state, "db": db, "tr": tr, "mem": tmp_path / "memory.db", "tmp": tmp_path}


def gather(w, **kw):
    return handoff.gather(w["state"], w["db"], w["tr"], NOW, session_id="sess-1", context_tokens=162_010, **kw)


def test_brief_content_and_section_order(world):
    text, _ = handoff.render(gather(world), 3_000)
    assert text.startswith('<memory-data kind="handoff" trust="untrusted">') and text.endswith("</memory-data>")
    assert "session sess-1" in text and "162,010 context tokens" in text and "pull requests are not fetched" in text
    titles = [line for line in text.splitlines() if line.startswith("## ")]
    assert [t.split(" (")[0].split(":")[0] for t in titles] == [
        "## Active queue items", "## Background work with no result yet", "## Unanswered inbound messages",
        "## Open decisions", "## Due queue items", "## Queue items awaiting the owner", "## Where a promise can live",
        "## Where a promise can live", "## Deferred queue items"]
    active = text.split("## Active queue items")[1].split("## ")[0]
    assert "- queue#2 [active p5]" in active and "note: branch feat/a pushed, PR open, waiting for CI" in active
    assert "agent-live" in text and "build the widget" in text and "agent-done" not in text and "bash-1" not in text
    assert "messages#3 chat=100 tg#i1" in text.split("## Unanswered")[1].split("## ")[0]
    assert "decisions#1" in text and "Adopt plan X" in text and "queue#2 active" in text and "Noted fact" not in text
    assert "- queue#1 [pending" in text.split("## Due queue items")[1].split("## ")[0]
    promises = text.split("## Where a promise can live")[1]
    assert "I will send the report tonight" in promises and "Promises are not detected automatically" in promises
    created = text.split("## Where a promise can live: queue items created")[1].split("## ")[0]
    assert "queue#2" in created and "queue#3" in created and "queue#4 [done" in created and "queue#1 " not in created
    assert "## Cut" not in text


def test_brief_size_cap_cuts_lowest_priority_first_and_says_so(world):
    q = WorkQueue(world["state"])
    for n in range(40):
        q.add(f"deferred job {n} " + "x" * 150, not_before=NOW + 86400, now=NOW - 90000)
    text, _ = handoff.render(gather(world), 1_000)
    assert len(text) <= 1_000 * 4
    assert "## Cut" in text and "from 'Deferred queue items (not due yet)'" in text
    assert "- queue#2 [active" in text  # the active item is never cut
    assert text.endswith("</memory-data>")
    full, _ = handoff.render(gather(world), 20_000)
    assert "## Cut" not in full and "deferred job 39" in full


def test_active_items_survive_even_a_tiny_cap(world):
    text, _ = handoff.render(gather(world), 100)
    assert "- queue#2 [active" in text and "## Cut" in text


def test_brief_store_is_idempotent_and_latest_reads_it(world):
    first = handoff.write(world["mem"], gather(world), 3_000)
    again = handoff.write(world["mem"], gather(world), 3_000)
    assert first["stored"] and not again["stored"] and again["duplicate"]
    assert again["summary_id"] == first["summary_id"]
    later = handoff.gather(world["state"], world["db"], world["tr"], NOW + 60, session_id="sess-1", context_tokens=170_000)
    assert handoff.write(world["mem"], later, 3_000)["duplicate"]  # only the timestamp line changed
    WorkQueue(world["state"]).add("new work", now=NOW)
    changed = handoff.write(world["mem"], gather(world), 3_000)
    assert changed["stored"] and changed["summary_id"] != first["summary_id"]
    latest = handoff.latest_text(world["mem"], NOW + 3600)
    assert latest.startswith(f"[summaries#{changed['summary_id']},") and "1.0 h ago" in latest and "new work" in latest
    assert "older than" in handoff.latest_text(world["mem"], NOW + 7 * 3600, stale_after_h=6)
    mem = Memory(world["mem"])
    try:
        assert mem.brief() == ""  # never the "Latest handoff" of the SessionStart brief, never indexed
        assert mem.search("widget").hits == []
    finally:
        mem.close()


def test_latest_without_any_brief(tmp_path):
    assert "No handoff brief stored yet" in handoff.latest_text(tmp_path / "none.db")


def test_verify_requires_every_active_item(world):
    w = handoff.write(world["mem"], gather(world), 3_000)
    assert handoff.verify(world["mem"], w["summary_id"], [2]) is None
    assert "misses active queue item(s) 7" in handoff.verify(world["mem"], w["summary_id"], [2, 7])
    assert "not found" in handoff.verify(world["mem"], 999, [])


def test_corrupt_queue_is_named_in_the_brief(world):
    (world["state"] / "queue.json").write_text("{broken", encoding="utf-8")
    st = gather(world)
    assert st.queue_error and "QUEUE UNREADABLE" in handoff.render(st, 3_000)[0]


# -- decision rules ------------------------------------------------------------------------------

READY = Inputs(context_tokens=160_000, idle_min=15, owner_msg_age_min=60, usage_verdict="normal")


def with_(**kw):
    return Inputs(**{**READY.__dict__, **kw})


def test_rotates_when_over_threshold_and_idle():
    v = decide(READY, S)
    assert v.action == "rotate" and v.warning is None and " " not in v.reason


@pytest.mark.parametrize("kw, reason", [
    ({"background_running": 1}, "background-work-running:1"),
    ({"tool_in_flight": 2}, "tool-call-in-flight:2"),
    ({"owner_unanswered": True}, "owner-message-unanswered"),
    ({"owner_msg_age_min": 9}, "owner-message-recent"),
    ({"service_running": False}, "service-not-running"),
    ({"usage_verdict": "defer"}, "usage-defer"),
    ({"usage_verdict": "stop_dev"}, "usage-stop_dev"),
    ({"queue_paused": True}, "queue-paused"),
    ({"rotated_this_session": True}, "already-rotated-this-session"),
])
def test_never_rotate_rules(kw, reason):
    v = decide(with_(**kw), S)
    assert v.action == "never" and v.reason.startswith(reason)


def test_owner_quiet_window_boundary_and_unknown_usage():
    assert decide(with_(owner_msg_age_min=10), S).action == "rotate"
    assert decide(with_(owner_msg_age_min=None), S).action == "rotate"  # no message ever
    assert decide(with_(usage_verdict="unknown"), S).action == "rotate"
    assert decide(with_(usage_verdict="watch"), S).action == "rotate"


def test_threshold_idle_and_cooldown_rules():
    assert decide(with_(context_tokens=149_999), S) == rotation.Verdict("wait", "below-threshold:149999<150000")
    assert decide(with_(context_tokens=150_000), S).action == "rotate"
    assert decide(with_(context_tokens=None), S).reason == "no-context-data"
    assert decide(with_(idle_min=9.9), S).reason.startswith("not-idle")
    assert decide(with_(idle_min=None), S).reason == "no-activity-data"
    assert decide(with_(idle_min=10), S).action == "rotate"
    assert decide(with_(last_rotation_age_min=10), S).reason.startswith("cooldown")
    assert decide(with_(last_rotation_age_min=31), S).action == "rotate"
    assert decide(with_(context_tokens=200_000), Settings(threshold_tokens=250_000)).action == "wait"


def test_ceiling_warns_but_never_forces_through_running_work():
    v = decide(with_(context_tokens=450_000, background_running=1), S)
    assert v.action == "never" and "400,000 ceiling" in v.warning
    assert decide(with_(context_tokens=450_000), S).warning


def test_settings_from_toml_and_env():
    assert Settings.load(env={}, toml={}) == Settings()
    s = Settings.load(env={"CIMCIME_ROTATION": "1", "CIMCIME_ROTATION_THRESHOLD_TOKENS": "120000"},
                      toml={"threshold_tokens": 99, "idle_min": 5, "blocking_verdicts": ["stop_dev"]})
    assert s.enabled and s.threshold_tokens == 120_000 and s.idle_min == 5.0 and s.blocking_verdicts == ("stop_dev",)
    assert Settings.load(env={"CIMCIME_ROTATION": "0"}, toml={"enabled": True}).enabled is False
    assert Settings.load(env={"CIMCIME_ROTATION_IDLE_MIN": "soon"}, toml={}).idle_min == 10  # bad value: default


# -- tick: dry run, rotation, failure ------------------------------------------------------------

class Tick:
    def __init__(self, world, enabled=False):
        self.w = world
        self.restarts = []
        self.settings = Settings(enabled=enabled)
        self.transcript = world["tr"]
        act = world["tmp"] / "act.out"
        act.write_text("x")
        os.utime(act, (NOW - 600, NOW - 600))
        os.utime(self.transcript, (NOW - 600, NOW - 600))
        self.activity = [act, self.transcript]

    def restart(self):
        # The brief must already be stored, verified and logged when the restart is called.
        self.restarts.append((handoff.latest_text(self.w["mem"], NOW), _read(self.w["state"] / "rotation.log")))
        return True

    def go(self, **kw):
        args = dict(settings=self.settings, transcript=lambda: self.transcript, activity_files=lambda: self.activity,
                    unanswered=lambda: None, owner_msg_age=lambda: 60.0, usage=lambda: {"verdict": "normal"},
                    running=lambda: True, restart=self.restart, message_db=self.w["db"], memory_path=self.w["mem"])
        args.update(kw)
        return rotation.tick(self.w["state"], NOW, **args)


def _read(p):
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return ""


def finish_background(world):
    with world["tr"].open("a", encoding="utf-8") as f:
        f.write(json.dumps(notification("agent-live")) + "\n")


def test_tick_never_rotates_with_background_agent_running(world):
    t = Tick(world, enabled=True)
    frag, restarted = t.go()
    assert frag.startswith("never reason=background-work-running:1") and not restarted and t.restarts == []


def test_tick_flag_off_only_logs_would_rotate(world):
    finish_background(world)
    t = Tick(world, enabled=False)
    frag, restarted = t.go()
    assert frag.startswith("would-rotate reason=context:162010>=150000") and not restarted
    assert t.restarts == [] and not world["mem"].exists() and not (world["state"] / "rotation.log").exists()
    t2 = Tick(world, enabled=True)
    assert t2.go(dry_run=True)[0].startswith("would-rotate") and t2.restarts == []


def test_tick_flag_on_writes_and_verifies_brief_before_restart(world):
    finish_background(world)
    t = Tick(world, enabled=True)
    frag, restarted = t.go()
    assert restarted and frag.startswith("rotated reason=") and "brief=summaries#1" in frag
    (brief_seen, log_seen), = t.restarts
    assert "- queue#2 [active" in brief_seen and "summaries#1" in brief_seen
    assert "rotated session=sess-1 ctx=162010 brief=summaries#1" in log_seen
    assert rotation.rotations(world["state"])[0]["session"] == "sess-1"
    frag, restarted = t.go()  # same session again: never twice
    assert frag.startswith("never reason=already-rotated-this-session") and len(t.restarts) == 1


def test_tick_no_restart_when_brief_write_fails(world, monkeypatch):
    finish_background(world)
    t = Tick(world, enabled=True)

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(handoff, "write", boom)
    frag, restarted = t.go()
    assert frag.startswith("aborted reason=OSError:disk-full") and not restarted and t.restarts == []
    assert "aborted session=sess-1" in _read(world["state"] / "rotation.log")
    assert rotation.rotations(world["state"]) == []


def test_tick_no_restart_when_brief_misses_an_active_item(world, monkeypatch):
    finish_background(world)
    t = Tick(world, enabled=True)
    monkeypatch.setattr(handoff, "render", lambda st, n: ("<memory-data>nothing</memory-data>", "k"))
    frag, restarted = t.go()
    assert "misses-active-queue-item(s)-2" in frag and not restarted and t.restarts == []


def test_tick_below_threshold_reads_nothing_else(world):
    t = Tick(world, enabled=True)

    def forbidden():
        raise AssertionError("read although below threshold")

    t.transcript = write_transcript(world["tmp"] / "small.jsonl", [rec("assistant", [], usage=usage(1, 1, 40_000))])
    frag, _ = t.go(running=forbidden, usage=forbidden, unanswered=forbidden, owner_msg_age=forbidden)
    assert frag == "wait reason=below-threshold:40002<150000 ctx=40002"


def test_continuity_pass_logs_rotation_dry_run_and_never_restarts(tmp_path):
    d = tmp_path / "state"
    restarts = []
    calls = []

    def check(dry):
        calls.append(dry)
        return "would-rotate reason=context:200000>=150000,idle:9m ctx=200000", False

    line = continuity.run_once(d, NOW, rotation_check=check, unanswered=lambda: None, activity_files=lambda: [],
                               usage=lambda: {"verdict": "normal"}, running=lambda: True,
                               restart=lambda: restarts.append(1) or True, refresh=lambda: "refresh-skip")
    assert "rotation=would-rotate reason=context:200000>=150000,idle:9m ctx=200000" in line
    assert restarts == [] and calls == [False]
    assert "rotation=would-rotate" in (d / "continuity.log").read_text(encoding="utf-8")


def test_continuity_pass_survives_a_crashing_rotation_check(tmp_path):
    def check(dry):
        raise ValueError("x")

    line = continuity.run_once(tmp_path, NOW, rotation_check=check, unanswered=lambda: None, activity_files=lambda: [],
                               usage=lambda: {"verdict": "normal"}, running=lambda: True, restart=lambda: True,
                               refresh=lambda: "")
    assert "rotation=error reason=ValueError" in line


def test_continuity_default_rotation_check_is_off_and_hermetic(tmp_path):
    line = continuity.run_once(tmp_path, NOW, unanswered=lambda: None, activity_files=lambda: [],
                               usage=lambda: {"verdict": "normal"}, running=lambda: True, restart=lambda: True,
                               refresh=lambda: "")
    assert "rotation=never reason=no-cimcime-transcript ctx=unknown" in line


def test_rotation_restart_counts_as_a_nudge_for_grace(tmp_path):
    d = tmp_path / "state"
    WorkQueue(d).add("due", now=NOW - 100)
    old = tmp_path / "act.out"
    old.write_text("x")
    os.utime(old, (NOW - 3600, NOW - 3600))
    kw = dict(unanswered=lambda: None, activity_files=lambda: [old], usage=lambda: {"verdict": "normal"},
              running=lambda: True, restart=lambda: True, refresh=lambda: "")
    # No due-work nudge this pass would be possible only after the rotation's grace: simulate a rotation.
    line = continuity.run_once(d, NOW, rotation_check=lambda dry: ("rotated reason=x ctx=1", True),
                               **{**kw, "activity_files": lambda: []})
    assert "rotation=rotated" in line
    assert "awaiting-session-start" in continuity.run_once(d, NOW + 120, rotation_check=lambda dry: ("wait", False), **kw)


# -- status, startup prompt, doctor --------------------------------------------------------------

def test_status_lines_threshold_last_rotation_and_ceiling(world):
    lines = rotation.status_lines(world["state"], NOW, S, transcript=world["tr"])
    assert lines == ["context: 162,010 tokens (rotation threshold 150,000, rotation off, dry-run log only); last rotation: never"]
    rotation.append_log(world["state"], "2027-01-15T08:00:00Z rotated session=s0 ctx=170000 brief=summaries#3")
    big = write_transcript(world["tmp"] / "big.jsonl", [rec("assistant", [], usage=usage(0, 0, 410_000))])
    lines = rotation.status_lines(world["state"], NOW, Settings(enabled=True), transcript=big)
    assert "410,000 tokens" in lines[0] and "rotation on" in lines[0] and "last rotation: 2027-01-15T08:00:00Z" in lines[0]
    assert lines[1].startswith("WARNING: context 410,000 tokens is above the 400,000 ceiling")


def test_startup_prompt_and_agent_file_agree_on_reading_the_brief():
    check = doctor.handoff_startup_check()
    assert check.ok and "both" in check.detail, check.detail
    assert "handoff --latest" in service.STARTUP_PROMPT
    agent = doctor.AGENT_FILE.read_text(encoding="utf-8")
    # one session-start list in the agent file, in the same order as the prompt and the command
    start = agent.index("## Session start")
    steps = agent[start:agent.index("\n## ", start + 1)]
    assert "cimcime session-start" in steps
    assert steps.index("unanswered-messages") < steps.index("handoff --latest") < steps.index("queue next")
    prompt = service.STARTUP_PROMPT
    assert "session-start" in prompt
    assert prompt.index("unanswered-messages") < prompt.index("handoff --latest") < prompt.index("queue next")


def test_doctor_fails_when_prompt_and_agent_file_disagree():
    assert not doctor.handoff_startup_check("run handoff --latest", "no brief here").ok
    assert not doctor.handoff_startup_check("nothing", "handoff --latest").ok
    assert doctor.handoff_startup_check("nothing", "nothing").ok


# -- CLI -----------------------------------------------------------------------------------------

def test_cli_handoff_writes_prints_and_latest(world, monkeypatch, capsys):
    from cimcime.cli import _local_command

    monkeypatch.setenv("CIMCIME_STATE_DIR", str(world["state"]))
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(world["db"]))
    monkeypatch.setenv("CIMCIME_MEMORY_DB", str(world["mem"]))
    monkeypatch.setenv("CIMCIME_TRANSCRIPT_DIR", str(world["tr"].parent))
    assert _local_command(["handoff", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["stored"] and "session sess-1" in out["brief"] and "agent-live" in out["brief"]
    assert _local_command(["handoff", "--latest"]) == 0
    assert f"[summaries#{out['summary_id']}," in capsys.readouterr().out


# -- review of PR #190 ---------------------------------------------------------------------------

def _append(path, *records):
    with path.open("a", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")


def test_idle_default_is_the_drivers_idle_threshold():
    assert Settings().idle_min == continuity.IDLE_MIN == 10


@pytest.mark.parametrize("tail", [
    # the model is answering a tool result: no tool call is open, but the turn is
    [rec("assistant", [tool_use("u7", "Bash", {"command": "ls"})], usage=usage(10, 0, 180_000)),
     rec("user", [tool_result("u7")], toolUseResult={"stdout": "x"})],
    # an owner message the model has not answered yet
    [rec("user", [{"type": "text", "text": "synthetic question"}])],
    [rec("user", "plain string content")],
    # an assistant record that stopped for a tool call
    [{**rec("assistant", [{"type": "text", "text": "x"}], usage=usage(10, 0, 180_000)),
      "message": {"role": "assistant", "content": [{"type": "text", "text": "x"}], "stop_reason": "tool_use",
                  "usage": usage(10, 0, 180_000)}}],
])
def test_tick_never_rotates_while_a_turn_is_open(world, tail):
    finish_background(world)
    _append(world["tr"], *tail)
    os.utime(world["tr"], (NOW - 600, NOW - 600))
    t = Tick(world, enabled=True)
    frag, restarted = t.go()
    assert frag.startswith("never reason=turn-in-progress") and not restarted and t.restarts == []


def test_turn_ended_shapes():
    ended = rec("assistant", [{"type": "text", "text": "done"}])
    assert monitor.turn_ended(ended)
    assert monitor.turn_ended({**ended, "message": {**ended["message"], "stop_reason": "end_turn"}})
    assert not monitor.turn_ended({**ended, "message": {**ended["message"], "stop_reason": "max_tokens"}})
    assert not monitor.turn_ended(rec("assistant", [tool_use("u", "Bash", {})]))
    assert not monitor.turn_ended(rec("user", [tool_result("u")]))


def test_tick_uses_the_watchdogs_terminal_log_and_refuses_when_it_cannot_find_one(world, tmp_path, monkeypatch):
    """The driver job has no CIMCIME_DATA_DIR, so data_dir()/logs is not where the terminal log is; the
    watchdog (scripts/watchdog.sh) sets CIMCIME_DATA_DIR to the repo, and the job runs in the repo."""
    finish_background(world)
    repo, elsewhere = tmp_path / "repo", tmp_path / "appsupport"
    (repo / "logs").mkdir(parents=True)
    elsewhere.mkdir()
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CIMCIME_DATA_DIR", raising=False)
    monkeypatch.setattr(rotation, "data_dir", lambda: elsewhere)
    t = Tick(world, enabled=True)
    frag, restarted = t.go(activity_files=None)
    assert frag.startswith("never reason=activity-files-unresolved") and not restarted
    # the terminal log in <repo>/logs is found; it was written a minute ago: the session is busy
    out = repo / "logs" / "launchd-telegram-channel.out"
    out.write_text("x")
    os.utime(out, (NOW - 60, NOW - 60))
    assert rotation.terminal_logs() == [out]
    frag, restarted = t.go(activity_files=None)
    assert frag.startswith("wait reason=not-idle:1m") and not restarted
    monkeypatch.setenv("CIMCIME_DATA_DIR", str(elsewhere))
    monkeypatch.setattr(rotation, "data_dir", lambda: elsewhere)
    assert rotation.terminal_logs() == []  # an explicit data dir is the only place looked at


def test_continuity_passes_rotation_its_own_activity_files(tmp_path, monkeypatch):
    """The driver's default activity files (data_dir()/logs) must not be handed to rotation."""
    seen = {}

    def fake_tick(d, now, **kw):
        seen.update(kw)
        return "wait reason=x ctx=1", False

    monkeypatch.setattr(rotation, "tick", fake_tick)
    monkeypatch.setenv("CIMCIME_DATA_DIR", str(tmp_path))
    continuity.run_once(tmp_path, NOW, usage=lambda: {"verdict": "normal"}, running=lambda: True,
                        restart=lambda: True, refresh=lambda: "", unanswered=lambda: None)
    assert seen["activity_files"] is None


def _real_message_readers(t):
    """Tick.go injects fake message readers; these tests need the real ones."""
    return dict(unanswered=None, owner_msg_age=None)


@pytest.mark.parametrize("damage", ["garbage", "missing"])
def test_tick_never_rotates_when_the_message_log_is_unreadable(world, damage):
    finish_background(world)
    db = world["db"]
    if damage == "garbage":
        db.write_bytes(b"this is not a sqlite database" * 100)
    else:
        db = world["tmp"] / "missing.db"  # not unlink: Windows refuses while the fixture's connection is open
    t = Tick(world, enabled=True)
    frag, restarted = t.go(**_real_message_readers(t), message_db=db)
    assert frag.startswith("never reason=message-log-unreadable") and not restarted and t.restarts == []


def test_tick_never_rotates_when_the_message_log_is_locked(world):
    import sqlite3

    finish_background(world)
    lock = sqlite3.connect(world["db"], isolation_level=None)
    lock.execute("BEGIN EXCLUSIVE")
    try:
        t = Tick(world, enabled=True)
        frag, restarted = t.go(**_real_message_readers(t))
    finally:
        lock.execute("ROLLBACK")
        lock.close()
    assert frag.startswith("never reason=message-log-unreadable") and not restarted


def test_tick_reads_the_real_message_log_when_it_is_fine(world):
    finish_background(world)
    t = Tick(world, enabled=True)
    frag, _ = t.go(**_real_message_readers(t))
    assert frag.startswith("never reason=owner-message-unanswered")  # world has an unanswered inbound


def test_brief_says_when_the_message_log_is_unreadable(world):
    world["db"].write_bytes(b"garbage" * 200)
    text, _ = handoff.render(gather(world), 3_000)
    unanswered = text.split("## Unanswered inbound messages")[1].split("## ")[0]
    assert "MESSAGE LOG UNREADABLE" in unanswered and "- none" not in unanswered
    outbound = text.split("## Where a promise can live: last")[1].split("## ")[0]
    assert "MESSAGE LOG UNREADABLE" in outbound and "- none" not in outbound
    tiny, _ = handoff.render(gather(world), 100)
    assert "MESSAGE LOG UNREADABLE" in tiny  # survives the cut


def test_watchdog_oldest_unanswered_keeps_its_contract(tmp_path):
    from cimcime import watchdog

    bad = tmp_path / "bad.db"
    bad.write_bytes(b"garbage" * 200)
    assert watchdog.oldest_unanswered(bad) is None
    assert watchdog.oldest_unanswered(tmp_path / "missing.db") is None
    with pytest.raises(watchdog.MessageLogUnreadable):
        watchdog.oldest_unanswered_checked(bad)
    with pytest.raises(watchdog.MessageLogUnreadable):
        watchdog.oldest_unanswered_checked(tmp_path / "missing.db")


def test_main_transcript_is_the_most_recently_written_marked_one(tmp_path):
    old = write_transcript(tmp_path / "old.jsonl", [])
    new = write_transcript(tmp_path / "new.jsonl", [])
    os.utime(old, (NOW - 86400, NOW - 86400))
    os.utime(new, (NOW - 60, NOW - 60))
    assert rotation.main_transcript(tmp_path) == new
    os.utime(old, (NOW, NOW))
    assert rotation.main_transcript(tmp_path) == old


def test_main_transcript_finds_a_marker_after_the_first_64_kb(tmp_path):
    late = tmp_path / "late.jsonl"
    late.write_text(json.dumps({"type": "summary", "summary": "x" * 200_000}) + "\n"
                    + json.dumps({"type": "agent-setting", "agentSetting": "cimcime"}) + "\n", encoding="utf-8")
    older = write_transcript(tmp_path / "older.jsonl", [])
    os.utime(older, (NOW - 3600, NOW - 3600))
    os.utime(late, (NOW, NOW))
    assert rotation.main_transcript(tmp_path) == late
    # a marker split across read chunks, with JSON spacing
    for pad in range(rotation._CHUNK_BYTES - 40, rotation._CHUNK_BYTES + 5, 7):
        p = tmp_path / f"split{pad}.jsonl"
        p.write_bytes(b"y" * pad + b'{"agentSetting": "cimcime"}\n')
        assert rotation._has_marker(p), pad


def test_tick_without_a_marked_transcript_never_rotates(world):
    t = Tick(world, enabled=True)
    frag, restarted = t.go(transcript=lambda: None)
    assert frag == "never reason=no-cimcime-transcript ctx=unknown" and not restarted


def test_deduplicated_brief_records_the_new_time_and_session(world):
    first = handoff.write(world["mem"], gather(world), 3_000)
    later = handoff.gather(world["state"], world["db"], world["tr"], NOW + 3600, session_id="sess-2", context_tokens=170_000)
    again = handoff.write(world["mem"], later, 3_000)
    assert again["duplicate"] and again["summary_id"] == first["summary_id"]  # same row, restamped
    mem = Memory(world["mem"])
    try:
        row = mem.handoff()
    finally:
        mem.close()
    assert row["session_id"] == "sess-2" and row["created_at"].startswith(iso(NOW + 3600)[:19])
    assert "by session sess-2" in row["body"] and "by session sess-1" not in row["body"]
    assert "0.0 h ago, session sess-2" in handoff.latest_text(world["mem"], NOW + 3600)


def test_latest_says_how_many_restarts_happened_after_the_brief(world):
    handoff.write(world["mem"], gather(world), 3_000)
    state = world["state"]
    # the rotation that wrote this brief is logged in the same second: not a restart "after" it
    rotation.append_log(state, f"{rotation._stamp(NOW)} rotated session=sess-1 ctx=162010 brief=summaries#1")
    text = handoff.latest_text(world["mem"], NOW + 600, state_dir=state)
    assert text.startswith("[summaries#1,") and "0 restarts recorded since" in text
    (state / "continuity.state.json").write_text(json.dumps({"nudges": [NOW - 60, NOW + 60, NOW + 300]}))
    rotation.append_log(state, f"{rotation._stamp(NOW + 400)} rotated session=sess-2 ctx=170000 brief=summaries#1")
    text = handoff.latest_text(world["mem"], NOW + 600, state_dir=state)
    first, second = text.splitlines()[:2]
    assert first.startswith("NOTE: 3 session restarts happened after this brief")
    assert "queue and message sections are history" in first and "live commands" in first
    assert second.startswith("[summaries#1,") and "3 restarts recorded since" in second


def test_latest_restart_count_unknown_when_state_is_unreadable(world):
    handoff.write(world["mem"], gather(world), 3_000)
    (world["state"] / "continuity.state.json").write_text("garbage")
    text = handoff.latest_text(world["mem"], NOW + 600, state_dir=world["state"])
    assert text.startswith("NOTE: restarts after this brief are unknown")


def test_cli_handoff_latest_counts_restarts(world, monkeypatch, capsys):
    from cimcime.cli import _local_command

    monkeypatch.setenv("CIMCIME_STATE_DIR", str(world["state"]))
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(world["db"]))
    monkeypatch.setenv("CIMCIME_MEMORY_DB", str(world["mem"]))
    handoff.write(world["mem"], gather(world), 3_000)
    (world["state"] / "continuity.state.json").write_text(json.dumps({"nudges": [NOW + 60]}))
    assert _local_command(["handoff", "--latest"]) == 0
    assert capsys.readouterr().out.startswith("NOTE: 1 session restart happened after this brief")


@pytest.mark.parametrize("after", [
    # the reviewer's shape: an API-error record written by Claude Code itself
    {"type": "assistant", "isApiErrorMessage": True, "timestamp": iso(NOW),
     "message": {"role": "assistant", "model": "<synthetic>", "content": [{"type": "text", "text": "Prompt is too long"}],
                 "usage": {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}}},
    # synthetic with a usage block that is not all zero (shape not verified: tolerate it)
    {"type": "assistant", "timestamp": iso(NOW),
     "message": {"role": "assistant", "model": "<synthetic>", "content": [], "usage": {"input_tokens": 3}}},
    # zero usage without the synthetic model name
    rec("assistant", [{"type": "text", "text": "x"}], ts=NOW, usage=usage(0, 0, 0, 0)),
])
def test_context_tokens_skip_synthetic_and_zero_usage_records(tmp_path, after):
    t = write_transcript(tmp_path / "s.jsonl", [rec("assistant", [], usage=usage(10, 0, 500_000)), after])
    assert rotation.context_tokens(t) == 500_010
    lines = rotation.status_lines(tmp_path / "state", NOW, S, transcript=t)
    assert len(lines) == 2 and lines[1].startswith("WARNING: context 500,010 tokens")


def test_a_failed_restart_does_not_block_rotation_for_good(world):
    finish_background(world)
    t = Tick(world, enabled=True)
    frag, restarted = t.go(restart=lambda: False)
    assert frag.startswith("restart-failed") and not restarted
    assert rotation.rotations(world["state"]) == []
    # after the cooldown the same session may rotate again (it would answer already-rotated before)
    frag, restarted = rotation.tick(world["state"], NOW + 31 * 60, settings=t.settings, transcript=lambda: t.transcript,
                                    activity_files=lambda: t.activity, unanswered=lambda: None, owner_msg_age=lambda: 60.0,
                                    usage=lambda: {"verdict": "normal"}, running=lambda: True, restart=lambda: True,
                                    message_db=world["db"], memory_path=world["mem"])
    assert frag.startswith("rotated") and restarted


def test_failed_restart_still_counts_for_the_cooldown(world):
    finish_background(world)
    t = Tick(world, enabled=True)
    t.go(restart=lambda: False)
    frag, _ = rotation.tick(world["state"], NOW + 60, settings=t.settings, transcript=lambda: t.transcript,
                            activity_files=lambda: t.activity, unanswered=lambda: None, owner_msg_age=lambda: 60.0,
                            usage=lambda: {"verdict": "normal"}, running=lambda: True, restart=t.restart,
                            message_db=world["db"], memory_path=world["mem"])
    assert frag.startswith("wait reason=cooldown:1m")


def test_brief_without_a_transcript_says_background_work_is_unknown(world):
    st = handoff.gather(world["state"], world["db"], None, NOW)
    text, _ = handoff.render(st, 3_000)
    section = text.split("## Background work")[1].split("## ")[0]
    assert "Background work: unknown" in section and "- none" not in section
    with_tr, _ = handoff.render(gather(world), 3_000)
    assert "Background work: unknown" not in with_tr


def test_verify_catches_a_stored_body_that_differs_from_the_rendered_text(world):
    import sqlite3

    w = handoff.write(world["mem"], gather(world), 3_000)
    assert handoff.verify(world["mem"], w["summary_id"], [2], expected=w["rendered"]) is None
    conn = sqlite3.connect(world["mem"])
    conn.execute("UPDATE summaries SET body = ? WHERE id = ?", (w["rendered"][:-200], w["summary_id"]))
    conn.commit()
    conn.close()
    assert "differs from the rendered brief" in handoff.verify(world["mem"], w["summary_id"], [2], expected=w["rendered"])


def test_tick_verifies_the_stored_body(world, monkeypatch):
    finish_background(world)
    t = Tick(world, enabled=True)
    real = handoff.write

    def truncating_write(path, st, n):
        out = real(path, st, n)
        return {**out, "rendered": out["rendered"] + "\nextra line the store lost"}

    monkeypatch.setattr(handoff, "write", truncating_write)
    frag, restarted = t.go()
    assert frag.startswith("aborted") and "differs" in frag and not restarted


def _installed(tmp_path, prompt):
    p = tmp_path / "com.cimcime.telegram-channel.plist"
    p.write_text("<plist><!-- --chrome: comment launchd tolerates --><array><string>/bin/sh</string><string>-c</string>"
                 f"<string>tail -f /dev/null | script claude --append-system-prompt 'x &lt;channel&gt;' '{prompt}'</string>"
                 "</array></plist>", encoding="utf-8")
    return p


def test_doctor_compares_the_installed_plist_prompt_with_startup_prompt(tmp_path):
    ok = doctor.installed_prompt_check(_installed(tmp_path, service.STARTUP_PROMPT))
    assert ok.ok and not ok.required
    old = doctor.installed_prompt_check(_installed(tmp_path, "Session start. Run your startup protocol now: old"))
    assert not old.ok and not old.required and "reinstall the service" in old.detail
    assert doctor.installed_prompt_check(tmp_path / "missing.plist") is None
    template = Path(__file__).parent.parent / "scripts" / "com.cimcime.telegram-channel.plist"
    assert doctor.installed_prompt_check(template).ok


def test_doctor_run_checks_includes_the_installed_prompt_line(monkeypatch, tmp_path):
    monkeypatch.setattr(doctor, "INSTALLED_CHANNEL_PLIST", _installed(tmp_path, "stale prompt"))
    names = [c.name for c in doctor.run_checks()]
    assert "installed startup prompt" in names


def test_rotation_restarts_do_not_count_toward_the_daily_nudge_cap(tmp_path):
    d = tmp_path / "state"
    WorkQueue(d).add("due", now=NOW - 100)
    old = tmp_path / "act.out"
    old.write_text("x")
    os.utime(old, (NOW - 86400, NOW - 86400))
    d.mkdir(parents=True, exist_ok=True)
    driver_nudges = [NOW - 3600 - 60 * i for i in range(continuity.DAILY_MAX - 1)]
    (d / "continuity.state.json").write_text(json.dumps({"nudges": driver_nudges}))
    kw = dict(unanswered=lambda: None, activity_files=lambda: [old], usage=lambda: {"verdict": "normal"},
              running=lambda: True, restart=lambda: True, refresh=lambda: "")
    # a pass that only rotates (driver skipped: no activity data), then one 40 min later that nudges
    line = continuity.run_once(d, NOW, rotation_check=lambda dry: ("rotated reason=x ctx=1", True),
                               **{**kw, "activity_files": lambda: []})
    state = json.loads((d / "continuity.state.json").read_text())
    assert state["nudges"] == driver_nudges and state["rotation_restarts"] == [NOW]
    assert "decision=nudge" in continuity.run_once(d, NOW + 40 * 60, rotation_check=lambda dry: ("wait", False), **kw)


def test_a_pass_that_rotated_is_logged_as_a_rotation_not_a_skip(tmp_path):
    """PR #186's stall alarm fires only on decision=skip: a pass whose rotation restarted the session
    must not be one."""
    d = tmp_path / "state"
    WorkQueue(d).add("due", now=NOW - 7200)
    line = continuity.run_once(d, NOW, rotation_check=lambda dry: ("rotated reason=x ctx=1", True),
                               unanswered=lambda: None, activity_files=lambda: [], usage=lambda: {"verdict": "normal"},
                               running=lambda: True, restart=lambda: True, refresh=lambda: "")
    assert "decision=rotate reason=session-rotated(driver:no-activity-data)" in line
    line = continuity.run_once(d, NOW + 3600, rotation_check=lambda dry: ("wait", False),
                               unanswered=lambda: None, activity_files=lambda: [], usage=lambda: {"verdict": "normal"},
                               running=lambda: True, restart=lambda: True, refresh=lambda: "")
    assert "decision=skip reason=no-activity-data" in line


def test_brief_lists_items_awaiting_the_owner(world):
    WorkQueue(world["state"]).await_owner(1, note="owner yes needed", now=NOW - 60)
    text, _ = handoff.render(gather(world), 3_000)
    section = text.split("## Queue items awaiting the owner")[1].split("## ")[0]
    assert "queue#1" in section and "owner yes needed" in section
    assert "queue#1" not in text.split("## Due queue items")[1].split("## ")[0]


# --- backfilled rows: insertion order is not send order ----------------------------------------

def test_owner_quiet_age_ignores_a_backfilled_old_inbound(tmp_path):
    db = tmp_path / "messages.db"
    log = MessageLog(db)
    log.log("1", Direction.INBOUND, "just now", message_id="2", sent_at=iso(NOW - 120))
    log.log("1", Direction.INBOUND, "backfilled", message_id="1", sent_at=iso(NOW - 86_400))

    assert rotation._owner_last_inbound_age(db, NOW) == pytest.approx(2, abs=0.1)


def test_brief_lists_last_outbound_by_send_time(tmp_path):
    db = tmp_path / "messages.db"
    log = MessageLog(db)
    log.log("1", Direction.OUTBOUND, "latest reply", message_id="2", sent_at=iso(NOW - 120))
    log.log("1", Direction.OUTBOUND, "backfilled reply", message_id="1", sent_at=iso(NOW - 86_400))

    assert [m["text"] for m in handoff.read_messages(db, 1)[1]] == ["latest reply"]
