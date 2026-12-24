"""`cimcime plan-budget`: raw tokens per row of a plan, and a refusal when a new job would not fit.

Jobs come from the job log (`job_log`, what `cimcime jobs list` shows); learners' headless runs from their own
meter, `<state dir>/log/tokens.jsonl`. Anything that cannot be read is *unknown*, never 0, and `check` refuses.
It starts and stops nothing. Plan format: docs/model-selector.md.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from cimcime import job_log, worker_meter

PLAN_ENV = "CIMCIME_PLAN_BUDGET"
PLAN_FILE = "plan-budget.json"
_TOP = {"ceiling", "start", "rows", "estimates"}
_ROW = {"name", "cap", "words", "jobs", "used", "meter", "run_estimate"}
_RUN = re.compile(r"^\S+ run (start|end)\b")


def plan_path() -> Path:
    if os.environ.get(PLAN_ENV):
        return Path(os.environ[PLAN_ENV])
    from cimcime.workqueue import state_dir

    return state_dir() / PLAN_FILE


def tokens(value: object) -> int:
    """1500000, "1.5M" or "650k". ValueError for anything else, including negatives."""
    number, scale = value, 1
    if isinstance(value, str):
        number = value.strip()
        scale = {"k": 1_000, "m": 1_000_000}.get(number[-1:].lower(), 1)
        number = float(number[:-1] if scale > 1 else number)
    if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number) or number < 0:
        raise ValueError(f"not a token count: {value!r}")
    return round(number * scale)


def _texts(value: object, what: str, shortest: int = 1) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and len(v.strip()) >= shortest for v in value):
        raise ValueError(f"{what} must be a list of texts of {shortest} or more characters")
    return value


def load_plan(path: Path) -> dict:
    """The checked plan. OSError or ValueError when it is missing or damaged; unknown keys are damage (typos)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) - _TOP or not {"ceiling", "start", "rows"} <= set(data):
        raise ValueError("expected an object with ceiling, start, rows and optionally estimates")
    start = datetime.fromisoformat(str(data["start"]))
    if start.tzinfo is None:
        raise ValueError("start needs a time zone, e.g. 2026-12-24T17:28:00+03:00")
    if not isinstance(data["rows"], list) or not data["rows"]:
        raise ValueError("rows must be a non-empty list")
    rows = []
    for r in data["rows"]:
        if not isinstance(r, dict) or set(r) - _ROW or not {"name", "cap"} <= set(r):
            raise ValueError(f"a row needs name and cap, and allows only {', '.join(sorted(_ROW))}: {r!r}")
        meter = r.get("meter")
        if not isinstance(r["name"], str) or not (meter is None or isinstance(meter, str) and meter.strip()):
            raise ValueError(f"name and meter must be texts: {r!r}")
        if "run_estimate" in r and not meter:
            raise ValueError(f"run_estimate needs a meter: {r!r}")
        rows.append({"name": r["name"], "cap": tokens(r["cap"]), "used": tokens(r.get("used", 0)),
                     "words": [w.lower() for w in _texts(r.get("words", []), "words")],
                     "jobs": _texts(r.get("jobs", []), "jobs", 6),
                     "meter": Path(meter).expanduser() if meter else None,
                     "run_estimate": tokens(r["run_estimate"]) if "run_estimate" in r else None})
    for key in ("name", "meter"):
        values = [r[key] for r in rows if r[key] is not None]
        if len(values) != len(set(values)):
            raise ValueError(f"two rows share a {key}")
    estimates = data.get("estimates", {})
    if not isinstance(estimates, dict):
        raise ValueError("estimates must map a job id to a token count")
    _texts(list(estimates), "estimate job ids", 6)
    return {"ceiling": tokens(data["ceiling"]), "start": start.timestamp(), "rows": rows,
            "estimates": {k: tokens(v) for k, v in estimates.items()}}


