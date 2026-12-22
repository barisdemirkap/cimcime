import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "design_delivery"))

import header_check as hc  # noqa: E402

ACCENT = "rgb(14, 116, 144)"


def _state(**over):
    s = {
        "counts": {a: 1 for a in hc.ACTIONS},
        "themeText": 3,
        "hasHeader": True,
        "hasActive": True,
        "buttons": [{"action": "account", "inHeader": True, "border": ACCENT},
                    {"action": "theme", "inHeader": True, "border": ACCENT}],
        "accent": [ACCENT, "rgb(14, 116, 144)"],
    }
    s.update(over)
    return s


def test_clean_header_passes():
    assert hc.screen_problems("home.tr.html", _state()) == []


def test_duplicate_control_fails():
    s = _state(counts={**{a: 1 for a in hc.ACTIONS}, "signout": 2})
    assert any('data-action="signout" appears 2 times' in p for p in hc.screen_problems("x", s))


def test_missing_control_fails():
    s = _state(counts={**{a: 1 for a in hc.ACTIONS}, "refresh": 0})
    assert any('"refresh" appears 0 times' in p for p in hc.screen_problems("x", s))


def test_theme_text_too_long():
    assert any("theme control shows 9" in p for p in hc.screen_problems("x", _state(themeText=9)))


def test_outline_mismatch_between_header_buttons():
    s = _state(buttons=[{"action": "account", "inHeader": True, "border": ACCENT},
                        {"action": "theme", "inHeader": True, "border": "rgb(200, 0, 0)"}])
    assert any("theme outline" in p for p in hc.screen_problems("x", s))


def test_outline_not_active_sidebar_accent():
    s = _state(accent=["rgb(200, 0, 0)"])
    assert any("not the active sidebar colour" in p for p in hc.screen_problems("x", s))


def test_zero_distance_is_a_match():
    # regression: a 0.0 colour distance must count as a match, not as missing
    assert hc.colour_de(ACCENT, ACCENT) == 0.0
    assert hc.screen_problems("x", _state(accent=[ACCENT])) == []


def test_colour_de_bad_input():
    assert hc.colour_de("transparent", ACCENT) is None


def test_public_detection(tmp_path):
    p = tmp_path / "home.tr.html"
    p.write_text('<html data-public><body></body></html>')
    assert hc.is_public(p) is True
    p.write_text("<html><body data-public></body></html>")
    assert hc.is_public(p) is True
    p.write_text("<html><body><main data-public></main></body></html>")
    assert hc.is_public(p) is False
