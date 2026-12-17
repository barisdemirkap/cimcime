"""Tests for tools/self_check.py. Each failing case reproduces a critical finding of trial 2."""
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "design_delivery"))

import self_check as sc  # noqa: E402

BRIEF = """# Brief

## Scope

1. **Alert rule editor**: for example "soil moisture below 25%
   for 2 hours".
2. **Sensor offline**: when a sensor has not reported for over 1 hour.

## Out of scope

Login and account management, maps, notifications outside the app.

## Notes

Mock data only.
"""

FIXTURE = {
    "entities": {
        "gh-2": {"type": "field", "name": "Greenhouse 2", "soil": 22.0, "soil_below_h": 2.5, "battery": 64,
                   "status": "alarm"},
        "gh-3": {"type": "field", "name": "Greenhouse 3", "soil": 37.1, "soil_below_h": 0, "battery": 8,
                   "status": "offline", "silent_h": 2},
        "A-1041": {"type": "alert", "field": "gh-2", "kind": "soil", "since": "13:45", "status": "active"},
        "A-1040": {"type": "alert", "field": "gh-3", "kind": "offline", "since": "13:00", "status": "active"},
        "A-1043": {"type": "alert", "field": "gh-3", "kind": "battery", "since": "12:00", "status": "active"},
    },
    "moments": {"B": {"A-1041": {"status": "acknowledged"}}},
}

TRACE = {
    "brief": "brief.md",
    "rules": [
        {"id": "R-soil", "brief_lines": [5, 6],
         "when": {"type": "field", "all": [{"field": "soil", "op": "<", "value": 25},
                                           {"field": "soil_below_h", "op": ">=", "value": 2}]},
         "then": {"exists": {"type": "alert", "match": {"field": "$id", "kind": "soil"}}}},
        {"id": "R-offline", "brief_lines": [7],
         "when": {"type": "field", "all": [{"field": "silent_h", "op": ">", "value": 1}]},
         "then": {"field": "status", "in": ["offline"]}},
        {"id": "S-01", "source": "plan.md: battery below 20% raises a warning",
         "when": {"type": "field", "all": [{"field": "battery", "op": "<", "value": 20}]},
         "then": {"exists": {"type": "alert", "match": {"field": "$id", "kind": "battery"}}}},
    ],
    "brief_lines_not_rules": {},
    "out_of_scope": [
        {"item": "Login and account management", "terms": {"tr": ["giriş yap", "hesap"], "en": ["log in", "account"]}},
        {"item": "maps", "terms": {"tr": ["harita"], "en": ["map"]}},
        {"item": "notifications outside the app",
         "terms": {"tr": ["bildirim", "telefon", "sms"], "en": ["notification", "phone", "sms"]}},
    ],
}

OVERVIEW_TR = """<!doctype html><html lang="tr"><body>
<h1>Genel bakış</h1>
<section data-rule="R-soil" data-entity="gh-2">
  <h2><span data-entity="gh-2" data-field="name">Greenhouse 2</span> sulanmalı</h2>
  <p>Toprak nemi <span data-entity="gh-2" data-field="soil">%22</span>,
     <span data-entity="A-1041" data-field="since">13:45</span>'ten beri</p>
  <span data-entity="gh-2" data-field="status" data-value="alarm">Alarm</span>
</section>
<section data-rule="R-offline S-01" data-entity="gh-3">
  <span data-entity="gh-3" data-field="status" data-value="offline">Çevrimdışı</span>
  Pil <span data-entity="gh-3" data-field="battery">%8</span>
</section>
<p data-static>Eksen 00:00 06:00 12:00</p>
</body></html>"""

ALERTS_EN = """<!doctype html><html lang="en"><body data-moment="B">
<h1>Alerts</h1>
<p><span data-entity="A-1041" data-field="since">13:45</span>
   <span data-entity="A-1041" data-field="status" data-value="acknowledged">Acknowledged</span></p>
</body></html>"""

