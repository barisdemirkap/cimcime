"""scripts/spikes/s1.py: the S1 harness renders the service's argv and reads a transcript into PASS/FAIL."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("spike_s1", REPO / "scripts" / "spikes" / "s1.py")
s1 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s1)


def call(ts, mid, ctx_read, write=0, out=100, model="claude-opus-5-5"):
    return {"type": "assistant", "timestamp": ts, "isSidechain": False,
            "message": {"id": mid, "model": model, "content": [],
                        "usage": {"input_tokens": 1, "cache_read_input_tokens": ctx_read,
                                  "cache_creation_input_tokens": write, "output_tokens": out}}}


def boundary(ts, pre):
    return {"type": "system", "subtype": "compact_boundary", "timestamp": ts,
            "compactMetadata": {"trigger": "auto", "preTokens": pre, "postTokens": 30_000, "durationMs": 9000}}


def text(ts, t):
    return {"type": "assistant", "timestamp": ts, "isSidechain": False,
            "message": {"id": "t" + ts, "content": [{"type": "text", "text": t}]}}


def agent(ts):
    return {"type": "assistant", "timestamp": ts, "isSidechain": False,
            "message": {"id": "a" + ts, "content": [{"type": "tool_use", "name": "Agent",
                                                       "input": {"run_in_background": True}}]}}


def hooks(n, ok=True, gap_min=2):
    out = []
    for i in range(n):
        for ev in ("PreCompact", "PostCompact", "SessionStart"):
            out.append({"at": f"2026-12-07T10:{gap_min * i + 1:02d}:00+00:00", "event": ev, "ok": ok})
    return out


def transcript(pre=(150_000, 152_000, 149_000), nxt=40_000):
    recs = [agent("2026-12-07T10:00:10Z")]
    for i, p in enumerate(pre):
        m = 2 * i + 1
        recs += [call(f"2026-12-07T10:{m:02d}:00Z", f"b{i}", p - 5_000),
                 boundary(f"2026-12-07T10:{m:02d}:30Z", p),
                 call(f"2026-12-07T10:{m:02d}:40Z", f"n{i}", 10_000, write=nxt - 10_000)]
    recs.append(text("2026-12-07T10:03:50Z", "AGENT-RESULT: BLUE-HERON-42 opens drawer 7 of the blue cabinet"))
    recs.append({"type": "cost-state", "modelUsage": {"claude-opus-5-5": {
        "cacheReadInputTokens": 1_000_000, "cacheCreationInputTokens": 100_000, "inputTokens": 30_000,
        "outputTokens": 5_000}}})
    return recs


def test_pass_when_every_rule_holds():
    out = s1.analyze(transcript(), hooks(3), 150_000)
    assert out["rules"] == dict.fromkeys(out["rules"], True)
    assert out["verdict"] == "PASS"
    assert out["agent"]["compactions_crossed"] == 2
    assert [c["next_call"]["ctx"] for c in out["compactions"]] == [40_001] * 3


def test_cost_is_cost_state_minus_transcript_calls():
    out = s1.analyze(transcript(), hooks(3), 150_000)
    cost = out["compaction_cost"]
    seen_read = sum(p - 5_000 for p in (150_000, 152_000, 149_000)) + 3 * 10_000
    assert cost["summary_calls_total"]["read"] == 1_000_000 - seen_read
    assert cost["per_compaction"]["output"] == round((5_000 - 600) / 3)


@pytest.mark.parametrize("kwargs,rule", [
    ({"pre": (150_000, 175_000, 150_000)}, "fires_within_20k"),
    ({"nxt": 65_000}, "next_call_at_most_60k"),
])
def test_fail_rules(kwargs, rule):
    out = s1.analyze(transcript(**kwargs), hooks(3), 150_000)
    assert out["rules"][rule] is False and out["verdict"] == "FAIL"


def test_loop_and_hook_failures():
    looping = [r for r in transcript() if r.get("message", {}).get("id") not in ("b1", "b2")]
    assert s1.analyze(looping, hooks(3), 150_000)["rules"]["no_compaction_loop"] is False
    assert s1.analyze(transcript(), hooks(3, ok=False), 150_000)["rules"]["hooks_all_ok"] is False
    assert s1.analyze(transcript(), hooks(2), 150_000)["rules"]["hooks_all_ok"] is False


def test_fewer_than_three_compactions_fails():
    assert s1.analyze(transcript(pre=(150_000, 150_000)), hooks(2), 150_000)["verdict"] == "FAIL"


@pytest.mark.skipif(sys.platform == "win32", reason="pty harness is POSIX only")
def test_argv_is_the_service_render_without_the_channel(tmp_path):
    argv = s1.spike_argv(tmp_path, "/x/cimcime", 190_000)
    assert argv[argv.index("--agent") + 1] == "spike"
    assert "--channels" not in argv
    assert argv[argv.index("--autocompact") + 1] == "190000"
    settings = argv[argv.index("--settings") + 1]
    for sub in ("memory-snapshot --hook", "memory-compact --hook", "handoff --latest --hook"):
        assert f"/x/cimcime {sub}" in settings
    assert '"telegram@claude-plugins-official":false' in settings
    assert argv[-1] == s1.READY_PROMPT


def test_prepare_and_messages(tmp_path):
    s1.prepare(tmp_path, n_small=3, n_big=5, n_pages=4)
    work = tmp_path / "work"
    assert len(list((work / "big").glob("*.txt"))) == 5
    assert (work / "slow" / "p04.txt").read_text().strip().endswith(s1.CODE_WORD)
    assert "b019 to b021" in s1.large_round(19, 3)
    msg = s1.fill_message(3, 4, s1.large_round(1, 2))
    assert "s003" in msg and "p04" in msg and "drawer" in msg and "b001 to b002" in msg


def test_large_round_stops_short_of_the_threshold():
    assert s1.large_count(45_000, 138_000) == 15
    assert s1.large_count(140_000, 138_000) == 1


def test_clean_env_drops_inherited_session_vars(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", "1")
    monkeypatch.setenv("CIMCIME_STATE_DIR", "/live")
    env = s1.clean_env(tmp_path, tmp_path / "t")
    assert "CLAUDE_CODE_CHILD_SESSION" not in env
    assert env["CIMCIME_STATE_DIR"] == str(tmp_path / "state")
    assert env["CIMCIME_HOOK_LOG_DIR"] == str(tmp_path / "state")
