"""Owner 2026-12-22: `opus` means claude-opus-5-6 and `sonnet` means claude-sonnet-5-6 everywhere."""
import json
from pathlib import Path

import pytest

from cimcime import doctor, model_hook
from cimcime.models import ALIAS_ENV, MODEL_IDS, family, stale_id

ROOT = Path(__file__).parent.parent


def test_central_mapping():
    assert MODEL_IDS == {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-6"}
    assert ALIAS_ENV == {"ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-6",
                         "ANTHROPIC_DEFAULT_SONNET_MODEL": "claude-sonnet-5-6"}


@pytest.mark.parametrize("model,fam", [("claude-opus-5-6", "opus"), ("claude-sonnet-5-6", "sonnet"),
                                       ("claude-opus-5-5", "opus"), ("claude-3-5-sonnet-20241022", "sonnet"),
                                       ("claude-haiku-4-5", "haiku"), ("fable", "fable"), ("opus", "opus"),
                                       ("<synthetic>", None), ("unknown", None), (None, None), ("", None)])
def test_family(model, fam):
    assert family(model) == fam


@pytest.mark.parametrize("model,alias", [("claude-opus-5-5", "opus"), ("claude-sonnet-4-6", "sonnet"),
                                         ("CLAUDE-OPUS-4-1", "opus"), ("claude-opus-5-6", None),
                                         ("claude-sonnet-5-6", None), ("opus", None), ("sonnet", None),
                                         ("opus[1m]", None), ("claude-haiku-4-5", None), ("fable", None), (None, None)])
def test_stale_id(model, alias):
    assert stale_id(model) == alias


def test_owner_example_sets_alias_env():
    env = json.loads((ROOT / ".claude" / "settings.owner.example.json").read_text())["env"]
    assert {k: env[k] for k in ALIAS_ENV} == ALIAS_ENV


def test_hook_replaces_old_explicit_id():
    out = model_hook.decide({"tool_name": "Agent", "tool_input": {"description": "Fix", "model": "claude-opus-5-5"}})
    spec = out["hookSpecificOutput"]
    assert spec["permissionDecision"] == "allow" and spec["updatedInput"]["model"] == "opus"
    assert "claude-opus-5-6" in spec["permissionDecisionReason"]


def test_hook_leaves_current_id_and_alias():
    for model in ("claude-sonnet-5-6", "sonnet", "haiku"):
        assert model_hook.decide({"tool_name": "Agent", "tool_input": {"description": "Fix", "model": model}}) is None


def test_hook_pinned_old_id_uses_alias(monkeypatch):
    seen = {}

    def fake_pick(kind, complexity="med", risk="low", quiet=False, **kw):
        seen["kind"] = kind
        return {"model": "sonnet", "reason": "r"}, False

    monkeypatch.setattr(model_hook, "pick_model", fake_pick)
    model_hook.decide({"tool_name": "Agent", "tool_input": {"description": "[pinned] x", "model": "claude-sonnet-4-6"}})
    assert seen["kind"] == "pinned:sonnet"


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def test_doctor_alias_check(tmp_path, monkeypatch):
    for name in ALIAS_ENV:
        monkeypatch.delenv(name, raising=False)
    home, cwd = tmp_path / "home", tmp_path / "cwd"
    cwd.mkdir()
    missing = doctor.model_alias_check(home, cwd)
    assert not missing.ok and not missing.required and "unset" in missing.detail
    _write(home / ".claude" / "settings.json", {"env": dict(ALIAS_ENV)})
    assert doctor.model_alias_check(home, cwd).ok
    _write(cwd / ".claude" / "settings.local.json", {"env": {"ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5"}})
    stale = doctor.model_alias_check(home, cwd)
    assert not stale.ok and "claude-opus-5-5" in stale.detail
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", "claude-opus-5-6")
    assert doctor.model_alias_check(home, cwd).ok
