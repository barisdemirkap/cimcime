"""Deterministic pre-delivery gate (docs/design-delivery.md step 8, review must-fix M1, M3, M4).

    uv run python scripts/design_delivery/gate_check.py deliveries/<id> [--repo-root .] [--no-write]

Exit 0 only when the delivery passes; exit 1 otherwise. Writes review/gate.md (generated, never typed
by hand; the designer must not write anything under review/). Stdlib only, no network, no browser.

The gate passes only when ALL of these hold:
  G1  self-check/checklist.json exists and has "pass": true            (scripts/design_delivery/self_check.py)
  G2  self-check/delivery-checklist.md has a PASS row for every E-item of docs/design-delivery.md
  G3  review/critic-r<N>.md exists (highest N is the last round) and has the line "Critic: <who>"
  G4  that file has the line "OPEN MUST-FIX: 0"
  G5  that file has one row per E-item and one per client-preference id of the delivery's request ledger
      (self-check/requests.md rows B<n> and C<n>) and every one is PASS. FAIL, NOT SEEN or a missing
      row blocks: a taste or preference miss is a must-fix whatever severity the critic gave it.
  G6  no row anywhere in the critic file is FAIL
  G7  review/ holds no feedback-r<N>.md (that name belongs to client feedback)
  G8  the automation results self-check/auto/<A#>.json (scripts/design_delivery/auto_common.py) exist, say pass: true, and were
      measured on the current screens (sha256 of screens/*.html): AU1 i18n, AU2 states, AU3 containers, AU4 header,
      AU5 palette/typeface/forbidden terms, AU7 per-theme contrast. AU6 (screenshot diff against the previous round)
      is required from round 2 on.

A critic row is a markdown table row:  | E7 | PASS | seen on app-offline.tr.360.png |
Value is PASS, FAIL or NOT SEEN. The critic's raw reply is stored unedited as the critic file; its
sha256 is recorded in gate.md so a later edit shows.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import auto_common as ac  # noqa: E402

VALUES = ("PASS", "FAIL", "NOT SEEN")
ROW_RE = re.compile(r"^\|\s*([A-Z]{1,2}\d+)\s*\|\s*(PASS|FAIL|NOT SEEN)\b", re.M)
MUST_RE = re.compile(r"^\s*\**OPEN MUST-FIX:\s*(\d+)\**\s*$", re.M)
CRITIC_RE = re.compile(r"^\s*Critic:\s*(\S.*)$", re.M)
E_ITEM_RE = re.compile(r"^\|\s*(E\d+)\s*\|", re.M)
LEDGER_PREF_RE = re.compile(r"^\|\s*([BC]\d+)\s*\|", re.M)
ROUND_RE = re.compile(r"^critic-r(\d+)\.md$")
AUTO_REQUIRED = ("AU1", "AU2", "AU3", "AU4", "AU5", "AU7")  # every round
AUTO_FROM_ROUND_2 = ("AU6",)  # screenshot diff against the previous round


def e_items(repo: pathlib.Path) -> list[str]:
    """E-item ids defined in docs/design-delivery.md, in order, without duplicates."""
    text = (repo / "docs" / "design-delivery.md").read_text(encoding="utf-8")
    seen: list[str] = []
    for m in E_ITEM_RE.finditer(text):
        if m.group(1) not in seen:
            seen.append(m.group(1))
    return seen


def preference_ids(delivery: pathlib.Path) -> list[str]:
    p = delivery / "self-check" / "requests.md"
    if not p.is_file():
        return []
    seen: list[str] = []
    for m in LEDGER_PREF_RE.finditer(p.read_text(encoding="utf-8")):
        if m.group(1) not in seen:
            seen.append(m.group(1))
    return seen


def parse_rows(text: str) -> dict[str, str]:
    """id -> worst value over duplicate rows (FAIL > NOT SEEN > PASS)."""
    rank = {"PASS": 0, "NOT SEEN": 1, "FAIL": 2}
    rows: dict[str, str] = {}
    for m in ROW_RE.finditer(text):
        i, v = m.group(1), m.group(2)
        if i not in rows or rank[v] > rank[rows[i]]:
            rows[i] = v
    return rows


def evaluate_critic(text: str, required: list[str]) -> tuple[list[str], dict]:
    """Rules G3-G6 on one critic reply. Returns (problems, stats)."""
    problems: list[str] = []
    rows = parse_rows(text)
    if not CRITIC_RE.search(text):
        problems.append("G3 critic file has no 'Critic: <who>' line")
    must = MUST_RE.findall(text)
    if not must:
        problems.append("G4 critic file has no 'OPEN MUST-FIX: <n>' line")
    elif any(int(n) != 0 for n in must):
        problems.append(f"G4 OPEN MUST-FIX is {max(int(n) for n in must)}, not 0")
    for i in required:
        v = rows.get(i)
        if v is None:
            problems.append(f"G5 {i}: no row in the critic file")
        elif v != "PASS":
            problems.append(f"G5 {i}: {v}")
    for i, v in rows.items():
        if v == "FAIL" and i not in required:
            problems.append(f"G6 {i}: FAIL")
    counts = {v: sum(1 for x in rows.values() if x == v) for v in VALUES}
    return problems, {"rows": len(rows), "counts": counts, "must_fix": must[-1] if must else "?"}


def delivery_checklist_problems(delivery: pathlib.Path, items: list[str]) -> list[str]:
    p = delivery / "self-check" / "delivery-checklist.md"
    if not p.is_file():
        return ["G2 self-check/delivery-checklist.md is missing"]
    text = p.read_text(encoding="utf-8")
    out = []
    for i in items:
        m = re.search(rf"^\|\s*{i}\s*\|.*$", text, re.M)
        if not m:
            out.append(f"G2 {i}: no row in delivery-checklist.md")
        elif not re.search(r"\|\s*PASS\b", m.group(0)):
            out.append(f"G2 {i}: not PASS in delivery-checklist.md")
    return out


def last_round(review: pathlib.Path) -> tuple[int, pathlib.Path] | None:
    best = None
    if review.is_dir():
        for f in review.iterdir():
            m = ROUND_RE.match(f.name)
            if m and (best is None or int(m.group(1)) > best[0]):
                best = (int(m.group(1)), f)
    return best


def check(delivery: pathlib.Path, repo: pathlib.Path) -> dict:
    problems: list[str] = []
    info: dict = {"delivery": delivery.name, "round": None, "critic_sha256": None, "critic": None}
    cj = delivery / "self-check" / "checklist.json"
    if not cj.is_file():
        problems.append("G1 self-check/checklist.json is missing")
    else:
        try:
            if json.loads(cj.read_text(encoding="utf-8")).get("pass") is not True:
                problems.append("G1 self-check/checklist.json does not say pass: true")
        except ValueError:
            problems.append("G1 self-check/checklist.json does not parse")
    items = e_items(repo)
    problems += delivery_checklist_problems(delivery, items)
    review = delivery / "review"
    for f in sorted(review.glob("feedback-r*.md")) if review.is_dir() else []:
        problems.append(f"G7 review/{f.name}: feedback-r<N> is client feedback, not a critic file")
    lr = last_round(review)
    digest = ac.screens_digest(delivery / "screens")
    required_auto = list(AUTO_REQUIRED) + (list(AUTO_FROM_ROUND_2) if lr and lr[0] >= 2 else [])
    for aid in required_auto:
        res = ac.load_result(ac.result_path(delivery, aid))
        problems += [f"G8 {m}" for m in ac.result_problems(res, aid, digest)]
    info["automation"] = {aid: (ac.load_result(ac.result_path(delivery, aid)) or {}).get("pass") is True
                          for aid in required_auto}
    stats = {"rows": 0, "counts": {v: 0 for v in VALUES}, "must_fix": "?"}
    if lr is None:
        problems.append("G3 no review/critic-r<N>.md")
    else:
        n, path = lr
        raw = path.read_bytes()
        info["round"], info["critic"] = n, path.name
        info["critic_sha256"] = hashlib.sha256(raw).hexdigest()
        prefs = preference_ids(delivery)
        if not prefs:
            problems.append("G5 self-check/requests.md has no client-preference rows (B<n>/C<n>)")
        p, stats = evaluate_critic(raw.decode("utf-8", "replace"), items + prefs)
        problems += p
        info["required"] = len(items) + len(prefs)
    info.update(stats=stats, problems=problems, passed=not problems)
    return info


def render(info: dict) -> str:
    c = info["stats"]["counts"]
    lines = [
        "# Pre-delivery gate (generated by scripts/design_delivery/gate_check.py, do not edit)",
        "",
        f"Delivery: `{info['delivery']}`",
        f"Last critic round: {info['round'] if info['round'] is not None else 'none'}"
        + (f" (`{info['critic']}`, sha256 `{info['critic_sha256']}`)" if info["critic"] else ""),
        f"Critic rows: {info['stats']['rows']} (PASS {c['PASS']}, FAIL {c['FAIL']}, NOT SEEN {c['NOT SEEN']});"
        f" required rows (E-items and client preferences): {info.get('required', 0)}",
        f"Open must-fix reported by the critic: {info['stats']['must_fix']}",
        "Automation (self-check/auto): " + ", ".join(f"{k} {'pass' if v else 'FAIL'}" for k, v in info.get("automation", {}).items()),
        "",
        f"## Result: {'PASS' if info['passed'] else 'FAIL'}",
        "",
    ]
    lines += [f"- {p}" for p in info["problems"]] or ["No problems."]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("delivery")
    ap.add_argument("--repo-root", default=None, help="repo root holding docs/design-delivery.md")
    ap.add_argument("--no-write", action="store_true", help="do not write review/gate.md")
    a = ap.parse_args(argv)
    delivery = pathlib.Path(a.delivery).resolve()
    repo = pathlib.Path(a.repo_root).resolve() if a.repo_root else pathlib.Path(__file__).resolve().parents[2]
    if not delivery.is_dir():
        print(f"gate_check: not a directory: {delivery}", file=sys.stderr)
        return 2
    info = check(delivery, repo)
    text = render(info)
    if not a.no_write:
        (delivery / "review").mkdir(exist_ok=True)
        (delivery / "review" / "gate.md").write_text(text, encoding="utf-8")
    print(text, end="")
    return 0 if info["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