TOKENS_OK = {"static": {"overall_share_resolving": 1.0, "raw_examples": []},
             "theme_drift": {"theme_vars_not_in_tokens": [], "tokens_missing_from_theme": []},
             "computed": {"360": {"overall_share_token_values": 1.0}, "1280": {"overall_share_token_values": 1.0}}}
A11Y_OK = {"axe": {"measured": True, "summary": {"360": {"total_violating_nodes": 0, "by_rule": {}}}},
           "contrast": {"360": {"distinct_pairs_failing": 0}},
           "stress": {"360": {"summary": {"tr": {"screens_with_any_issue": []},
                                          "en": {"screens_with_any_issue": []}}}}}


def make(tmp_path, screens=None, fixture=None, trace=None, tokens=TOKENS_OK, a11y=A11Y_OK, brief=BRIEF):
    d = tmp_path / "delivery"
    (d / "screens").mkdir(parents=True)
    (d / "data").mkdir()
    (d / "self-check").mkdir()
    (d / "rubric-raw").mkdir()
    (d / "brief.md").write_text(brief)
    (d / "data" / "fixtures.json").write_text(json.dumps(fixture if fixture is not None else FIXTURE))
    (d / "self-check" / "trace.json").write_text(json.dumps(trace if trace is not None else TRACE))
    for name, html in (screens or {"overview.tr.html": OVERVIEW_TR, "alerts.en.html": ALERTS_EN}).items():
        (d / "screens" / name).write_text(html)
    if tokens is not None:
        (d / "rubric-raw" / "token_consistency.json").write_text(json.dumps(tokens))
    if a11y is not None:
        (d / "rubric-raw" / "a11y.json").write_text(json.dumps(a11y))
    return d


def results(d):
    return {r.item: r for r in sc.run(d)}


def failed(d):
    return {k for k, r in results(d).items() if not r.ok}


def test_clean_delivery_passes_and_writes_checklist(tmp_path):
    d = make(tmp_path)
    assert failed(d) == set(), {k: r.problems for k, r in results(d).items() if not r.ok}
    assert sc.main([str(d)]) == 0
    md = (d / "self-check" / "checklist.md").read_text()
    assert "Result: **PASS**" in md and "| B2 |" in md
    assert json.loads((d / "self-check" / "checklist.json").read_text())["pass"] is True


def test_one_alert_two_start_times_fails_a2(tmp_path):
    # trial 2 must-fix 1: A-1041 pin 13:45, card 11:45
    d = make(tmp_path, screens={"overview.tr.html": OVERVIEW_TR,
                                "alerts.en.html": ALERTS_EN.replace(">13:45<", ">11:45<")})
    r = results(d)
    assert not r["A2"].ok
    assert any("A-1041.since shows '11:45'" in p for p in r["A2"].problems)
    assert sc.main([str(d)]) == 1
    assert "Result: **FAIL**" in (d / "self-check" / "checklist.md").read_text()


def test_hard_coded_time_outside_binding_fails_a3(tmp_path):
    html = OVERVIEW_TR.replace("</body>", "<p>Greenhouse 1 14:00'ten beri uyarı, nem %58</p></body>")
    r = results(make(tmp_path, screens={"overview.tr.html": html}))
    assert not r["A3"].ok
    assert any("'14:00'" in p for p in r["A3"].problems) and any("'%58'" in p for p in r["A3"].problems)


def test_data_value_mismatch_and_unknown_entity_fail(tmp_path):
    html = OVERVIEW_TR.replace('data-value="alarm"', 'data-value="warning"').replace(
        "</body>", '<span data-entity="gh-9" data-field="soil">%30</span></body>')
    probs = results(make(tmp_path, screens={"overview.tr.html": html}))["A2"].problems
    assert any("data-value 'warning'" in p for p in probs)
    assert any("'gh-9' is not in the fixture" in p for p in probs)


def test_second_data_file_fails_a1(tmp_path):
    d = make(tmp_path)
    (d / "data" / "mock.json").write_text("{}")
    assert "A1" in failed(d)


