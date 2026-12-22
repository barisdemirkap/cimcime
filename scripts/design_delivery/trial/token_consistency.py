#!/usr/bin/env python3
"""Rubric criterion 2: token and component consistency for a delivery.

Usage: python token_consistency.py deliveries/<name> [--out deliveries/<name>/rubric-raw/token_consistency.json]

Three measurements (all offline, deterministic):
  A. static   : every colour / spacing / radius / type value written in the CSS the screens load
                (<link> stylesheets, <style> blocks) and in inline style="" attributes. A value counts as
                'token' if it is var(--x) with --x defined in theme.css, 'literal_token' if it is a literal
                equal to a tokens.json value, 'exempt' for neutral values (0, auto, %, keywords, unitless
                multipliers), otherwise 'raw'. Stylesheets are counted once; inline styles per screen.
  B. computed : Playwright computed styles of every visible element on every screen (360/768/1280):
                colour, background, border colour, font-size/weight/family/line-height, padding, gap, radius.
                Share of values that equal a tokens.json value (value-level, however it was written).
  C. component: elements with the same tag + class list (+ state attributes) used on >=2 screens must have an
                identical token-relevant computed-style signature on each.
share = (token + literal_token) / (token + literal_token + raw); exempt values are excluded and reported.
"""
import argparse, collections, json, pathlib, re, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from _common import *
def sync_playwright():
    from playwright.sync_api import sync_playwright as _sp  # lazy: only the browser run needs it
    return _sp()

CAT_PROPS = {
    "color": re.compile(r"^(color|background|background-color|border(-(top|right|bottom|left))?(-color)?|outline(-color)?|fill|stroke|caret-color|accent-color|text-decoration-color|box-shadow)$"),
    "spacing": re.compile(r"^(margin|padding)(-(top|right|bottom|left|inline|block)(-(start|end))?)?$|^(gap|row-gap|column-gap)$"),
    "radius": re.compile(r"^border(-(top|bottom|start|end)-(left|right|start|end))?-radius$"),
    "type": re.compile(r"^(font|font-size|font-family|font-weight|line-height|letter-spacing)$"),
}
HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")
FUNC_COLOR = re.compile(r"\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\([^)]*\)")
NAMED = {"white", "black", "red", "green", "blue", "gray", "grey", "yellow", "orange", "purple", "silver", "navy", "teal"}
LEN = re.compile(r"(?<![\w#.-])-?\d*\.?\d+(?:px|rem|em|pt|vh|vw|ch)\b")
NEUTRAL = {"0", "auto", "inherit", "initial", "unset", "none", "normal", "currentcolor", "transparent", "revert",
           "solid", "dashed", "dotted", "double", "medium", "thin", "thick", "hidden"}


def split_top(s, sep):
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == sep and depth == 0:
            out.append(cur); cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    return out


def decls_from_css(css):
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):  # innermost blocks: declaration blocks, also inside @media
        sel = m.group(1).strip()
        if sel.startswith("@font-face"):
            continue
        for d in split_top(m.group(2), ";"):
            if ":" in d:
                p, v = d.split(":", 1)
                yield sel, p.strip().lower(), v.strip()


def norm_len(s):
    s = s.strip().lower()
    m = re.match(r"^(-?[\d.]+)(px|rem|em)$", s)
    if not m:
        return s
    n = float(m.group(1)) * (16 if m.group(2) in ("rem", "em") else 1)
    return f"{n:g}px"


