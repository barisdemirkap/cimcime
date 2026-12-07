"""Worker meter and daily worker cap (plan WP4, ADR-0023).

A *worker* is any subagent run: a transcript under ``<session>/subagents/`` in a Claude Code project
transcript directory (the same split ``usage_report`` uses). Its agent type comes from the sibling
``agent-*.meta.json`` (``agentType``), else ``unknown``; its model from each API response.

Token measure ("tokens")
    ``input_tokens + cache_creation_input_tokens + cache_read_input_tokens + output_tokens`` of one API
    call (records merged by ``message.id``, last usage block wins). The daily cap and the calibration
    (``usage_calibrate``) use this same measure, so a cap can be set from tokens per percentage point.
Day
    UTC date of the call's timestamp.

Not metered: ``claude -p`` runs (no transcript), and workers started from another working directory
(their transcripts live in another project directory) unless ``[workers] transcript_dir`` points there.

Only aggregates leave this module; no transcript text is read beyond the usage fields.
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

TOKEN_FIELDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
CAP_ENV = "CIMCIME_WORKER_DAILY_CAP"
CAP_REASON = "worker-daily-cap"


def _epoch(ts: str) -> float | None:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def agent_type(transcript: Path) -> str:
    try:
        meta = json.loads(transcript.with_suffix(".meta.json").read_text(encoding="utf-8"))
        return str(meta.get("agentType") or "unknown")
    except (OSError, ValueError, AttributeError):
        return "unknown"


def load_calls(files: list[tuple[Path, bool]], skipped: dict | None = None) -> list[dict]:
    """One dict per API call: t (epoch), day, model, agent, sub, tokens {field: n}. files: (path, is_subagent).

    Never raises on bad input: an unreadable file, undecodable bytes (replaced), a malformed line or a
    record with a non-numeric usage field is skipped. `skipped`, when given, is filled with counts
    {"files": n, "records": n} so a caller can report them."""
    if skipped is None:
        skipped = {}
    skipped.setdefault("files", 0)
    skipped.setdefault("records", 0)
    calls: dict[str, dict] = {}
    for path, is_sub in files:
        agent = agent_type(path) if is_sub else "main"
        try:
            with path.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"assistant"' not in line:
                        continue
                    try:
                        _merge_record(calls, json.loads(line), agent, is_sub)
                    except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
                        skipped["records"] += 1  # RecursionError: a worker can write JSON nested past the limit
        except OSError:  # also a read error mid-file: what was read so far stays
            skipped["files"] += 1
    out = []
    for c in calls.values():
        if c["tokens"] is None:
            continue
        try:
            c["day"] = datetime.fromtimestamp(c["t"], timezone.utc).strftime("%Y-%m-%d")
        except (ValueError, OverflowError, OSError):
            skipped["records"] += 1
            continue
        out.append(c)
    return out


def _count(value) -> int:
    """A usage field as a non-negative int; anything else (string, float junk, bool) raises ValueError."""
    if value is None:
        return 0
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"bad usage value {value!r}")
    return value


def _merge_record(calls: dict, rec, agent: str, is_sub: bool) -> None:
    if not isinstance(rec, dict) or rec.get("type") != "assistant" or not isinstance(rec.get("message"), dict):
        return
    msg = rec["message"]
    key = msg.get("id") or rec.get("uuid")
    t = _epoch(rec.get("timestamp") or "")
    if not key or not isinstance(key, str) or t is None:
        return
    usage = msg.get("usage")
    tokens = {f: _count(usage.get(f)) for f in TOKEN_FIELDS} if isinstance(usage, dict) else None  # raises first
    c = calls.setdefault(key, {"t": t, "model": str(msg.get("model") or "unknown"), "agent": agent,
                               "sub": is_sub, "tokens": None})
    if tokens is not None:
        c["tokens"] = tokens


def total(c: dict) -> int:
    return sum(c["tokens"].values())


def project_files(root: Path, since: float | None = None, subagents_only: bool = False) -> list[tuple[Path, bool]]:
    """Transcripts of one project directory. `since` skips files last written before it (cheap prefilter)."""
    files = [] if subagents_only else [(p, False) for p in sorted(root.glob("*.jsonl"))]
    files += [(p, True) for p in sorted(root.glob("*/subagents/*.jsonl"))]
    if since is None:
        return files
    out = []
    for p, sub in files:
        try:
            if p.stat().st_mtime >= since:
                out.append((p, sub))
        except OSError:
            continue
    return out


def daily(calls: list[dict], since: str | None = None) -> dict:
    """{day: {"tokens": n, "calls": n, "by": {"agent/model": tokens}}} over worker (subagent) calls only."""
    days: dict[str, dict] = defaultdict(lambda: {"tokens": 0, "calls": 0, "by": defaultdict(int)})
    for c in calls:
        if not c["sub"] or (since and c["day"] < since):
            continue
        d = days[c["day"]]
        n = total(c)
        d["tokens"] += n
        d["calls"] += 1
        d["by"][f"{c['agent']}/{c['model']}"] += n
    return {day: {"tokens": d["tokens"], "calls": d["calls"], "by": dict(sorted(d["by"].items()))}
            for day, d in sorted(days.items())}


def _day_start(now: float) -> float:
    d = datetime.fromtimestamp(now, timezone.utc)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def next_reset(now: float) -> float:
    """Next UTC midnight: when today's worker tokens start again from zero."""
    return _day_start(now) + 86400


