"""Per-job log: what every dispatched subagent cost and how its first check went (`cimcime jobs`).

A *job* is one subagent transcript (``<session>/subagents/agent-*.jsonl`` plus its ``.meta.json``), the same
unit `worker_meter` counts. Claude Code writes those files anyway, so nothing runs while a job is dispatched or
running: `sync` reads the files that changed since the last sync, whenever `cimcime jobs` or `cimcime status`
runs, and keeps one row per job in ``<state dir>/jobs.db`` ($CIMCIME_JOB_LOG overrides). Rows outlive the
transcripts, which Claude Code deletes after a while.

Stored: ids, the job title (the Agent description without its tag), and numbers. Never prompt or message text.

raw tokens     input + cache write + cache read + output (`worker_meter`); cached = cache read, other = the rest
peak context   largest input + cache write + cache read of one API call
duration       first to last record; a job that was resumed later includes the pause
state          finished (Claude Code marked it), running (active in the last 30 min), else stopped
outcome        accepted | reworked | failed, from the first independent check, set only by
               `cimcime jobs outcome`. Not set = unknown: reported as unknown, never as a success.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from cimcime import worker_meter
from cimcime.model_selector import COMPLEXITY, FABLE_KINDS, KIND_TIER, RISK, WRITTEN_MARK
from cimcime.models import family

LOG_ENV = "CIMCIME_JOB_LOG"
LOG_FILE = "jobs.db"
BUDGET_ENV = "CIMCIME_FABLE_JOB_BUDGET"
DEFAULT_FABLE_BUDGET = 2_500_000
OUTCOMES = ("accepted", "reworked", "failed")
UNKNOWN = "unknown"
UNTAGGED = "untagged"
MIN_SUCCESS = 0.8
MIN_KNOWN = 5       # below this a rate says too little to warn about
RUNNING_S = 30 * 60
TITLE_CHARS = 120
_TAG = re.compile(r"^\s*\[([^\]]*)\]\s*")
_KINDS = {*KIND_TIER, *FABLE_KINDS}

_COLUMNS = ("id", "session", "started", "ended", "state", "agent_type", "depth", "kind", "complexity", "risk",
            "written", "title", "model", "calls", "tool_calls", "raw", "cached", "other", "peak_context")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, session TEXT, started REAL, ended REAL, state TEXT, agent_type TEXT, depth INTEGER,
    kind TEXT, complexity TEXT, risk TEXT, written INTEGER, title TEXT, model TEXT, calls INTEGER,
    tool_calls INTEGER, raw INTEGER, cached INTEGER, other INTEGER, peak_context INTEGER,
    outcome TEXT, outcome_at REAL);
CREATE TABLE IF NOT EXISTS synced (root TEXT PRIMARY KEY, at REAL);
CREATE TABLE IF NOT EXISTS skipped (path TEXT PRIMARY KEY, at REAL);
"""


def log_path() -> Path:
    if os.environ.get(LOG_ENV):
        return Path(os.environ[LOG_ENV])
    from cimcime.workqueue import state_dir

    return state_dir() / LOG_FILE


def fable_budget() -> tuple[int | None, str | None]:
    """(raw tokens per Fable job, warning). $CIMCIME_FABLE_JOB_BUDGET, else `[models] fable_job_budget`; 0 turns it
    off (None). Anything that is not a whole number >= 0 is the default, with a warning."""
    raw: object = os.environ.get(BUDGET_ENV)
    if raw is None:
        try:
            from cimcime.config import load_config

            models = load_config().get("models")
        except (OSError, ValueError) as exc:
            return DEFAULT_FABLE_BUDGET, f"config unreadable ({type(exc).__name__}): default Fable job budget"
        raw = models.get("fable_job_budget") if isinstance(models, dict) else None
        if raw is None:
            return DEFAULT_FABLE_BUDGET, None
    text = str(raw).strip().replace("_", "")
    if isinstance(raw, bool) or not (text.isascii() and text.isdigit()):
        return DEFAULT_FABLE_BUDGET, f"invalid Fable job budget {raw!r}: using {DEFAULT_FABLE_BUDGET:,}"
    return int(text) or None, None


