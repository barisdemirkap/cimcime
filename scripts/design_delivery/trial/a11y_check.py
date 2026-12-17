#!/usr/bin/env python3
"""Rubric criterion 3: accessibility measurements for a delivery.

Usage: python a11y_check.py deliveries/<name> [--axe /path/to/axe.min.js] [--out <dir>/rubric-raw/a11y.json]

  3a axe-core   : axe.run on every screens/*.html at 360 and 1280 px. axe is injected from a LOCAL file only
                  (--axe, $AXE_JS, then ./node_modules/axe-core/axe.min.js). Nothing is downloaded. If no copy exists the result is
                  "not measured: no local axe-core".
  3b contrast   : every visible text node's colour vs. the effective background (computed styles, alpha
                  composited through ancestors, opacity applied). WCAG 2.2 AA: 4.5:1, or 3:1 for large text
                  (>=24px, or >=18.66px and bold). Text over gradients/images or disabled controls is counted
                  as 'unmeasurable'/'exempt' and excluded from the share.
  3c stress     : on every screen in every language (tr, en) at 360/768/1280 px: horizontal page overflow,
                  elements wider than the viewport, clipped text (overflow hidden/clip with scroll size larger
                  than box), ellipsis/line-clamp truncation, text spilling out of its own box.
"""
import argparse, collections, json, os, pathlib, re, subprocess, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from _common import *
def sync_playwright():
    from playwright.sync_api import sync_playwright as _sp  # lazy: only the browser run needs it
    return _sp()
import auto_common as ac

AXE_VIEWPORTS = (360, 1280)
CONTAINER_VIEWPORT = 360          # AU3: containers are measured at 360 px (design-delivery.md E7 replaced by AU3)
REQUIRED_THEMES = ("light", "dark")  # AU7: every theme must be measured with 0 failing pairs
MIN_TEXT_INSET = 8                # AU3: text at least 8 px inside the container's border box
KNOWN_AXE = ["node_modules/axe-core/axe.min.js"]  # relative to the working directory; axe-core is not vendored


def find_axe(explicit):
    cands = [explicit, os.environ.get("AXE_JS")] + KNOWN_AXE
    for c in cands:
        if c and pathlib.Path(c).expanduser().is_file():
            return pathlib.Path(c).expanduser().resolve()
    return None


CONTRAST_JS = r"""
() => {
  const parse = c => { const m = c.match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(/[,/ ]+/).filter(Boolean).map(parseFloat); return {r:p[0],g:p[1],b:p[2],a:p.length>3?p[3]:1}; };
  const lum = c => { const f = v => { v/=255; return v<=0.03928? v/12.92 : Math.pow((v+0.055)/1.055,2.4); }; return 0.2126*f(c.r)+0.7152*f(c.g)+0.0722*f(c.b); };
  const ratio = (a,b) => { const l1=lum(a), l2=lum(b); return (Math.max(l1,l2)+0.05)/(Math.min(l1,l2)+0.05); };
  const over = (top, bot) => { const a = top.a + bot.a*(1-top.a); if (a === 0) return {r:0,g:0,b:0,a:0};
    return {r:(top.r*top.a+bot.r*bot.a*(1-top.a))/a, g:(top.g*top.a+bot.g*bot.a*(1-top.a))/a, b:(top.b*top.a+bot.b*bot.a*(1-top.a))/a, a}; };
  const opacityOf = el => { let o = 1; for (let e = el; e; e = e.parentElement) o *= parseFloat(getComputedStyle(e).opacity); return o; };
  // effective background: composite every ancestor background from the root down; null if an image/gradient is hit
  const bgOf = el => {
    const chain = []; for (let e = el; e; e = e.parentElement) chain.push(e);
    let acc = {r:255,g:255,b:255,a:1};  // canvas default white
    for (const e of chain.reverse()) {
      const cs = getComputedStyle(e);
      if (cs.backgroundImage !== 'none') return null;
      const c = parse(cs.backgroundColor); if (c && c.a > 0) acc = over(c, acc);
    }
    return acc;
  };
  const out = {items: []};
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const seen = new Set();
  while (walker.nextNode()) {
    const t = walker.currentNode; const txt = t.textContent.trim(); if (!txt) continue;
    const el = t.parentElement; const cs = getComputedStyle(el);
    if (['SCRIPT','STYLE','NOSCRIPT'].includes(el.tagName)) continue;
    const range = document.createRange(); range.selectNodeContents(t); const r = range.getBoundingClientRect();
    if (cs.display === 'none' || cs.visibility === 'hidden' || r.width <= 1 || r.height <= 1) continue;
    if (el.closest('svg')) continue;
    const disabled = !!el.closest(':disabled, [aria-disabled="true"]');
    const size = parseFloat(cs.fontSize), bold = parseInt(cs.fontWeight) >= 700;
    const need = (size >= 24 || (bold && size >= 18.66)) ? 3 : 4.5;
    const fg0 = parse(cs.color); const bg = bgOf(el);
    let status, rat = null, fgs = null, bgs = null;
    if (disabled) status = 'exempt_disabled';
    else if (!bg || !fg0) status = 'unmeasurable';
    else { const fg = over({...fg0, a: fg0.a*opacityOf(el)}, bg); rat = ratio(fg, {...bg, a: 1});
      status = rat + 1e-9 >= need ? 'pass' : 'fail';
      fgs = `rgb(${Math.round(fg.r)}, ${Math.round(fg.g)}, ${Math.round(fg.b)})`; bgs = `rgb(${Math.round(bg.r)}, ${Math.round(bg.g)}, ${Math.round(bg.b)})`; }
    out.items.push({status, ratio: rat === null ? null : Math.round(rat*100)/100, need, size, bold, fg: fgs, bg: bgs, text: txt.slice(0, 40),
      sel: el.tagName.toLowerCase() + (el.className && typeof el.className === 'string' ? '.' + el.className.trim().split(/\s+/).join('.') : '')});
  }
  return out;
}
"""