class Tokens:
    def __init__(self, delivery):
        self.flat = flatten_tokens(json.loads((delivery / "tokens.json").read_text()))
        self.var_names = {"--" + k.replace(".", "-") for k in self.flat}
        theme = delivery / "theme.css"
        self.theme_text = theme.read_text() if theme.is_file() else ""
        self.theme_vars = set(re.findall(r"(--[\w-]+)\s*:", self.theme_text))
        pick = lambda *pre: {k: v for k, v in self.flat.items() if k.split(".")[0] in pre}
        self.colors = {hex_to_rgba(v) for v in pick("color").values()}
        self.color_hex = {v.lower() for v in pick("color").values()}
        self.lengths = {norm_len(v) for v in pick("space", "size", "border").values()}
        self.radii = {norm_len(v) for v in pick("radius").values()}
        self.sizes = {norm_len(v) for v in pick("font-size").values()}
        self.weights = {str(v) for v in pick("font-weight").values()}
        self.lh = {float(v) for v in pick("line-height").values()}
        self.fams = {re.sub(r"[\"'\s]", "", ",".join(v)).lower() for k, v in self.flat.items() if k.startswith("font.")}

    def theme_drift(self):
        got = set(self.theme_vars)
        return {"tokens_missing_from_theme": sorted(self.var_names - got),
                "theme_vars_not_in_tokens": sorted(got - self.var_names)}


def classify_value(cat, prop, val, T):
    """Return [(verdict, atom)] for every value atom in one declaration."""
    v = val.replace("!important", "").strip()
    low = v.lower()
    atoms = []
    for m in re.finditer(r"var\((--[\w-]+)", v):
        atoms.append(("token" if m.group(1) in T.theme_vars else "raw", "var(" + m.group(1) + ")"))
    rest = re.sub(r"var\([^()]*(?:\([^()]*\)[^()]*)*\)", " ", v)
    r = rest.strip()
    if cat == "color":
        for m in list(HEX.finditer(rest)) + list(FUNC_COLOR.finditer(rest)):
            atoms.append(("literal_token" if m.group(0).lower() in T.color_hex else "raw", m.group(0)))
        for w in re.findall(r"[a-z]+", FUNC_COLOR.sub(" ", rest.lower())):
            if w in NAMED:
                atoms.append(("raw", w))
    elif cat in ("spacing", "radius"):
        allowed = T.lengths if cat == "spacing" else T.radii
        for s in LEN.findall(rest):
            n = norm_len(s)
            atoms.append(("exempt", s) if n == "0px" else ("literal_token" if n in allowed else "raw", s))
    else:
        if prop == "font-size":
            for s in LEN.findall(rest):
                atoms.append(("literal_token" if norm_len(s) in T.sizes else "raw", s))
        elif prop == "font-weight" and r:
            atoms.append(("exempt" if r.lower() in NEUTRAL else ("literal_token" if r in T.weights else "raw"), r))
        elif prop == "line-height" and r:
            try:
                atoms.append(("literal_token" if float(r) in T.lh else "raw", r))
            except ValueError:
                atoms.append(("exempt" if r.lower() in NEUTRAL else "raw", r))
        elif prop == "font-family" and r:
            k = re.sub(r"[\"'\s]", "", r).lower()
            atoms.append(("literal_token" if k in T.fams else ("exempt" if k in NEUTRAL else "raw"), r))
        elif prop == "letter-spacing":
            for s in LEN.findall(rest):
                atoms.append(("exempt" if norm_len(s) == "0px" else "raw", s))
        elif prop == "font" and r:
            atoms.append(("raw", r))
    if not atoms:
        atoms.append(("exempt", low))
    return atoms


def category_of(prop):
    for c, rx in CAT_PROPS.items():
        if rx.match(prop):
            return c
    return None


def tally_items(items, T):
    t = {c: collections.Counter() for c in CAT_PROPS}
    raws = collections.Counter()
    for sel, prop, val in items:
        cat = category_of(prop)
        if not cat:
            continue
        for verdict, atom in classify_value(cat, prop, val, T):
            t[cat][verdict] += 1
            if verdict == "raw":
                raws[f"{cat}|{prop}: {atom}   [{sel[:40]}]"] += 1
    return t, raws


