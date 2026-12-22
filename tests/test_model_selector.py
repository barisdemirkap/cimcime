import pytest

from cimcime.model_selector import Selection, select_model


@pytest.fixture(autouse=True)
def _fable_on(monkeypatch):
    # The CLI tests below assume Fable on; the live machine config may switch it off (owner m3198).
    monkeypatch.setenv("CIMCIME_FABLE", "on")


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
    assert select_model("security", "very_high", "low", "normal", written=True).model == "fable"
    assert sel("security", "very_high").model == "opus"  # not declared written
    assert sel("security", "high").model == "opus"
    assert sel("security", "very_high", verdict="watch").model != "fable"
    assert sel("security", "very_high", verdict="unknown").model != "fable"


def test_watch_downgrades_one_tier_never_fable():
    assert sel("security", verdict="watch").model == "sonnet"
    assert sel("edit", verdict="watch").model == "haiku"
    assert sel("translation", "low", verdict="watch").model == "haiku"
    assert sel("security", "very_high", verdict="watch").model == "sonnet"


def test_unknown_small_is_watch_and_says_so():
    u, w = sel("security", verdict="unknown"), sel("security", verdict="watch")
    assert u.model == w.model
    assert "unknown" in u.reason.lower() and "watch" in u.reason.lower()


@pytest.mark.parametrize("kind", ["edit", "security", "pinned:sonnet", "self_review", "decision"])
@pytest.mark.parametrize("complexity", ["high", "very_high"])
def test_unknown_refuses_large(kind, complexity):
    """Stale usage data: no large job until a fresh reading (Fable review 2026-12-05, finding 1)."""
    r = sel(kind, complexity, verdict="unknown")
    assert r.refused and r.model is None and "unknown" in r.reason


@pytest.mark.parametrize("verdict", ["defer", "stop_dev"])
def test_defer_and_stop_refuse_large(verdict):
    for c in ("high", "very_high"):
        r = sel("security", c, verdict=verdict)
        assert r.refused and r.model is None and verdict in r.reason


def test_defer_small_capped_at_haiku():
    r = sel("edit", "low", verdict="defer")
    assert not r.refused and r.model == "haiku"


@pytest.mark.parametrize("kind", ["edit", "tests", "planning", "review", "security"])
@pytest.mark.parametrize("complexity", ["low", "med"])
def test_stop_dev_refuses_dev_kinds_even_small(kind, complexity):
    """Owner msg 975: stop_dev means no new dev agents (finding 2)."""
    r = sel(kind, complexity, verdict="stop_dev")
    assert r.refused and "stop_dev" in r.reason


@pytest.mark.parametrize("kind", ["translation", "lookup", "formatting"])
def test_stop_dev_allows_message_work_on_haiku(kind):
    r = sel(kind, "low", verdict="stop_dev")
    assert not r.refused and r.model == "haiku"


def test_stop_dev_pinned_only_low_complexity():
    assert sel("pinned:sonnet", "low", verdict="stop_dev").model == "haiku"
    assert sel("pinned:sonnet", "med", verdict="stop_dev").refused


def test_high_risk_and_high_complexity_bump_one_tier():
    assert sel("edit", risk="high").model == "opus"
    assert sel("edit", "high").model == "opus"
    assert sel("translation", "low", risk="high").model == "sonnet"
    assert sel("security", risk="high").model == "opus"


@pytest.mark.parametrize("kind", ["mystery", "self-review", "archtecture", "desicion"])
def test_unknown_kind_raises(kind):
    """A typo must not silently route a Fable-only job to sonnet (finding 4)."""
    with pytest.raises(ValueError):
        sel(kind)


def test_cli_unknown_kind_exits_2(capsys):
    from cimcime.cli import _local_command as main

    assert main(["model-select", "desicion", "--verdict", "normal"]) == 2
    assert '"error"' in capsys.readouterr().out


def test_bump_and_watch_combined():
    assert sel("edit", "high", "high", "watch").model == "sonnet"