def tokens_today(root: Path, now: float | None = None, skipped: dict | None = None) -> int:
    now = time.time() if now is None else now
    start = _day_start(now)
    today = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    calls = load_calls(project_files(root, since=start, subagents_only=True), skipped)
    return sum(total(c) for c in calls if c["day"] == today)


# --- config -------------------------------------------------------------------------------------------

def _workers_config() -> dict:
    from cimcime.config import load_config

    try:
        section = load_config().get("workers") or {}
    except (OSError, ValueError):
        return {}
    return section if isinstance(section, dict) else {}


def cap_setting() -> tuple[int | None, str | None]:
    """(cap, error). cap None = off (the default). $CIMCIME_WORKER_DAILY_CAP overrides
    `[workers] daily_token_cap` in cimcime.toml; 0, empty or absent is off. Only a positive integer (a TOML
    integer, or a string of digits) is a cap; anything else (true/false, a float, a negative, text) is off
    and reported, so a typo never blocks dispatch."""
    raw = os.environ.get(CAP_ENV)
    if raw is None:
        raw = _workers_config().get("daily_token_cap")
    if raw is None or (isinstance(raw, str) and raw.strip() in ("", "0")) or (type(raw) is int and raw == 0):
        return None, None
    invalid = f"invalid worker daily cap {raw!r} (needs a positive integer): cap off"
    if type(raw) is int:  # not bool, not float
        cap = raw
    elif isinstance(raw, str) and raw.strip().isdigit():
        cap = int(raw.strip())
    else:
        return None, invalid
    return (cap, None) if cap > 0 else (None, invalid)


def transcript_root() -> Path:
    configured = _workers_config().get("transcript_dir")
    if configured and not os.environ.get("CIMCIME_TRANSCRIPT_DIR"):
        return Path(str(configured)).expanduser()
    from cimcime import rotation

    return rotation.transcript_root()


def cap_status(now: float | None = None, root: Path | None = None) -> dict | None:
    """None when the cap is off; else {cap, used, reached, resets_at, resets_at_epoch} (plus `skipped` when
    malformed transcript lines were ignored). An invalid setting gives {cap: None, error}. Never raises: if
    the meter itself fails, the cap is *unknown* ({used: None, reached: None, error}) and blocks nothing."""
    now = time.time() if now is None else now
    try:
        cap, error = cap_setting()
    except Exception as exc:  # noqa: BLE001 - a broken setting must never block dispatch
        return {"cap": None, "error": f"worker daily cap setting unreadable ({type(exc).__name__}: {exc}): cap off"}
    if cap is None:
        return {"cap": None, "error": error} if error else None
    reset = next_reset(now)
    out = {"cap": cap, "resets_at": datetime.fromtimestamp(reset, timezone.utc).isoformat().replace("+00:00", "Z"),
           "resets_at_epoch": int(reset)}
    skipped: dict = {}
    try:
        used = tokens_today(root or transcript_root(), now, skipped)
    except Exception as exc:  # noqa: BLE001 - a meter failure must never refuse work
        return {**out, "used": None, "reached": None,
                "error": f"worker meter failed ({type(exc).__name__}: {exc}): cap unknown, nothing refused"}
    out.update(used=used, reached=used >= cap)
    if skipped.get("files") or skipped.get("records"):
        out["skipped"] = skipped
    if skipped.get("files"):
        out["warning"] = (f"worker meter could not read {skipped['files']} transcript file(s): "
                          "used tokens may be undercounted")
    return out


def cap_warnings(status: dict | None) -> list[str]:
    """stderr lines for a cap that is configured but not (fully) enforced: invalid setting, meter failure,
    unreadable transcript files. Empty when the cap is off or healthy."""
    if not status:
        return []
    return [f"warning: {status[k]}" for k in ("error", "warning") if status.get(k)]


def cap_line(status: dict | None) -> str:
    """One `cimcime status` line with the cap state, so an unenforced cap leaves a visible trace."""
    if status is None:
        return "worker daily cap: off"
    if status.get("cap") is None:
        return f"worker daily cap: off ({status.get('error', 'not set')})"
    if status.get("used") is None:
        return f"worker daily cap: {status['cap']:,} tokens, used unknown ({status.get('error', 'meter failed')})"
    state = "REACHED" if status.get("reached") else "ok"
    extra = f"; {status['warning']}" if status.get("warning") else ""
    return (f"worker daily cap: {status['used']:,} / {status['cap']:,} tokens today ({state}, "
            f"resets {status['resets_at']}){extra}")


