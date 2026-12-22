import io
import json

import pytest

from cimcime import model_hook
from cimcime.model_selector import select_model


@pytest.fixture
def verdict(monkeypatch):
    state = {"v": "normal", "resets": None}

    def fake_pick(kind, complexity="med", risk="low", verdict=None, built_by=None, quiet=False, written=False):
        r = select_model(kind, complexity, risk, state["v"], written=written)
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


@pytest.mark.parametrize("model", ["fable", "claude-fable-5-2"])
def test_untagged_fable_is_told_to_declare_or_split(verdict, monkeypatch, model):
    monkeypatch.setenv("CIMCIME_FABLE", "on")
    spec = _spec(_decide(description="Fix the parser", model=model, prompt="p"))
    assert spec["permissionDecision"] == "deny"
    for hint in ("written]", "[self_review", "split it", "model: opus"):
        assert hint in spec["permissionDecisionReason"]


# --- `written`: Fable only for decision-only jobs (owner 2026-12-22) -------------------------------------

def test_written_is_the_optional_last_word():
    assert model_hook.parse_tag("[design high low written] x") == ("design", "high", "low")
    assert model_hook.parse_tag("[design written] x") == ("design", "med", "low")
    assert model_hook.is_written("[design written] x") and model_hook.is_written("[pinned:fable high low written] x")
    for text in ("[design high low] written", "[written] x", "written", None):
        assert not model_hook.is_written(text)
    for bad in ("[design written high] x", "[design high low written written] x", "[design high low writen] x"):
        with pytest.raises(ValueError):
            model_hook.parse_tag(bad)


def test_fable_kind_without_the_word_gets_opus_and_an_unchanged_prompt(verdict):
    for tag in ("[design high low]", "[complex_problem high low]", "[architecture]", "[pinned:fable]"):
        spec = _spec(_decide(description=f"{tag} x", prompt="p"))
        assert spec["permissionDecision"] == "allow"
        assert spec["updatedInput"] == {"description": f"{tag} x", "prompt": "p", "model": "opus"}


def test_declared_fable_job_is_held_to_it_in_the_prompt(verdict):
    for tag in ("[design high low written]", "[decision]", "[self_review high high]"):
        updated = _spec(_decide(description=f"{tag} x", prompt="p"))["updatedInput"]
        assert updated["model"] == "fable" and updated["prompt"].startswith("p\n\n[model hook]")
        assert "Do not build" in updated["prompt"] and "Budget: 2.5M raw tokens, about 25 tool calls" in updated["prompt"]


def test_broken_budget_setting_does_not_block_a_fable_dispatch(verdict, monkeypatch):
    from cimcime import job_log

    monkeypatch.setattr(job_log, "fable_budget", lambda: 1 / 0)
    updated = _spec(_decide(description="[decision] x", prompt="p"))["updatedInput"]
    assert updated["model"] == "fable" and "Do not build" in updated["prompt"] and "Budget" not in updated["prompt"]


def test_dispatch_never_opens_the_job_log(verdict, monkeypatch):
    from cimcime import job_log

    monkeypatch.setattr(job_log, "connect", lambda *a: pytest.fail("the hook must not touch the job log"))
    assert _spec(_decide(description="[decision] x", prompt="p"))["permissionDecision"] == "allow"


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


def test_absurd_budget_falls_back_to_the_default(verdict, monkeypatch):
    monkeypatch.setenv("CIMCIME_FABLE_JOB_BUDGET", "1" + "0" * 400)
    updated = _spec(_decide(description="[decision] x", prompt="p"))["updatedInput"]
    assert updated["model"] == "fable" and "Budget: 2.5M raw tokens, about 25 tool calls" in updated["prompt"]