def test_pinned_high_at_watch_steps_down():
    assert sel("pinned:opus", "high", verdict="watch").model == "sonnet"


def test_invalid_pinned_raises():
    with pytest.raises(ValueError):
        sel("pinned:gpt")


# Reviewer is not the builder (finding 3).
def test_self_review_never_returns_opus():
    for v in ("normal", "watch", "unknown", "defer", "stop_dev"):
        for c in ("low", "med"):
            assert sel("self_review", c, verdict=v).model != "opus"
    assert sel("self_review").model == "fable"
    assert sel("self_review", verdict="watch").refused  # opus built it; below opus not allowed


def test_built_by_moves_reviewer():
    assert select_model("review", "med", "low", "normal", built_by="opus").model == "fable"
    assert select_model("review", "med", "low", "watch", built_by="sonnet").model == "haiku"
    assert select_model("edit", "med", "low", "watch", built_by="haiku").model == "sonnet"
    assert select_model("review", "med", "low", "normal", built_by="sonnet").model == "opus"  # differs already
    with pytest.raises(ValueError):
        select_model("review", "med", "low", "normal", built_by="gpt")


def test_cli_built_by(capsys):
    import json

    from cimcime.cli import _local_command as main

    assert main(["model-select", "review", "--verdict", "normal", "--built-by", "opus"]) == 0
    assert json.loads(capsys.readouterr().out)["model"] == "fable"


@pytest.mark.parametrize("args", [("edit", "huge", "low", "normal"), ("edit", "low", "mid", "normal"), ("edit", "low", "low", "bogus")])
def test_invalid_input_raises(args):
    with pytest.raises(ValueError):
        select_model(*args)


def test_reason_always_present():
    assert isinstance(sel("edit"), Selection) and sel("edit").reason


def test_cli_model_select(capsys):
    from cimcime.cli import _local_command as main

    assert main(["model-select", "architecture", "--complexity", "very_high", "--verdict", "normal", "--written"]) == 0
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
    assert select_model(f"pinned:{pinned}", "med", "low", "normal", written=True).model == normal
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
    assert select_model(kind, "med", "low", "normal", written=True).model == "fable"
    watch = select_model(kind, "med", "low", "watch")
    # self_review: Cimcime (opus) built the work, so opus cannot review it; below opus is not allowed.
    assert watch.refused if kind == "self_review" else watch.model == "opus"
    assert select_model(kind, "med", "low", "defer").refused


# --- Fable only for a written result (owner 2026-12-22) ----------------------------------------------------

@pytest.mark.parametrize("kind", ["architecture", "design", "data_model", "complex_problem", "pinned:fable"])
def test_fable_needs_the_written_declaration(kind):
    s = select_model(kind, "med", "low", "normal")
    assert s.model == "opus" and not s.refused and "not declared `written`" in s.reason and "split" in s.reason


@pytest.mark.parametrize("kind", ["decision", "self_review"])
def test_kinds_that_name_a_written_result_need_no_declaration(kind):
    assert select_model(kind, "med", "low", "normal").model == "fable"


def test_a_review_of_opus_work_still_reaches_fable():
    # built_by means the job is a review: its output is a written verdict
    for kind in ("review", "security", "architecture"):
        assert select_model(kind, "med", "low", "normal", built_by="opus").model == "fable"


def test_written_changes_only_the_way_to_fable():
    import itertools

    from cimcime.model_selector import COMPLEXITY, KIND_TIER, RISK, VERDICTS
    kinds = list(KIND_TIER) + ["decision", "design", "self_review", "pinned:fable", "pinned:sonnet"]
    for kind, c, r, v, b in itertools.product(kinds, COMPLEXITY, RISK, VERDICTS, [None, "opus", "sonnet"]):
        plain = select_model(kind, c, r, v, built_by=b)
        declared = select_model(kind, c, r, v, built_by=b, written=True)
        assert declared == plain or (declared.model == "fable" and plain.model == "opus"), (kind, c, r, v, b)
        assert select_model(kind, c, r, v, built_by=b, written=True, fable_enabled=False).model != "fable"