# --- model picks (token audit 2026-12-07, item 8) ----------------------------------------------------
# One JSON line per `model-select` call: kind, complexity, risk, verdict and the resulting model, so the opus
# share of worker dispatches can be reviewed after a week. Written next to the queue (state dir).

PICK_LOG_ENV = "CIMCIME_PICK_LOG"
PICK_LOG_FILE = "model-picks.jsonl"


def pick_log_path() -> Path:
    if os.environ.get(PICK_LOG_ENV):
        return Path(os.environ[PICK_LOG_ENV])
    from cimcime.workqueue import state_dir

    return state_dir() / PICK_LOG_FILE


def log_pick(kind: str, complexity: str, risk: str, verdict: str, model: str | None, refused: bool,
             built_by: str | None = None, now: float | None = None, path: Path | None = None) -> None:
    """Append one pick. Never raises: a logging failure must not change what the picker returned."""
    row = {"t": int(time.time() if now is None else now), "kind": kind, "complexity": complexity, "risk": risk,
           "verdict": verdict, "model": model, "refused": refused}
    if built_by:
        row["built_by"] = built_by
    try:
        target = path or pick_log_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except Exception:  # noqa: BLE001
        pass


def pick_summary(days: float = 7, now: float | None = None, path: Path | None = None) -> dict:
    """{days, picks, refused, by_model {model: n}, opus_share (opus picks / non-refused picks, or None),
    opus_by {"kind/complexity": n}} over the last `days`. Malformed lines are skipped."""
    now = time.time() if now is None else now
    since = now - days * 86400
    by_model: dict[str, int] = defaultdict(int)
    opus_by: dict[str, int] = defaultdict(int)
    picks = refused = 0
    try:
        lines = (path or pick_log_path()).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            row = json.loads(line)
            if float(row["t"]) < since:
                continue
        except (ValueError, TypeError, KeyError):
            continue
        picks += 1
        if row.get("refused"):
            refused += 1
            continue
        model = str(row.get("model"))
        by_model[model] += 1
        if model == "opus":
            opus_by[f"{row.get('kind')}/{row.get('complexity')}"] += 1
    chosen = picks - refused
    return {"days": days, "picks": picks, "refused": refused, "by_model": dict(sorted(by_model.items())),
            "opus_share": round(by_model.get("opus", 0) / chosen, 3) if chosen else None,
            "opus_by": dict(sorted(opus_by.items(), key=lambda kv: -kv[1]))}


def pick_line(summary: dict) -> str:
    """One `cimcime status` line."""
    if not summary["picks"]:
        return f"model picks ({summary['days']:g}d): none logged"
    models = ", ".join(f"{m} {n}" for m, n in summary["by_model"].items()) or "-"
    share = "n/a" if summary["opus_share"] is None else f"{summary['opus_share']:.0%}"
    top = ", ".join(f"{k} {n}" for k, n in list(summary["opus_by"].items())[:3])
    return (f"model picks ({summary['days']:g}d): {summary['picks']} ({summary['refused']} refused); {models}; "
            f"opus share {share}" + (f" (top: {top})" if top else ""))


# --- CLI ----------------------------------------------------------------------------------------------

def format_table(report: dict) -> str:
    lines = [f"{'day':<11}{'calls':>7}{'tokens':>14}  by agent/model (tokens)"]
    for day, r in report.items():
        by = ", ".join(f"{k}={v:,}" for k, v in sorted(r["by"].items(), key=lambda kv: -kv[1])) or "-"
        lines.append(f"{day:<11}{r['calls']:>7}{r['tokens']:>14,}  {by}")
    return "\n".join(lines) if report else "no worker (subagent) calls found"


def run(argv: list[str]) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="cimcime worker-meter", description="Per-day worker (subagent) tokens by agent type and model")
    p.add_argument("--dir", type=Path, default=None, help="project transcript directory (default: this project's)")
    p.add_argument("--since", default=None, help="first day to include, YYYY-MM-DD (UTC)")
    p.add_argument("--json", action="store_true", dest="as_json")
    p.add_argument("--picks", action="store_true", help="model-select picks instead: opus share by kind/complexity")
    p.add_argument("--days", type=float, default=7, help="with --picks: window in days (default 7)")
    a = p.parse_args(argv)
    if a.picks:
        summary = pick_summary(a.days)
        print(json.dumps(summary, indent=2) if a.as_json else pick_line(summary))
        return 0
    root = a.dir or transcript_root()
    since_epoch = _epoch(a.since + "T00:00:00+00:00") if a.since else None
    report = daily(load_calls(project_files(root, since=since_epoch, subagents_only=True)), a.since)
    status = cap_status()
    for line in cap_warnings(status):
        print(line, file=sys.stderr)
    if a.as_json:
        print(json.dumps({"days": report, "cap": status}, indent=2))
    else:
        print(format_table(report))
        print(f"daily cap: {'off' if status is None else status}")
    return 0