STRESS_JS = r"""
() => {
  const vw = window.innerWidth;
  const out = {docOverflowX: document.documentElement.scrollWidth > vw, scrollWidth: document.documentElement.scrollWidth, viewport: vw,
               wide: [], clipped: [], truncated: [], spill: []};
  const label = el => el.tagName.toLowerCase() + (typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/).join('.') : '');
  const inScroller = el => { for (let e = el.parentElement; e && e !== document.body; e = e.parentElement) { const o = getComputedStyle(e); if (['auto','scroll'].includes(o.overflowX)) return true; } return false; };
  const hasText = el => (el.innerText || '').trim().length > 0;
  for (const el of document.body.querySelectorAll('*')) {
    if (el.closest('svg')) continue;
    const cs = getComputedStyle(el); if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    if (el.closest('.sr-only, .skip')) continue;
    const r = el.getBoundingClientRect(); if (r.width <= 1 || r.height <= 1) continue;
    if ((r.right > vw + 1 || r.left < -1) && !inScroller(el) && cs.position !== 'fixed')
      out.wide.push({el: label(el), left: Math.round(r.left), right: Math.round(r.right), text: (el.innerText||'').trim().slice(0, 40)});
    const clipX = ['hidden','clip'].includes(cs.overflowX), clipY = ['hidden','clip'].includes(cs.overflowY);
    if ((clipX && el.scrollWidth > el.clientWidth + 1) || (clipY && el.scrollHeight > el.clientHeight + 1)) {
      if (hasText(el)) out.clipped.push({el: label(el), scrollW: el.scrollWidth, clientW: el.clientWidth, scrollH: el.scrollHeight, clientH: el.clientHeight, text: el.innerText.trim().slice(0, 40)});
    }
    if (cs.textOverflow === 'ellipsis' && el.scrollWidth > el.clientWidth + 1) out.truncated.push({el: label(el), kind: 'ellipsis', text: el.innerText.trim().slice(0, 40)});
    if ((cs.webkitLineClamp && cs.webkitLineClamp !== 'none') && el.scrollHeight > el.clientHeight + 1) out.truncated.push({el: label(el), kind: 'line-clamp', text: el.innerText.trim().slice(0, 40)});
    // text spilling out of its own box (overflow visible): a text node's rects beyond the element's box
    if (!clipX && [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim())) {
      for (const n of el.childNodes) { if (n.nodeType !== 3 || !n.textContent.trim()) continue;
        const rg = document.createRange(); rg.selectNodeContents(n); const t = rg.getBoundingClientRect();
        if (t.right > r.right + 1.5 || t.left < r.left - 1.5) { out.spill.push({el: label(el), textRight: Math.round(t.right), boxRight: Math.round(r.right), text: n.textContent.trim().slice(0, 40)}); break; } }
    }
  }
  return out;
}
"""


