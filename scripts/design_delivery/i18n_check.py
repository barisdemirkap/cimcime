"""AU1 - E2 i18n completeness (stdlib, no browser). docs/design-delivery.md E2, review S1 and automation sketch AU1.

    uv run python scripts/design_delivery/i18n_check.py deliveries/<name> [--locales tr,en] [--themes light,dark]
        [--widths 360,768,1280] [--catalogues tr.json en.json] [--out <file>]

Screen names follow <screen>[-dark].<lang>.html and PNGs <screen>[-dark].<lang>.<width>.png.
Checks (pass = no problem):
  (a) every screen x theme x locale has an HTML file, and every HTML file has a PNG at every width
  (b) text on an English screen (visible text plus placeholder/aria-label/title/alt) has no Turkish letter
      and no word that occurs only on Turkish screens; the reverse for Turkish screens. Words inside
      data-name or translate="no" are names and are not counted.
  (c) with --catalogues TR.json EN.json (the build gate): every key of the Turkish catalogue exists in the
      English one, and no English value is identical to its Turkish value ("air temperature" bug, PM row 16)
Result: <delivery>/self-check/auto/AU1.json (or --out). Exit 1 on any problem.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import auto_common as ac  # noqa: E402
import self_check as sc  # noqa: E402

NAME = re.compile(r"^(?P<base>.+?)(?P<dark>-dark)?\.(?P<lang>[a-z]{2})\.html$")
TR_CHARS = re.compile(r"[çğıİöşüÇĞÖŞÜ]")
WORD = re.compile(r"[^\W\d_]+")
ATTRS = ("placeholder", "aria-label", "title", "alt")


def visible_strings(root) -> list[str]:
    """Visible text and user-read attributes, minus names (data-name, translate=no)."""
    out = []
    for text, client in sc.text_segments(root):
        if any(a.attrs.get("translate") == "no" or "data-name" in a.attrs for a in client.ancestors()):
            continue
        out.append(" ".join(text.split()))
    for n in root.iter():
        if n.attrs.get("translate") == "no" or "data-name" in n.attrs:
            continue
        for attr in ATTRS:
            if n.attrs.get(attr):
                out.append(n.attrs[attr])
    return out


def words(strings: list[str]) -> set[str]:
    return {w.lower() for s in strings for w in WORD.findall(s) if len(w) >= 3}


def flatten(d, prefix=""):
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flatten(v, key + "."))
        else:
            out[key] = v
    return out


def check_matrix(screens_dir: pathlib.Path, locales, themes, widths) -> tuple[list[str], dict]:
    problems = []
    files = {}
    for f in sorted(screens_dir.glob("*.html")):
        m = NAME.match(f.name)
        if not m:
            problems.append(f"(a) {f.name}: name is not <screen>[-dark].<lang>.html")
            continue
        theme = "dark" if m.group("dark") else "light"
        files[(m.group("base"), theme, m.group("lang"))] = f
    bases = sorted({b for b, _, _ in files})
    for b in bases:
        for theme in themes:
            for lang in locales:
                if (b, theme, lang) not in files:
                    problems.append(f"(a) {b} [{theme}] {lang}: HTML screen missing")
                    continue
                suffix = "-dark" if theme == "dark" else ""
                for w in widths:
                    png = screens_dir / f"{b}{suffix}.{lang}.{w}.png"
                    if not png.is_file():
                        problems.append(f"(a) {png.name}: PNG missing")
    return problems, {"screens": len(files), "bases": len(bases)}


def catalogue_words(path: pathlib.Path) -> set[str]:
    """Words of every string value in a catalogue. The vocabulary for the (b) word-leak check."""
    return words([str(v) for v in flatten(json.loads(path.read_text(encoding="utf-8"))).values()])


def check_text(screens_dir: pathlib.Path, locales, vocab: dict | None = None) -> tuple[list[str], dict]:
    """(b) Turkish letters on the second locale's screens; with vocab {locale: words} from the catalogues,
    also words that belong to the other locale only. Screen word lists are NOT used for the word check:
    a leaked word would appear in both locales' lists and never be flagged."""
    problems = []
    by_lang = {lang: [] for lang in locales}
    parsed = []
    for f in sorted(screens_dir.glob("*.html")):
        m = NAME.match(f.name)
        if not m or m.group("lang") not in by_lang:
            continue
        root = sc.parse_html(f.read_text(encoding="utf-8"))
        strings = visible_strings(root)
        by_lang[m.group("lang")].extend(strings)
        parsed.append((f, m.group("lang"), strings))
    if len(locales) != 2:
        return ["(b) word lists need exactly two locales"], {}
    a, b = locales
    only_a = only_b = set()
    if vocab is not None:
        only_a = vocab[a] - vocab[b]
        only_b = vocab[b] - vocab[a]
    for f, lang, strings in parsed:
        for s in strings:
            if lang == b and TR_CHARS.search(s):
                problems.append(f"(b) {f.name}: '{s[:60]}' has Turkish letters on a {lang} screen")
            bad = (only_a if lang == b else only_b) & {w.lower() for w in WORD.findall(s)}
            for w in sorted(bad):
                problems.append(f"(b) {f.name}: '{s[:60]}' contains '{w}', a word of the other locale only")
    stats = {"words_only_" + a: len(only_a), "words_only_" + b: len(only_b), "word_check": vocab is not None}
    return problems, stats


