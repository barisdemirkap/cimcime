"""Transcript-based usage report (`cimcime usage-report`, plan WP0).

Reads Claude Code session transcripts (``*.jsonl`` plus ``<session>/subagents/*.jsonl``) and prints
aggregates only: no transcript text ever leaves this module.

Definitions
-----------
API call
    One distinct ``message.id`` among assistant records. A single API response is written as several
    records (one per content block), so records are merged by id; the last usage block wins.
Context size
    ``input_tokens + cache_creation_input_tokens + cache_read_input_tokens`` of an API call.
Main vs subagent
    Records in ``subagents/`` files count as ``sub`` calls, all others as ``main``.
Bookkeeping-only turn (main turns that use at least one tool)
    A turn is bookkeeping-only when EVERY tool_use block in it is bookkeeping:
    * ``Bash`` whose command, after removing quoted strings and ``cd ...`` segments, consists only of
      ``cimcime`` calls to ``log-message``, ``log-decision``, ``usage-check``, ``recent-messages`` or
      ``unanswered-messages`` (invoked as ``cimcime ...`` or ``python -m cimcime.cli ...``); or
    * ``Agent`` dispatching the ``turkish-translator`` subagent.
    Any other tool (a Telegram reply, Read, Edit, a different Bash command, another agent) makes the
    turn real work. Share = bookkeeping-only turns / tool-using main turns.
Dispatch
    An ``Agent`` tool_use in a main transcript, counted by ``subagent_type`` and ``model`` (the
    tool input's ``model``, else ``default``).
Day
    UTC date of the call's timestamp.

Spot-check (2026-12-04, seed 1; tool names and cimcime subcommands only, no content): 10 turns classified
bookkeeping-only and 10 classified real work (each containing a bookkeeping tool plus another). 20/20
agreed with a manual reading: the bookkeeping sample was log-message/log-decision/recent-messages calls
and translator dispatches; the real sample always held a Telegram reply, `voice`, a non-translator
Agent, or an opaque shell function `c`, which the rule conservatively keeps as real work. The share here
(about 11%) is lower than the plan's 28% because the plan also counted turns outside this project's
transcripts; the rule itself is stricter on `&&` chains with non-bookkeeping commands.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path

BOOKKEEPING_SUBCOMMANDS = ("log-message", "log-decision", "usage-check", "recent-messages", "unanswered-messages")
TRANSLATOR = "turkish-translator"

_QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")
_SEGMENT_SPLIT = re.compile(r"&&|\|\||[;|\n]")
_CIMCIME_CALL = re.compile(
    r"^(?:uv run )?(?:python3? -m cimcime\.cli|cimcime)\s+(" + "|".join(BOOKKEEPING_SUBCOMMANDS) + r")\b"
)


def is_bookkeeping_bash(command: str) -> bool:
    """True when the command is only cimcime bookkeeping calls (plus `cd`)."""
    stripped = _QUOTED.sub("''", command)
    found = False
    for seg in _SEGMENT_SPLIT.split(stripped):
        seg = seg.strip()
        if not seg or seg.startswith("cd ") or seg == "cd":
            continue
        # drop trailing redirections like `>/dev/null 2>&1`
        seg = re.sub(r"\s*\d*>>?\s*\S+|\s*2>&1|\s*&$", "", seg).strip()
        if not _CIMCIME_CALL.match(seg):
            return False
        found = True
    return found


def is_bookkeeping_tool(name: str, tool_input: dict) -> bool:
    if name == "Bash":
        return is_bookkeeping_bash(str(tool_input.get("command", "")))
    if name in ("Agent", "Task"):
        return tool_input.get("subagent_type") == TRANSLATOR
    return False


def is_bookkeeping_turn(tools: list[tuple[str, dict]]) -> bool:
    return bool(tools) and all(is_bookkeeping_tool(n, i) for n, i in tools)


def _percentile(sorted_vals: list[int], p: float) -> int:
    if not sorted_vals:
        return 0
    idx = min(len(sorted_vals) - 1, max(0, round(p * (len(sorted_vals) - 1))))
    return sorted_vals[idx]


def load_turns(files: list[tuple[Path, bool]]) -> list[dict]:
    """Merge assistant records into one dict per API call. files: (path, is_subagent)."""
    turns: dict[str, dict] = {}
    for path, is_sub in files:
        try:
            fh = path.open(encoding="utf-8")
        except OSError:
            continue
        with fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("type") != "assistant" or not isinstance(rec.get("message"), dict):
                    continue
                msg = rec["message"]
                key = msg.get("id") or rec.get("uuid")
                if not key:
                    continue
                t = turns.setdefault(key, {"day": None, "ctx": None, "tools": [], "sub": is_sub, "model": msg.get("model")})
                ts = rec.get("timestamp")
                if ts and not t["day"]:
                    t["day"] = str(ts)[:10]
                usage = msg.get("usage")
                if isinstance(usage, dict):
                    t["ctx"] = sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
                for block in msg.get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        t["tools"].append((block.get("name", ""), block.get("input") or {}))
    return [t for t in turns.values() if t["day"]]


def find_transcripts(root: Path) -> list[tuple[Path, bool]]:
    files = [(p, False) for p in sorted(root.glob("*.jsonl"))]
    files += [(p, True) for p in sorted(root.glob("*/subagents/*.jsonl"))]
    return files


def build_report(turns: list[dict], since: str | None = None) -> dict:
    days: dict[str, dict] = defaultdict(lambda: {"calls_main": 0, "calls_sub": 0, "ctx": [], "tool_turns": 0, "bookkeeping_turns": 0, "dispatches": Counter()})
    for t in turns:
        if since and t["day"] < since:
            continue
        d = days[t["day"]]
        d["calls_sub" if t["sub"] else "calls_main"] += 1
        if t["ctx"] is not None:
            d["ctx"].append(t["ctx"])
        if t["sub"]:
            continue
        if t["tools"]:
            d["tool_turns"] += 1
            if is_bookkeeping_turn(t["tools"]):
                d["bookkeeping_turns"] += 1
        for name, inp in t["tools"]:
            if name in ("Agent", "Task"):
                d["dispatches"][f"{inp.get('subagent_type') or 'general-purpose'}/{inp.get('model') or 'default'}"] += 1
    out = {}
    for day in sorted(days):
        d = days[day]
        ctx = sorted(d["ctx"])
        out[day] = {
            "api_calls": d["calls_main"] + d["calls_sub"],
            "main_calls": d["calls_main"],
            "subagent_calls": d["calls_sub"],
            "context_p50": _percentile(ctx, 0.5),
            "context_p90": _percentile(ctx, 0.9),
            "tool_turns": d["tool_turns"],
            "bookkeeping_turns": d["bookkeeping_turns"],
            "bookkeeping_share": round(d["bookkeeping_turns"] / d["tool_turns"], 3) if d["tool_turns"] else 0.0,
            "dispatches": dict(sorted(d["dispatches"].items())),
        }
    return out


def default_root() -> Path:
    """Claude Code's transcript dir for the current working directory."""
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(Path.cwd()))
    return Path.home() / ".claude" / "projects" / slug


