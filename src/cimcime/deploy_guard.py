"""`cimcime deploy-restart`: decide whether a deploy must restart the live channel session.

Run by .github/workflows/deploy.yml in the live checkout. Reinstalling the service kills the session's
in-flight turn and every background agent (2026-12-09: the deploys of #227 and #228, the latter only
touching scripts/restore-backup.sh, each killed three running agents with exit 137). So:

1. Only a change to something the running session has already loaded needs a restart (RESTART_PATHS):
   the agent definitions, settings and skills under .claude/, the installer and the plists it renders,
   src/cimcime/service.py (renders the unit's --settings hooks and arguments), and deploy.yml. A standalone
   script (backup, restore, netwatch) or any other Python is picked up by its next run without a restart.
   A diff that cannot be read (force push, first push, missing commit) counts as "needs a restart".
2. A service that is down is always (re)installed, busy or not: there is nothing left to kill.
3. A needed restart while background work is running is deferred, not done: one queue item asks the
   session to restart itself once its agents are finished, and the deploy succeeds.

Busy (`busy_reasons`) is read from durable state, the safe side when unsure:
- background Agent/Bash tasks the cimcime session launched with no final <task-notification> yet
  (monitor.session_work on rotation.main_transcript, the same reading handoff and rotation use);
- any subagent transcript (<project>/<session>/subagents/*.jsonl) written in the last BUSY_WINDOW_MIN
  minutes, which also covers a subagent whose launch record the reader did not recognise.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

RESTART_PATHS = re.compile(
    r"^(\.claude/"
    r"|\.github/workflows/deploy\.yml$"
    r"|scripts/install_telegram_launchd\.sh$"
    r"|scripts/com\.cimcime\.(telegram-channel|watchdog)\.plist$"
    r"|src/cimcime/service\.py$)"
)
BUSY_WINDOW_MIN = 3
DEFER_PREFIX = "Deferred session restart after deploy"
CHANNEL_LABEL = "com.cimcime.telegram-channel"


@dataclass(frozen=True)
class Decision:
    action: str  # "restart" | "skip" | "defer"
    reason: str

    def line(self) -> str:
        return f"{self.action} {self.reason}"


def restart_paths(changed: list[str]) -> list[str]:
    """The changed paths that the running session has loaded (each one needs a restart)."""
    return [p for p in changed if RESTART_PATHS.match(p)]


def decide(changed: list[str] | None, service_running: bool, busy: list[str]) -> Decision:
    """changed None = the diff could not be read. busy = why the session is busy (empty: idle)."""
    if not service_running:
        return Decision("restart", "service-down")
    if changed is None:
        why = "unknown-diff"
    else:
        hits = restart_paths(changed)
        if not hits:
            return Decision("skip", f"no-loaded-file-changed ({len(changed)} files)")
        why = "changed: " + ", ".join(hits[:5]) + (f" (+{len(hits) - 5} more)" if len(hits) > 5 else "")
    if busy:
        return Decision("defer", f"{why}; busy: " + "; ".join(busy[:5]))
    return Decision("restart", why)


def changed_files(before: str, after: str, cwd: Path | None = None) -> list[str] | None:
    """`git diff --name-only before after`, or None when git cannot answer (unknown diff)."""
    if not before or set(before) == {"0"}:
        return None
    try:
        out = subprocess.run(["git", "diff", "--name-only", before, after], cwd=cwd,
                             capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return [line for line in out.stdout.splitlines() if line.strip()]


def busy_reasons(root: Path, now: float | None = None, window_min: float = BUSY_WINDOW_MIN) -> list[str]:
    """Why the live session counts as busy; empty when no background work is seen under `root`
    (the session's ~/.claude/projects/<slug> directory)."""
    from cimcime import monitor, rotation

    now = time.time() if now is None else now
    reasons: list[str] = []
    main = rotation.main_transcript(root)
    if main is not None:
        for ts, desc, task in monitor.session_work(main)["background"]:
            reasons.append(f"background task {task} since {ts or '?'}: {desc}")
    try:
        subs = list(root.glob("*/subagents/*.jsonl"))
    except OSError:
        subs = []
    for f in subs:
        try:
            age = now - f.stat().st_mtime
        except OSError:
            continue
        if age < window_min * 60:
            reasons.append(f"subagent transcript {f.parent.parent.name[:8]}/{f.name} written {int(age)}s ago")
    return reasons


def defer(sha: str, queue_dir: Path | None = None) -> dict:
    """One queue item asking the session to restart itself when idle; reuses an open one."""
    from cimcime.workqueue import WorkQueue

    q = WorkQueue(queue_dir)
    open_item = next((i for i in q.list() if str(i.get("task", "")).startswith(DEFER_PREFIX)), None)
    if open_item is not None:
        return {**open_item, "reused": True}
    task = (f"{DEFER_PREFIX} {sha[:12]}: restart {CHANNEL_LABEL} when no background agent is running "
            "(run scripts/install_telegram_launchd.sh in the live checkout)")
    return {**q.add(task, priority=1, source="deploy"), "reused": False}


def run(argv: list[str], running: Callable[[], bool] | None = None, root: Path | None = None,
        queue_dir: Path | None = None) -> int:
    """Prints one line: `<restart|skip|defer> <reason>`. deploy.yml reinstalls only on `restart`."""
    from cimcime import rotation, service

    p = argparse.ArgumentParser(prog="cimcime deploy-restart", description=__doc__.splitlines()[0])
    p.add_argument("--before", default="", help="the push's previous head (github.event.before)")
    p.add_argument("--after", required=True, help="the deployed commit (github.sha)")
    a = p.parse_args(argv)
    changed = changed_files(a.before, a.after)
    up = (running or service.is_running)()
    needed = up and (changed is None or bool(restart_paths(changed)))
    busy = busy_reasons(root or rotation.transcript_root()) if needed else []
    d = decide(changed, up, busy)
    line = d.line()
    if d.action == "defer":
        item = defer(a.after, queue_dir)
        line += f" -> queue#{item.get('id')}{' (existing)' if item.get('reused') else ''}"
    print(line)
    return 0
