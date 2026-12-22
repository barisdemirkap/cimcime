import io
import json

import pytest

from cimcime import model_hook
from cimcime.model_selector import select_model


@pytest.fixture
def verdict(monkeypatch):
    state = {"v": "normal", "resets": None}

    def fake_pick(kind, complexity="med", risk="low", verdict=None, built_by=None, quiet=False, agent=None):
        r = select_model(kind, complexity, risk, state["v"], agent=agent)
        out = {"model": r.model, "reason": r.reason, "refused": r.refused, "verdict": state["v"]}
        if r.refused and state["resets"]:
            out["resets_at"] = state["resets"]
        return out, r.refused

    monkeypatch.setattr(model_hook, "pick_model", fake_pick)
    return state


def _decide(**tool_input):
    return model_hook.decide({"tool_name": "Agent", "tool_input": tool_input})


def _spec(result):
    return result["hookSpecificOutput"]


def test_parse_tag():
    assert model_hook.parse_tag("[edit high low] Title") == ("edit", "high", "low")
    assert model_hook.parse_tag("[review] Title") == ("review", "med", "low")
    assert model_hook.parse_tag("[tests very_high high] x") == ("tests", "very_high", "high")
    assert model_hook.parse_tag("[pinned:sonnet] x") == ("pinned:sonnet", "med", "low")
    assert model_hook.parse_tag("no tag") is None
    assert model_hook.parse_tag(None) is None
    with pytest.raises(ValueError):
        model_hook.parse_tag("[edit bogus] x")


def test_tag_sets_model(verdict):
    spec = _spec(_decide(description="[edit med low] Fix", prompt="p"))
    assert spec["permissionDecision"] == "allow"
    assert spec["updatedInput"] == {"description": "[edit med low] Fix", "prompt": "p", "model": "sonnet"}


def test_refused_denies_with_reason_and_resets_at(verdict):
    verdict["v"], verdict["resets"] = "stop_dev", "2026-12-09T03:00"
    spec = _spec(_decide(description="[edit med low] Fix"))
    assert spec["permissionDecision"] == "deny"
    assert "refused" in spec["permissionDecisionReason"] and "no new dev agents" in spec["permissionDecisionReason"]
    assert "resets_at: 2026-12-09T03:00" in spec["permissionDecisionReason"]


def test_pinned_steps_down_at_watch(verdict):
    assert _spec(_decide(description="[pinned:opus] x"))["updatedInput"]["model"] == "opus"
    verdict["v"] = "watch"
    assert _spec(_decide(description="[pinned:opus] x"))["updatedInput"]["model"] == "sonnet"
    assert _spec(_decide(description="[pinned] x", model="sonnet"))["updatedInput"]["model"] == "haiku"


def test_bare_pinned_without_model_denies(verdict):
    assert _spec(_decide(description="[pinned] x"))["permissionDecision"] == "deny"


def test_untagged_without_model_denies(verdict):
    spec = _spec(_decide(description="Fix the parser"))
    assert spec["permissionDecision"] == "deny"
    assert "add a tag" in spec["permissionDecisionReason"]


def test_untagged_with_explicit_model_passes_through(verdict):
    assert _decide(description="Fix the parser", model="opus") is None


def test_explicit_fable_becomes_opus_when_fable_off(verdict, monkeypatch):
    monkeypatch.setenv("CIMCIME_FABLE", "off")
    spec = _spec(_decide(description="Fix the parser", model="fable", prompt="p"))
    assert spec["permissionDecision"] == "allow"
    assert spec["updatedInput"] == {"description": "Fix the parser", "model": "opus", "prompt": "p"}


def test_explicit_fable_passes_when_fable_on(verdict, monkeypatch):
    monkeypatch.setenv("CIMCIME_FABLE", "on")
    assert _decide(description="Fix the parser", model="fable", prompt="p") is None


def test_explicit_sonnet_passes_when_fable_off(verdict, monkeypatch):
    monkeypatch.setenv("CIMCIME_FABLE", "off")
    assert _decide(description="Fix the parser", model="sonnet", prompt="p") is None


def test_bad_tag_denies(verdict):
    assert _spec(_decide(description="[nonsense] x"))["permissionDecision"] == "deny"


def test_other_tools_and_malformed_input_are_ignored(verdict):
    assert model_hook.decide({"tool_name": "Bash", "tool_input": {"command": "ls"}}) is None
    assert model_hook.decide({"tool_name": "Agent", "tool_input": "oops"}) is None
    assert model_hook.decide({"tool_name": "Agent"}) is None


def test_main_malformed_json_fails_open(capsys):
    assert model_hook.main(io.StringIO("not json")) == 0
    captured = capsys.readouterr()
    assert captured.out == "" and "model_hook: allowing unchanged" in captured.err