CONTAINER_JS = r"""
() => {
  const out = [];
  for (const el of document.querySelectorAll('.card, .notice, .info, [role=note], [role=alert], [data-container]')) {
    const cs = getComputedStyle(el); const r = el.getBoundingClientRect();
    if (cs.display === 'none' || r.width <= 1 || r.height <= 1) continue;
    const pad = {top: parseFloat(cs.paddingTop), right: parseFloat(cs.paddingRight), bottom: parseFloat(cs.paddingBottom), left: parseFloat(cs.paddingLeft)};
    const texts = [];
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const t = walker.currentNode; if (!t.textContent.trim()) continue;
      const pe = t.parentElement; if (!pe || pe.closest('svg, .sr-only')) continue;
      const rg = document.createRange(); rg.selectNodeContents(t); const tr = rg.getBoundingClientRect();
      if (tr.width <= 0 || tr.height <= 0) continue;
      texts.push({text: t.textContent.trim().slice(0, 40), fontSize: parseFloat(getComputedStyle(pe).fontSize),
        inset: {top: tr.top - r.top, right: r.right - tr.right, bottom: r.bottom - tr.bottom, left: tr.left - r.left}});
    }
    out.push({el: el.tagName.toLowerCase() + (typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/).join('.') : ''), pad, texts});
  }
  return out;
}
"""


