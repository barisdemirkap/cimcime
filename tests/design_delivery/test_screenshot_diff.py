import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "design_delivery"))

import screenshot_diff as sd  # noqa: E402


def _r(share, size=(360, 800), other=None):
    return {"share": share, "size": list(size), "other": other}


def test_fixed_matches_prefix():
    assert sd.fixed("app-account-add.tr.360.png", {"app-account-add"})
    assert not sd.fixed("app-home.tr.360.png", {"app-account-add"})


def test_round_unchanged_passes():
    problems, notes = sd.judge_round({"home.tr.360.png": _r(0.0)}, {"home.tr.360.png"}, set(), 0.01)
    assert problems == [] and notes[0].endswith("none")


def test_round_unexplained_change_fails():
    problems, _ = sd.judge_round({"home.tr.360.png": _r(0.2)}, {"home.tr.360.png"}, set(), 0.01)
    assert any("home.tr.360.png" in p and "not in the fix list" in p for p in problems)


def test_round_fixed_change_passes_and_is_listed():
    problems, notes = sd.judge_round({"app-account-add.tr.360.png": _r(0.2)},
                                     {"app-account-add.tr.360.png"}, {"app-account-add"}, 0.01)
    assert problems == []
    assert "app-account-add.tr.360.png" in notes[0]


def test_round_missing_and_resized_screens(tmp_path):
    problems, _ = sd.judge_round({}, {"gone.tr.360.png"}, set(), 0.01)
    assert any("gone.tr.360.png" in p and "previous round" in p for p in problems)
    problems, _ = sd.judge_round({"x.tr.360.png": _r(None, size=(10, 10), other=(20, 20))}, {"x.tr.360.png"}, set(), 0.01)
    assert any("size changed" in p for p in problems)


def test_round_fixed_but_unchanged_is_noted():
    _, notes = sd.judge_round({"a.tr.360.png": _r(0.0)}, {"a.tr.360.png"}, {"a.tr.360.png"}, 0.01)
    assert any("unchanged" in n for n in notes)


def test_build_judgement():
    expected = {"a.tr.360.png", "b.tr.360.png", "c.tr.360.png", "d.tr.360.png"}
    results = {"a.tr.360.png": _r(0.0), "b.tr.360.png": _r(0.2), "c.tr.360.png": _r(None, other=(1, 1))}
    problems, notes = sd.judge_build(results, expected, {"extra.tr.360.png"}, 0.15)
    assert any("a.tr.360.png" not in p and "b.tr.360.png" in p and "20.0% of pixels" in p for p in problems)
    assert any("c.tr.360.png" in p and "differs from design" in p for p in problems)
    assert any("d.tr.360.png: build screenshot missing" in p for p in problems)
    assert len(problems) == 3
    assert any("extra.tr.360.png" in n for n in notes)


def test_build_within_threshold_passes():
    problems, _ = sd.judge_build({"a.tr.360.png": _r(0.1)}, {"a.tr.360.png"}, set(), 0.15)
    assert problems == []