def test_main_internal_error_fails_open(monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(model_hook, "pick_model", boom)
    payload = {"tool_name": "Agent", "tool_input": {"description": "[edit] x"}}
    assert model_hook.main(io.StringIO(json.dumps(payload))) == 0
    captured = capsys.readouterr()
    assert captured.out == "" and "RuntimeError" in captured.err


def test_main_prints_json(verdict, capsys):
    payload = {"tool_name": "Agent", "tool_input": {"description": "[lookup low] x"}}
    assert model_hook.main(io.StringIO(json.dumps(payload))) == 0
    assert json.loads(capsys.readouterr().out)["hookSpecificOutput"]["updatedInput"]["model"] == "haiku"


# Carmack's own gate decides the model of its topic-agent and spot-checker (gated_by_carmack).

@pytest.fixture
def carmack(tmp_path, monkeypatch):
    """A project that has Carmack's gate, as Claude Code presents it to a hook."""
    root = tmp_path / "carmack"
    for name in model_hook.CARMACK_GATE_FILES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("")
    (root / ".claude").mkdir()
    gate = {"type": "command", "command": 'sh "$CLAUDE_PROJECT_DIR/ops/topic-cap-hook.sh"', "timeout": 20}
    (root / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "sh ops/approval-hook.sh"}]},
        {"matcher": "*", "hooks": [gate]}]}}))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    return root


def _carmack_payload(agent, model, **tool_input):
    return {"session_id": "s", "cwd": "/x", "hook_event_name": "PreToolUse", "agent_id": "a1",
            "agent_type": "carmack-lang-cpp", "tool_name": "Agent",
            "tool_input": {"subagent_type": agent, "description": f"[pinned:{model}] study", "model": model,
                           "prompt": "topic_id: cpp-raii\nx", **tool_input}}


GATED = [("topic-agent", "sonnet"), ("topic-agent", "opus"), ("spot-checker", "sonnet"), ("spot-checker", "opus")]


@pytest.mark.parametrize("usage", ["normal", "watch", "unknown", "defer", "stop_dev"])
@pytest.mark.parametrize("agent, model", GATED)
def test_gated_carmack_call_is_left_unchanged(verdict, carmack, agent, model, usage):
    verdict["v"] = usage
    assert model_hook.decide(_carmack_payload(agent, model)) is None
    assert model_hook.decide(_carmack_payload(agent, None, description="study")) is None  # the frontmatter's model


@pytest.mark.parametrize("usage, expected", [("normal", "opus"), ("watch", "sonnet"), ("unknown", "sonnet")])
def test_same_agent_name_outside_carmack_goes_through_the_picker(verdict, tmp_path, monkeypatch, usage, expected):
    verdict["v"] = usage
    for project in (str(tmp_path), None):
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", project) if project else monkeypatch.delenv("CLAUDE_PROJECT_DIR")
        for agent in model_hook.CARMACK_AGENTS:
            spec = _spec(model_hook.decide(_carmack_payload(agent, "opus")))
            assert spec["updatedInput"]["model"] == expected


@pytest.mark.parametrize("tool_input", [
    {"subagent_type": "carmack-lang-cpp"},          # another agent of Carmack
    {"subagent_type": ["topic-agent"]},             # not a name
    {"description": "[pinned:sonnet] study"},       # contradicts its `model`: the gate denies it
])
def test_other_calls_in_carmack_go_through_the_picker(verdict, carmack, tool_input):
    verdict["v"] = "watch"
    spec = _spec(model_hook.decide(_carmack_payload("topic-agent", "opus", **tool_input)))
    assert spec["updatedInput"]["model"] == ("haiku" if "description" in tool_input else "sonnet")


def test_fable_topic_agent_in_carmack_goes_through_the_picker(verdict, carmack):
    verdict["v"] = "watch"
    assert _spec(model_hook.decide(_carmack_payload("topic-agent", "fable")))["updatedInput"]["model"] == "opus"


def test_stop_still_refuses_other_agents_in_carmack(verdict, carmack):
    verdict["v"] = "stop_dev"
    spec = _spec(model_hook.decide(_carmack_payload("carmack-lang-cpp", "sonnet")))
    assert spec["permissionDecision"] == "deny"


def _drop_registration(root):
    (root / ".claude" / "settings.json").write_text("{}")


def _gate_for_bash_only(root):
    path = root / ".claude" / "settings.json"
    path.write_text(path.read_text().replace('"*"', '"Bash"'))


def _broken_settings(root):
    (root / ".claude" / "settings.json").write_text("{not json")


@pytest.mark.parametrize("break_gate", [_drop_registration, _gate_for_bash_only, _broken_settings] + [
    lambda root, name=name: (root / name).unlink() for name in model_hook.CARMACK_GATE_FILES])
def test_carmack_without_a_working_gate_goes_through_the_picker(verdict, carmack, break_gate):
    break_gate(carmack)
    verdict["v"] = "watch"
    assert _spec(model_hook.decide(_carmack_payload("topic-agent", "opus")))["updatedInput"]["model"] == "sonnet"
