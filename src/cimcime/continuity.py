"""Continuity driver (ADR-0018), run every 5 minutes by the service manager (`cimcime continuity`).

When due work sits in the queue and the channel session is idle, restart the session so a fresh
one runs its startup protocol (`unanswered-messages`, then `queue next`). All of these must hold:
queue not paused; a due item exists; no unanswered owner message (the watchdog owns that case);
the service is running; terminal AND transcript idle >= IDLE_MIN (any activity = busy = never
restart, running background agents must not be killed); usage verdict normal/watch and fresh;
cooldowns (1 per 30 min, 8 per 24 h, and 10 min for a new session to show activity).
Every pass appends one line to continuity.log.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from cimcime import rotation, service, usage_guard, watchdog
from cimcime.config import data_dir
from cimcime.message_log import default_path
from cimcime.workqueue import WorkQueue, state_dir
from cimcime.usage_guard import DEFER_PCT

IDLE_MIN = 10
STALE_USAGE_IDLE_MIN = 30
COOLDOWN_S = 20 * 60
DAILY_MAX = 30  # was 8: exhausted by 23:30 and stalled the 12-03 night shift (owner m2429)
STARTUP_GRACE_S = 10 * 60
DEFER_FALLBACK_S = 30 * 60


def defer_until_from(usage: dict, now: float) -> float:
    """Epoch to wake up after a 'defer' verdict: the reset of the window at or above the defer threshold."""
    resets = usage.get("resets_at") or {}
    key = "five_hour" if (usage.get("five_hour") or 0) >= DEFER_PCT else "seven_day"
    try:
        t = float(resets.get(key))
        if t > now:
            return t
    except (TypeError, ValueError):
        pass
    return now + DEFER_FALLBACK_S


def newest_activity(files: list[Path]) -> float | None:
    mt = []
    for f in files:
        try:
            mt.append(f.stat().st_mtime)
        except OSError:
            continue
    return max(mt) if mt else None


def _default_activity_files() -> list[Path]:
    logs = data_dir() / "logs"
    return watchdog.activity_files([logs / "launchd-telegram-channel.out", logs / "channel.out"])


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def run_once(
    directory: Path | None = None,
    now: float | None = None,
    *,
    dry_run: bool = False,
    rotation_check: Callable[[bool], tuple[str, bool]] | None = None,
    unanswered: Callable[[], object] | None = None,
    activity_files: Callable[[], list[Path]] | None = None,
    usage: Callable[[], dict] | None = None,
    running: Callable[[], bool] | None = None,
    restart: Callable[[], bool] | None = None,
    refresh: Callable[[], str] | None = None,
) -> str:
    d = directory or state_dir()
    now = time.time() if now is None else now
    # Rotation reads its own defaults (terminal log as the watchdog finds it): pass only what was injected.
    injected = {"unanswered": unanswered, "activity_files": activity_files}
    queue = WorkQueue(d)
    state_file = d / "continuity.state.json"
    state = _load(state_file)
    nudges = [t for t in state.get("nudges", []) if now - t < 86400]
    unanswered = unanswered or (lambda: watchdog.oldest_unanswered(default_path()))
    activity_files = activity_files or _default_activity_files
    usage = usage or (lambda: usage_guard.check(d, now))
    running = running or service.is_running
    restart = restart or service.restart
    # Keep the usage snapshot fresh while idle (queue 135); never blocks or fails the pass.
    refresh = refresh or (lambda: usage_guard.refresh_if_stale(d, now, paused=queue.paused()))
    try:
        refreshed = refresh()
    except Exception as e:  # noqa: BLE001
        refreshed = f"refresh-error {type(e).__name__}"

    # Rotation restarts (ADR-0022) are kept apart from the driver's nudges: they start the same grace and
    # cooldown, but never count toward DAILY_MAX (a rotation must not cause daily-cap skips).
    rotation_restarts = [t for t in state.get("rotation_restarts", []) if now - t < 86400]
    trace: dict[str, object] = {}
    decision, reason = _decide(queue, now, nudges, unanswered, activity_files, usage, running, trace,
                               other_restarts=rotation_restarts)
    if decision == "nudge" and not dry_run:
        if restart():
            nudges.append(now)
        else:
            decision, reason = "skip", "restart-failed"
    elif decision == "nudge":
        reason = "dry-run"
    if decision != "nudge":  # a nudge already restarted the session this pass
        restarted = _rotation(trace, rotation_check or (lambda dry: rotation.tick(
            d, now, dry_run=dry, unanswered=injected["unanswered"], activity_files=injected["activity_files"], usage=usage,
            running=running, restart=restart)), dry_run)
        if restarted:
            rotation_restarts.append(now)
            # PR #186 (stall alarm): its alarm fires only on decision=skip and runs after this block, so a pass
            # whose rotation just restarted the session can never page the owner. Keep it that way on merge.
            decision, reason = "rotate", f"session-rotated(driver:{reason.split()[0]})"
    state["nudges"] = nudges
    state["rotation_restarts"] = rotation_restarts
    d.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state), encoding="utf-8")

    line = f"{datetime.fromtimestamp(now, timezone.utc):%Y-%m-%dT%H:%M:%SZ} decision={decision} reason={reason} due={len(queue.due(now))} preds[{_fmt_trace(trace)}] {refreshed}"
    log = d / "continuity.log"
    with log.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    lines = log.read_text(encoding="utf-8").splitlines()
    if len(lines) > 5000:
        log.write_text("\n".join(lines[-2000:]) + "\n", encoding="utf-8")
    return line


def _rotation(trace: dict, check: Callable[[bool], tuple[str, bool]], dry_run: bool) -> bool:
    """Session rotation (ADR-0022): off by default, so this normally only records what it would do
    (`rotation=would-rotate reason=...`). Never breaks the pass."""
    try:
        fragment, restarted = check(dry_run)
    except Exception as e:  # noqa: BLE001
        fragment, restarted = f"error reason={type(e).__name__}", False
    trace["rotation"] = fragment
    return restarted


def _fmt_trace(trace: dict) -> str:
    """Every predicate evaluated this pass, so one line shows paused/due/usage/idle together."""
    return " ".join(f"{k}={v}" for k, v in trace.items())


def _decide(queue, now, nudges, unanswered, activity_files, usage, running, trace=None,
            other_restarts=()) -> tuple[str, str]:
    trace = {} if trace is None else trace
    trace["paused"] = queue.paused()
    if trace["paused"]:
        return "skip", "paused"
    trace["due"] = len(queue.due(now))
    if not trace["due"]:
        return "skip", "no-due-items"
    waiting = unanswered()
    trace["unanswered_age_min"] = f"{getattr(waiting, 'age_min', 0):.0f}" if waiting else "none"
    # A fresh message belongs to the live session/watchdog; one unanswered for IDLE_MIN+ means
    # the session missed it, so waking it is exactly what is needed (owner m2367).
    if waiting and getattr(waiting, "age_min", 0) < IDLE_MIN:
        return "skip", "unanswered-owner-message"
    trace["running"] = running()
    if not trace["running"]:
        return "skip", "service-not-running"
    u = usage()
    verdict = u.get("verdict")
    trace["usage"] = verdict
    if verdict == "defer":
        until = defer_until_from(u, now)
        n = queue.defer_due(until, now)
        return "skip", f"usage-defer deferred={n} until={datetime.fromtimestamp(until, timezone.utc):%Y-%m-%dT%H:%M:%SZ}"
    # "unknown" means the usage data is stale. Only a running session refreshes it, so blocking on it
    # deadlocks (12-03 4h stall): a long-idle session may be woken anyway; the woken session itself
    # refuses large jobs while usage is unknown (usage-check rule).
    stale_ok = verdict == "unknown"
    if verdict not in ("normal", "watch") and not stale_ok:
        return "skip", f"usage-{verdict}"
    newest = newest_activity(activity_files())
    if newest is None:
        return "skip", "no-activity-data"
    idle_min = (now - newest) / 60
    trace["idle_min"] = f"{idle_min:.0f}"
    if idle_min < (STALE_USAGE_IDLE_MIN if stale_ok else IDLE_MIN):
        return "skip", f"busy idle_min={idle_min:.0f}" if not stale_ok else f"usage-unknown idle_min={idle_min:.0f}"
    last = max([*nudges, *other_restarts], default=None)  # any restart starts grace and cooldown
    if last is not None:
        if now - last < STARTUP_GRACE_S and newest <= last:
            return "skip", "awaiting-session-start"
        if now - last < COOLDOWN_S:
            return "skip", "cooldown-20m"
    if len(nudges) >= DAILY_MAX:  # driver nudges only
        return "skip", "daily-cap"
    return "nudge", f"due-work idle_min={idle_min:.0f}"
