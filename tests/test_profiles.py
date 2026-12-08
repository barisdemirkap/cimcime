"""Model profiles v1 (owner 2026-12-08): economy / balanced / max."""
import itertools
import json

import pytest

from cimcime import config, council, model_hook, usage_guard
from cimcime.cli import _local_command
from cimcime.decision_log import DecisionLog
from cimcime.model_selector import (
    COMPLEXITY,
    FABLE_KINDS,
    KIND_TIER,
    LADDER,
    PROFILES,
    RISK,
    VERDICTS,
    select_model,
)

TABLE_KINDS = list(KIND_TIER)
PINNED = [f"pinned:{m}" for m in LADDER]
ALL_KINDS = TABLE_KINDS + list(FABLE_KINDS) + PINNED
AGENTS = [None, "board", "board-cto", "board-investor", "turkish-translator"]
RANK = {m: i for i, m in enumerate(LADDER)}
_REAL_STATE_PATH = config.profile_state_path  # captured at import, before the conftest patch


def _sel(kind, c="med", r="low", v="normal", profile="balanced", **kw):
    return select_model(kind, c, r, v, profile=profile, **kw)


# --- picker: kind x profile x verdict ------------------------------------------------------------------

@pytest.mark.parametrize("fable", [True, False])
def test_balanced_is_today(fable):
    """balanced == calling select_model without a profile (today's behaviour), for every input."""
    for kind, c, r, v, b, cap, agent in itertools.product(ALL_KINDS, COMPLEXITY, RISK, VERDICTS,
                                                          [None, "opus", "sonnet"], [False, True], AGENTS):
        today = select_model(kind, c, r, v, built_by=b, worker_cap_reached=cap, fable_enabled=fable)
        assert select_model(kind, c, r, v, built_by=b, worker_cap_reached=cap, fable_enabled=fable,
                            profile="balanced", agent=agent) == today, (kind, c, r, v, b, cap, agent)


@pytest.mark.parametrize("profile", PROFILES)
def test_refusals_identical_across_profiles(profile):
    """The usage verdict and the worker cap apply after the profile: same refusal set and reason in every profile."""
    for kind, c, r, v, cap, agent in itertools.product(ALL_KINDS, COMPLEXITY, RISK, VERDICTS, [False, True], AGENTS):
        base = _sel(kind, c, r, v, worker_cap_reached=cap, agent=agent)
        got = _sel(kind, c, r, v, profile=profile, worker_cap_reached=cap, agent=agent)
        assert got.refused == base.refused, (profile, kind, c, r, v, cap)
        if base.refused:
            assert got.reason == base.reason and got.model is None


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("verdict", ["normal", "watch", "unknown"])
def test_floors_hold(profile, verdict):
    """security, review and the Fable kinds are never lower than in balanced (at least opus at normal)."""
    for kind, c, r in itertools.product(["security", "review", *FABLE_KINDS], COMPLEXITY, RISK):
        base = _sel(kind, c, r, verdict)
        got = _sel(kind, c, r, verdict, profile=profile)
        if base.refused:
            continue
        assert RANK[got.model] >= RANK[base.model], (profile, kind, c, r, verdict)
        if verdict == "normal":
            assert RANK[got.model] >= RANK["opus"], (profile, kind, c, r)


@pytest.mark.parametrize("profile", PROFILES)
def test_review_never_builders_model(profile):
    for c, r, v, b in itertools.product(COMPLEXITY, RISK, ["normal", "watch"], ["haiku", "sonnet", "opus"]):
        got = _sel("review", c, r, v, profile=profile, built_by=b, fable_enabled=False)
        assert got.refused or got.model != b or (v == "normal" and b == "opus"), (profile, c, r, v, b)


@pytest.mark.parametrize("profile", PROFILES)
def test_no_profile_turns_fable_on(profile):
    for kind, c, r, v, agent in itertools.product(ALL_KINDS, COMPLEXITY, RISK, VERDICTS, AGENTS):
        assert _sel(kind, c, r, v, profile=profile, agent=agent, fable_enabled=False).model != "fable"