# --- reading transcripts --------------------------------------------------------------------------------

def read_tag(description: object) -> dict:
    """Kind, complexity, risk, written and title of a job description. Lenient: old or odd tags must not lose a
    job. No known kind: `untagged`; a word that is not a valid level: `unknown`; a pin to something that is not a
    model: `pinned`. So free text of a tag can only end up in the title."""
    text = description if isinstance(description, str) else ""
    m = _TAG.match(text)
    words = m.group(1).split() if m else []
    kind = words[0] if words else ""
    if kind.startswith("pinned:"):
        model = family(kind.removeprefix("pinned:"))
        kind = f"pinned:{model}" if model else "pinned"
    if not (kind in _KINDS or kind.partition(":")[0] == "pinned"):
        return {"kind": UNTAGGED, "complexity": UNKNOWN, "risk": UNKNOWN, "written": 0,
                "title": text.strip()[:TITLE_CHARS]}
    levels = words[1:]
    written = bool(levels) and levels[-1] == WRITTEN_MARK
    if written:
        levels.pop()
    level = lambda i, allowed, default: (  # noqa: E731
        default if len(levels) <= i else levels[i] if levels[i] in allowed else UNKNOWN)
    return {"kind": kind, "complexity": level(0, COMPLEXITY, "med"), "risk": level(1, RISK, "low"),
            "written": int(written), "title": text[m.end():].strip()[:TITLE_CHARS]}


