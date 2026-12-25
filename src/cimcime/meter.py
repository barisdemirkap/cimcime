"""`cimcime meter`: where the tokens of a period went, and how many finished jobs have a recorded outcome.

Read-only: it opens the transcripts, the job log (`job_log`) and the reading history (`usage_history`) and writes
nothing, so jobs the log has not seen yet simply have no outcome. It prints numbers and labels, no titles or text.

call       one API message of the period; transcripts repeat a message once per content block, its last usage counts
tokens     fresh input + cache write + cache read + output, unweighted: how the usage limit weighs them is unknown
source     main session (typed or channel session), headless run (`claude -p`, SDK), agent (any subagent, also those
           a headless run started)
job        one agent transcript with a call in the period; its kind is the tag of its description
coverage   finished jobs with an outcome in the job log / all finished jobs. The gate (decision 2026-12-25, F1) is
           judged on all projects; `job_log` gives the same for the jobs the log knows

All projects under ~/.claude/projects count, because the usage limit is account-wide. Not visible here: claude.ai,
other machines, runs without a saved session, transcripts Claude Code has deleted.
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from cimcime import job_log, usage_history, worker_meter
from cimcime.usage_calibrate import all_project_files

GATE = 0.5
MAIN, HEADLESS, AGENT, UNKNOWN_START = "main session", "headless run", "agent", "unknown start"
PARTS = {"fresh_input": "input_tokens", "cache_write": "cache_creation_input_tokens",
         "cache_read": "cache_read_input_tokens", "output": "output_tokens"}
TURKEY = timezone(timedelta(hours=3))


def _source(entrypoint: object) -> str:
    if entrypoint == "cli":
        return MAIN
    return HEADLESS if str(entrypoint or "").startswith("sdk") else UNKNOWN_START


def _meta(path: Path) -> dict:
    try:
        meta = json.loads(path.with_suffix(".meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def read_runs(files: list[tuple[Path, bool]], since: float, until: float) -> tuple[list[dict], dict]:
    """(one dict per transcript with a call in the period: source, calls and, for an agent, job, kind, finished;
    counts of what could not be read)."""
    unknown = {"unreadable_files": 0, "unreadable_records": 0, "calls_without_usage": 0}
    seen: set[str] = set()  # message ids of all files: a message copied into a second file counts once
    runs = []
    for path, is_agent in files:
        calls: dict[str, dict] = {}
        entrypoint = None
        try:
            with path.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"assistant"' not in line:
                        continue
                    try:
                        rec = json.loads(line)
                        worker_meter._merge_record(calls, rec, "", is_agent)
                        entrypoint = entrypoint or rec.get("entrypoint")
                    except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
                        unknown["unreadable_records"] += 1
        except OSError:  # what was read before the error stays
            unknown["unreadable_files"] += 1
        mine = [c for i, c in calls.items() if i not in seen and since <= c["t"] < until
                and c["model"] != "<synthetic>"]  # written by Claude Code itself, not an API call
        seen.update(calls)
        unknown["calls_without_usage"] += sum(c["tokens"] is None for c in mine)
        mine = [c for c in mine if c["tokens"] is not None]
        if not mine:
            continue
        run = {"source": AGENT if is_agent else _source(entrypoint), "calls": mine}
        if is_agent:
            meta = _meta(path)
            run.update(job=path.stem.removeprefix("agent-"), kind=job_log.read_tag(meta.get("description"))["kind"],
                       finished=bool(meta.get("finished")))
        runs.append(run)
    return runs, unknown


def read_outcomes() -> tuple[dict[str, str | None] | None, str | None]:
    """({job id: outcome or None} of the job log, None) or (None, why it is unknown)."""
    path = job_log.log_path()
    if not path.is_file():
        return None, "there is no job log yet"
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as db:
            return dict(db.execute("SELECT id, outcome FROM jobs")), None
    except sqlite3.Error as exc:
        return None, f"the job log cannot be read ({type(exc).__name__})"


def _sum(calls: list[dict]) -> dict:
    parts = {name: sum(c["tokens"][field] for c in calls) for name, field in PARTS.items()}
    return {"calls": len(calls), **parts, "tokens": sum(parts.values())}


def _groups(pairs: list[tuple[str, dict]]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for key, item in pairs:
        groups[key].append(item)
    return groups


def _by_size(groups: dict[str, dict]) -> dict[str, dict]:
    return dict(sorted(groups.items(), key=lambda kv: -kv[1]["tokens"]))


def _all_calls(runs: list[dict]) -> list[dict]:
    return [c for r in runs for c in r["calls"]]


def coverage(recorded: list[bool] | None, finished: int | None = None) -> dict:
    """`recorded`: per finished job, whether it has an outcome; None = the log is unreadable, so nobody knows."""
    if recorded is None:
        return {"finished": finished, "recorded": None, "coverage": None, "met": None}
    share = sum(recorded) / len(recorded) if recorded else None
    return {"finished": len(recorded), "recorded": sum(recorded), "coverage": share,
            "met": None if share is None else share >= GATE}


def _outcomes(jobs: list[dict]) -> dict:
    log, why = read_outcomes()
    done = [j for j in jobs if j["finished"]]

    def cover(members: list[dict]) -> dict:
        return coverage(None if log is None else [log.get(j["job"]) in job_log.OUTCOMES for j in members], len(members))

    kinds = _groups([(j["kind"], j) for j in done])
    overall = cover(done)
    return {"gate": GATE, "gate_met": overall["met"], "overall": overall,
            "job_log": None if log is None else cover([j for j in done if j["job"] in log]),
            "by_kind": {k: cover(kinds[k]) for k in sorted(kinds, key=lambda k: (-len(kinds[k]), k))},
            "not_finished": len(jobs) - len(done), "why_unknown": why}


def _readings(state_dir: Path) -> dict:
    try:
        rows = usage_history.load(state_dir)
    except (sqlite3.Error, OSError) as exc:
        return {"rows": None, "why_unknown": type(exc).__name__}
    return {"rows": len(rows), "first": rows[0]["t"] if rows else None, "last": rows[-1]["last_t"] if rows else None}


def measure(since: float, until: float, projects: Path, now: float | None = None) -> dict:
    from cimcime.workqueue import state_dir

    runs, unknown = read_runs(all_project_files(projects, since), since, until)
    jobs = [r for r in runs if r["source"] == AGENT]
    calls = _all_calls(runs)
    by_kind = {}
    for kind, members in _groups([(j["kind"], j) for j in jobs]).items():
        counts = [len(j["calls"]) for j in members]
        by_kind[kind] = {"jobs": len(members), "calls_per_job": sum(counts) / len(members), "median_calls": median(counts),
                         **_sum(_all_calls(members))}
    return {"since": since, "until": until, "measured_at": time.time() if now is None else now, "total": _sum(calls),
            "by_source": _by_size({k: {"runs": len(m), **_sum(_all_calls(m))}
                                   for k, m in _groups([(r["source"], r) for r in runs]).items()}),
            "by_kind": _by_size(by_kind),
            "by_model": _by_size({k: _sum(m) for k, m in _groups([(c["model"], c) for c in calls]).items()}),
            "outcomes": _outcomes(jobs), "unknown": unknown, "usage_readings": _readings(state_dir())}


# --- text -----------------------------------------------------------------------------------------------

def _n(tokens: int) -> str:
    """Never shows a small number as zero."""
    return f"{tokens / 1e6:,.1f}M" if tokens >= 1e6 else f"{tokens / 1e3:.1f}k" if tokens >= 1e3 else str(tokens)


def _pct(share: float | None) -> str:
    return "unknown" if share is None else f"{share:.1%}"


def _time(t: float) -> str:
    return datetime.fromtimestamp(t, TURKEY).strftime("%Y-%m-%d %H:%M")


def _table(title: str, groups: dict[str, dict], total: int, extra: dict | None = None) -> list[str]:
    """`extra`: heading -> how to show it, for the columns before the token split."""
    extra = extra or {}
    lines = ["", f"{title:<20}" + "".join(f"{h:>8}" for h in extra)
             + f"{'calls':>8}{'tokens':>10}{'share':>8}{'read':>10}{'write':>9}{'fresh':>8}{'output':>9}"]
    for name, g in groups.items():
        lines.append(f"{name:<20}" + "".join(f"{show(g):>8}" for show in extra.values())
                     + f"{g['calls']:>8,}{_n(g['tokens']):>10}{g['tokens'] / total if total else 0:>8.1%}"
                       f"{_n(g['cache_read']):>10}{_n(g['cache_write']):>9}{_n(g['fresh_input']):>8}{_n(g['output']):>9}")
    return lines


def _coverage_lines(r: dict) -> list[str]:
    """The period stands next to the percentage, because the same log gives very different ones for 2 and 30 days."""
    o, days = r["outcomes"], f"{(r['until'] - r['since']) / 86400:g}"

    def line(name: str, c: dict) -> str:
        recorded = "unknown" if c["recorded"] is None else c["recorded"]
        return f"{name:<20}{c['finished']:>10}{recorded:>10}{_pct(c['coverage']):>10}"

    state = {True: "met", False: "NOT met", None: "unknown"}[o["gate_met"]]
    lines = ["", f"outcome coverage over {days} day{'' if days == '1' else 's'} ({_time(r['since'])} to {_time(r['until'])}): "
                 f"{_pct(o['overall']['coverage'])}, gate of {o['gate']:.0%} {state}"
                 + (f" ({o['why_unknown']})" if o["why_unknown"] else ""),
             f"{'finished jobs':<20}{'finished':>10}{'recorded':>10}{'coverage':>10}", line("all", o["overall"])]
    if o["job_log"]:
        lines.append(line("known to job log", o["job_log"]))
    lines += [line(f"  {kind}", c) for kind, c in o["by_kind"].items()]
    return lines + [f"not finished (running or stopped), not counted: {o['not_finished']}"]


def format_report(r: dict) -> str:
    total = r["total"]["tokens"]
    lines = [f"meter {_time(r['since'])} to {_time(r['until'])} (Turkey time), all projects on this machine"]
    if r["total"]["calls"]:
        lines += _table("where", {**r["by_source"], "total": r["total"]}, total, {"runs": lambda g: g.get("runs", "")})
        lines += _table("agent jobs by kind", r["by_kind"], total, {
            "jobs": lambda g: g["jobs"], "per job": lambda g: f"{g['calls_per_job']:.1f}",
            "median": lambda g: f"{g['median_calls']:g}"})
        lines += _table("model", r["by_model"], total)
        lines += _coverage_lines(r)
    else:
        lines.append("no calls found in this period")
    u, h = r["unknown"], r["usage_readings"]
    names = {"unreadable_files": "unreadable transcript(s)", "unreadable_records": "unreadable record(s)",
             "calls_without_usage": "call(s) without a usage record"}
    missing = [f"{u[key]} {name}" for key, name in names.items() if u[key]]
    lines += ["", "tokens unknown, not in these numbers: " + (", ".join(missing) or "none found")]
    if h["rows"] is None:
        lines.append(f"stored usage readings: unknown ({h['why_unknown']})")
    else:
        lines.append(f"stored usage readings: {h['rows']}"
                     + (f", {_time(h['first'])} to {_time(h['last'])}" if h["rows"] else " (none yet)"))
    return "\n".join(lines)


# --- CLI ------------------------------------------------------------------------------------------------

def _days(text: str) -> float:
    days = float(text)
    if not (math.isfinite(days) and days > 0):
        raise ValueError(text)
    return days


def _until(text: str) -> float:
    t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if t.utcoffset() is None:
        raise ValueError(text)
    return t.timestamp()


def run(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="cimcime meter", description="Where the tokens went, and outcome coverage; read-only")
    p.add_argument("--days", type=_days, default=7.0, help="length of the period (default 7)")
    p.add_argument("--until", type=_until, default=None, help="end of the period, ISO time with offset (default: now)")
    p.add_argument("--projects-dir", type=Path, default=Path.home() / ".claude" / "projects",
                   help="Claude Code transcripts root (all projects)")
    p.add_argument("--json", action="store_true", dest="as_json")
    a = p.parse_args(argv)
    if not a.projects_dir.is_dir():
        print(json.dumps({"ok": False, "error": f"no transcripts at {a.projects_dir}"}))
        return 1
    now = time.time()
    until = now if a.until is None else a.until
    report = measure(until - a.days * 86400, until, a.projects_dir, now)
    print(json.dumps(report, indent=2) if a.as_json else format_report(report))
    return 0