def token_px(v):
    """'12px' -> 12.0, '0.75rem' -> 12.0 (16 px root), 12 -> 12.0; anything else None."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    m = re.fullmatch(r"\s*(-?[\d.]+)\s*(px|rem)?\s*", str(v))
    if not m:
        return None
    n = float(m.group(1))
    return n * 16 if m.group(2) == "rem" else n


def spacing_and_body(tokens):
    """Spacing values (px) and the body text size (px) from the flattened tokens.json."""
    spacing = [token_px(v) for k, v in tokens.items() if re.search(r"(^|\.)(space|spacing)", k) and token_px(v) is not None]
    body = next((token_px(v) for k, v in sorted(tokens.items())
                 if "body" in k and re.search(r"size|font|type", k) and token_px(v) is not None), None)
    if body is None:  # T-shirt scale: font-size.md is the body size
        body = next((token_px(v) for k, v in sorted(tokens.items())
                     if re.search(r"(^|\.)font-?size\.md$", k) and token_px(v) is not None), None)
    return spacing, body


def container_problems(containers, spacing, body, min_inset=MIN_TEXT_INSET):
    """AU3 rules on the 360 px measurements: padding is a spacing token, at least the smallest one above 0;
    text is at least the body size; text sits at least min_inset px inside the border box."""
    problems = []
    if not spacing:
        return ["(AU3) tokens.json has no spacing tokens (space.* or spacing.*)"]
    if body is None:
        return ["(AU3) tokens.json has no body text size token"]
    smallest = min(v for v in spacing if v > 0)
    for screen, items in sorted(containers.items()):
        for c in items:
            for side, v in c["pad"].items():
                if v + 0.01 < smallest:
                    problems.append(f"(AU3) {screen}: {c['el']} padding-{side} {v:g}px is under the smallest spacing token {smallest:g}px")
                elif not any(abs(v - s) < 0.5 for s in spacing):
                    problems.append(f"(AU3) {screen}: {c['el']} padding-{side} {v:g}px is not a spacing token")
            for t in c["texts"]:
                if t["fontSize"] + 0.01 < body:
                    problems.append(f"(AU3) {screen}: '{t['text']}' is {t['fontSize']:g}px, under the body size {body:g}px")
                low = min(t["inset"].values())
                if low + 0.01 < min_inset:
                    problems.append(f"(AU3) {screen}: '{t['text']}' sits {low:.1f}px from the container edge (min {min_inset})")
    return problems


def theme_of(name):
    return "dark" if re.search(r"-dark\.[a-z]{2}\.html$", name) else "light"


def theme_summary(items, screen_names):
    """Per theme: screens, measured text nodes, failing text nodes (AU7)."""
    out = {}
    for n in screen_names:
        out.setdefault(theme_of(n), {"screens": 0, "measured": 0, "failing": 0, "failing_examples": []})["screens"] += 1
    for i in items:
        t = out.setdefault(theme_of(i["screen"]), {"screens": 0, "measured": 0, "failing": 0, "failing_examples": []})
        if i["status"] in ("pass", "fail"):
            t["measured"] += 1
        if i["status"] == "fail":
            t["failing"] += 1
            if len(t["failing_examples"]) < 5:
                t["failing_examples"].append(f"{i['screen']} {i['sel']} {i['fg']} on {i['bg']} = {i['ratio']}:1 (need {i['need']})")
    return out


def theme_problems(by_width, required=REQUIRED_THEMES):
    """AU7: every required theme has screens and measured text, and 0 failing text nodes at every width."""
    problems = []
    for w, themes in sorted(by_width.items()):
        for th in required:
            t = themes.get(th)
            if not t or t["screens"] == 0:
                problems.append(f"(AU7) @{w}: no {th} screens to measure")
            elif t["measured"] == 0:
                problems.append(f"(AU7) @{w}: {th} theme has no measurable text")
            if t and t["failing"]:
                problems.append(f"(AU7) @{w}: {th} theme has {t['failing']} failing text node(s): " + "; ".join(t["failing_examples"][:3]))
    return problems


def run_axe(page, axe_src):
    page.evaluate(axe_src)
    return page.evaluate("""async () => { const r = await axe.run(document, {resultTypes: ['violations','incomplete']});
      const slim = x => ({id: x.id, impact: x.impact, tags: x.tags.filter(t => /^wcag|best-practice/.test(t)), help: x.help,
        nodes: x.nodes.length, targets: x.nodes.slice(0, 5).map(n => n.target.join(' '))});
      return {version: axe.version, violations: r.violations.map(slim), incomplete: r.incomplete.map(slim)}; }""")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("delivery"); ap.add_argument("--axe"); ap.add_argument("--out")
    a = ap.parse_args()
    d = delivery_dir(a.delivery); files = screen_files(d)
    axe_path = find_axe(a.axe)
    axe_src = axe_path.read_text(encoding="utf-8") if axe_path else None
    out = {"delivery": d.name, "screens": len(files),
           "axe": {"measured": bool(axe_path), "path": str(axe_path) if axe_path else None,
                   "sha256": sha256(axe_path) if axe_path else None,
                   "note": None if axe_path else "not measured: no local axe-core"},
           "contrast": {}, "stress": {}}
    axe_runs = {}
    containers, by_theme = {}, {}
    tokens = flatten_tokens(json.loads((d / "tokens.json").read_text(encoding="utf-8")))
    with sync_playwright() as p:
        b = p.chromium.launch()
        for width, height in VIEWPORTS.items():
            ctx = b.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
            page = ctx.new_page()
            c_items, c_per, s_per = [], {}, {}
            for f in files:
                page.goto(f.as_uri()); page.evaluate("document.fonts.ready")
                items = page.evaluate(CONTRAST_JS)["items"]
                for i in items: i["screen"] = f.name
                c_items += items
                cnt = collections.Counter(i["status"] for i in items)
                c_per[f.name] = dict(cnt)
                s_per[f.name] = page.evaluate(STRESS_JS)
                if width == CONTAINER_VIEWPORT:
                    containers[f.name] = page.evaluate(CONTAINER_JS)
                if axe_src and width in AXE_VIEWPORTS:
                    axe_runs.setdefault(str(width), {})[f.name] = run_axe(page, axe_src)
            cnt = collections.Counter(i["status"] for i in c_items)
            measured = cnt["pass"] + cnt["fail"]
            pairs = {}
            for i in c_items:
                if i["status"] in ("pass", "fail"):
                    pairs.setdefault((i["fg"], i["bg"], i["need"]), i)
            pair_fail = [v for v in pairs.values() if v["status"] == "fail"]
            fails = collections.Counter((i["fg"], i["bg"], i["need"], i["ratio"], i["sel"]) for i in c_items if i["status"] == "fail")
            by_theme[str(width)] = theme_summary(c_items, [f.name for f in files])
            out["contrast"][str(width)] = {
                "text_nodes": dict(cnt), "measured": measured,
                "share_passing_AA_text_nodes": round(cnt["pass"] / measured, 4) if measured else None,
                "distinct_pairs_measured": len(pairs), "distinct_pairs_failing": len(pair_fail),
                "share_passing_AA_distinct_pairs": round(1 - len(pair_fail) / len(pairs), 4) if pairs else None,
                "failing_examples": [{"fg": k[0], "bg": k[1], "need": k[2], "ratio": k[3], "selector": k[4], "count": n} for k, n in fails.most_common(30)],
                "unmeasurable_examples": sorted({(i["screen"], i["sel"]) for i in c_items if i["status"] == "unmeasurable"})[:20],
                "per_screen": c_per}
            lang_sum = {}
            for lang in ("tr", "en"):
                sc = {n: v for n, v in s_per.items() if lang_of(pathlib.Path(n)) == lang}
                lang_sum[lang] = {
                    "screens": len(sc),
                    "screens_with_doc_overflow_x": sorted(n for n, v in sc.items() if v["docOverflowX"]),
                    "screens_with_wide_elements": sorted(n for n, v in sc.items() if v["wide"]),
                    "screens_with_clipped_text": sorted(n for n, v in sc.items() if v["clipped"]),
                    "screens_with_truncated_text": sorted(n for n, v in sc.items() if v["truncated"]),
                    "screens_with_text_spill": sorted(n for n, v in sc.items() if v["spill"]),
                    "screens_with_any_issue": sorted(n for n, v in sc.items() if v["docOverflowX"] or v["wide"] or v["clipped"] or v["truncated"] or v["spill"]),
                }
            out["stress"][str(width)] = {"summary": lang_sum, "per_screen": s_per}
            ctx.close()
        b.close()
    if axe_src:
        summ = {}
        for w, runs in axe_runs.items():
            by_rule = collections.defaultdict(lambda: {"screens": 0, "nodes": 0, "impact": None, "tags": [], "help": None})
            for name, r in runs.items():
                for v in r["violations"]:
                    e = by_rule[v["id"]]; e["screens"] += 1; e["nodes"] += v["nodes"]; e["impact"] = v["impact"]; e["tags"] = v["tags"]; e["help"] = v["help"]
            summ[w] = {"axe_version": next(iter(runs.values()))["version"], "screens_run": len(runs),
                       "screens_with_violations": sum(1 for r in runs.values() if r["violations"]),
                       "total_violation_rules_instances": sum(len(r["violations"]) for r in runs.values()),
                       "total_violating_nodes": sum(v["nodes"] for r in runs.values() for v in r["violations"]),
                       "distinct_rules": len(by_rule), "by_rule": dict(by_rule),
                       "incomplete_needs_review_total": sum(len(r["incomplete"]) for r in runs.values())}
        out["axe"]["summary"] = summ
        out["axe"]["runs"] = axe_runs
    digest = ac.screens_digest(d / "screens")
    spacing, body = spacing_and_body(tokens)
    a3 = container_problems(containers, spacing, body)
    a7 = theme_problems(by_theme)
    out_a3 = ac.write_result(ac.result_path(d, "AU3"), "AU3", "scripts/design_delivery/trial/a11y_check.py", a3, digest,
                             [f"containers measured at {CONTAINER_VIEWPORT}px on {len(containers)} screens"])
    out_a7 = ac.write_result(ac.result_path(d, "AU7"), "AU7", "scripts/design_delivery/trial/a11y_check.py", a7, digest,
                             [f"themes {', '.join(REQUIRED_THEMES)} measured per width"])
    out["auto"] = {"AU3": out_a3["pass"], "AU7": out_a7["pass"]}
    out["contrast_by_theme"] = by_theme
    write_json(a.out or d / "rubric-raw" / "a11y.json", out)
    print("AU3 " + ("PASS" if out_a3["pass"] else "FAIL") + f" ({len(a3)} problem(s)); AU7 " + ("PASS" if out_a7["pass"] else "FAIL") + f" ({len(a7)} problem(s))")
    print("axe:", out["axe"]["note"] or {w: {k: v for k, v in s.items() if k != "by_rule"} for w, s in out["axe"]["summary"].items()})
    for w, c in out["contrast"].items():
        print(f"contrast @{w}: text nodes {c['text_nodes']} pass-share={c['share_passing_AA_text_nodes']}; distinct pairs {c['distinct_pairs_measured']} failing {c['distinct_pairs_failing']}")
    for w, s in out["stress"].items():
        for lang, v in s["summary"].items():
            print(f"stress @{w} {lang}: {len(v['screens_with_any_issue'])}/{v['screens']} screens with issues "
                  f"(overflowX {len(v['screens_with_doc_overflow_x'])}, wide {len(v['screens_with_wide_elements'])}, clipped {len(v['screens_with_clipped_text'])}, truncated {len(v['screens_with_truncated_text'])}, spill {len(v['screens_with_text_spill'])})")


if __name__ == "__main__":
    main()