def read_meter(directory: Path, start: float, run_estimate: int | None = None) -> tuple[int, int, list[str]]:
    """(tokens of a learner's runs that ended after `start`, tokens reserved for a run in progress, reasons why
    that is not the whole truth). A run is logged only when it ends, so a run in progress (claimed queue item, or a
    driver.log start without an end) counts as `run_estimate`; without one it makes the meter unknown."""
    total, running, problems = 0, 0, []
    try:
        lines = (directory / "log" / "tokens.jsonl").read_text(encoding="utf-8").splitlines()
        rows = [json.loads(line) for line in lines if line.strip()]
        if not rows:
            raise ValueError("empty")
        for row in rows:
            if float(row["end"]) < start:
                continue
            if row.get("measured") is not True or type(row.get("total")) is not int or row["total"] < 0:
                raise ValueError("a run after the plan's start was not measured")
            total += row["total"]
        items = json.loads((directory / "queue.json").read_text(encoding="utf-8"))["items"]
        busy = any(item["status"] == "active" for item in items)
        log = directory / "log" / "driver.log"
        if log.exists():
            marks = [m.group(1) for line in log.read_text(encoding="utf-8", errors="replace").splitlines()
                     if (m := _RUN.match(line))]
            busy = busy or marks[-1:] == ["start"]
        if busy and run_estimate is not None:
            running = run_estimate
        elif busy:
            problems.append(f"meter {directory}: a run is in progress and is logged only when it ends")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        problems.append(f"meter {directory} cannot be read ({type(exc).__name__}: {exc})")
    return total, running, problems


def read_jobs(start: float, directory: Path | None, now: float) -> tuple[list[dict], list[dict], list[str]]:
    """(all logged jobs, those that count: running or ended after `start`, problems)."""
    root = directory or worker_meter.transcript_root()
    problems = [] if root.is_dir() else [f"transcript directory {root} is missing (--dir): job log not up to date"]
    try:
        with closing(job_log.connect()) as db:
            job_log.sync(db, root, now)
            rows = job_log.jobs(db)
            skipped = job_log.skipped_warning(db, start)
    except (ValueError, sqlite3.Error, OSError) as exc:
        return [], [], [f"job log cannot be read ({type(exc).__name__}: {exc})"]
    problems += [skipped] if skipped else []
    return rows, [j for j in rows if j["state"] == "running" or j["ended"] >= start], problems


def measure(plan: dict, directory: Path | None = None, now: float | None = None) -> dict:
    """Per row and in total: used, running (reserved for running jobs: the larger of use and estimate), and the
    reasons why a number is unknown. A job in two rows counts in both and once in the total."""
    logged, counted, job_problems = read_jobs(plan["start"], directory, time.time() if now is None else now)
    rows = [{**r, "running": 0, "problems": []} for r in plan["rows"]]
    total = {"used": 0, "running": 0, "cap": plan["ceiling"], "problems": list(job_problems)}
    for r in rows:
        r["problems"] += job_problems
        for wanted in r["jobs"]:
            if not any(j["id"].startswith(wanted) for j in logged):
                r["problems"].append(f"row {r['name']}: job {wanted} is not in the job log")
        if r["meter"]:
            used, running, problems = read_meter(r["meter"], plan["start"], r["run_estimate"])
            r["used"] += used
            r["running"] += running
            total["running"] += running
            r["problems"] += problems
            total["problems"] += problems
        total["used"] += r["used"]
        total["problems"] += [p for p in r["problems"] if p not in total["problems"]]
    unmatched, double = [], []
    for j in counted:
        title = j["title"].lower()
        matched = [r for r in rows if any(j["id"].startswith(i) for i in r["jobs"])] \
            or [r for r in rows if any(w in title for w in r["words"])]
        if not matched:
            unmatched.append(j)
            continue
        if len(matched) > 1:
            double.append((j, [r["name"] for r in matched]))
        key, amount, problem = "used", j["raw"], None
        if j["state"] == "running":
            key = "running"
            estimate = next((v for k, v in plan["estimates"].items() if j["id"].startswith(k)), None)
            if estimate is None:
                problem = f"running job {j['id']} has no estimate in the plan: its final use is unknown"
            amount = max(amount, estimate or 0)
        for target in [*matched, total]:
            target[key] += amount
            if problem:
                target["problems"].append(problem)
    return {"rows": rows, "total": total, "unmatched": unmatched, "double": double}


