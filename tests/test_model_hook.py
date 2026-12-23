import ast
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from cimcime import model_hook
from cimcime.model_selector import select_model


@pytest.fixture
def verdict(monkeypatch):
    state = {"v": "normal", "resets": None}

    def fake_pick(kind, complexity="med", risk="low", verdict=None, built_by=None, quiet=False, agent=None, written=False):
        r = select_model(kind, complexity, risk, state["v"], agent=agent, written=written)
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


def _assert_reported(stdout, reason):
    """A failure lets the call go ahead unchanged, and tells the user, the calling agent and `cimcime doctor`."""
    from cimcime.doctor import model_hook_recent_failure

    out = json.loads(stdout)
    assert reason in out["systemMessage"] and "went ahead unchanged" in out["systemMessage"]
    assert _spec(out) == {"hookEventName": "PreToolUse", "additionalContext": out["systemMessage"]}
    assert reason in model_hook_recent_failure()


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
    assert "model_hook: allowing unchanged" in captured.err
    _assert_reported(captured.out, "JSONDecodeError")


def test_main_internal_error_fails_open(monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(model_hook, "pick_model", boom)
    payload = {"tool_name": "Agent", "tool_input": {"description": "[edit] x"}}
    assert model_hook.main(io.StringIO(json.dumps(payload))) == 0
    captured = capsys.readouterr()
    assert "RuntimeError" in captured.err
    _assert_reported(captured.out, "RuntimeError")


def test_main_prints_json(verdict, capsys):
    payload = {"tool_name": "Agent", "tool_input": {"description": "[lookup low] x"}}
    assert model_hook.main(io.StringIO(json.dumps(payload))) == 0
    assert json.loads(capsys.readouterr().out)["hookSpecificOutput"]["updatedInput"]["model"] == "haiku"


def test_absurd_budget_falls_back_to_the_default(verdict, monkeypatch):
    monkeypatch.setenv("CIMCIME_FABLE_JOB_BUDGET", "1" + "0" * 400)
    updated = _spec(_decide(description="[decision] x", prompt="p"))["updatedInput"]
    assert updated["model"] == "fable" and "Budget: 2.5M raw tokens, about 25 tool calls" in updated["prompt"]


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


@pytest.mark.parametrize("usage", ["normal", "watch", "unknown", "defer"])
@pytest.mark.parametrize("agent, model", GATED)
def test_gated_carmack_call_is_left_unchanged(verdict, carmack, agent, model, usage):
    verdict["v"] = usage
    assert model_hook.decide(_carmack_payload(agent, model)) is None
    assert model_hook.decide(_carmack_payload(agent, None, description="study")) is None  # the frontmatter's model


@pytest.mark.parametrize("agent, model", GATED)
def test_usage_stop_refuses_a_gated_carmack_call(verdict, carmack, agent, model):
    verdict["v"] = "stop_dev"
    for payload in (_carmack_payload(agent, model), _carmack_payload(agent, None, description="study"),
                    _carmack_payload(agent, model, description="[four words are wrong] study")):
        spec = _spec(model_hook.decide(payload))
        assert spec["permissionDecision"] == "deny" and "stop_dev" in spec["permissionDecisionReason"]
        assert "updatedInput" not in spec


def test_the_picker_judges_a_gated_carmack_call_by_its_own_complexity(verdict, carmack):
    def denied(complexity):
        return model_hook.decide(_carmack_payload("topic-agent", "opus", description=f"[study {complexity}] s"))

    verdict["v"] = "stop_dev"
    assert denied("low") is None  # and the model stays opus: no haiku cap
    verdict["v"] = "defer"
    assert denied("med") is None and _spec(denied("high"))["permissionDecision"] == "deny"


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


# The hook runs whatever Python the PATH offers (14 to 22 December 2026: macOS 3.9 in every headless run).

HOOK = Path(model_hook.__file__).resolve()
PINNED = {"tool_name": "Agent", "tool_input": {"description": "[pinned:opus] \u00e7al\u0131\u015f", "model": "opus"}}


def _run(argv, tmp_path, payload=PINNED, **env):
    """Start the hook as a headless run does: minimal PATH, nothing else inherited."""
    return subprocess.run(
        argv, input=json.dumps(payload, ensure_ascii=False).encode(), capture_output=True, timeout=60,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "CIMCIME_STATE_DIR": str(tmp_path),
             "CIMCIME_HOOK_LOG_DIR": os.environ["CIMCIME_HOOK_LOG_DIR"],
             "CIMCIME_PICK_LOG": str(tmp_path / "picks.jsonl"),
             "CIMCIME_DELEGATION_LOG": str(tmp_path / "delegations.db"), "CIMCIME_WORKER_DAILY_CAP": "0", **env})


