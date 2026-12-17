"""AU5 - palette, typeface, surfaces and forbidden-terms lint (E3, E4, E11). Playwright + stdlib.

    uv run python scripts/design_delivery/preference_lint.py deliveries/<name> --prefs docs/client-preferences/example-client.json
        [--surfaces-dir <dir>] [--extra-terms <file>] [--out <file>]

--prefs is the machine-readable client file (docs/client-preferences/<client>.json). Checks, all must pass:
  (a) palette: on every screen and theme, the background of body, main and each element larger than 25 % of
      the viewport is not near-black (OKLCH L < max_L and chroma < max_chroma); dark-theme surfaces with
      L < 0.5 have a hue inside palette.dark_bg_hue (PM row 1)
  (b) typeface: the first family of body and of the heading is in fonts; document.fonts.check passes for
      "çğıİöşü" in that family (PM row 2)
  (c) surfaces: every file named in surfaces exists under --surfaces-dir (E4 inventory); a PNG icon's
      dominant colour (k-means, k=3, opaque pixels) is within dE76 10 of a colour token of the delivery's
      tokens.json; a manifest's theme_color equals a colour token (PM rows 3-5)
  (d) forbidden terms: no term of forbidden_terms.public (plus --extra-terms, kept out of the repo) appears
      in text or user-read attributes of a public screen (public_screens, matched on the screen name);
      the same scanner as C2 (self_check.term_hits). A subtree marked data-term-ok="<reason>" is excused.
Result: <delivery>/self-check/auto/AU5.json (or --out). Exit 1 on any problem.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "trial"))
import auto_common as ac  # noqa: E402
import self_check as sc  # noqa: E402
from _common import flatten_tokens  # noqa: E402

DE_ICON_MAX = 10.0
DE_MANIFEST_MAX = 1.0
DARK_L = 0.5
BIG_AREA = 0.25

SURFACE_JS = r"""
() => {
  const vw = innerWidth, vh = innerHeight, out = [];
  for (const el of document.querySelectorAll('body, main, body *')) {
    const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    if (cs.display === 'none' || r.width <= 0 || r.height <= 0) continue;
    const big = el.tagName === 'BODY' || el.tagName === 'MAIN' || r.width * r.height > 0.25 * vw * vh;
    if (!big || cs.backgroundColor === 'rgba(0, 0, 0, 0)') continue;
    out.push({el: el.tagName.toLowerCase() + (el.id ? '#' + el.id : ''), bg: cs.backgroundColor});
  }
  return out;
}
"""

FONT_JS = r"""
() => {
  const fam = sel => { const e = document.querySelector(sel); return e ? getComputedStyle(e).fontFamily : null; };
  return {body: fam('body'), heading: fam('h1') || fam('h2') || fam('h3')};
}
"""

FONT_CHECK_JS = r"""(name) => document.fonts.check('16px "' + name + '"', 'çğıİöşü')"""


def first_family(stack: str | None) -> str | None:
    if not stack:
        return None
    return stack.split(",")[0].strip().strip('"\'').strip()


def theme_of(name: str) -> str:
    return "dark" if name.split(".")[0].endswith("-dark") else "light"


def palette_problems(name: str, theme: str, surfaces: list[dict], palette: dict) -> list[str]:
    out = []
    max_l, max_c = palette["forbid_bg"]["max_L"], palette["forbid_bg"]["max_chroma"]
    band = palette["dark_bg_hue"]
    seen = set()
    for s in surfaces:
        rgb = ac.parse_css_rgb(s["bg"])
        if rgb is None or rgb[3] == 0:
            continue
        L, C, H = ac.srgb_to_oklch(rgb[:3])
        key = (s["el"], s["bg"])
        if key in seen:
            continue
        seen.add(key)
        if L < max_l and C < max_c:
            out.append(f"(a) {name} [{theme}]: {s['el']} background {s['bg']} is near-black (L {L:.3f}, C {C:.3f})")
        elif theme == "dark" and L < DARK_L and not ac.hue_in(H, band):
            out.append(f"(a) {name} [dark]: {s['el']} background {s['bg']} hue {H:.0f} is outside the navy band {band}")
    return out


def font_problems(name: str, fonts_seen: dict, allowed: list[str], check_ok: bool | None) -> list[str]:
    out = []
    allowed_l = {f.lower() for f in allowed}
    for role in ("body", "heading"):
        fam = first_family(fonts_seen.get(role))
        if fam is None:
            out.append(f"(b) {name}: no {role} element to read the typeface from")
        elif fam.lower() not in allowed_l:
            out.append(f"(b) {name}: {role} typeface '{fam}' is not in the allowed list {allowed}")
    if check_ok is False:
        out.append(f"(b) {name}: document.fonts.check fails for the Turkish test string")
    return out


def surface_problems(surfaces_dir: pathlib.Path | None, inventory: dict, tokens: dict) -> list[str]:
    out = []
    palette = [ac.hex_to_rgb(v) for v in tokens.values() if isinstance(v, str) and v.startswith("#") and len(v) in (4, 7)]
    if not palette:
        return ["(c) tokens.json has no hex colour tokens to compare surfaces with"]
    for kind, fname in inventory.items():
        if surfaces_dir is None or not (surfaces_dir / fname).is_file():
            out.append(f"(c) surface '{kind}': {fname} missing from the surfaces folder (E4 inventory)")
            continue
        path = surfaces_dir / fname
        if fname.endswith(".png"):
            try:
                w, h, rgba = ac.decode_png(path.read_bytes())
            except ValueError as e:
                out.append(f"(c) surface '{kind}': {e}")
                continue
            pts = ac.opaque_rgb_points(rgba, w, h)
            clusters = ac.kmeans(pts, k=3)
            if not clusters:
                out.append(f"(c) surface '{kind}': no opaque pixels")
                continue
            dom = clusters[0][0]
            lab = ac.srgb_to_lab(dom)
            best = min(ac.delta_e(lab, ac.srgb_to_lab(p)) for p in palette)
            if best >= DE_ICON_MAX:
                out.append(f"(c) surface '{kind}': dominant colour #{dom[0]:02x}{dom[1]:02x}{dom[2]:02x} is dE {best:.1f} from every palette token (max {DE_ICON_MAX:g})")
        elif fname.endswith(".json"):
            try:
                theme_color = json.loads(path.read_text(encoding="utf-8")).get("theme_color")
            except (ValueError, AttributeError):
                out.append(f"(c) surface '{kind}': {fname} is not a JSON object")
                continue
            if not theme_color:
                out.append(f"(c) surface '{kind}': {fname} has no theme_color")
                continue
            tc = ac.hex_to_rgb(theme_color)
            best = min(ac.delta_e(ac.srgb_to_lab(tc), ac.srgb_to_lab(p)) for p in palette)
            if best > DE_MANIFEST_MAX:
                out.append(f"(c) surface '{kind}': theme_color {theme_color} is not a palette token")
    return out


def term_problems(screens: list[pathlib.Path], prefs: dict, extra_terms: list[str]) -> list[str]:
    """(d): forbidden terms on public screens, with the C2 scanner."""
    out = []
    pats = prefs.get("public_screens", [])
    terms = [("forbidden", t) for t in prefs.get("forbidden_terms", {}).get("public", [])]
    terms += [("extra", t) for t in extra_terms]
    for f in screens:
        if not any(fnmatch.fnmatch(f.name.split(".")[0], pat) for pat in pats):
            continue
        root = sc.parse_html(f.read_text(encoding="utf-8"))
        for shown, label, term in sc.term_hits(root, terms, ok_attr="data-term-ok"):
            out.append(f"(d) {f.name}: {shown} mentions '{term}' ({label})")
    return out


def tokens_structure_error(d, path: str = "") -> str | None:
    """None if d is DTCG-nested the way flatten_tokens walks it (groups are objects, tokens carry $value);
    otherwise a message naming the first offending key."""
    if not isinstance(d, dict):
        return f"tokens.json: top level must be an object of DTCG groups, got {type(d).__name__}"
    for k, v in d.items():
        if k.startswith("$"):
            continue
        where = path + k
        if not isinstance(v, dict):
            return (f"tokens.json: '{where}' must be a DTCG group (object) or token (object with $value), "
                    f"got {type(v).__name__}")
        if "$value" in v:
            continue
        err = tokens_structure_error(v, where + ".")
        if err:
            return err
    return None


def load_tokens(path: pathlib.Path) -> dict:
    """Flattened tokens of a delivery's tokens.json ({} if absent). Raises ValueError with a clear message."""
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ValueError(f"tokens.json is not valid JSON: {e}") from e
    err = tokens_structure_error(raw)
    if err:
        raise ValueError(err)
    return flatten_tokens(raw)


