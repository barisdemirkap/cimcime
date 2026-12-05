import json
from datetime import datetime, timezone

from cimcime import monitor


def _ev(ts, content):
    return json.dumps({"type": "assistant", "timestamp": ts, "message": {"content": content}})


def test_parse_transcript_finds_running_tool(tmp_path):
    f = tmp_path / "s.jsonl"
    f.write_text("\n".join([
        _ev("2026-11-11T10:00:00Z", [{"type": "tool_use", "id": "a", "name": "Bash", "input": {"command": "ls"}}]),
        _ev("2026-11-11T10:00:01Z", [{"type": "tool_result", "tool_use_id": "a"}]),
        _ev("2026-11-11T10:00:02Z", [{"type": "tool_use", "id": "b", "name": "Agent",
                                      "input": {"subagent_type": "board", "description": "audit"}}]),
        json.dumps({"type": "api-request-blob", "message": {"content": [
            {"type": "tool_use", "id": "a", "name": "Bash", "input": {}}]}}),
        "not json",
    ]))
    info = monitor.parse_transcript(f)
    assert [d for _, d in info["running"]] == ["Agent board: audit"]
    assert len(info["trail"]) == 2 and info["last_event"] == "2026-11-11T10:00:02Z"


def test_age_formats():
    now = datetime(2026, 11, 11, 10, 10, tzinfo=timezone.utc)
    assert monitor._age("2026-11-11T10:09:30Z", now) == "30s ago"
    assert monitor._age("2026-11-11T10:00:00Z", now) == "10m ago"


def _dispatch_record(ts, use_id, model=None, name="Agent"):
    inp = {"subagent_type": "x", "description": "d", "prompt": "p"}
    if model:
        inp["model"] = model
    return json.dumps({"type": "assistant", "timestamp": ts,
                       "message": {"content": [{"type": "tool_use", "id": use_id, "name": name, "input": inp}]}})


def test_dispatch_counts_per_model_dedupes_and_flags_unset(tmp_path):
    from datetime import datetime, timezone

    from cimcime.monitor import dispatch_counts, dispatch_line

    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    main = tmp_path / "s1.jsonl"
    main.write_text("\n".join([
        _dispatch_record("2026-12-05T10:00:00Z", "a", "opus"),
        _dispatch_record("2026-12-05T10:01:00Z", "b", "haiku"),
        _dispatch_record("2026-12-05T10:02:00Z", "c"),                 # no model -> unset
        _dispatch_record("2026-12-04T09:00:00Z", "old", "fable"),      # outside 24h
        _dispatch_record("2026-12-05T10:03:00Z", "bash", name="Bash"),  # not a dispatch
        "not json",
    ]) + "\n")
    sub = tmp_path / "s1" / "subagents"
    sub.mkdir(parents=True)
    (sub / "agent-1.jsonl").write_text("\n".join([
        _dispatch_record("2026-12-05T11:00:00Z", "a", "opus"),  # same id copied: counted once
        _dispatch_record("2026-12-05T11:00:00Z", "t1", "sonnet", name="Task"),
    ]) + "\n")
    counts = dispatch_counts(tmp_path, now)
    assert counts == {"opus": 1, "haiku": 1, "unset": 1, "sonnet": 1}
    line = dispatch_line(counts)
    assert line.startswith("agent dispatches (24h): ")
    assert "[1 without model-select]" in line
    assert dispatch_line({}) == "agent dispatches (24h): none"