def _pretend_old(tmp_path, hook=HOOK):
    """A command that runs the hook on a Python that says it is 3.9 and has no tomllib."""
    script = tmp_path / "old_python.py"
    script.write_text("import runpy, sys\nsys.version_info = (3, 9, 6, 'final', 0)\nsys.modules['tomllib'] = None\n"
                      f"runpy.run_path({str(hook)!r}, run_name='__main__')\n")
    return [sys.executable, "-I", str(script)]


def _tool_python(tmp_path):
    """A `uv tool install` of cimcime, so that a new Python exists also where the checkout has no .venv."""
    python = tmp_path / "tools" / "cimcime" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    return str(tmp_path / "tools")


def test_hook_file_parses_on_python_39():
    ast.parse(HOOK.read_text(encoding="utf-8"), feature_version=(3, 9))


def test_old_python_runs_the_hook_on_a_newer_one(tmp_path):
    res = _run(_pretend_old(tmp_path), tmp_path, UV_TOOL_DIR=_tool_python(tmp_path))
    assert res.returncode == 0 and res.stderr == b""
    # no usage data in this HOME: the verdict is `unknown`, so the pin steps down
    assert _spec(json.loads(res.stdout))["updatedInput"] == {**PINNED["tool_input"], "model": "sonnet"}


def test_system_python_with_a_minimal_path(tmp_path):
    system = Path("/usr/bin/python3")
    if not system.exists():
        pytest.skip("no /usr/bin/python3 here")
    res = _run(["sh", "-c", f'python3 -I "{HOOK}"'], tmp_path, UV_TOOL_DIR=_tool_python(tmp_path))
    assert res.returncode == 0 and res.stderr == b""
    assert _spec(json.loads(res.stdout))["updatedInput"]["model"] == "sonnet"


def test_old_python_passes_the_carmack_project_on(tmp_path, carmack):
    res = _run(_pretend_old(tmp_path), tmp_path, _carmack_payload("topic-agent", "opus"),
               UV_TOOL_DIR=_tool_python(tmp_path), CLAUDE_PROJECT_DIR=str(carmack))
    assert (res.returncode, res.stdout, res.stderr) == (0, b"", b"")


def _relaunch(monkeypatch, candidates):
    monkeypatch.setattr(model_hook, "python_candidates", lambda: iter(candidates))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"{}")))
    return model_hook.relaunch()


def _script(path, body):
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return path


def test_no_new_python_is_reported(tmp_path, monkeypatch, capfd):
    old = _script(tmp_path / "old", "exit 1")
    assert _relaunch(monkeypatch, [tmp_path / "missing", tmp_path, old]) == 0
    _assert_reported(capfd.readouterr().out, "no Python 3.11 or newer found")


def test_new_python_that_dies_is_reported(tmp_path, monkeypatch, capfd):
    dies = _script(tmp_path / "dies", '[ "$2" = -c ] && exit 0\necho half an answer\nexit 3')
    assert _relaunch(monkeypatch, [dies]) == 0
    _assert_reported(capfd.readouterr().out, "ended with exit code 3")