def static_scan(d, T, files):
    res = {"stylesheets": {}}
    sheets, style_blocks = set(), []
    for f in files:
        html = f.read_text(encoding="utf-8")
        for tag in re.findall(r"<link[^>]*>", html):
            if "stylesheet" in tag:
                m = re.search(r'href=["\']([^"\']+)', tag)
                if m and not m.group(1).startswith("http"):
                    sheets.add((f.parent / m.group(1)).resolve())
        for blk in re.findall(r"<style[^>]*>(.*?)</style>", html, flags=re.S):
            style_blocks.append((f.name, blk))
    all_raw = collections.Counter()
    tot = {c: collections.Counter() for c in CAT_PROPS}
    inl = {c: collections.Counter() for c in CAT_PROPS}
    for p in sorted(sheets):
        if p.name == "theme.css":
            continue  # the token definitions themselves
        t, raws = tally_items(decls_from_css(p.read_text(encoding="utf-8")), T)
        res["stylesheets"][str(p.relative_to(d))] = {c: dict(t[c]) for c in t}
        for c in t: tot[c].update(t[c])
        all_raw.update(raws)
    for name, blk in style_blocks:
        t, raws = tally_items(decls_from_css(blk), T)
        res["stylesheets"][f"<style> in {name}"] = {c: dict(t[c]) for c in t}
        for c in t: tot[c].update(t[c])
        all_raw.update(raws)
    n_inline = 0
    for f in files:
        items = []
        for sv in re.findall(r'style="([^"]*)"', f.read_text(encoding="utf-8")):
            n_inline += 1
            for dd in split_top(sv, ";"):
                if ":" in dd:
                    p, v = dd.split(":", 1)
                    if not p.strip().startswith("--"):  # custom props carry data (--t, --v), not styling
                        items.append(("inline", p.strip().lower(), v.strip()))
        t, raws = tally_items(items, T)
        for c in t: inl[c].update(t[c])
        all_raw.update({k + f" ({f.name})": n for k, n in raws.items()})
    comb = {}
    for c in CAT_PROPS:
        s = tot[c] + inl[c]
        ok = s["token"] + s["literal_token"]
        den = ok + s["raw"]
        comb[c] = {**dict(s), "share_resolving": round(ok / den, 4) if den else None}
    ok = sum(comb[c].get("token", 0) + comb[c].get("literal_token", 0) for c in comb)
    den = ok + sum(comb[c].get("raw", 0) for c in comb)
    res.update({"inline_style_attributes": n_inline,
                "stylesheet_totals": {c: dict(tot[c]) for c in tot},
                "inline_totals": {c: dict(inl[c]) for c in inl},
                "combined": comb, "overall_share_resolving": round(ok / den, 4) if den else None,
                "raw_examples": [{"what": k, "count": n} for k, n in all_raw.most_common(60)]})
    return res


COMPUTED_JS = r"""
() => {
  const props = ['color','backgroundColor','borderTopColor','borderRightColor','borderBottomColor','borderLeftColor',
    'fontSize','fontWeight','fontFamily','lineHeight','paddingTop','paddingRight','paddingBottom','paddingLeft',
    'rowGap','columnGap','borderTopLeftRadius','borderTopRightRadius','borderBottomRightRadius','borderBottomLeftRadius'];
  const out = [];
  for (const el of document.body.querySelectorAll('*')) {
    if (el.closest('svg') && el.tagName.toLowerCase() !== 'svg') continue;
    const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    if (r.width <= 1 || r.height <= 1) continue;  // sr-only and zero boxes
    const s = {};
    for (const p of props) s[p] = cs[p];
    for (const side of ['Top','Right','Bottom','Left']) { s['bw'+side] = cs['border'+side+'Width']; s['bs'+side] = cs['border'+side+'Style']; }
    s.ownText = [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    out.push({tag: el.tagName.toLowerCase(), cls: (el.getAttribute('class')||'').split(/\s+/).filter(Boolean),
      state: ['aria-current','aria-invalid','aria-pressed','aria-selected','aria-expanded','disabled','data-state'].filter(a => el.hasAttribute(a)).map(a => a+'='+el.getAttribute(a)),
      s});
  }
  return out;
}
"""


def parse_rgba(c):
    m = re.match(r"rgba?\(([^)]+)\)", c)
    if not m:
        return None
    p = [float(x) for x in re.split(r"[,/ ]+", m.group(1).strip()) if x]
    return (int(p[0]), int(p[1]), int(p[2]), round(p[3] if len(p) > 3 else 1.0, 2))


