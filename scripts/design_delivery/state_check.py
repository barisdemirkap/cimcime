"""AU2 - E6 state matrix plus browser autofill (Playwright for the render). design-delivery.md E6, review AU2.

    uv run python scripts/design_delivery/state_check.py deliveries/<name> [--no-render] [--out <file>]

Inputs:
  self-check/states.json   {"forms": {"<form-id>": [...]}, "lists": {"<list-id>": [...]}}; every form must
                           list the six states empty, focus, filled, autofill, error, disabled; every list
                           the three states empty, loading, full.
  screens/*.html           the state shown on a screen is tagged: data-form="<id>" data-state="<state>" on an
                           element (a form), or data-list="<id>" data-state="<state>" (a list).
Checks:
  (1) every listed form and list has a tagged screen element for every state
  (2) the stylesheet (delivery *.css and each screen's inline <style>) has an input:-webkit-autofill rule
      whose selector list also names .is-autofilled
  (3) render (Playwright, default on): each screen with a data-state="autofill" input gets the class
      is-autofilled and is screenshotted; the four inner corners (2 px in) must be within dE76 2 of the
      centre sample, so the autofill background fills the field edge to edge (PM row 8).
Result: <delivery>/self-check/auto/AU2.json (or --out).
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import auto_common as ac  # noqa: E402
import self_check as sc  # noqa: E402

FORM_STATES = ["empty", "focus", "filled", "autofill", "error", "disabled"]
LIST_STATES = ["empty", "loading", "full"]
CORNER_DE_MAX = 2.0
INSET = 2
RULE = re.compile(r"([^{}]+)\{")
STYLE = re.compile(r"<style[^>]*>(.*?)</style>", re.S | re.I)


def tagged_states(screens: list[sc.Node], attr: str) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for root in screens:
        for n in root.iter():
            if attr in n.attrs and n.attrs.get("data-state"):
                out.setdefault(n.attrs[attr], set()).add(n.attrs["data-state"])
    return out


def check_matrix(states: dict, screens: list[sc.Node]) -> list[str]:
    problems = []
    forms = tagged_states(screens, "data-form")
    lists = tagged_states(screens, "data-list")
    for fid, listed in (states.get("forms") or {}).items():
        for s in FORM_STATES:
            if s not in listed:
                problems.append(f"(1) form {fid}: state '{s}' not listed in states.json")
        for s in FORM_STATES:
            if s not in forms.get(fid, set()):
                problems.append(f"(1) form {fid}: no screen shows state '{s}'")
    for lid, listed in (states.get("lists") or {}).items():
        for s in LIST_STATES:
            if s not in listed:
                problems.append(f"(1) list {lid}: state '{s}' not listed in states.json")
        for s in LIST_STATES:
            if s not in lists.get(lid, set()):
                problems.append(f"(1) list {lid}: no screen shows state '{s}'")
    if not states.get("forms") and not states.get("lists"):
        problems.append("(1) states.json lists no forms and no lists")
    return problems


def autofill_rule_problems(css_texts: list[str]) -> list[str]:
    """(2): one selector list must hold both input:-webkit-autofill and .is-autofilled."""
    for css in css_texts:
        for m in RULE.finditer(css):
            sel = m.group(1)
            if "-webkit-autofill" in sel and ".is-autofilled" in sel:
                return []
    return ["(2) no stylesheet rule shares 'input:-webkit-autofill' and '.is-autofilled' in one selector list"]


def corner_problems(w: int, h: int, rgba: bytes, label: str) -> list[str]:
    """(3): inner corners versus centre, dE76 <= CORNER_DE_MAX."""
    if w < 2 * INSET + 2 or h < 2 * INSET + 2:
        return [f"(3) {label}: autofill crop too small to sample ({w}x{h})"]
    centre = ac.srgb_to_lab(ac.pixel(rgba, w, w // 2, 3)[:3])
    out = []
    for name, (x, y) in {"top-left": (INSET, INSET), "top-right": (w - 1 - INSET, INSET),
                         "bottom-left": (INSET, h - 1 - INSET), "bottom-right": (w - 1 - INSET, h - 1 - INSET)}.items():
        de = ac.delta_e(ac.srgb_to_lab(ac.pixel(rgba, w, x, y)[:3]), centre)
        if de > CORNER_DE_MAX:
            out.append(f"(3) {label}: {name} corner differs from the centre by dE {de:.1f} (autofill does not fill the field)")
    return out


def render_problems(delivery: pathlib.Path, screens_dir: pathlib.Path) -> list[str]:
    from playwright.sync_api import sync_playwright  # lazy: only this check needs a browser

    problems = []
    targets = []
    for f in sorted(screens_dir.glob("*.html")):
        if 'data-state="autofill"' in f.read_text(encoding="utf-8"):
            targets.append(f)
    if not targets:
        return ["(3) no screen carries data-state=\"autofill\""]
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
        for f in targets:
            page.goto(f.as_uri())
            page.evaluate("document.fonts.ready")
            page.evaluate("""() => document.querySelectorAll('[data-state="autofill"] input')
                .forEach(e => e.classList.add('is-autofilled'))""")
            loc = page.locator('[data-state="autofill"] input').first
            png = pathlib.Path(tmp) / (f.stem + ".png")
            loc.screenshot(path=str(png))
            w, h, rgba = ac.decode_png(png.read_bytes())
            problems += corner_problems(w, h, rgba, f.name)
        b.close()
    return problems


def run(delivery: pathlib.Path, render: bool) -> tuple[list[str], dict]:
    screens_dir = delivery / "screens"
    sj = delivery / "self-check" / "states.json"
    states = ac.load_result(sj) if sj.is_file() else None
    if states is None:
        return ["(1) self-check/states.json missing or unreadable"], {}
    roots = [sc.parse_html(f.read_text(encoding="utf-8")) for f in sorted(screens_dir.glob("*.html"))]
    problems = check_matrix(states, roots)
    css = [f.read_text(encoding="utf-8", errors="replace") for f in sorted(delivery.glob("*.css"))]
    for root in roots:
        for n in root.iter():
            if n.tag == "style" and n.children:
                css.append("".join(c for c in n.children if isinstance(c, str)))
    problems += autofill_rule_problems(css)
    if render:
        problems += render_problems(delivery, screens_dir)
    return problems, {"forms": len(states.get("forms") or {}), "lists": len(states.get("lists") or {}),
                      "rendered": render}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("delivery")
    ap.add_argument("--no-render", action="store_true", help="skip the Playwright autofill render (3)")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    delivery = pathlib.Path(a.delivery).resolve()
    if not (delivery / "screens").is_dir():
        print(f"state_check: no screens/ in {delivery}", file=sys.stderr)
        return 2
    problems, stats = run(delivery, render=not a.no_render)
    out = pathlib.Path(a.out) if a.out else ac.result_path(delivery, "AU2")
    res = ac.write_result(out, "AU2", "scripts/design_delivery/state_check.py", problems, ac.screens_digest(delivery / "screens"),
                          [json.dumps(stats)])
    print("\n".join(problems) or "AU2 pass: state matrix complete, autofill fills the field")
    print(f"AU2 {'PASS' if res['pass'] else 'FAIL'} ({len(problems)} problem(s)) -> {out}")
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