def read_job(path: Path, now: float) -> dict | None:
    """The log row of one subagent transcript, or None when it holds no API call. Malformed lines are skipped."""
    try:
        meta = json.loads(path.with_suffix(".meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    calls: dict[str, dict] = {}
    tools: set[str] = set()
    first = last = None
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"assistant"' not in line and '"user"' not in line:
                continue
            try:
                rec = json.loads(line)
                if rec.get("type") not in ("assistant", "user"):
                    continue
                t = worker_meter._epoch(rec.get("timestamp") or "")
                if t is not None:
                    first, last = min(t, first or t), max(t, last or t)
                if rec["type"] == "user":
                    continue
                for block in rec["message"].get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tools.add(str(block.get("id")))
                worker_meter._merge_record(calls, rec, "", True)
            except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
                continue
    used = [c for c in calls.values() if c["tokens"] is not None]
    if not used or first is None:
        return None
    raw = sum(worker_meter.total(c) for c in used)
    cached = sum(c["tokens"]["cache_read_input_tokens"] for c in used)
    by_model: dict[str, int] = defaultdict(int)
    for c in used:
        by_model[family(c["model"]) or UNKNOWN] += worker_meter.total(c)
    state = "finished" if meta.get("finished") else "running" if now - last < RUNNING_S else "stopped"
    depth = meta.get("spawnDepth")
    return {"id": path.stem.removeprefix("agent-"), "session": path.parent.parent.name, "started": first,
            "ended": last, "state": state, "agent_type": str(meta.get("agentType") or UNKNOWN),
            "depth": depth if type(depth) is int else None, **read_tag(meta.get("description")),
            "model": max(by_model, key=lambda m: by_model[m]), "calls": len(used), "tool_calls": len(tools),
            "raw": raw, "cached": cached, "other": raw - cached,
            "peak_context": max(worker_meter.total(c) - c["tokens"]["output_tokens"] for c in used)}


# --- the log --------------------------------------------------------------------------------------------

def connect(path: Path | None = None) -> sqlite3.Connection:
    target = path or log_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(target, timeout=5)
    db.row_factory = sqlite3.Row
    db.executescript(_SCHEMA)
    return db


def _changed(path: Path) -> float:
    """Last write of the transcript or its meta file (the finished mark can come after the last record)."""
    newest = 0.0
    for p in (path, path.with_suffix(".meta.json")):
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            continue
    return newest


def sync(db: sqlite3.Connection, root: Path | None = None, now: float | None = None) -> int:
    """Bring the log up to date; returns the number of jobs written. Reads only transcripts changed since the last
    sync of this directory, those of jobs still running and those skipped before. A transcript that cannot be read
    or stored is noted in `skipped` and the others are kept. A recorded outcome is never touched."""
    now = time.time() if now is None else now
    root = root or worker_meter.transcript_root()
    row = db.execute("SELECT at FROM synced WHERE root = ?", (str(root),)).fetchone()
    since = row["at"] - 60 if row else 0.0
    running = {r["id"] for r in db.execute("SELECT id FROM jobs WHERE state = 'running'")}
    skipped = {r["path"] for r in db.execute("SELECT path FROM skipped")}
    names = ", ".join(_COLUMNS)
    values = ", ".join(f":{c}" for c in _COLUMNS)
    updates = ", ".join(f"{c} = excluded.{c}" for c in _COLUMNS[1:])
    written = 0
    with db:
        for path, _ in worker_meter.project_files(root, subagents_only=True):
            key = str(path).encode("utf-8", "backslashreplace").decode("utf-8")  # always storable
            changed = _changed(path)
            if changed < since and path.stem.removeprefix("agent-") not in running and key not in skipped:
                continue
            try:
                job = read_job(path, now)
                if job:
                    db.execute(f"INSERT INTO jobs ({names}) VALUES ({values}) ON CONFLICT(id) DO UPDATE SET {updates}",
                               job)
                    written += 1
            except Exception:  # noqa: BLE001 - one bad transcript must not stop the log; it is reported
                db.execute("INSERT INTO skipped VALUES (?, ?) ON CONFLICT(path) DO UPDATE SET at = excluded.at",
                           (key, changed))
                continue
            db.execute("DELETE FROM skipped WHERE path = ?", (key,))
        db.execute("INSERT INTO synced VALUES (?, ?) ON CONFLICT(root) DO UPDATE SET at = excluded.at", (str(root), now))
    return written


def jobs(db: sqlite3.Connection, since: float = 0.0) -> list[dict]:
    """Jobs started at or after `since`, oldest first; an outcome nobody recorded is `unknown`."""
    rows = [dict(r) for r in db.execute("SELECT * FROM jobs WHERE started >= ? ORDER BY started", (since,))]
    for r in rows:
        r["outcome"] = r["outcome"] or UNKNOWN
        r["duration_s"] = round(r["ended"] - r["started"])
    return rows


def skipped_warning(db: sqlite3.Connection, since: float = 0.0) -> str | None:
    """Transcripts written at or after `since` that `sync` could not log, or None."""
    names = [Path(r["path"]).stem for r in db.execute("SELECT path FROM skipped WHERE at >= ? ORDER BY path", (since,))]
    if not names:
        return None
    more = f"; and {len(names) - 3} more" if len(names) > 3 else ""
    return f"{len(names)} job(s) skipped, not in these numbers: {', '.join(names[:3])}{more}"


def record_outcome(db: sqlite3.Connection, job: str, outcome: str, force: bool = False, now: float | None = None) -> dict:
    """Set a job's outcome; `job` is its agent id or a unique start of it (6+ characters). ValueError when there is
    no single such job, it is still running, or it already has another outcome (the first check counts)."""
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of {OUTCOMES}, got {outcome!r}")
    wanted = job.removeprefix("agent-")
    if len(wanted) < 6:
        raise ValueError("give at least 6 characters of the agent id")
    found = [r for r in jobs(db) if r["id"].startswith(wanted)]
    if len(found) != 1:
        raise ValueError(f"{len(found)} jobs match {job!r} (`cimcime jobs list` shows the ids)")
    row = found[0]
    if row["state"] == "running" and not force:
        raise ValueError(f"job {row['id']} is still running; --force to record anyway")
    if row["outcome"] not in (UNKNOWN, outcome) and not force:
        raise ValueError(f"job {row['id']} already has outcome {row['outcome']} (the first check counts); "
                         "--force to correct a mistake")
    if row["outcome"] != outcome:
        with db:
            db.execute("UPDATE jobs SET outcome = ?, outcome_at = ? WHERE id = ?",
                       (outcome, time.time() if now is None else now, row["id"]))
    return {**row, "outcome": outcome}


# --- reporting ------------------------------------------------------------------------------------------

def _group(rows: list[dict]) -> dict:
    known = [r for r in rows if r["outcome"] in OUTCOMES]
    accepted = sum(r["outcome"] == "accepted" for r in known)
    raw = sum(r["raw"] for r in rows)
    return {"jobs": len(rows), "raw": raw, "cached": sum(r["cached"] for r in rows),
            "median_raw": round(median(r["raw"] for r in rows)) if rows else 0,
            "peak_context": max((r["peak_context"] for r in rows), default=0),
            "known": len(known), "accepted": accepted, "unknown": len(rows) - len(known),
            "success_rate": round(accepted / len(known), 3) if known else None}


def over_budget(rows: list[dict], budget: int | None) -> list[dict]:
    return [r for r in rows if budget and r["model"] == "fable" and r["raw"] > budget]


def summarize(rows: list[dict], budget: int | None) -> dict:
    """Totals, one group per kind and model, the Fable share of raw tokens, and warnings."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    kinds: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        groups[r["kind"], r["model"]].append(r)
        kinds[r["kind"]].append(r)
    total = _group(rows)
    fable = [r for r in rows if r["model"] == "fable"]
    fable_raw = sum(r["raw"] for r in fable)
    warnings = []
    for kind, members in sorted(kinds.items()):
        g = _group(members)
        if g["known"] >= MIN_KNOWN and g["accepted"] < MIN_SUCCESS * g["known"]:
            warnings.append(f"{kind}: first-check success {g['success_rate']:.0%} ({g['accepted']} of {g['known']} "
                            f"known) is under {MIN_SUCCESS:.0%}")
    over = sorted(over_budget(rows, budget), key=lambda r: -r["raw"])
    if over:
        shown = "; ".join(f"{r['raw'] / 1e6:.1f}M {r['title'][:50]} ({r['id'][:8]}"
                          + (", still running)" if r["state"] == "running" else ")") for r in over[:3])
        more = f"; and {len(over) - 3} more" if len(over) > 3 else ""
        warnings.append(f"{len(over)} Fable job(s) over the {budget / 1e6:g}M budget: {shown}{more}")
    return {"total": total, "fable": {"jobs": len(fable), "raw": fable_raw,
                                      "share": round(fable_raw / total["raw"], 3) if total["raw"] else None},
            "groups": [{"kind": k, "model": m, **_group(g)}
                       for (k, m), g in sorted(groups.items(), key=lambda kv: -sum(r["raw"] for r in kv[1]))],
            "warnings": warnings}


def _rate(g: dict) -> str:
    return "-" if g["success_rate"] is None else f"{g['success_rate']:.0%} of {g['known']}"


def headline(s: dict, days: float) -> str:
    t, f = s["total"], s["fable"]
    if not t["jobs"]:
        return f"jobs ({days:g}d): none logged"
    checks = f"{_rate(t)} accepted, {t['unknown']} unknown" if t["known"] else f"none recorded, {t['unknown']} unknown"
    return (f"jobs ({days:g}d): {t['jobs']}, {t['raw'] / 1e6:.1f}M raw subagent tokens "
            f"({t['cached'] / t['raw'] if t['raw'] else 0:.0%} cached re-reads); Fable {f['share'] or 0:.0%} "
            f"({f['raw'] / 1e6:.1f}M in {f['jobs']} jobs); first check: {checks}")


def format_summary(s: dict, days: float) -> str:
    lines = [headline(s, days)]
    if s["groups"]:
        lines.append(f"{'kind':<16}{'model':<8}{'jobs':>5}{'raw':>9}{'median':>8}{'cached':>8}{'peak ctx':>10}"
                     f"{'1st check ok':>14}{'unknown':>9}")
    for g in s["groups"]:
        lines.append(f"{g['kind']:<16}{g['model']:<8}{g['jobs']:>5}{g['raw'] / 1e6:>8.1f}M{g['median_raw'] / 1e6:>7.1f}M"
                     f"{g['cached'] / g['raw'] if g['raw'] else 0:>8.0%}{g['peak_context'] // 1000:>9}k{_rate(g):>14}{g['unknown']:>9}")
    return "\n".join(lines + [f"WARNING {w}" for w in s["warnings"]])


def format_list(rows: list[dict]) -> str:
    """One line per job; times in Turkey time (UTC+3, no DST), as the owner reads them."""
    lines = [f"{'id':<9}{'start (TR)':<13}{'kind':<16}{'c/r':<16}{'model':<8}{'raw':>7}{'cached':>8}{'tools':>6}"
             f"{'peak':>6}{'min':>5}  {'state':<9}{'outcome':<9} title"]
    for r in rows:
        start = datetime.fromtimestamp(r["started"], timezone(timedelta(hours=3))).strftime("%m-%d %H:%M")
        level = f"{r['complexity']}/{r['risk']}" + ("/w" if r["written"] else "")
        lines.append(f"{r['id'][:8]:<9}{start:<13}{r['kind']:<16}{level:<16}{r['model']:<8}{r['raw'] / 1e6:>6.1f}M"
                     f"{r['cached'] / r['raw'] if r['raw'] else 0:>8.0%}{r['tool_calls']:>6}{r['peak_context'] // 1000:>5}k"
                     f"{r['duration_s'] // 60:>5}  {r['state']:<9}{r['outcome']:<9} {r['title'][:60]}")
    return "\n".join(lines) if rows else "no jobs"


def status_lines(now: float, days: float = 7, root: Path | None = None) -> list[str]:
    """The `cimcime status` lines: the headline, then one line per warning."""
    with closing(connect()) as db:
        sync(db, root, now)
        rows = jobs(db, now - days * 86400)
        skipped = skipped_warning(db, now - days * 86400)
    budget, warning = fable_budget()
    s = summarize(rows, budget)
    return [headline(s, days)] + [f"  WARNING {w}" for w in s["warnings"] + [w for w in (skipped, warning) if w]]


# --- CLI ------------------------------------------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cimcime jobs", description="Tokens and first-check outcome per dispatched job")
    sub = p.add_subparsers(dest="action")
    for name, text in (("summary", "by kind and model (the default)"), ("list", "one line per job")):
        s = sub.add_parser(name, help=text)
        s.add_argument("--days", type=float, default=7, help="jobs started in the last N days (default 7)")
        s.add_argument("--json", action="store_true", dest="as_json")
        s.add_argument("--dir", type=Path, default=None, help="project transcript directory (default: this project's)")
        if name == "list":
            s.add_argument("--kind")
            s.add_argument("--model")
    o = sub.add_parser("outcome", help="record the result of a job's first independent check")
    o.add_argument("job", help="agent id (or its first 6+ characters), as the Agent tool reported it")
    o.add_argument("outcome", choices=OUTCOMES)
    o.add_argument("--force", action="store_true", help="correct a wrong entry, or record for a running job")
    o.add_argument("--dir", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def run(argv: list[str]) -> int:
    if not argv or (argv[0].startswith("-") and argv[0] not in ("-h", "--help")):
        argv = ["summary", *argv]
    a = _parser().parse_args(argv)
    budget, warning = fable_budget()
    if warning:
        print(f"warning: {warning}", file=sys.stderr)
    now = time.time()
    try:
        with closing(connect()) as db:
            sync(db, a.dir, now)
            if a.action == "outcome":
                row = record_outcome(db, a.job, a.outcome, a.force, now)
                print(json.dumps({"ok": True, **{k: row[k] for k in ("id", "title", "kind", "model", "raw", "outcome")},
                                  "over_budget": bool(over_budget([row], budget))}, ensure_ascii=False))
                return 0
            rows = jobs(db, now - a.days * 86400)
            skipped = skipped_warning(db, now - a.days * 86400)
    except (ValueError, sqlite3.Error, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    if a.action == "list":
        rows = [r for r in rows if (not a.kind or r["kind"] == a.kind) and (not a.model or r["model"] == a.model)]
        print(json.dumps(rows, indent=2, ensure_ascii=False) if a.as_json else format_list(rows))
        if skipped:  # --json stays a plain array
            print(f"WARNING {skipped}", file=sys.stderr if a.as_json else sys.stdout)
        return 0
    s = summarize(rows, budget)
    s["warnings"] += [skipped] if skipped else []
    print(json.dumps({"days": a.days, "fable_job_budget": budget, **s}, indent=2) if a.as_json else format_summary(s, a.days))
    return 0
