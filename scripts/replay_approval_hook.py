#!/usr/bin/env python3
"""Replay the Bash commands of past Claude Code sessions through the approval hook. Nothing is executed.

    python3 scripts/replay_approval_hook.py ~/.claude/projects/<project> [--days 7] [--examples FILE]

Reads every *.jsonl below the folder (main sessions and subagents), passes each Bash command to
`approval_hook.check` and prints counts only. Commands can contain secrets, so they are never printed. `--examples`
writes the blocked commands, with likely credentials masked, to a private file (mode 0600) for local reading: masking
is a best effort, so never commit or share that file.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from cimcime import approval_hook  # noqa: E402

_SECRET = re.compile(
    r"(?i)(gh[pousr]_|github_pat_|sk-|xox[a-z]-|AKIA|AIza|eyJ)[\w\-.]{8,}|bot\d{6,}:[\w-]+|\b\d{8,}:[\w-]{30,}"
    r"|(authorization|bearer|basic|cookie|password|passwd|secret|token|api[_-]?key)(['\"]?\s*[:= ]\s*)\S+"
    r"|//[^/\s:@]+:[^/\s@]+@|\b[A-Za-z0-9+/_-]{40,}\b"
)


def bash_calls(folder: Path, since: datetime):
    """(command, its folder, is subagent) of every Bash call since then, each id once."""
    seen = set()
    for path in sorted(folder.rglob("*.jsonl")):
        if path.stat().st_mtime < since.timestamp():
            continue
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if '"Bash"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                    when = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00"))
                    blocks = entry["message"]["content"]
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                if when < since or not isinstance(blocks, list):
                    continue
                for b in blocks:
                    if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Bash" and b.get("id") not in seen:
                        seen.add(b.get("id"))
                        command = (b.get("input") or {}).get("command")
                        if isinstance(command, str):
                            yield command, str(entry.get("cwd") or ""), bool(entry.get("isSidechain")) or "subagents" in path.parts


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--days", type=float, default=7)
    ap.add_argument("--examples", type=Path, help="private file for the blocked commands, credentials masked")
    opts = ap.parse_args()
    since = datetime.now(timezone.utc) - timedelta(days=opts.days)
    totals, blocked, rules, rows = Counter(), Counter(), Counter(), []
    for command, cwd, sub in bash_calls(opts.folder.expanduser(), since):
        kind = "subagent" if sub else "main"
        totals[kind] += 1
        try:
            verdict = approval_hook.check(command, cwd)
        except Exception as exc:  # noqa: BLE001 - the hook blocks on this too
            verdict = approval_hook.Verdict(None, f"crash-{type(exc).__name__}", "hook error")
        if verdict:
            blocked[kind] += 1
            rules[verdict.rule, verdict.reason] += 1
            rows.append({"rule": verdict.rule, "reason": verdict.reason, "kind": kind, "command": _SECRET.sub("<masked>", command)})
    n, b = sum(totals.values()), sum(blocked.values())
    print(f"commands {n} (main {totals['main']}, subagents {totals['subagent']}), since {since:%Y-%m-%d %H:%M} UTC")
    print(f"blocked  {b} (main {blocked['main']}, subagents {blocked['subagent']}), {100 * b / max(n, 1):.2f}%")
    for (rule, reason), count in rules.most_common():
        print(f"{count:6} {rule}: {reason[:150]}")
    if opts.examples:
        fd = os.open(opts.examples, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            for row in sorted(rows, key=lambda r: r["rule"]):
                out.write(json.dumps(row) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