def test_cli_written_flag(capsys):
    import json

    from cimcime.cli import _local_command as main
    assert main(["model-select", "design", "--verdict", "normal"]) == 0
    assert json.loads(capsys.readouterr().out)["model"] == "opus"
    assert main(["model-select", "design", "--verdict", "normal", "--written"]) == 0
    assert json.loads(capsys.readouterr().out)["model"] == "fable"


# --- Fable on/off switch (owner m3198, token optimization) ------------------------------------------------

FABLE_KINDS_ALL = ["decision", "architecture", "design", "data_model", "complex_problem", "self_review"]


@pytest.mark.parametrize("kind", FABLE_KINDS_ALL)
def test_fable_off_fable_kinds_go_to_opus(kind):
    s = select_model(kind, "med", "low", "normal", fable_enabled=False)
    assert s.model == "opus" and not s.refused and "fable off" in s.reason


def test_fable_off_never_returns_fable():
    import itertools

    from cimcime.model_selector import COMPLEXITY, KIND_TIER, RISK, VERDICTS
    kinds = list(KIND_TIER) + FABLE_KINDS_ALL + ["pinned:fable", "pinned:opus", "pinned:sonnet", "pinned:haiku"]
    for kind, c, r, v, b in itertools.product(kinds, COMPLEXITY, RISK, VERDICTS, [None, "opus", "sonnet"]):
        assert select_model(kind, c, r, v, built_by=b, fable_enabled=False).model != "fable", (kind, c, r, v, b)


def test_fable_off_pinned_fable_is_opus():
    assert select_model("pinned:fable", "med", "low", "normal", fable_enabled=False).model == "opus"


def test_fable_off_very_high_is_opus():
    assert select_model("security", "very_high", "low", "normal", fable_enabled=False).model == "opus"


def test_fable_off_review_of_opus_work_moves_down_not_up():
    # review is not a Fable kind: the reviewer steps away from opus to sonnet instead of up to fable
    assert select_model("review", "med", "low", "normal", built_by="opus", fable_enabled=False).model == "sonnet"


def test_fable_off_self_review_stays_on_opus_when_normal_refused_at_watch():
    s = select_model("self_review", "med", "low", "normal", fable_enabled=False)
    assert s.model == "opus" and not s.refused
    assert select_model("self_review", "med", "low", "watch", fable_enabled=False).refused


def test_fable_off_leaves_cheap_tiers_alone():
    assert select_model("translation", "low", "low", "normal", fable_enabled=False).model == "haiku"
    assert select_model("edit", "med", "low", "normal", fable_enabled=False).model == "sonnet"


@pytest.mark.parametrize("value,expected", [("off", False), ("false", False), ("0", False), ("on", True),
                                            ("true", True), ("1", True), ("maybe", False)])
def test_fable_env_switch(monkeypatch, value, expected):
    from cimcime.config import fable_setting
    monkeypatch.setenv("CIMCIME_FABLE", value)
    on, warning = fable_setting()
    assert on is expected and (warning is not None) == (value == "maybe")


@pytest.mark.parametrize("body,expected", [("[models]\nfable = false\n", False), ("[models]\nfable = true\n", True),
                                           ("[remote.x]\nhost = 'h'\n", True), ("[models]\nfable = 'off'\n", False)])
def test_fable_config_switch(monkeypatch, tmp_path, body, expected):
    from cimcime.config import fable_setting
    monkeypatch.delenv("CIMCIME_FABLE", raising=False)
    cfg = tmp_path / "cimcime.toml"
    cfg.write_text(body)
    monkeypatch.setenv("CIMCIME_CONFIG", str(cfg))
    assert fable_setting()[0] is expected


def test_cli_model_select_fable_off(monkeypatch, capsys):
    import json

    from cimcime.cli import _local_command as main
    monkeypatch.setenv("CIMCIME_FABLE", "off")
    assert main(["model-select", "architecture", "--verdict", "normal"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["model"] == "opus" and out["fable"] is False