def px(s):
    try:
        return float(s.replace("px", ""))
    except ValueError:
        return None


def eval_element(e, T):
    """-> [(category, property, value, resolves_to_token)] for one element."""
    s = e["s"]; vals = []
    def col(prop, c):
        rgba = parse_rgba(c)
        if rgba and rgba[3] > 0:
            vals.append(("color", prop, c, rgba in T.colors))
    if s["ownText"]:
        col("color", s["color"])
    col("background-color", s["backgroundColor"])
    for side in ("Top", "Right", "Bottom", "Left"):
        if px(s["bw" + side]) and s["bs" + side] != "none":
            col("border-" + side.lower() + "-color", s["border" + side + "Color"])
        if px(s["padding" + side]):
            vals.append(("spacing", "padding-" + side.lower(), s["padding" + side], norm_len(s["padding" + side]) in T.lengths))
    for k in ("rowGap", "columnGap"):
        if s[k] != "normal" and px(s[k]):
            vals.append(("spacing", k, s[k], norm_len(s[k]) in T.lengths))
    for k in ("TopLeft", "TopRight", "BottomRight", "BottomLeft"):
        raw = s["border" + k + "Radius"].split(" ")[0]
        if px(raw):
            vals.append(("radius", "border-" + k + "-radius", raw, norm_len(raw) in T.radii))
    if s["ownText"]:
        vals.append(("type", "font-size", s["fontSize"], norm_len(s["fontSize"]) in T.sizes))
        vals.append(("type", "font-weight", s["fontWeight"], s["fontWeight"] in T.weights))
        fam = re.sub(r"[\"'\s]", "", s["fontFamily"]).lower()
        vals.append(("type", "font-family", s["fontFamily"], fam in T.fams))
        fs = px(s["fontSize"]); lh = s["lineHeight"]
        if lh == "normal" or not fs:
            vals.append(("type", "line-height", lh, False))
        else:
            ratio = px(lh) / fs
            vals.append(("type", "line-height", lh, any(abs(ratio - t) < 0.02 for t in T.lh)))
    return vals


SIG_KEYS = ["backgroundColor", "borderTop", "borderRight", "borderBottom", "borderLeft",
            "paddingTop", "paddingRight", "paddingBottom", "paddingLeft", "rowGap", "columnGap",
            "borderTopLeftRadius", "borderTopRightRadius", "borderBottomRightRadius", "borderBottomLeftRadius",
            "color", "fontSize", "fontWeight", "fontFamily", "lineHeight"]


def signature(s):
    """Token-relevant computed style. Text properties only where the element owns text (icons and wrappers inherit
    them by design); border colour only where a border is drawn; gap 'normal' counts as 0."""
    sig = [s["backgroundColor"]]
    for side in ("Top", "Right", "Bottom", "Left"):
        drawn = px(s["bw" + side]) and s["bs" + side] != "none"
        sig.append(f'{s["bw" + side]} {s["border" + side + "Color"]}' if drawn else "none")
    sig += [s["padding" + x] for x in ("Top", "Right", "Bottom", "Left")]
    sig += ["0px" if s[k] == "normal" else s[k] for k in ("rowGap", "columnGap")]
    sig += [s["border" + k + "Radius"] for k in ("TopLeft", "TopRight", "BottomRight", "BottomLeft")]
    sig += [s[k] for k in ("color", "fontSize", "fontWeight", "fontFamily", "lineHeight")] if s["ownText"] else [None] * 5
    return sig


