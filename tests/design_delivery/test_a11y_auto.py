import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "design_delivery" / "trial"))
sys.path.insert(0, str(ROOT / "scripts" / "design_delivery"))

import a11y_check as a11y  # noqa: E402


def test_token_px():
    assert a11y.token_px("12px") == 12.0
    assert a11y.token_px("0.75rem") == 12.0
    assert a11y.token_px(12) == 12.0
    assert a11y.token_px("auto") is None


def test_spacing_and_body_from_tokens():
    tokens = {"space.2": "8px", "space.4": "16px", "type.body.size": "16px", "color.text": "#fff"}
    spacing, body = a11y.spacing_and_body(tokens)
    assert sorted(spacing) == [8.0, 16.0] and body == 16.0


def _container(pad=8, font=16, inset=9):
    return {"home": [{"el": "div", "pad": {"top": pad, "right": pad, "bottom": pad, "left": pad},
                      "texts": [{"text": "Hi", "fontSize": font,
                                 "inset": {"top": inset, "right": inset, "bottom": inset, "left": inset}}]}]}


def test_container_clean_passes():
    assert a11y.container_problems(_container(), [8, 16], 16) == []


def test_container_padding_under_smallest_token():
    out = a11y.container_problems(_container(pad=4), [8, 16], 16)
    assert any("under the smallest spacing token" in p for p in out)


def test_container_padding_off_scale():
    out = a11y.container_problems(_container(pad=10), [8, 16], 16)
    assert any("is not a spacing token" in p for p in out)


def test_container_text_too_small_and_too_close():
    assert any("under the body size" in p for p in a11y.container_problems(_container(font=12), [8, 16], 16))
    assert any("from the container edge" in p for p in a11y.container_problems(_container(inset=3), [8, 16], 16))


def test_container_without_tokens():
    assert "no spacing tokens" in a11y.container_problems(_container(), [], 16)[0]
    assert "no body text size" in a11y.container_problems(_container(), [8], None)[0]


def test_theme_of_names():
    assert a11y.theme_of("home-dark.tr.html") == "dark"
    assert a11y.theme_of("home.en.html") == "light"


def _item(screen, status, **kw):
    base = {"screen": screen, "status": status, "sel": "p", "fg": "#111", "bg": "#fff", "ratio": 4.6, "need": 4.5}
    base.update(kw)
    return base


def test_theme_summary_counts():
    items = [_item("home.tr.html", "pass"), _item("home-dark.tr.html", "fail", ratio=2.1),
             _item("home-dark.tr.html", "pass")]
    s = a11y.theme_summary(items, ["home.tr.html", "home-dark.tr.html"])
    assert s["light"]["screens"] == 1 and s["light"]["measured"] == 1
    assert s["dark"]["screens"] == 1 and s["dark"]["measured"] == 2 and s["dark"]["failing"] == 1
    assert "2.1:1" in s["dark"]["failing_examples"][0]


def test_theme_problems_require_both_themes_measured():
    by_width = {360: {"light": {"screens": 1, "measured": 3, "failing": 0, "failing_examples": []},
                      "dark": {"screens": 1, "measured": 0, "failing": 0, "failing_examples": []}}}
    assert any("dark theme has no measurable text" in p for p in a11y.theme_problems(by_width))
    by_width[360]["dark"] = {"screens": 1, "measured": 2, "failing": 1, "failing_examples": ["x"]}
    assert any("dark theme has 1 failing text node" in p for p in a11y.theme_problems(by_width))
    by_width[360]["dark"] = {"screens": 1, "measured": 2, "failing": 0, "failing_examples": []}
    assert a11y.theme_problems(by_width) == []
    assert any("no light screens" in p for p in a11y.theme_problems({360: {}}))


def test_body_size_falls_back_to_font_size_md():
    _, body = a11y.spacing_and_body({"font-size.sm": "14px", "font-size.md": "16px"})
    assert body == 16
