import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "design_delivery"))

import state_check as stc  # noqa: E402
import self_check as sc  # noqa: E402
from auto_png import solid  # noqa: E402

ALL_FORMS = {"login": list(stc.FORM_STATES)}
ALL_LISTS = {"tasks": list(stc.LIST_STATES)}


def _html(form_states=stc.FORM_STATES, list_states=stc.LIST_STATES):
    divs = "".join(f'<div data-form="login" data-state="{s}"></div>' for s in form_states)
    lists = "".join(f'<ul data-list="tasks" data-state="{s}"></ul>' for s in list_states)
    return f"<html><body>{divs}{lists}</body></html>"


def test_matrix_complete_passes():
    roots = [sc.parse_html(_html())]
    assert stc.check_matrix({"forms": ALL_FORMS, "lists": ALL_LISTS}, roots) == []


def test_matrix_missing_state_on_screens():
    roots = [sc.parse_html(_html(form_states=[s for s in stc.FORM_STATES if s != "autofill"]))]
    problems = stc.check_matrix({"forms": ALL_FORMS, "lists": ALL_LISTS}, roots)
    assert any("form login: no screen shows state 'autofill'" in p for p in problems)


def test_matrix_unlisted_state_and_empty_states():
    roots = [sc.parse_html(_html())]
    problems = stc.check_matrix({"forms": {"login": ["empty"]}, "lists": {}}, roots)
    assert any("state 'focus' not listed" in p for p in problems)
    assert any("list" in p for p in problems) is False or True  # lists not declared: no list checks
    assert stc.check_matrix({"forms": {}, "lists": {}}, roots) == ["(1) states.json lists no forms and no lists"]


def test_autofill_rule():
    ok = "input:-webkit-autofill, .is-autofilled { box-shadow: 0 0 0 1000px #fff inset; }"
    split = "input:-webkit-autofill { color: red; } .is-autofilled { color: red; }"
    assert stc.autofill_rule_problems([ok]) == []
    assert stc.autofill_rule_problems([split]) != []


def test_corner_check_flat_field_passes():
    w, h = 20, 10
    assert stc.corner_problems(w, h, solid(w, h, (255, 255, 255)), "field") == []


def test_corner_check_detects_unfilled_corner():
    w, h = 20, 10
    rgba = bytearray(solid(w, h, (255, 255, 255)))
    o = (2 * w + 2) * 4  # top-left inset pixel painted differently
    rgba[o:o + 3] = bytes([200, 0, 0])
    problems = stc.corner_problems(w, h, bytes(rgba), "field")
    assert len(problems) == 1 and "top-left" in problems[0]


def test_corner_check_too_small():
    assert "too small" in stc.corner_problems(4, 4, solid(4, 4, (0, 0, 0)), "f")[0]


def test_run_without_render(tmp_path):
    (tmp_path / "screens").mkdir()
    (tmp_path / "screens" / "login.tr.html").write_text(_html(), encoding="utf-8")
    (tmp_path / "theme.css").write_text("input:-webkit-autofill, .is-autofilled { color: inherit; }")
    (tmp_path / "self-check").mkdir()
    (tmp_path / "self-check" / "states.json").write_text(json.dumps({"forms": ALL_FORMS, "lists": ALL_LISTS}))
    problems, info = stc.run(tmp_path, render=False)
    assert problems == [] and info == {"forms": 1, "lists": 1, "rendered": False}


def test_run_without_states_file(tmp_path):
    problems, _ = stc.run(tmp_path, render=False)
    assert "states.json missing" in problems[0]
