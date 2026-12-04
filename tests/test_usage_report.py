import json

from cimcime import usage_report as ur
from cimcime.cli import _local_command


def _rec(mid, ts, tools=(), usage=None):
    content = [{"type": "tool_use", "name": n, "input": i} for n, i in tools] or [{"type": "text", "text": "x"}]
    msg = {"id": mid, "model": "m", "content": content}
    if usage:
        msg["usage"] = usage
    return json.dumps({"type": "assistant", "timestamp": ts, "uuid": mid + ts, "message": msg})


def _u(ctx):
    return {"input_tokens": 1, "cache_creation_input_tokens": ctx - 11, "cache_read_input_tokens": 10, "output_tokens": 5}


LOG = {"command": "cd /x && uv run python -m cimcime.cli log-message --text 'a; b | c'"}


def test_bookkeeping_rule():
    assert ur.is_bookkeeping_bash(LOG["command"])
    assert ur.is_bookkeeping_bash("cimcime usage-check")
    assert not ur.is_bookkeeping_bash("uv run python -m cimcime.cli log-message x && git push")
    assert not ur.is_bookkeeping_bash("git status")
    assert not ur.is_bookkeeping_bash("cd /x")
    assert ur.is_bookkeeping_turn([("Bash", LOG), ("Agent", {"subagent_type": "turkish-translator"})])
    assert not ur.is_bookkeeping_turn([("Bash", LOG), ("mcp__plugin_telegram_telegram__reply", {})])
    assert not ur.is_bookkeeping_turn([("Agent", {"subagent_type": "general-purpose"})])
    assert not ur.is_bookkeeping_turn([])


def test_report_aggregates(tmp_path):
    lines = [
        _rec("a", "2026-12-01T01:00:00Z", [("Bash", LOG)], _u(100)),
        _rec("a", "2026-12-01T01:00:01Z", [("Agent", {"subagent_type": "turkish-translator", "model": "haiku"})], _u(100)),  # same call, 2nd block
        _rec("b", "2026-12-01T02:00:00Z", [("Agent", {"subagent_type": "general-purpose", "model": "opus"})], _u(300)),
        _rec("c", "2026-12-02T02:00:00Z", [], _u(200)),
    ]
    (tmp_path / "s.jsonl").write_text("\n".join(lines))
    (tmp_path / "s" / "subagents").mkdir(parents=True)
    (tmp_path / "s" / "subagents" / "agent-1.jsonl").write_text(_rec("z", "2026-12-01T03:00:00Z", [], _u(500)))
    rep = ur.build_report(ur.load_turns(ur.find_transcripts(tmp_path)))
    d1 = rep["2026-12-01"]
    assert (d1["api_calls"], d1["main_calls"], d1["subagent_calls"]) == (3, 2, 1)
    assert d1["tool_turns"] == 2 and d1["bookkeeping_turns"] == 1 and d1["bookkeeping_share"] == 0.5
    assert d1["dispatches"] == {"general-purpose/opus": 1, "turkish-translator/haiku": 1}
    assert d1["context_p50"] in (300, 500) and d1["context_p90"] == 500
    assert rep["2026-12-02"]["api_calls"] == 1
    assert "2026-12-01" not in ur.build_report(ur.load_turns(ur.find_transcripts(tmp_path)), since="2026-12-02")


def test_cli_usage_report(tmp_path, capsys):
    (tmp_path / "s.jsonl").write_text(_rec("a", "2026-12-01T01:00:00Z", [], _u(100)))
    assert _local_command(["usage-report", "--dir", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["2026-12-01"]["api_calls"] == 1