def test_economy_kind_map():
    assert _sel("planning", profile="economy").model == "sonnet"
    assert _sel("planning", "high", profile="economy").model == "sonnet"  # no bump for size alone
    assert _sel("planning", r="high", profile="economy").model == "opus"
    assert _sel("edit", "high", profile="economy").model == "sonnet"
    assert _sel("edit", r="high", profile="economy").model == "opus"
    assert _sel("lookup", "very_high", profile="economy").model == "haiku"
    assert _sel("security", profile="economy").model == "opus"
    assert _sel("planning", v="watch", profile="economy").model == "haiku"


def test_max_kind_map():
    assert _sel("lookup", "low", profile="max").model == "sonnet"
    assert _sel("formatting", "low", profile="max").model == "sonnet"
    assert _sel("translation", "low", profile="max").model == "haiku"
    assert _sel("edit", profile="max").model == "sonnet"
    assert _sel("edit", r="high", profile="max").model == "opus"
    assert _sel("tests", "high", profile="max").model == "opus"
    # max never lifts a refusal and keeps the defer/stop_dev cap
    assert _sel("lookup", "low", v="defer", profile="max").model == "haiku"
    assert _sel("edit", v="stop_dev", profile="max").refused
    assert _sel("edit", worker_cap_reached=True, profile="max").refused


def test_economy_pins():
    assert _sel("pinned:opus", profile="economy", agent="board").model == "opus"
    assert _sel("pinned:opus", profile="economy", agent="board-cto").model == "opus"
    inv = _sel("pinned:opus", profile="economy", agent="board-investor")
    assert inv.model == "sonnet" and "profile economy" in inv.reason
    assert _sel("pinned:opus", profile="economy").model == "sonnet"
    assert _sel("pinned:opus", v="watch", profile="economy", agent="board-investor").model == "haiku"
    assert _sel("pinned:sonnet", profile="economy", agent="turkish-translator").model == "sonnet"
    for profile in ("balanced", "max"):
        assert _sel("pinned:opus", profile=profile, agent="board-investor").model == "opus"


def test_unknown_profile_is_an_error():
    with pytest.raises(ValueError):
        _sel("edit", profile="turbo")


# --- council -------------------------------------------------------------------------------------------

def test_council_mode_per_profile():
    dm = council.decide_mode
    assert dm("auto", "normal", False, 0, False, "balanced")["mode"] == "council"
    assert dm("auto", "normal", False, 0, False) == dm("auto", "normal", False, 0, False, "balanced")
    eco = dm("auto", "normal", False, 0, False, "economy")
    assert eco["mode"] == "single" and eco["reason"] == "profile-economy"
    assert dm("auto", "normal", False, 0, True, "economy")["mode"] == "council"
    assert dm("auto", "normal", False, 3, False, "balanced")["reason"] == "council-daily-count"
    assert dm("auto", "normal", False, 3, False, "max")["mode"] == "council"
    assert dm("auto", "normal", False, 4, False, "max")["mode"] == "council"
    assert dm("auto", "normal", False, 5, False, "max")["reason"] == "council-daily-count"
    # usage still wins: max at watch is single, refusals are identical
    assert dm("auto", "watch", False, 0, False, "max")["reason"] == "usage-watch"
    for profile in PROFILES:
        assert dm("auto", "stop_dev", False, 0, True, profile) == dm("auto", "stop_dev", False, 0, True)
        assert dm("auto", "normal", True, 0, True, profile) == dm("auto", "normal", True, 0, True)


def test_council_plan_pins_per_profile():
    def models(profile):
        plan, refusal = council.build_plan("council", "normal", False, profile)
        assert refusal is None
        return {p["agent"]: p["model"] for p in plan}

    assert models("balanced") == {**council.PINS, "ranker": "sonnet"}
    assert models("max") == models("balanced")
    eco = models("economy")
    assert eco["board"] == "opus" and eco["board-cto"] == "opus" and eco["board-investor"] == "sonnet"
    assert eco["ranker"] == "sonnet" and eco["board-ceo"] == "sonnet"


