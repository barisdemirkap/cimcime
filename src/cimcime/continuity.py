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
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from cimcime import service, usage_guard, watchdog
from cimcime.config import data_dir
from cimcime.message_log import default_path
from cimcime.workqueue import STALL_AFTER_S, WorkQueue, state_dir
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
    unanswered: Callable[[], object] | None = None,
    activity_files: Callable[[], list[Path]] | None = None,
    usage: Callable[[], dict] | None = None,
    running: Callable[[], bool] | None = None,
    restart: Callable[[], bool] | None = None,
    refresh: Callable[[], str] | None = None,
    alarm: Callable[[str], bool] | None = None,
) -> str:
    d = directory or state_dir()
    now = time.time() if now is None else now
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

    trace: dict[str, object] = {}
    decision, reason = _decide(queue, now, nudges, unanswered, activity_files, usage, running, trace)
    if decision == "nudge" and not dry_run:
        if restart():
            nudges.append(now)
        else:
            decision, reason = "skip", "restart-failed"
    elif decision == "nudge":
        reason = "dry-run"
    state["nudges"] = nudges
    stall = ""
    if not dry_run:
        stall = _stall_alarm(queue, now, decision, reason, trace, state, alarm or send_alarm)
    d.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state), encoding="utf-8")

    line = f"{datetime.fromtimestamp(now, timezone.utc):%Y-%m-%dT%H:%M:%SZ} decision={decision} reason={reason} due={len(queue.due(now))} preds[{_fmt_trace(trace)}] {refreshed}{stall}"
    log = d / "continuity.log"
    with log.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    lines = log.read_text(encoding="utf-8").splitlines()
    if len(lines) > 5000:
        log.write_text("\n".join(lines[-2000:]) + "\n", encoding="utf-8")
    return line


# Skips where waiting is intended or somebody else owns the case: the owner's usage rules
# (defer / stop_dev), a busy session (it will claim work itself), the watchdog's unanswered-message
# and service-down cases.
STALL_EXEMPT_USAGE = {"defer", "stop_dev"}
STALL_EXEMPT_REASONS = {"busy", "unanswered-owner-message", "service-not-running"}


def _stall_alarm(queue, now, decision, reason, trace, state, send) -> str:
    """Tell the owner once per stall: a due item unclaimed for more than STALL_AFTER_S.

    A stall is identified by its longest-waiting item; `state["stall_alarm_item"]` remembers the one
    already reported and is cleared when nothing is due or the queue is paused. Returns a log suffix.
    """
    due = queue.due(now)
    if queue.paused() or not due:
        state.pop("stall_alarm_item", None)
        return ""
    if decision != "skip" or trace.get("usage") in STALL_EXEMPT_USAGE or reason.split()[0] in STALL_EXEMPT_REASONS:
        return ""
    oldest = min(due, key=lambda i: queue.due_at(i, now))
    wait_s = now - queue.due_at(oldest, now)
    if wait_s <= STALL_AFTER_S or state.get("stall_alarm_item") == oldest["id"]:
        return ""
    text = (f"Cimcime: queue item {oldest['id']} has been due for {wait_s / 60:.0f} min and nothing has claimed it "
            f"(driver is skipping: {reason.split()[0]}).")
    try:
        sent = bool(send(text))
    except Exception:  # noqa: BLE001 - an alarm failure must never break the driver pass
        sent = False
    if sent:
        state["stall_alarm_item"] = oldest["id"]
    return " stall-alarm=sent" if sent else " stall-alarm=failed"


def send_alarm(text: str) -> bool:
    """Plain Telegram text to the owner through the watchdog's own sender (same token, chat and transport)."""
    token, chat = watchdog.read_token(), watchdog.owner_chat_id()
    return bool(token and chat and watchdog.send_alert(token, chat, text))


def drill(directory: Path | None = None, now: float | None = None, *, unanswered=None, activity_files=None,
          usage=None, running=None) -> tuple[bool, str]:
    """Dry run of the driver's decision on the real queue and state. Changes nothing: no nudge, no state or
    log file, no queue write (the decision runs on a temp copy of the queue, so a 'defer' verdict cannot
    reschedule real items). Fails when the driver could not decide."""
    d = directory or state_dir()
    now = time.time() if now is None else now
    try:
        queue_file, state_file = d / "queue.json", d / "continuity.state.json"
        with tempfile.TemporaryDirectory() as tmp:
            if queue_file.exists():
                json.loads(queue_file.read_text(encoding="utf-8"))  # strict: unreadable is a failure
                (Path(tmp) / "queue.json").write_text(queue_file.read_text(encoding="utf-8"), encoding="utf-8")
            state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
            nudges = [t for t in state.get("nudges", []) if now - t < 86400]
            decision, reason = _decide(
                WorkQueue(Path(tmp)), now, nudges,
                unanswered or (lambda: watchdog.oldest_unanswered(default_path())),
                activity_files or _default_activity_files,
                usage or (lambda: usage_guard.check(d, now)),
                running or service.is_running)
    except Exception as e:  # noqa: BLE001 - unreadable queue/state or any crash in the decision path is a drill failure
        return False, f"cannot decide: {type(e).__name__}: {e}"
    return True, f"decision={decision} reason={reason.split()[0]}"


def _fmt_trace(trace: dict) -> str:
    """Every predicate evaluated this pass, so one line shows paused/due/usage/idle together."""
    return " ".join(f"{k}={v}" for k, v in trace.items())


def _decide(queue, now, nudges, unanswered, activity_files, usage, running, trace=None) -> tuple[str, str]:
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
    last = max(nudges, default=None)
    if last is not None:
        if now - last < STARTUP_GRACE_S and newest <= last:
            return "skip", "awaiting-session-start"
        if now - last < COOLDOWN_S:
            return "skip", "cooldown-20m"
    if len(nudges) >= DAILY_MAX:
        return "skip", "daily-cap"
    return "nudge", f"due-work idle_min={idle_min:.0f}"
