"""AU4 - header and account controls (DOM scan, Playwright). design-delivery.md E9, review AU4 and CP:13-15.

    uv run python scripts/design_delivery/header_check.py deliveries/<name> [--out <file>]

Signed-in screens are the screens whose <html> or <body> does not carry data-public. On each of them:
  (1) each global action appears exactly once in the DOM, hidden menus included:
      data-action="theme|lang|signout|refresh|account" (sign-out lives in the header, not in the avatar menu;
      the avatar menu holds the account items only)
  (2) the theme control shows at most 5 characters of visible text (sun/moon icon or dark/light)
  (3) the outline (border colour) of every visible header utility button is the same colour across the
      buttons, and that colour equals one of the active sidebar item's colours (text, background or left
      border) within dE76 2. The active item is nav [aria-current=page] or nav .is-active.
Result: <delivery>/self-check/auto/AU4.json (or --out). Exit 1 on any problem.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import auto_common as ac  # noqa: E402
import self_check as sc  # noqa: E402

ACTIONS = ("theme", "lang", "signout", "refresh", "account")
THEME_TEXT_MAX = 5
OUTLINE_DE_MAX = 2.0

SCAN_JS = r"""
(actions) => {
  const counts = {};
  for (const a of actions) counts[a] = document.querySelectorAll(`[data-action="${a}"]`).length;
  const visible = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const buttons = [...document.querySelectorAll('[data-action]')].filter(visible).map(el => ({
    action: el.getAttribute('data-action'), border: getComputedStyle(el).borderTopColor, inHeader: !!el.closest('header, [data-header]')}));
  const themeEl = document.querySelector('[data-action="theme"]');
  const themeText = themeEl ? themeEl.innerText.trim().length : null;
  const active = document.querySelector('nav [aria-current="page"], nav .is-active, [data-nav][aria-current="page"], [data-nav].is-active');
  let accent = [];
  if (active) {
    const cs = getComputedStyle(active);
    accent = [cs.color, cs.backgroundColor, cs.borderLeftColor];
  }
  return {counts, buttons, themeText, accent, hasActive: !!active, hasHeader: !!document.querySelector('header, [data-header]')};
}
"""


def colour_de(a: str, b: str) -> float | None:
    ca, cb = ac.parse_css_rgb(a), ac.parse_css_rgb(b)
    if ca is None or cb is None:
        return None
    return ac.delta_e(ac.srgb_to_lab(ca[:3]), ac.srgb_to_lab(cb[:3]))


def screen_problems(name: str, s: dict) -> list[str]:
    out = []
    for a in ACTIONS:
        n = s["counts"].get(a, 0)
        if n != 1:
            out.append(f"(1) {name}: data-action=\"{a}\" appears {n} times, must be 1")
    if s["themeText"] is not None and s["themeText"] > THEME_TEXT_MAX:
        out.append(f"(2) {name}: theme control shows {s['themeText']} characters, max {THEME_TEXT_MAX}")
    if not s["hasHeader"]:
        out.append(f"(3) {name}: no header element holds the utility buttons")
    if not s["hasActive"]:
        out.append(f"(3) {name}: no active sidebar item to take the accent colour from")
    btns = [b for b in s["buttons"] if b["inHeader"]]
    if not btns:
        out.append(f"(3) {name}: no visible header utility button")
    if btns and s["hasActive"]:
        first = btns[0]["border"]
        for b in btns:
            d = colour_de(b["border"], first)
            if d is None or d > OUTLINE_DE_MAX:
                out.append(f"(3) {name}: {b['action']} outline {b['border']} differs from {first}")
                break
        accents = [c for c in s["accent"] if ac.parse_css_rgb(c) and ac.parse_css_rgb(c)[3] > 0]
        matches = [colour_de(first, c) for c in accents]
        if accents and not any(d is not None and d <= OUTLINE_DE_MAX for d in matches):
            out.append(f"(3) {name}: utility outline {first} is not the active sidebar colour {accents[0]}")
    return out


def is_public(path: pathlib.Path) -> bool:
    root = sc.parse_html(path.read_text(encoding="utf-8"))
    return any("data-public" in n.attrs for n in root.iter() if n.tag in ("html", "body"))


def run(delivery: pathlib.Path) -> tuple[list[str], dict]:
    from playwright.sync_api import sync_playwright  # lazy

    files = [f for f in sorted((delivery / "screens").glob("*.html")) if not is_public(f)]
    problems: list[str] = []
    if not files:
        return ["(1) no signed-in screens found"], {"screens": 0}
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
        for f in files:
            page.goto(f.as_uri())
            page.evaluate("document.fonts.ready")
            problems += screen_problems(f.name, page.evaluate(SCAN_JS, list(ACTIONS)))
        b.close()
    return problems, {"screens": len(files)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("delivery")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    delivery = pathlib.Path(a.delivery).resolve()
    if not (delivery / "screens").is_dir():
        print(f"header_check: no screens/ in {delivery}", file=sys.stderr)
        return 2
    problems, stats = run(delivery)
    out = pathlib.Path(a.out) if a.out else ac.result_path(delivery, "AU4")
    res = ac.write_result(out, "AU4", "scripts/design_delivery/header_check.py", problems, ac.screens_digest(delivery / "screens"),
                          [json.dumps(stats)])
    print("\n".join(problems) or "AU4 pass: header controls once each, outlines match the sidebar accent")
    print(f"AU4 {'PASS' if res['pass'] else 'FAIL'} ({len(problems)} problem(s)) -> {out}")
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