def test_broken_checkout_is_reported(tmp_path):
    package = tmp_path / "src" / "cimcime"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "cli.py").write_text("def broken(:")
    (package / "model_hook.py").write_text(HOOK.read_text(encoding="utf-8"), encoding="utf-8")
    res = _run([sys.executable, "-I", str(package / "model_hook.py")], tmp_path)
    assert res.returncode == 0
    _assert_reported(res.stdout, "cannot import Cimcime: SyntaxError")


def test_candidates_do_not_depend_on_path(tmp_path, monkeypatch):
    expected = [".venv/bin/python", "tools/cimcime/bin/python", "onpath/python3", ".local/bin/python3",
                "/opt/homebrew/bin/python3", "cpython-3.12-x/bin/python3"]
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "onpath"))
    for name in ("UV_TOOL_DIR", "UV_PYTHON_INSTALL_DIR", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    managed = tmp_path / ".local/share/uv/python/cpython-3.12-x/bin/python3"
    managed.parent.mkdir(parents=True)
    managed.write_text("")
    found = [str(p) for p in model_hook.python_candidates()]
    at = [next(i for i, p in enumerate(found) if p.endswith(e)) for e in expected]
    assert at == sorted(at)


def test_the_current_folder_on_path_is_no_place_for_a_python(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "bin", "../x", "/usr/bin", ""]))
    found = list(model_hook.python_candidates())
    assert Path("/usr/bin/python3") in found and all(p.is_absolute() for p in found)


def test_cli_command_is_the_hook(verdict, monkeypatch, capsys):
    from cimcime import cli

    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(PINNED).encode())))
    assert cli._local_command(["model-hook"]) == 0
    assert _spec(json.loads(capsys.readouterr().out))["updatedInput"]["model"] == "opus"


@pytest.mark.parametrize("tag", ["[pinned:opus med low]", "[pinned:opus high]", "[pinned:opus written]"])
def test_a_pin_with_more_words_is_gated_like_a_bare_pin(verdict, carmack, tag):
    verdict["v"] = "watch"
    for model in ("opus", None):
        assert model_hook.decide(_carmack_payload("topic-agent", model, description=f"{tag} study")) is None


def test_a_pin_in_a_bad_tag_is_refused(verdict, carmack):
    spec = _spec(model_hook.decide(_carmack_payload("topic-agent", "opus", description="[pinned:opus huge] s")))
    assert spec["permissionDecision"] == "deny" and "unknown complexity" in spec["permissionDecisionReason"]


@pytest.mark.parametrize("model, alias", [("claude-opus-5-5", "opus"), ("claude-sonnet-4-5", "sonnet"),
                                          (model_hook.MODEL_IDS["opus"], "opus")])
@pytest.mark.parametrize("description", ["study", "[pinned:{model}] study", "[pinned:{alias} med low] study"])
def test_a_full_id_is_gated_like_its_alias(verdict, carmack, model, alias, description):
    payload = _carmack_payload("topic-agent", model, description=description.format(model=model, alias=alias))
    verdict["v"] = "stop_dev"
    assert _spec(model_hook.decide(payload))["permissionDecision"] == "deny"
    verdict["v"] = "watch"
    out = model_hook.decide(payload)
    if model == model_hook.MODEL_IDS[alias]:
        assert out is None
    else:  # the old id still becomes the alias, the tier stays
        assert _spec(out)["updatedInput"] == {**payload["tool_input"], "model": alias}


@pytest.mark.parametrize("name", ["UV_TOOL_DIR", "UV_PYTHON_INSTALL_DIR", "XDG_DATA_HOME"])
def test_a_relative_folder_variable_is_ignored(tmp_path, monkeypatch, name):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    managed = tmp_path / "rel" / ("uv/python" if name == "XDG_DATA_HOME" else "") / "cpython-3.12-x/bin/python3"
    managed.parent.mkdir(parents=True)
    managed.write_text("")
    for other in ("UV_TOOL_DIR", "UV_PYTHON_INSTALL_DIR", "XDG_DATA_HOME"):
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, "rel")
    found = list(model_hook.python_candidates())
    assert all(p.is_absolute() for p in found)
    assert tmp_path / "home/.local/share/uv/tools/cimcime/bin/python" in found