def check_catalogues(tr_path: pathlib.Path, en_path: pathlib.Path) -> list[str]:
    tr = flatten(json.loads(tr_path.read_text(encoding="utf-8")))
    en = flatten(json.loads(en_path.read_text(encoding="utf-8")))
    problems = []
    for k in sorted(tr):
        if k not in en:
            problems.append(f"(c) key '{k}' missing from {en_path.name}")
            continue
        t, e = str(tr[k]), str(en[k])
        if e == t and re.search(r"[^\W\d_]{2,}", t):
            problems.append(f"(c) key '{k}': English value identical to Turkish ('{t[:50]}')")
        if TR_CHARS.search(e):
            problems.append(f"(c) key '{k}': Turkish letters in English value '{e[:50]}'")
    return problems


def run(delivery: pathlib.Path, locales, themes, widths, catalogues=None) -> tuple[list[str], dict]:
    screens = delivery / "screens"
    p1, s1 = check_matrix(screens, locales, themes, widths)
    vocab = None
    if catalogues:
        vocab = {locales[0]: catalogue_words(catalogues[0]), locales[1]: catalogue_words(catalogues[1])}
    p2, s2 = check_text(screens, locales, vocab)
    p3 = check_catalogues(*catalogues) if catalogues else []
    return p1 + p2 + p3, {**s1, **s2, "catalogues_checked": bool(catalogues)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("delivery")
    ap.add_argument("--locales", default="tr,en")
    ap.add_argument("--themes", default="light,dark")
    ap.add_argument("--widths", default="360,768,1280")
    ap.add_argument("--catalogues", nargs=2, metavar=("TR_JSON", "EN_JSON"))
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    delivery = pathlib.Path(a.delivery).resolve()
    if not (delivery / "screens").is_dir():
        print(f"i18n_check: no screens/ in {delivery}", file=sys.stderr)
        return 2
    cats = tuple(pathlib.Path(p).resolve() for p in a.catalogues) if a.catalogues else None
    problems, stats = run(delivery, a.locales.split(","), a.themes.split(","),
                          [int(w) for w in a.widths.split(",")], cats)
    out = pathlib.Path(a.out) if a.out else ac.result_path(delivery, "AU1")
    res = ac.write_result(out, "AU1", "scripts/design_delivery/i18n_check.py", problems, ac.screens_digest(delivery / "screens"),
                          [json.dumps(stats, ensure_ascii=False)])
    print("\n".join(problems) or "AU1 pass: no i18n problems")
    print(f"AU1 {'PASS' if res['pass'] else 'FAIL'} ({len(problems)} problem(s)) -> {out}")
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
