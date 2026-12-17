"""AU6 - screenshot diff between rounds, and design against build (review M2/O3, automation sketch AU6).

    uv run python scripts/design_delivery/screenshot_diff.py round <new_screens_dir> <old_screens_dir> --delivery deliveries/<id>
        [--fixes screen-a,screen-b] [--max-unexplained 0.01]
    uv run python scripts/design_delivery/screenshot_diff.py build <build_shots_dir> <design_dir> --acceptance deliveries/<id>/acceptance.json
        [--max-share 0.15] [--out <file>]

Pixels are compared in headless Chromium (Playwright, canvas getImageData), so the diff is fast on full-size
screens. A pixel counts as changed when its R+G+B difference is above 30 (anti-aliasing noise is ignored).
  round  every screen present in both rounds: the changed share. --fixes names PNG names or prefixes. A screen above
         --max-unexplained and that is not named in --fixes is a problem (a fix broke another screen), as is
         a screen that disappeared or changed size without being in --fixes. The changed screens are listed
         as notes: the critic reviews only those (O3). Result: <delivery>/self-check/auto/AU6.json.
  build  every PNG the acceptance matrix names must exist in the build with the design's size, and its changed
         share against the design must be at most --max-share (0.15, tuned on first use). Build-only PNGs are
         listed as notes for the critic. Result: <build_shots_dir>/auto/AU6.json (or --out).
"""
from __future__ import annotations

import argparse
import base64
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import auto_common as ac  # noqa: E402
import build_acceptance as ba  # noqa: E402

DIFF_JS = r"""
async ([a, b]) => {
  const load = src => new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = rej; i.src = src; });
  const [ia, ib] = await Promise.all([load(a), load(b)]);
  const size = [ia.naturalWidth, ia.naturalHeight], other = [ib.naturalWidth, ib.naturalHeight];
  if (size[0] !== other[0] || size[1] !== other[1]) return {size, other, changed: null};
  const px = img => { const c = document.createElement('canvas'); c.width = img.naturalWidth; c.height = img.naturalHeight;
    const g = c.getContext('2d'); g.drawImage(img, 0, 0); return g.getImageData(0, 0, c.width, c.height).data; };
  const da = px(ia), db = px(ib); let changed = 0;
  for (let i = 0; i < da.length; i += 4) {
    if (Math.abs(da[i] - db[i]) + Math.abs(da[i + 1] - db[i + 1]) + Math.abs(da[i + 2] - db[i + 2]) > 30) changed++;
  }
  return {size, other, changed};
}
"""


