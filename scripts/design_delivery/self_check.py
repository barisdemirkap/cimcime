"""Design self-check (docs/design-delivery.md step 5): mechanical checks on a rendered delivery.

Runs after the screens are rendered and before any review. Stdlib only; no network, no browser.

    uv run python scripts/design_delivery/self_check.py deliveries/<name> [--brief docs/trial/brief.md]
        [--token-report <json>] [--a11y-report <json>]

Reads, inside the delivery directory:
  data/fixtures.json        the single fixture: {"entities": {id: {field: value}}, "moments": {m: {id: {...}}}}
  self-check/trace.json     rules, brief lines that are not rules, out-of-scope terms (format in the doc)
  screens/*.html            annotated with data-entity / data-field / data-value / data-rule / data-moment
Writes self-check/checklist.md and self-check/checklist.json. Exit code 1 when any item fails;
a failed item fails the delivery.

Items:
  A1 one fixture file      data/fixtures.json exists, parses, and is the only JSON file under data/
  A2 bound values match    every data-entity/data-field value equals the fixture (for the screen's moment)
  A3 no unbound figures    every time, percent or degree figure on a screen sits inside a bound or
                           data-static element (a hard-coded figure is how one alert got two start times)
  B1 brief thresholds      every brief line with a threshold is traced to a rule or excused with a reason
  B2 rules fire            every rule matches at least one fixture entity, every match satisfies `then`
                           (so a sensor at 8% cannot sit without its warning), and a screen proves it
  C1 scope items traced    every item in the brief's "Out of scope" section has terms in every locale
  C2 no out-of-scope promise  no screen text contains an out-of-scope term, unless marked data-scope-ok
  D1 tokens                token report: static share 1.0, no theme drift, computed share >= 0.99
  D2 accessibility         a11y report: 0 axe violating nodes, 0 failing contrast pairs
  D3 truncation            a11y report: 0 screens with overflow, clipping, truncation or spill
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from html.parser import HTMLParser

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
SKIP_TEXT = {"script", "style", "template", "noscript"}
# Figures that must come from the fixture: clock times, percentages (tr "%8" and en "8%"), degrees.
FIGURE = re.compile(r"(?<![\d:])\d{1,2}:\d{2}(?![\d:])|%\s?\d+(?:[.,]\d+)?|\d+(?:[.,]\d+)?\s?%|\d+(?:[.,]\d+)?\s?°")
# Brief lines that state a threshold: a number with a unit, or a comparison word before a number.
THRESHOLD = re.compile(
    r"\d+(?:[.,]\d+)?\s?(?:%|°C|px|hours?|minutes?|seconds?)\b|\b(?:below|above|over|under|at least|at most)\s+\d",
    re.I,
)
OPS = {
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
    "in": lambda a, b: a in b,
}


# ---------- HTML ----------

class Node:
    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.parent, self.children = tag, attrs, parent, []

    def text(self) -> str:
        out = []
        for c in self.children:
            if isinstance(c, str):
                out.append(c)
            elif c.tag not in SKIP_TEXT:
                out.append(c.text())
        return " ".join(" ".join(out).split())

    def iter(self):
        yield self
        for c in self.children:
            if isinstance(c, Node):
                yield from c.iter()

    def ancestors(self):
        n = self
        while n is not None:
            yield n
            n = n.parent


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        n = Node(tag, {k: (v if v is not None else "") for k, v in attrs}, self.cur)
        self.cur.children.append(n)
        if tag not in VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.cur.children.append(Node(tag, {k: (v if v is not None else "") for k, v in attrs}, self.cur))

    def handle_endtag(self, tag):
        n = self.cur
        while n is not None and n.tag != tag:
            n = n.parent
        if n is not None and n.parent is not None:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.children.append(data)


def parse_html(text: str) -> Node:
    t = _Tree()
    t.feed(text)
    t.close()
    return t.root


def screen_moment(root: Node) -> str | None:
    for n in root.iter():
        if n.tag in ("html", "body") and n.attrs.get("data-moment"):
            return n.attrs["data-moment"]
    return None


def screen_lang(path: pathlib.Path, root: Node) -> str:
    for n in root.iter():
        if n.tag == "html" and n.attrs.get("lang"):
            return n.attrs["lang"].split("-")[0].lower()
    parts = path.name.split(".")
    return parts[-2].split("-")[0].lower() if len(parts) >= 3 else ""


def text_segments(root: Node):
    """(text, owning element) for every visible text run."""
    def walk(n):
        if n.tag in SKIP_TEXT or "hidden" in n.attrs:
            return
        for c in n.children:
            if isinstance(c, str):
                if c.strip():
                    yield c, n
            else:
                yield from walk(c)
    yield from walk(root)


# ---------- fixture ----------

def entities_at(fixture: dict, moment: str | None) -> dict:
    base = {k: dict(v) for k, v in fixture.get("entities", {}).items()}
    if moment:
        for eid, over in fixture.get("moments", {}).get(moment, {}).items():
            if isinstance(over, dict):
                base.setdefault(eid, {}).update(over)
    return base


def all_views(fixture: dict) -> dict:
    views = {None: entities_at(fixture, None)}
    for m in fixture.get("moments", {}):
        views[m] = entities_at(fixture, m)
    return views


def values_equal(fixture_value, shown: str) -> bool:
    if isinstance(fixture_value, bool):
        return str(fixture_value).lower() == shown.strip().lower()
    if isinstance(fixture_value, (int, float)):
        try:
            return float(shown.replace(",", ".")) == float(fixture_value)
        except ValueError:
            return False
    return str(fixture_value) == shown.strip()


def spellings(value) -> set[str]:
    s = str(value)
    if isinstance(value, float) and value == int(value):
        s = str(int(value))
    return {s, s.replace(".", ",")}


# ---------- checks ----------

class Result:
    def __init__(self, item, title):
        self.item, self.title, self.problems, self.notes = item, title, [], []

    @property
    def ok(self):
        return not self.problems

    def fail(self, msg):
        self.problems.append(msg)


def check_fixture(d: pathlib.Path):
    r = Result("A1", "One fixture file is the source of every figure")
    path = d / "data" / "fixtures.json"
    fixture = None
    if not path.is_file():
        r.fail("data/fixtures.json is missing")
    else:
        try:
            fixture = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            r.fail(f"data/fixtures.json does not parse: {e}")
        else:
            if not isinstance(fixture.get("entities"), dict) or not fixture["entities"]:
                r.fail("data/fixtures.json has no 'entities'")
                fixture = None
    others = sorted(p.relative_to(d).as_posix() for p in (d / "data").rglob("*.json")
                    if p.name != "fixtures.json") if (d / "data").is_dir() else []
    for o in others:
        r.fail(f"second data file {o}: every screen must read the one fixture")
    if fixture:
        r.notes.append(f"{len(fixture['entities'])} entities, moments: {sorted(fixture.get('moments', {})) or 'none'}")
    return r, fixture


def check_bindings(screens, fixture):
    a2 = Result("A2", "Every bound value equals the fixture on every screen")
    a3 = Result("A3", "No hard-coded figure (time, %, degrees) outside a bound element")
    if fixture is None:
        a2.fail("no fixture")
        a3.fail("no fixture")
        return a2, a3
    bound = 0
    for path, root in screens:
        moment = screen_moment(root)
        if moment and moment not in fixture.get("moments", {}):
            a2.fail(f"{path.name}: data-moment '{moment}' is not in the fixture")
            continue
        ents = entities_at(fixture, moment)
        for n in root.iter():
            eid, field = n.attrs.get("data-entity"), n.attrs.get("data-field")
            if eid is None or field is None:
                continue
            bound += 1
            if eid not in ents:
                a2.fail(f"{path.name}: entity '{eid}' is not in the fixture")
                continue
            if field not in ents[eid]:
                a2.fail(f"{path.name}: {eid}.{field} is not in the fixture")
                continue
            want, shown = ents[eid][field], n.text()
            if "data-value" in n.attrs:
                if not values_equal(want, n.attrs["data-value"]):
                    a2.fail(f"{path.name}: {eid}.{field} data-value '{n.attrs['data-value']}' != fixture '{want}'")
                elif not isinstance(want, str) or re.search(r"\d", str(want)):
                    if shown and not any(s in shown for s in spellings(want)):
                        a2.fail(f"{path.name}: {eid}.{field} shows '{shown}', fixture '{want}'")
            elif not any(s in shown for s in spellings(want)):
                a2.fail(f"{path.name}: {eid}.{field} shows '{shown}', fixture '{want}'")
        for text, client in text_segments(root):
            if any(("data-entity" in a.attrs and "data-field" in a.attrs) or "data-static" in a.attrs
                   for a in client.ancestors()):
                continue
            for m in FIGURE.finditer(text):
                a3.fail(f"{path.name}: '{m.group(0)}' in '{' '.join(text.split())[:60]}' is not bound to the fixture")
    a2.notes.append(f"{bound} bound values on {len(screens)} screens")
    return a2, a3


def _matches(entity: dict, when: dict) -> bool:
    if "type" in when and entity.get("type") != when["type"]:
        return False
    for c in when.get("all", []):
        if c["field"] not in entity:
            return False
        try:
            if not OPS[c["op"]](entity[c["field"]], c["value"]):
                return False
        except TypeError:
            return False
    return True


def _then_holds(eid: str, entity: dict, then: dict, view: dict) -> bool:
    if "field" in then and entity.get(then["field"]) not in then.get("in", []):
        return False
    if "exists" in then:
        ex = then["exists"]
        want = {k: (eid if v == "$id" else v) for k, v in ex.get("match", {}).items()}
        found = any((ex.get("type") is None or e.get("type") == ex["type"])
                    and all(e.get(k) == v for k, v in want.items()) for e in view.values())
        if not found:
            return False
    return True


def check_rules(screens, fixture, trace, brief_lines):
    b1 = Result("B1", "Every threshold line of the brief is traced to a rule")
    b2 = Result("B2", "Every rule fires in the fixture, is obeyed by every entity, and a screen proves it")
    rules = trace.get("rules", [])
    traced = {int(n) for r in rules for n in r.get("brief_lines", [])}
    excused = {int(k): v for k, v in trace.get("brief_lines_not_rules", {}).items()}
    if brief_lines is None:
        b1.fail("brief not found")
    else:
        hits = [i for i, line in enumerate(brief_lines, 1) if THRESHOLD.search(line)]
        for i in hits:
            if i not in traced and not str(excused.get(i, "")).strip():
                b1.fail(f"brief line {i} states a threshold but no rule traces it: '{brief_lines[i - 1].strip()[:80]}'")
        b1.notes.append(f"{len(hits)} threshold lines in the brief, {len(traced & set(hits))} traced to rules, "
                        f"{len(set(excused) & set(hits))} excused")
    if fixture is None:
        b2.fail("no fixture")
        return b1, b2
    if not rules:
        b2.fail("trace.json has no rules")
    views = all_views(fixture)
    proofs = {}
    for path, root in screens:
        m = screen_moment(root)
        for n in root.iter():
            if n.attrs.get("data-rule"):
                for rid in n.attrs["data-rule"].split():
                    proofs.setdefault(rid, []).append((path.name, m, n.attrs.get("data-entity")))
    for rule in rules:
        rid, when, then = rule.get("id", "?"), rule.get("when", {}), rule.get("then", {})
        fired = set()
        for m, view in views.items():
            for eid, ent in view.items():
                if _matches(ent, when):
                    fired.add((m, eid))
                    if not _then_holds(eid, ent, then, view):
                        where = f" at moment {m}" if m else ""
                        b2.fail(f"{rid}: {eid}{where} meets the condition but the fixture does not show {then}")
        if not fired:
            b2.fail(f"{rid}: no fixture entity meets the condition, so no screen can show it firing")
            continue
        proved = [p for p in proofs.get(rid, []) if (p[1], p[2]) in fired]
        if not proved:
            b2.fail(f"{rid}: no screen marks a firing entity with data-rule=\"{rid}\" data-entity=...")
        else:
            b2.notes.append(f"{rid}: fires for {len({e for _, e in fired})} entities, proved on {proved[0][0]}")
    return b1, b2


def out_of_scope_items(brief_lines):
    text, on = [], False
    for line in brief_lines:
        if line.startswith("## "):
            on = line.strip().lower() == "## out of scope"
            continue
        if on:
            text.append(line.strip())
    joined = " ".join(t for t in text if t).rstrip(".")
    return [p.strip().rstrip(".") for p in joined.split(",") if p.strip().rstrip(".")]


def _fold(s: str) -> str:
    return s.replace("İ", "i").replace("I", "ı").lower().replace("̇", "")


def check_scope(screens, trace, brief_lines):
    c1 = Result("C1", "Every out-of-scope item in the brief has terms to scan for, in every locale")
    c2 = Result("C2", "No screen promises anything out of scope")
    oos = trace.get("out_of_scope", [])
    langs = sorted({lang for _, _, lang in screens if lang})
    by_item = {_fold(o.get("item", "")): o for o in oos}
    if brief_lines is None:
        c1.fail("brief not found")
    else:
        items = out_of_scope_items(brief_lines)
        if not items:
            c1.fail("the brief has no '## Out of scope' section to trace")
        for it in items:
            o = by_item.get(_fold(it))
            if o is None:
                c1.fail(f"out-of-scope item '{it}' has no entry in trace.json")
                continue
            for lang in langs:
                if not o.get("terms", {}).get(lang):
                    c1.fail(f"out-of-scope item '{it}' has no {lang} terms")
        c1.notes.append(f"{len(items)} items, locales {langs}")
    for path, root, lang in screens:
        terms = [(o.get("item", ""), t) for o in oos for t in o.get("terms", {}).get(lang, [])]
        for shown, item, term in term_hits(root, terms):
            c2.fail(f"{path.name}: {shown} mentions '{term}' ({item})")
    return c1, c2


def term_hits(root, terms, ok_attr="data-scope-ok"):
    """Shared scanner (C2 and A5 forbidden terms): visible text and the attributes a user reads (placeholder,
    aria-label, title, alt) that mention a term. terms is [(label, term)]; a subtree marked ok_attr is skipped.
    Returns [(how the hit is shown, label, term)]."""
    hits = []
    for text, client in text_segments(root):
        if any(ok_attr in a.attrs for a in client.ancestors()):
            continue
        f = _fold(text)
        for label, term in terms:
            if re.search(r"(?<!\w)" + re.escape(_fold(term)), f):
                hits.append((f"'{' '.join(text.split())[:70]}'", label, term))
    for n in root.iter():
        for attr in ("placeholder", "aria-label", "title", "alt"):
            v = n.attrs.get(attr)
            if v and not any(ok_attr in a.attrs for a in n.ancestors()):
                for label, term in terms:
                    if re.search(r"(?<!\w)" + re.escape(_fold(term)), _fold(v)):
                        hits.append((f"{attr} '{v[:60]}'", label, term))
    return hits


def _load(path):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def check_tools(token_report, a11y_report, computed_min=0.99):
    d1 = Result("D1", "Tokens: every value resolves to a token")
    d2 = Result("D2", "Accessibility: no axe violation, no failing contrast pair")
    d3 = Result("D3", "Truncation: no overflow, clipping, truncation or spill in any locale or width")
    t = _load(token_report) if token_report else None
    if t is None:
        d1.fail(f"token report not found or unreadable: {token_report} (run scripts/design_delivery/trial/token_consistency.py)")
    else:
        share = t.get("static", {}).get("overall_share_resolving")
        if share != 1.0:
            d1.fail(f"static share {share}, needs 1.0; raw: {t.get('static', {}).get('raw_examples')}")
        drift = t.get("theme_drift", {})
        if any(drift.get(k) for k in drift):
            d1.fail(f"tokens.json and theme.css drift: {drift}")
        for w, c in sorted(t.get("computed", {}).items()):
            s = c.get("overall_share_token_values")
            if s is None or s < computed_min:
                d1.fail(f"computed share at {w}: {s}, needs >= {computed_min}")
    a = _load(a11y_report) if a11y_report else None
    if a is None:
        msg = f"a11y report not found or unreadable: {a11y_report} (run scripts/design_delivery/trial/a11y_check.py)"
        d2.fail(msg)
        d3.fail(msg)
        return d1, d2, d3
    axe = a.get("axe", {})
    if not axe.get("measured", True) or not axe.get("summary"):
        d2.fail("axe not measured")
    for w, s in sorted(axe.get("summary", {}).items()):
        if s.get("total_violating_nodes", 0):
            d2.fail(f"axe at {w}: {s['total_violating_nodes']} violating nodes {s.get('by_rule')}")
    for w, c in sorted(a.get("contrast", {}).items()):
        if c.get("distinct_pairs_failing", 0):
            d2.fail(f"contrast at {w}: {c['distinct_pairs_failing']} failing pairs")
    if not a.get("stress"):
        d3.fail("stress not measured")
    for w, s in sorted(a.get("stress", {}).items()):
        for lang, summ in sorted(s.get("summary", {}).items()):
            bad = summ.get("screens_with_any_issue", [])
            if bad:
                d3.fail(f"{lang} at {w}: {len(bad)} screens with issues, e.g. {bad[:3]}")
    return d1, d2, d3


# ---------- run ----------

def run(delivery, brief=None, token_report=None, a11y_report=None):
    d = pathlib.Path(delivery).resolve()
    trace = _load(d / "self-check" / "trace.json")
    results = []
    tr = Result("T0", "self-check/trace.json exists and parses")
    if trace is None:
        tr.fail("self-check/trace.json missing or unreadable")
        trace = {}
    results.append(tr)
    brief_path = pathlib.Path(brief) if brief else (d / trace["brief"] if trace.get("brief") else None)
    brief_lines = brief_path.read_text(encoding="utf-8").splitlines() if brief_path and brief_path.is_file() else None
    files = sorted((d / "screens").glob("*.html"))
    parsed = [(p, parse_html(p.read_text(encoding="utf-8"))) for p in files]
    if not parsed:
        tr.fail("no screens/*.html")
    a1, fixture = check_fixture(d)
    a2, a3 = check_bindings(parsed, fixture)
    b1, b2 = check_rules(parsed, fixture, trace, brief_lines)
    c1, c2 = check_scope([(p, r, screen_lang(p, r)) for p, r in parsed], trace, brief_lines)
    tok = token_report or d / "rubric-raw" / "token_consistency.json"
    a11 = a11y_report or d / "rubric-raw" / "a11y.json"
    results += [a1, a2, a3, b1, b2, c1, c2, *check_tools(tok, a11)]
    return results


def write_outputs(delivery, results):
    out = pathlib.Path(delivery) / "self-check"
    out.mkdir(parents=True, exist_ok=True)
    passed = all(r.ok for r in results)
    lines = ["# Design self-check", "",
             f"Generated by `scripts/design_delivery/self_check.py`. Result: **{'PASS' if passed else 'FAIL'}** "
             f"({sum(r.ok for r in results)} of {len(results)} items pass). Any FAIL fails the delivery.", "",
             "| Item | Check | Result | Detail |", "| --- | --- | --- | --- |"]
    for r in results:
        detail = "; ".join(r.problems[:5]) + (f"; ... {len(r.problems) - 5} more" if len(r.problems) > 5 else "")
        detail = detail or "; ".join(r.notes)
        lines.append(f"| {r.item} | {r.title} | {'PASS' if r.ok else 'FAIL'} | {detail.replace('|', '/')} |")
    problems = [f"- {r.item}: {p}" for r in results for p in r.problems]
    lines += ["", "## All problems", ""] + (problems or ["- none"])
    (out / "checklist.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "checklist.json").write_text(json.dumps(
        {"pass": passed, "items": [{"item": r.item, "title": r.title, "pass": r.ok, "problems": r.problems,
                                    "notes": r.notes} for r in results]}, indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8")
    return passed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("delivery")
    ap.add_argument("--brief", help="brief path (default: trace.json 'brief', relative to the delivery)")
    ap.add_argument("--token-report", help="default: <delivery>/rubric-raw/token_consistency.json")
    ap.add_argument("--a11y-report", help="default: <delivery>/rubric-raw/a11y.json")
    a = ap.parse_args(argv)
    results = run(a.delivery, a.brief, a.token_report, a.a11y_report)
    passed = write_outputs(a.delivery, results)
    for r in results:
        print(f"{'PASS' if r.ok else 'FAIL'} {r.item} {r.title}" + "".join(f"\n     - {p}" for p in r.problems[:10]))
    print("SELF-CHECK", "PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