def _m(n: int) -> str:
    return f"{n / 1e6:.2f}M"


def format_show(report: dict) -> str:
    lines = [f"{'row':<24}{'used':>10}{'running':>10}{'cap':>10}{'left':>10}"]
    problems: list[str] = []
    for r in [*report["rows"], {**report["total"], "name": "total"}]:
        unknown = bool(r["problems"])
        left = r["cap"] - r["used"] - r["running"]
        lines.append(f"{r['name']:<24}{'unknown' if unknown else _m(r['used']):>10}"
                     f"{'unknown' if unknown else _m(r['running']):>10}{_m(r['cap']):>10}"
                     f"{'unknown' if unknown else _m(left):>10}")
        problems += [p for p in r["problems"] if p not in problems]
    lines += [f"unknown: {p}" for p in problems]
    job = lambda j: f"  {j['id']}  {_m(j['raw'])}  {j['state']}  {j['title'][:60]}"  # noqa: E731
    if report["double"]:
        lines.append("in more than one row (counted in each, once in the total):")
        lines += [f"{job(j)}  [{', '.join(names)}]" for j, names in report["double"]]
    if report["unmatched"]:
        lines.append(f"in no row, not counted ({_m(sum(j['raw'] for j in report['unmatched']))}):")
        lines += [job(j) for j in report["unmatched"]]
    return "\n".join(lines)


def refusals(report: dict, name: str, estimate: int) -> list[str]:
    row = next((r for r in report["rows"] if r["name"] == name), None)
    if row is None:
        return [f"the plan has no row {name!r} (rows: {', '.join(r['name'] for r in report['rows'])})"]
    total = report["total"]
    out = [f"unknown: {p}" for p in dict.fromkeys(row["problems"] + total["problems"])]
    for label, part in ((f"row {name}", row), ("overall ceiling", total)):
        after = part["used"] + part["running"] + estimate
        if after > part["cap"]:
            out.append(f"{label}: used {_m(part['used'])} + running {_m(part['running'])} + estimate {_m(estimate)} "
                       f"= {_m(after)}, over the cap of {_m(part['cap'])}")
    return out


def run(argv: list[str]) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--plan", type=Path, default=None, help=f"plan file (${PLAN_ENV}, else <state dir>/{PLAN_FILE})")
    common.add_argument("--dir", type=Path, default=None, help="project transcript directory (default: this project's)")
    p = argparse.ArgumentParser(prog="cimcime plan-budget", description="Token rows of a plan; read-only")
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("show", parents=[common], help="used, running, cap and left per row")
    c = sub.add_parser("check", parents=[common], help="exit 1 when a new job does not fit")
    c.add_argument("--row", required=True)
    c.add_argument("--estimate", required=True, help="raw tokens, e.g. 1.5M")
    a = p.parse_args(argv)
    path = a.plan or plan_path()
    try:
        plan = load_plan(path)
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        print(f"refused: plan file {path} is missing or damaged ({type(exc).__name__}: {exc})")
        return 1
    estimate = 0
    if a.action == "check":
        try:
            estimate = tokens(a.estimate)
        except (ValueError, OverflowError):
            pass
        if not estimate:
            print(f"refused: --estimate {a.estimate!r} is not a token count above 0")
            return 1
    report = measure(plan, a.dir)
    if a.action == "show":
        print(format_show(report))
        return 0
    reasons = refusals(report, a.row, estimate)
    if reasons:
        print("\n".join(["refused:", *reasons]))
        return 1
    print(f"ok: {_m(estimate)} fits row {a.row} and the overall ceiling")
    return 0
