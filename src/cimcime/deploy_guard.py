"""`cimcime deploy-restart` and `cimcime update-restart`: must a deploy, or the daily update of the claude binary
and its plugins, restart the live channel session?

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

The daily update (.github/workflows/update-claude-code.yml) follows rules 2 and 3 as well; for it a restart is needed
when the version of claude or of an installed plugin is not what `update-restart --record` wrote down before the upgrades
(2026-12-25: it restarted with nothing upgraded and killed five agents). Unreadable versions count as "needs a restart".

Busy (`busy_reasons`) is read from durable state, the safe side when unsure:
- background Agent/Bash tasks the cimcime session launched with no final <task-notification> yet
  (monitor.session_work on rotation.main_transcript, the same reading handoff and rotation use);
- any subagent transcript (<project>/<session>/subagents/*.jsonl) written in the last BUSY_WINDOW_MIN
  minutes, which also covers a subagent whose launch record the reader did not recognise.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from cimcime.ci_wait import Runner, run_cmd

RESTART_PATHS = re.compile(
    r"^(\.claude/"
    r"|\.github/workflows/deploy\.yml$"
    r"|scripts/install_telegram_launchd\.sh$"
    r"|scripts/com\.cimcime\.(telegram-channel|watchdog)\.plist$"
    r"|src/cimcime/service\.py$)"
)
BUSY_WINDOW_MIN = 3
DEFER_PREFIX = "Deferred session restart"  # finds the open item, whether a deploy or an update queued it
VERSIONS_FILE = "update-versions.json"  # in the state dir, from `update-restart --record` until the decision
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


def _decide(why: str, skip: str, service_running: bool, busy: list[str]) -> Decision:
    """why = what needs a restart (empty: nothing, then `skip` says so). busy = why the session is busy (empty: idle)."""
    if not service_running:
        return Decision("restart", "service-down")
    if not why:
        return Decision("skip", skip)
    if busy:
        return Decision("defer", f"{why}; busy: " + "; ".join(busy[:5]))
    return Decision("restart", why)


def _changed(hits: list[str]) -> str:
    return "changed: " + ", ".join(hits[:5]) + (f" (+{len(hits) - 5} more)" if len(hits) > 5 else "")


def _deploy_why(changed: list[str] | None) -> tuple[str, str]:
    """(why, skip) for _decide. changed None = the diff could not be read."""
    if changed is None:
        return "unknown-diff", ""
    hits = restart_paths(changed)
    return (_changed(hits) if hits else ""), f"no-loaded-file-changed ({len(changed)} files)"


def _update_why(before: dict[str, str] | None, after: dict[str, str] | None) -> tuple[str, str]:
    """(why, skip) for _decide. None = the versions could not be read."""
    if before is None or after is None:
        return "unknown-versions", ""
    hits = [f"{name} {before.get(name, 'none')} -> {after.get(name, 'none')}"
            for name in sorted({*before, *after}) if before.get(name) != after.get(name)]
    return (_changed(hits) if hits else ""), f"no-version-changed ({len(after)} checked)"


def decide(changed: list[str] | None, service_running: bool, busy: list[str]) -> Decision:
    """The decision for a deploy. changed None = the diff could not be read."""
    return _decide(*_deploy_why(changed), service_running, busy)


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


def installed_versions(runner: Runner = run_cmd) -> dict[str, str] | None:
    """{"claude" or plugin: version}; None when they cannot be read. Built-in plugins come with the binary."""
    rc, version, _ = runner(["claude", "--version"])
    rc_plugins, listed, _ = runner(["claude", "plugin", "list", "--json"])
    if rc or rc_plugins or not version.strip():
        return None
    try:
        plugins = json.loads(listed)
        if not isinstance(plugins, list):
            return None
        return {"claude": version.strip(), **{f"{p['id']} ({p.get('scope')})": str(p.get("version"))
                                              for p in plugins if not p["id"].endswith("@builtin")}}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def _recorded_versions(path: Path) -> dict[str, str] | None:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def defer(cause: str, source: str, queue_dir: Path | None = None) -> dict:
    """One queue item asking the session to restart itself when idle; reuses an open one, whatever its cause:
    any restart picks up everything that changed."""
    from cimcime.workqueue import WorkQueue

    q = WorkQueue(queue_dir)
    open_item = next((i for i in q.list() if str(i.get("task", "")).startswith(DEFER_PREFIX)), None)
    if open_item is not None:
        return {**open_item, "reused": True}
    task = (f"{DEFER_PREFIX} after {cause}: restart {CHANNEL_LABEL} when no background agent is running "
            "(run scripts/install_telegram_launchd.sh in the live checkout)")
    return {**q.add(task, priority=1, source=source), "reused": False}


def _answer(why: str, skip: str, cause: str, source: str, running: Callable[[], bool] | None, root: Path | None,
            queue_dir: Path | None) -> None:
    """Prints one line: `<restart|skip|defer> <reason>`. The workflows reinstall only on `restart`."""
    from cimcime import rotation, service

    up = (running or service.is_running)()
    busy = busy_reasons(root or rotation.transcript_root()) if up and why else []
    d = _decide(why, skip, up, busy)
    line = d.line()
    if d.action == "defer":
        item = defer(cause, source, queue_dir)
        line += f" -> queue#{item.get('id')}{' (existing)' if item.get('reused') else ''}"
    print(line)


def run(argv: list[str], running: Callable[[], bool] | None = None, root: Path | None = None,
        queue_dir: Path | None = None) -> int:
    """`cimcime deploy-restart`, run by deploy.yml."""
    p = argparse.ArgumentParser(prog="cimcime deploy-restart", description="must this deploy restart the session?")
    p.add_argument("--before", default="", help="the push's previous head (github.event.before)")
    p.add_argument("--after", required=True, help="the deployed commit (github.sha)")
    a = p.parse_args(argv)
    why, skip = _deploy_why(changed_files(a.before, a.after))
    _answer(why, skip, f"deploy {a.after[:12]}", "deploy", running, root, queue_dir)
    return 0


def run_update(argv: list[str], running: Callable[[], bool] | None = None, root: Path | None = None,
               state: Path | None = None, versions: Callable[[], dict[str, str] | None] = installed_versions) -> int:
    """`cimcime update-restart`, run by update-claude-code.yml: with --record before the upgrades, without it after."""
    from cimcime.workqueue import state_dir

    p = argparse.ArgumentParser(prog="cimcime update-restart", description="must this update restart the session?")
    p.add_argument("--record", action="store_true", help="only write down the installed versions, before the upgrades")
    a = p.parse_args(argv)
    state = state or state_dir()
    path = state / VERSIONS_FILE
    before = _recorded_versions(path)
    if a.record:
        # A record still here is from a run that ended before its decision: what it upgraded still needs one.
        found = versions() if before is None else before
        if before is None and found is not None:
            state.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(found), encoding="utf-8")
        print(f"versions before the update: {found or 'unknown'}")
        return 0
    why, skip = _update_why(before, versions())
    _answer(why, skip, f"update ({why})", "update", running, root, state)
    path.unlink(missing_ok=True)
    return 0