def run(delivery: pathlib.Path, prefs: dict, surfaces_dir: pathlib.Path | None, extra_terms: list[str]):
    from playwright.sync_api import sync_playwright  # lazy

    screens = sorted((delivery / "screens").glob("*.html"))
    problems: list[str] = []
    tokens = load_tokens(delivery / "tokens.json")
    problems += surface_problems(surfaces_dir, prefs.get("surfaces", {}), tokens)

    problems += term_problems(screens, prefs, extra_terms)

    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
        for f in screens:
            theme = theme_of(f.name)
            page.goto(f.as_uri())
            page.evaluate("document.fonts.ready")
            problems += palette_problems(f.name, theme, page.evaluate(SURFACE_JS), prefs["palette"])
            fonts_seen = page.evaluate(FONT_JS)
            fam = first_family(fonts_seen.get("body"))
            check_ok = page.evaluate(FONT_CHECK_JS, fam) if fam else None
            problems += font_problems(f.name, fonts_seen, prefs.get("fonts", []), check_ok)
        b.close()
    return problems, {"screens": len(screens), "forbidden_terms": len(prefs.get("forbidden_terms", {}).get("public", [])) + len(extra_terms),
                      "surfaces_checked": len(prefs.get("surfaces", {}))}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("delivery")
    ap.add_argument("--prefs", required=True)
    ap.add_argument("--surfaces-dir", default=None)
    ap.add_argument("--extra-terms", default=None, help="file with one extra forbidden term per line (private)")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    delivery = pathlib.Path(a.delivery).resolve()
    if not (delivery / "screens").is_dir():
        print(f"preference_lint: no screens/ in {delivery}", file=sys.stderr)
        return 2
    try:
        load_tokens(delivery / "tokens.json")  # fail before any browser starts
    except ValueError as e:
        print(f"preference_lint: {e} ({delivery / 'tokens.json'})", file=sys.stderr)
        return 2
    prefs = json.loads(pathlib.Path(a.prefs).read_text(encoding="utf-8"))
    extra = []
    if a.extra_terms:
        extra = [t.strip() for t in pathlib.Path(a.extra_terms).read_text(encoding="utf-8").splitlines() if t.strip()]
    surf = pathlib.Path(a.surfaces_dir).resolve() if a.surfaces_dir else None
    problems, stats = run(delivery, prefs, surf, extra)
    out = pathlib.Path(a.out) if a.out else ac.result_path(delivery, "AU5")
    res = ac.write_result(out, "AU5", "scripts/design_delivery/preference_lint.py", problems, ac.screens_digest(delivery / "screens"),
                          [json.dumps(stats)])
    print("\n".join(problems) or "AU5 pass: palette, typeface, surfaces and forbidden terms")
    print(f"AU5 {'PASS' if res['pass'] else 'FAIL'} ({len(problems)} problem(s)) -> {out}")
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