def format_table(report: dict) -> str:
    lines = [f"{'day':<11}{'calls':>7}{'main':>7}{'sub':>7}{'ctx p50':>10}{'ctx p90':>10}{'bk turns':>10}{'bk share':>9}  dispatches"]
    for day, r in report.items():
        disp = ", ".join(f"{k}={v}" for k, v in r["dispatches"].items()) or "-"
        lines.append(
            f"{day:<11}{r['api_calls']:>7}{r['main_calls']:>7}{r['subagent_calls']:>7}{r['context_p50']:>10}{r['context_p90']:>10}"
            f"{r['bookkeeping_turns']:>5}/{r['tool_turns']:<4}{r['bookkeeping_share']:>8.0%}  {disp}"
        )
    return "\n".join(lines)


def run(argv: list[str]) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="cimcime usage-report", description="Per-day usage aggregates from Claude Code transcripts")
    p.add_argument("--dir", type=Path, default=None, help="transcript directory (default: this project's)")
    p.add_argument("--since", default=None, help="first day to include, YYYY-MM-DD (UTC)")
    p.add_argument("--json", action="store_true", dest="as_json")
    a = p.parse_args(argv)
    root = a.dir or default_root()
    report = build_report(load_turns(find_transcripts(root)), a.since)
    print(json.dumps(report, indent=2) if a.as_json else format_table(report))
    return 0