def test_council_start_records_profile(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CIMCIME_PROFILE", "economy")
    (tmp_path / "repo").mkdir()
    dec = tmp_path / "d.md"
    dec.write_text(f"# D\nRepo roots: {tmp_path / 'repo'}\n\nBody.\n", encoding="utf-8")
    code = _local_command(["council", "start", "--decision-file", str(dec), "--title", "T", "--verdict", "normal"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["profile"] == "economy" and out["mode"] == "single"
    assert out["mode_reason"] == "profile-economy" and out["board_model"] == "opus"


# --- resolution ----------------------------------------------------------------------------------------

def _toml(monkeypatch, tmp_path, body):
    cfg = tmp_path / "cimcime.toml"
    cfg.write_text(body)
    monkeypatch.setenv("CIMCIME_CONFIG", str(cfg))
    monkeypatch.chdir(tmp_path)


def test_precedence(monkeypatch, tmp_path):
    state = config.profile_state_path()
    monkeypatch.setattr(config, "load_config", dict)
    assert config.active_profile() == ("balanced", "default", None)
    monkeypatch.setattr(config, "load_config", lambda: {"profile": {"default": "max"}})
    assert config.active_profile() == ("max", "toml", None)
    state.write_text(json.dumps({"name": "economy"}))
    assert config.active_profile() == ("economy", "state", None)
    monkeypatch.setenv("CIMCIME_PROFILE", "balanced")
    assert config.active_profile() == ("balanced", "env", None)


def test_toml_default_from_file(monkeypatch, tmp_path):
    _toml(monkeypatch, tmp_path, '[profile]\ndefault = "economy"\n')
    assert config.active_profile() == ("economy", "toml", None)


@pytest.mark.parametrize("setup", ["env", "state", "toml", "state-garbage", "state-noname"])
def test_unknown_or_unreadable_is_balanced_with_warning(monkeypatch, tmp_path, setup):
    monkeypatch.setattr(config, "load_config", dict)
    if setup == "env":
        monkeypatch.setenv("CIMCIME_PROFILE", "turbo")
    elif setup == "state":
        config.profile_state_path().write_text(json.dumps({"name": "MAXX"}))
    elif setup == "state-garbage":
        config.profile_state_path().write_text("{not json")
    elif setup == "state-noname":
        config.profile_state_path().write_text("{}")
    else:
        monkeypatch.setattr(config, "load_config", lambda: {"profile": {"default": "ultra"}})
    name, _, warning = config.active_profile()
    assert name == "balanced" and warning and "balanced" in warning


def test_profile_state_path_uses_data_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("CIMCIME_DATA_DIR", str(tmp_path))
    assert _REAL_STATE_PATH() == tmp_path / "profile.json"


# --- CLI -----------------------------------------------------------------------------------------------

def _cli(capsys, *args):
    code = _local_command(["profile", *args])
    cap = capsys.readouterr()
    return code, json.loads(cap.out), cap.err


def _decisions():
    return [d for d in DecisionLog().recent("cimcime") if d.decision.startswith("profile ->")]


def test_set_max_refused_without_owner_approved(capsys):
    code, out, err = _cli(capsys, "set", "max", "--reason", "big job")
    assert code == 1 and out["refused"] and "owner" in err
    assert not config.profile_state_path().exists() and _decisions() == []


def test_set_writes_state_and_one_decision_row(capsys):
    code, out, err = _cli(capsys, "set", "economy", "--reason", "weekly at 80%")
    assert code == 0 and out["profile"] == "economy" and "warning" not in out and err == ""
    state = json.loads(config.profile_state_path().read_text())
    assert state["name"] == "economy" and state["reason"] == "weekly at 80%" and state["owner_approved"] is None
    assert state["set_at"]
    rows = _decisions()
    assert len(rows) == 1 and rows[0].decision == "profile -> economy" and rows[0].rationale == "weekly at 80%"
    assert config.active_profile()[:2] == ("economy", "state")

    code, out, _ = _cli(capsys, "set", "max", "--reason", "release day", "--owner-approved", "TR 14:34 'max ok'")
    assert code == 0 and json.loads(config.profile_state_path().read_text())["owner_approved"] == "TR 14:34 'max ok'"
    rows = sorted(_decisions(), key=lambda d: d.id)
    assert len(rows) == 2 and rows[1].decision == "profile -> max" and "TR 14:34" in rows[1].rationale


def test_set_warns_when_env_overrides(monkeypatch, capsys):
    monkeypatch.setenv("CIMCIME_PROFILE", "balanced")
    code, out, err = _cli(capsys, "set", "economy", "--reason", "x")
    assert code == 0 and "CIMCIME_PROFILE" in out["warning"] and "overrides" in err
    assert config.active_profile()[:2] == ("balanced", "env")


def test_set_rejects_unknown_name_and_empty_reason(capsys):
    with pytest.raises(SystemExit):
        _local_command(["profile", "set", "turbo", "--reason", "x"])
    capsys.readouterr()
    code, out, _ = _cli(capsys, "set", "economy", "--reason", "  ")
    assert code == 2 and "error" in out and _decisions() == []


def test_show(monkeypatch, capsys):
    monkeypatch.setattr(config, "load_config", dict)
    code, out, _ = _cli(capsys, "show")
    assert code == 0 and out["profile"] == "balanced" and out["source"] == "default" and out["state"] is None
    assert out["knobs"]["kind_tier"]["planning"] == "opus" and out["knobs"]["pins"]["board-investor"] == "opus"
    monkeypatch.setenv("CIMCIME_PROFILE", "economy")
    code, out, _ = _cli(capsys, "show")
    k = out["knobs"]
    assert out["source"] == "env" and k["kind_tier"]["planning"] == "sonnet" and k["pins"]["board-investor"] == "sonnet"
    assert k["pins"]["board"] == "opus" and k["pins"]["board-cto"] == "opus" and "single" in k["board_mode"]
    monkeypatch.setenv("CIMCIME_PROFILE", "max")
    k = _cli(capsys, "show")[1]["knobs"]
    assert k["kind_tier"]["lookup"] == "sonnet" and "5/day" in k["board_mode"]


def test_status_shows_profile(monkeypatch):
    from cimcime import monitor

    monkeypatch.setenv("CIMCIME_PROFILE", "economy")
    assert "profile: economy (env)" in monitor.snapshot().splitlines()


def test_model_select_output_carries_profile(monkeypatch, capsys):
    monkeypatch.setenv("CIMCIME_PROFILE", "economy")
    assert _local_command(["model-select", "planning", "--verdict", "normal"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["model"] == "sonnet" and out["profile"] == "economy"


# --- hook end to end -----------------------------------------------------------------------------------

def test_hook_economy_planning_gets_sonnet(monkeypatch):
    monkeypatch.setattr(usage_guard, "check", lambda *a, **k: {"verdict": "normal"})
    payload = {"tool_name": "Agent", "tool_input": {"description": "[planning med low] Plan it", "prompt": "p"}}
    assert model_hook.decide(payload)["hookSpecificOutput"]["updatedInput"]["model"] == "opus"
    monkeypatch.setenv("CIMCIME_PROFILE", "economy")
    spec = model_hook.decide(payload)["hookSpecificOutput"]
    assert spec["permissionDecision"] == "allow" and spec["updatedInput"]["model"] == "sonnet"


def test_hook_economy_pins_read_subagent_type(monkeypatch):
    monkeypatch.setattr(usage_guard, "check", lambda *a, **k: {"verdict": "normal"})
    monkeypatch.setenv("CIMCIME_PROFILE", "economy")

    def model(agent):
        ti = {"description": "[pinned:opus] Board", "prompt": "p", "subagent_type": agent}
        return model_hook.decide({"tool_name": "Agent", "tool_input": ti})["hookSpecificOutput"]["updatedInput"]["model"]

    assert model("board") == "opus" and model("board-cto") == "opus" and model("board-investor") == "sonnet"
