import pytest

from cimcime.model_selector import Selection, select_model


def sel(kind, complexity="med", risk="low", verdict="normal"):
    return select_model(kind, complexity, risk, verdict)


@pytest.mark.parametrize("kind", ["translation", "lookup", "formatting"])
def test_cheap_kinds_haiku(kind):
    assert sel(kind, "low").model == "haiku"


@pytest.mark.parametrize("kind", ["edit", "tests"])
def test_routine_kinds_sonnet(kind):
    assert sel(kind).model == "sonnet"


@pytest.mark.parametrize("kind", ["planning", "review", "security"])
def test_heavy_kinds_opus(kind):
    assert sel(kind).model == "opus"


def test_fable_only_very_high_and_normal():
    assert sel("security", "very_high").model == "fable"
    assert sel("security", "high").model == "opus"
    assert sel("security", "very_high", verdict="watch").model != "fable"
    assert sel("security", "very_high", verdict="unknown").model != "fable"


def test_watch_downgrades_one_tier_never_fable():
    assert sel("security", verdict="watch").model == "sonnet"
    assert sel("edit", verdict="watch").model == "haiku"
    assert sel("translation", "low", verdict="watch").model == "haiku"
    assert sel("security", "very_high", verdict="watch").model == "sonnet"


def test_unknown_is_watch_and_says_so():
    u, w = sel("security", verdict="unknown"), sel("security", verdict="watch")
    assert u.model == w.model
    assert "unknown" in u.reason.lower() and "watch" in u.reason.lower()


@pytest.mark.parametrize("verdict", ["defer", "stop_dev"])
def test_defer_and_stop_refuse_large(verdict):
    for c in ("high", "very_high"):
        r = sel("security", c, verdict=verdict)
        assert r.refused and r.model is None and verdict in r.reason


@pytest.mark.parametrize("verdict", ["defer", "stop_dev"])
def test_defer_small_capped_at_haiku(verdict):
    r = sel("edit", "low", verdict=verdict)
    assert not r.refused and r.model == "haiku"


def test_high_risk_and_high_complexity_bump_one_tier():
    assert sel("edit", risk="high").model == "opus"
    assert sel("edit", "high").model == "opus"
    assert sel("translation", "low", risk="high").model == "sonnet"
    assert sel("security", risk="high").model == "opus"


def test_unknown_kind_defaults_sonnet_with_reason():
    r = sel("mystery")
    assert r.model == "sonnet" and "mystery" in r.reason


@pytest.mark.parametrize("args", [("edit", "huge", "low", "normal"), ("edit", "low", "mid", "normal"), ("edit", "low", "low", "bogus")])
def test_invalid_input_raises(args):
    with pytest.raises(ValueError):
        select_model(*args)


def test_reason_always_present():
    assert isinstance(sel("edit"), Selection) and sel("edit").reason


def test_cli_model_select(capsys):
    from cimcime.cli import _local_command as main

    assert main(["model-select", "architecture", "--complexity", "very_high", "--verdict", "normal"]) == 0
    assert '"model": "fable"' in capsys.readouterr().out
    assert main(["model-select", "edit", "--complexity", "high", "--verdict", "defer"]) == 1


# Owner m2278: all decisions are made with Fable (when usage allows).
@pytest.mark.parametrize("complexity", ["low", "med", "high", "very_high"])
def test_decision_uses_fable_when_usage_normal(complexity):
    s = sel("decision", complexity)
    assert s.model == "fable" and not s.refused


@pytest.mark.parametrize("verdict", ["watch", "unknown"])
def test_decision_falls_back_to_opus_not_below(verdict):
    s = sel("decision", "low", verdict=verdict)
    assert s.model == "opus"


@pytest.mark.parametrize("verdict", ["defer", "stop_dev"])
def test_decision_refused_under_defer_and_stop_dev(verdict):
    s = sel("decision", "low", verdict=verdict)
    assert s.refused and s.model is None


def test_cli_model_select_defaults_to_live_verdict(capsys, monkeypatch):
    """Owner m2332 / queue 114: omitting --verdict uses the live usage-check verdict, not 'unknown'."""
    import json

    from cimcime import usage_guard
    from cimcime.cli import _local_command as main

    monkeypatch.setattr(usage_guard, "check", lambda *a, **k: {"verdict": "normal"})
    assert main(["model-select", "decision"]) == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["model"] == "fable" and out["verdict"] == "normal"

    monkeypatch.setattr(usage_guard, "check", lambda *a, **k: {"verdict": "stop_dev"})
    assert main(["model-select", "edit", "--complexity", "high"]) == 1


# Owner m2336: from the watch threshold (85%) every model steps down one tier.
@pytest.mark.parametrize("pinned,normal,watch", [("fable", "fable", "opus"), ("opus", "opus", "sonnet"),
                                                 ("sonnet", "sonnet", "haiku"), ("haiku", "haiku", "haiku")])
def test_pinned_models_step_down_at_watch(pinned, normal, watch):
    assert select_model(f"pinned:{pinned}", "med", "low", "normal").model == normal
    assert select_model(f"pinned:{pinned}", "med", "low", "watch").model == watch
    assert select_model(f"pinned:{pinned}", "med", "low", "unknown").model == watch
    assert select_model(f"pinned:{pinned}", "low", "low", "defer").model == "haiku"
    assert select_model(f"pinned:{pinned}", "high", "low", "stop_dev").refused


def test_unpinned_kinds_step_down_at_watch():
    assert select_model("decision", "med", "low", "watch").model == "opus"
    assert select_model("review", "med", "low", "watch").model == "sonnet"
    assert select_model("edit", "med", "low", "watch").model == "haiku"


# Owner m2338: architecture, data/model structure, complex problems and reviews of Cimcime's own work -> Fable.
@pytest.mark.parametrize("kind", ["architecture", "design", "data_model", "complex_problem", "self_review"])
def test_fable_kinds(kind):
    assert select_model(kind, "med", "low", "normal").model == "fable"
    assert select_model(kind, "med", "low", "watch").model == "opus"
    assert select_model(kind, "med", "low", "defer").refused