def computed_scan(T, files, browser):
    result = {}
    for width, height in VIEWPORTS.items():
        ctx = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
        page = ctx.new_page()
        tally = {c: collections.Counter() for c in CAT_PROPS}
        raw_vals = collections.Counter()
        per_screen = {}
        comps = collections.defaultdict(lambda: collections.defaultdict(collections.Counter))  # key -> signature -> {file: n}
        for f in files:
            page.goto(f.as_uri()); page.evaluate("document.fonts.ready")
            st = collections.Counter()
            for e in page.evaluate(COMPUTED_JS):
                for cat, prop, val, ok in eval_element(e, T):
                    tally[cat]["ok" if ok else "raw"] += 1
                    st["ok" if ok else "raw"] += 1
                    if not ok:
                        raw_vals[f"{cat}|{prop}: {val}"] += 1
                if e["cls"]:
                    key = f'{e["tag"]}.{".".join(sorted(e["cls"]))}' + (" [" + ",".join(e["state"]) + "]" if e["state"] else "")
                    comps[key][json.dumps(signature(e["s"]))][f.name] += 1
            n = st["ok"] + st["raw"]
            per_screen[f.name] = {"ok": st["ok"], "raw": st["raw"], "share": round(st["ok"] / n, 4) if n else None}
        ctx.close()
        cat = {}
        for c in tally:
            n = tally[c]["ok"] + tally[c]["raw"]
            cat[c] = {**dict(tally[c]), "share_token_values": round(tally[c]["ok"] / n, 4) if n else None}
        ok = sum(tally[c]["ok"] for c in tally); den = ok + sum(tally[c]["raw"] for c in tally)
        multi, inconsistent, inst_total, inst_modal = 0, [], 0, 0
        for key, sigs in comps.items():
            files_with = {fn for s in sigs.values() for fn in s}
            if len(files_with) < 2:
                continue
            multi += 1
            inst_total += sum(sum(s.values()) for s in sigs.values())
            inst_modal += max(sum(s.values()) for s in sigs.values())
            if len(sigs) > 1:
                sl = [json.loads(s) for s in sigs]
                inconsistent.append({
                    "component": key, "screens": len(files_with), "distinct_style_signatures": len(sigs),
                    "differing_properties": [SIG_KEYS[i] for i in range(len(SIG_KEYS)) if len({x[i] for x in sl}) > 1],
                    "variants": [{"screens_sample": sorted(fs)[:3], "instances": sum(fs.values()),
                                  "values": {SIG_KEYS[i]: json.loads(s)[i] for i in range(len(SIG_KEYS)) if len({x[i] for x in sl}) > 1}}
                                 for s, fs in sigs.items()]})
        result[str(width)] = {
            "overall_share_token_values": round(ok / den, 4) if den else None, "values_measured": den,
            "by_category": cat, "per_screen": per_screen,
            "top_raw_values": [{"value": k, "count": n} for k, n in raw_vals.most_common(40)],
            "components": {"variants_on_2plus_screens": multi,
                           "consistent_variants": multi - len(inconsistent),
                           "share_consistent_variants": round((multi - len(inconsistent)) / multi, 4) if multi else None,
                           "instances_in_those_variants": inst_total, "instances_matching_modal_style": inst_modal,
                           "share_instances_matching_modal": round(inst_modal / inst_total, 4) if inst_total else None,
                           "inconsistent": sorted(inconsistent, key=lambda x: (-x["screens"], x["component"]))},
        }
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("delivery"); ap.add_argument("--out")
    a = ap.parse_args()
    d = delivery_dir(a.delivery); files = screen_files(d); T = Tokens(d)
    out = {"delivery": d.name, "screens": len(files), "tokens_json_sha256": sha256(d / "tokens.json"),
           "theme_drift": T.theme_drift(), "static": static_scan(d, T, files)}
    with sync_playwright() as p:
        b = p.chromium.launch()
        out["computed"] = computed_scan(T, files, b)
        b.close()
    write_json(a.out or d / "rubric-raw" / "token_consistency.json", out)
    s = out["static"]
    print("theme drift:", out["theme_drift"])
    print("static overall share resolving to tokens:", s["overall_share_resolving"])
    for c, v in s["combined"].items():
        print("  ", c, v)
    for w, v in out["computed"].items():
        c = v["components"]
        print(f"computed @{w}: share={v['overall_share_token_values']} n={v['values_measured']}; "
              f"component variants consistent={c['consistent_variants']}/{c['variants_on_2plus_screens']} instances={c['share_instances_matching_modal']}")


if __name__ == "__main__":
    main()