def data_url(path: pathlib.Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def measure(pairs: dict[str, tuple[pathlib.Path, pathlib.Path]]) -> dict[str, dict]:
    """name -> {size, other, share (None when sizes differ)}. Browser-backed; see module doc."""
    from playwright.sync_api import sync_playwright  # lazy

    out = {}
    if not pairs:
        return out
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page()
        page.set_content("<!doctype html><html><body></body></html>")
        for name, (a, c) in pairs.items():
            r = page.evaluate(DIFF_JS, [data_url(a), data_url(c)])
            total = r["size"][0] * r["size"][1]
            share = None if r["changed"] is None else round(r["changed"] / total, 5) if total else 0.0
            out[name] = {"size": r["size"], "other": r["other"], "share": share}
        b.close()
    return out


def fixed(name: str, fixes: set[str]) -> bool:
    """A fix names a PNG or a prefix of PNG names (for example app-account-add covers all its locales/widths)."""
    return any(name == f or name.startswith(f) for f in fixes)


def judge_round(results: dict[str, dict], old_names: set[str], fixes: set[str], max_unexplained: float):
    problems, notes = [], []
    for name in sorted(old_names - set(results)):
        if not fixed(name, fixes):
            problems.append(f"(AU6) {name}: in the previous round but not in this one")
    changed = []
    for name, r in sorted(results.items()):
        if r["share"] is None:
            if not fixed(name, fixes):
                problems.append(f"(AU6) {name}: size changed {r['other']} -> {r['size']} without being in the fix list")
            changed.append(name)
            continue
        if r["share"] > 0:
            changed.append(name)
        if r["share"] > max_unexplained and not fixed(name, fixes):
            problems.append(f"(AU6) {name}: {r['share'] * 100:.2f}% of pixels changed, not in the fix list (max {max_unexplained * 100:g}%)")
        if fixed(name, fixes) and r["share"] == 0:
            notes.append(f"{name}: named in the fix list but unchanged")
    notes.insert(0, "critic review set (changed or fixed screens): " + (", ".join(changed) or "none"))
    return problems, notes


def judge_build(results: dict[str, dict], expected: set[str], build_only: set[str], max_share: float):
    problems, notes = [], []
    for name in sorted(expected):
        r = results.get(name)
        if r is None:
            problems.append(f"(AU6) {name}: build screenshot missing")
        elif r["share"] is None:
            problems.append(f"(AU6) {name}: build size {r['other']} differs from design {r['size']}")
        elif r["share"] > max_share:
            problems.append(f"(AU6) {name}: {r['share'] * 100:.1f}% of pixels differ from the design (max {max_share * 100:g}%)")
    if build_only:
        notes.append("build-only screenshots for the critic: " + ", ".join(sorted(build_only)))
    return problems, notes


def cmd_round(a) -> tuple[list[str], list[str], dict, pathlib.Path]:
    new, old = pathlib.Path(a.new).resolve(), pathlib.Path(a.old).resolve()
    new_pngs = {f.name: f for f in new.glob("*.png")}
    old_pngs = {f.name: f for f in old.glob("*.png")}
    both = {n: (old_pngs[n], new_pngs[n]) for n in set(new_pngs) & set(old_pngs)}
    results = measure(both)
    fixes = {x.strip() for x in a.fixes.split(",") if x.strip()}
    problems, notes = judge_round(results, set(old_pngs), fixes, a.max_unexplained)
    out = ac.result_path(pathlib.Path(a.delivery).resolve(), "AU6")
    return problems, notes, results, out


def cmd_build(a) -> tuple[list[str], list[str], dict, pathlib.Path]:
    shots, design = pathlib.Path(a.shots).resolve(), pathlib.Path(a.design).resolve()
    matrix = json.loads(pathlib.Path(a.acceptance).read_text(encoding="utf-8"))
    expected = {name: (design / name, shots / name) for name, _ in ba.expected_names(matrix)}
    existing = {name: (design / name, shots / name) for name in expected if (design / name).is_file() and (shots / name).is_file()}
    results = measure(existing)
    build_only = {f.name for f in shots.glob("*.png")} - set(expected)
    problems, notes = judge_build(results, set(expected), build_only, a.max_share)
    out = pathlib.Path(a.out).resolve() if a.out else shots / "auto" / "AU6.json"
    return problems, notes, results, out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    r = sub.add_parser("round")
    r.add_argument("new")
    r.add_argument("old")
    r.add_argument("--delivery", required=True)
    r.add_argument("--fixes", default="", help="comma-separated screen names the revision was meant to change")
    r.add_argument("--max-unexplained", type=float, default=0.01)
    r.add_argument("--out", default=None)
    b = sub.add_parser("build")
    b.add_argument("shots")
    b.add_argument("design")
    b.add_argument("--acceptance", required=True)
    b.add_argument("--max-share", type=float, default=0.15)
    b.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    problems, notes, results, out = cmd_round(a) if a.mode == "round" else cmd_build(a)
    digest = ac.screens_digest(pathlib.Path(a.new).resolve()) if a.mode == "round" else None
    if a.out:
        out = pathlib.Path(a.out).resolve()
    res = ac.write_result(out, "AU6", "scripts/design_delivery/screenshot_diff.py", problems, digest,
                          notes + [json.dumps({k: v["share"] for k, v in sorted(results.items())})])
    print("\n".join(problems) or "AU6 pass: no unexplained pixel changes")
    print("\n".join(notes))
    print(f"AU6 {'PASS' if res['pass'] else 'FAIL'} ({len(problems)} problem(s)) -> {out}")
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
