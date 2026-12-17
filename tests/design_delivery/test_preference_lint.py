import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "design_delivery"))

import preference_lint as pl  # noqa: E402
from auto_png import encode, solid  # noqa: E402

PALETTE = {"forbid_bg": {"max_L": 0.08, "max_chroma": 0.02}, "dark_bg_hue": [240, 280]}
PALETTE_PREFS = {"palette": {"forbid_bg": {"max_L": 0.08, "max_chroma": 0.02}, "dark_bg_hue": [240, 280]}}
NAVY = "rgb(27, 47, 82)"
GREEN = "rgb(10, 60, 20)"


def test_theme_of():
    assert pl.theme_of("home-dark.tr.html") == "dark"
    assert pl.theme_of("home.tr.html") == "light"


def test_palette_near_black_fails():
    out = pl.palette_problems("home.tr.html", "light", [{"el": "body", "bg": "rgb(0, 0, 0)"}], PALETTE)
    assert any("near-black" in p for p in out)


def test_palette_navy_dark_passes_and_off_hue_dark_fails():
    assert pl.palette_problems("d.tr.html", "dark", [{"el": "body", "bg": NAVY}], PALETTE) == []
    out = pl.palette_problems("d.tr.html", "dark", [{"el": "body", "bg": GREEN}], PALETTE)
    assert any("outside the navy band" in p for p in out)
    assert pl.palette_problems("d.tr.html", "light", [{"el": "body", "bg": GREEN}], PALETTE) == []


def test_palette_skips_transparent():
    assert pl.palette_problems("x", "light", [{"el": "div", "bg": "rgba(0, 0, 0, 0)"}], PALETTE) == []


def test_first_family():
    assert pl.first_family('"IBM Plex Sans", sans-serif') == "IBM Plex Sans"
    assert pl.first_family(None) is None


def test_font_checks():
    allowed = ["IBM Plex Sans"]
    ok = {"body": '"IBM Plex Sans", sans-serif', "heading": "ibm plex sans"}
    assert pl.font_problems("x", ok, allowed, True) == []
    bad = {"body": "Arial", "heading": "IBM Plex Sans"}
    assert any("'Arial' is not in the allowed list" in p for p in pl.font_problems("x", bad, allowed, True))
    assert any("no heading element" in p for p in pl.font_problems("x", {"body": "IBM Plex Sans"}, allowed, True))
    assert any("Turkish test string" in p for p in pl.font_problems("x", ok, allowed, False))


def _surfaces(tmp_path, fav_rgb, theme_color):
    d = tmp_path / "surfaces"
    d.mkdir()
    (d / "favicon.png").write_bytes(encode(4, 4, solid(4, 4, fav_rgb), colour_type=6))
    (d / "manifest.json").write_text(json.dumps({"theme_color": theme_color}))
    return d


INVENTORY = {"favicon": "favicon.png", "manifest": "manifest.json"}
TOKENS = {"color.brand": "#1B2F52", "color.text": "#FFFFFF", "name": "Acme"}


def test_surfaces_match_palette(tmp_path):
    d = _surfaces(tmp_path, (0x1B, 0x2F, 0x52), "#1B2F52")
    assert pl.surface_problems(d, INVENTORY, TOKENS) == []


def test_surfaces_off_palette_and_missing(tmp_path):
    d = _surfaces(tmp_path, (255, 0, 255), "#ff00ff")
    out = pl.surface_problems(d, INVENTORY, TOKENS)
    assert any("favicon" in p and "dominant colour" in p for p in out)
    assert any("manifest" in p and "theme_color" in p for p in out)
    (d / "favicon.png").unlink()
    assert any("favicon.png missing" in p for p in pl.surface_problems(d, INVENTORY, TOKENS))
    assert any("no hex colour tokens" in p for p in pl.surface_problems(d, INVENTORY, {"name": "x"}))


def test_term_problems_on_public_screens(tmp_path):
    prefs = {"public_screens": ["home*"], "forbidden_terms": {"public": ["Telegram"]}}
    home = tmp_path / "home.tr.html"
    home.write_text("<html><body><p>Telegram bot</p></body></html>")
    ok = tmp_path / "home-dark.tr.html"
    ok.write_text('<html><body><p data-term-ok>Telegram</p></body></html>')
    internal = tmp_path / "settings.tr.html"
    internal.write_text("<html><body><p>Telegram</p></body></html>")
    out = pl.term_problems([home, ok, internal], prefs, [])
    assert len(out) == 1 and out[0].startswith("(d) home.tr.html")
    extra = pl.term_problems([internal], prefs, ["Secretname"])
    assert extra == []
    home.write_text("<html><body><p>Secretname here</p></body></html>")
    assert any("Secretname" in p for p in pl.term_problems([home], prefs, ["Secretname"]))


def test_tokens_structure_accepts_dtcg_and_names_bad_nodes():
    assert pl.tokens_structure_error({"color": {"ink": {"$value": "#000000"}}, "$description": "x"}) is None
    assert pl.tokens_structure_error({}) is None
    assert "top level must be an object" in pl.tokens_structure_error(["#fff"])
    assert "'color' must be a DTCG group" in pl.tokens_structure_error({"color": "#fff"})
    msg = pl.tokens_structure_error({"color": {"ink": "#000000"}})
    assert "'color.ink' must be a DTCG group" in msg and "got str" in msg


def test_load_tokens_missing_file_and_bad_json(tmp_path):
    assert pl.load_tokens(tmp_path / "tokens.json") == {}
    (tmp_path / "tokens.json").write_text('{"color": {"ink": {"$value": "#000"}}}')
    assert pl.load_tokens(tmp_path / "tokens.json") == {"color.ink": "#000"}
    (tmp_path / "tokens.json").write_text("{not json")
    try:
        pl.load_tokens(tmp_path / "tokens.json")
        raise AssertionError("expected ValueError")
    except ValueError as e:
        assert "not valid JSON" in str(e)


def test_main_rejects_non_dtcg_tokens_with_exit_2(tmp_path, capsys):
    delivery = tmp_path / "d"
    (delivery / "screens").mkdir(parents=True)
    (delivery / "screens" / "home.tr.html").write_text("<html><body></body></html>")
    (delivery / "tokens.json").write_text('{"color": "#fff"}')
    prefs = tmp_path / "prefs.json"
    prefs.write_text(json.dumps(PALETTE_PREFS))
    assert pl.main([str(delivery), "--prefs", str(prefs)]) == 2
    err = capsys.readouterr().err
    assert "'color' must be a DTCG group" in err and "Traceback" not in err


def test_example_client_preferences_are_valid():
    prefs = json.loads((ROOT / "docs" / "client-preferences" / "example-client.json").read_text())
    for key in ("palette", "fonts", "surfaces", "public_screens", "forbidden_terms", "items"):
        assert key in prefs
    assert prefs["palette"]["forbid_bg"]["max_L"] < 0.5
    assert all({"id", "text", "check"} <= set(i) for i in prefs["items"])
    assert (ROOT / "docs" / "client-preferences" / "example-client.md").is_file()