def test_battery_without_warning_fails_b2(tmp_path):
    # trial 2 must-fix 2: Greenhouse 3 at 8% battery and no battery alert although rule S-01 says < 20% warns
    fx = json.loads(json.dumps(FIXTURE))
    del fx["entities"]["A-1043"]
    probs = results(make(tmp_path, fixture=fx))["B2"].problems
    assert any(p.startswith("S-01: gh-3") for p in probs)


def test_rule_that_never_fires_or_is_not_shown_fails_b2(tmp_path):
    fx = json.loads(json.dumps(FIXTURE))
    fx["entities"]["gh-3"]["silent_h"] = 0.5
    probs = results(make(tmp_path, fixture=fx))["B2"].problems
    assert any(p.startswith("R-offline: no fixture entity meets") for p in probs)
    html = OVERVIEW_TR.replace('data-rule="R-offline S-01"', 'data-rule="S-01"')
    probs = results(make(tmp_path / "b", screens={"overview.tr.html": html}))["B2"].problems
    assert any(p.startswith("R-offline: no screen marks") for p in probs)


def test_untraced_brief_threshold_fails_b1(tmp_path):
    tr = json.loads(json.dumps(TRACE))
    tr["rules"][1]["brief_lines"] = []
    r = results(make(tmp_path, trace=tr))
    assert any("brief line 7" in p for p in r["B1"].problems)
    tr["brief_lines_not_rules"] = {"7": "covered elsewhere"}
    assert results(make(tmp_path / "b", trace=tr))["B1"].ok


def test_phone_notification_promise_fails_c2(tmp_path):
    # trial 2 must-fix 3: the rule editor promised phone notifications, out of scope
    html = OVERVIEW_TR.replace("</body>", "<p>Alarm: telefona bildirim gönderilir.</p></body>")
    r = results(make(tmp_path, screens={"rules.tr.html": html}))
    assert not r["C2"].ok
    assert any("bildirim" in p or "telefon" in p for p in r["C2"].problems)
    ok = OVERVIEW_TR.replace("</body>", '<p data-scope-ok="states the limit">Telefona bildirim yok.</p></body>')
    assert results(make(tmp_path / "b", screens={"rules.tr.html": ok}))["C2"].ok


def test_out_of_scope_promise_in_attribute_fails_c2(tmp_path):
    html = OVERVIEW_TR.replace("<h1>", '<button aria-label="Show on map">x</button><h1>').replace('lang="tr"', 'lang="en"')
    assert "C2" in failed(make(tmp_path, screens={"overview.en.html": html}))


def test_out_of_scope_item_without_terms_fails_c1(tmp_path):
    tr = json.loads(json.dumps(TRACE))
    tr["out_of_scope"] = tr["out_of_scope"][:2]
    tr["out_of_scope"][1]["terms"].pop("en")
    probs = results(make(tmp_path, trace=tr))["C1"].problems
    assert any("'notifications outside the app' has no entry" in p for p in probs)
    assert any("'maps' has no en terms" in p for p in probs)


def test_brief_out_of_scope_parsing():
    assert sc.out_of_scope_items(BRIEF.splitlines()) == [
        "Login and account management", "maps", "notifications outside the app"]


@pytest.mark.parametrize("tokens,a11y,item", [
    ({**TOKENS_OK, "static": {"overall_share_resolving": 0.993, "raw_examples": ["13px"]}}, A11Y_OK, "D1"),
    (TOKENS_OK, {**A11Y_OK, "axe": {"measured": True, "summary": {"360": {"total_violating_nodes": 6}}}}, "D2"),
    (TOKENS_OK, {**A11Y_OK, "contrast": {"360": {"distinct_pairs_failing": 1}}}, "D2"),
    (TOKENS_OK, {**A11Y_OK, "stress": {"360": {"summary": {"tr": {"screens_with_any_issue": ["a.tr.html"]}}}}}, "D3"),
    (None, A11Y_OK, "D1"),
    (TOKENS_OK, None, "D2"),
])
def test_tool_gates(tmp_path, tokens, a11y, item):
    assert item in failed(make(tmp_path, tokens=tokens, a11y=a11y))


def test_turkish_casing_fold():
    assert sc._fold("BİLDİRİM") == "bildirim"
    assert sc._fold("IŞIK") == "ışık"
