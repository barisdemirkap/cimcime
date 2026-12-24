"""Continuity driver (ADR-0018), run every 5 minutes by the service manager (`cimcime continuity`).

When due work sits in the queue and the channel session is idle, restart the session so a fresh
one runs its startup protocol (`unanswered-messages`, then `queue next`). All of these must hold:
queue not paused; a due item exists; no unanswered owner message (the watchdog owns that case);
the service is running; transcripts (subagents included) idle >= IDLE_MIN, and the terminal too, but
output there without a transcript write counts for TERMINAL_BUSY_MIN only (a hung call keeps its spinner
running); any activity = busy = never restart; no live background command or agent, within the limits in
background.py (skip reasons `background-*`), which also end `busy` when the main session itself is silent; usage verdict normal/watch and fresh;
a stale ('unknown') verdict is read from its last reset times (infer_stale_verdict, driver only);
cooldowns (1 per 20 min, 30 per 24 h, and 10 min for a new session to show activity).
Before a nudge restarts the session, a fresh handoff brief is stored (the `cimcime handoff` path), so
the new session's `handoff --latest` reads the state the killed session left, not an old brief.
Storing never blocks the restart: a failure is logged (`brief=error:...`) and the restart goes on.
Rotation restarts store and verify their own brief (rotation.tick).
A nudge after which no session wrote a transcript is a failed start: see _failed_start for what follows.
Every pass appends one line to continuity.log.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from cimcime import background as bg
from cimcime import rotation, service, startcheck, usage_guard, watchdog
from cimcime.message_log import default_path
from cimcime.workqueue import STALL_AFTER_S, QueueCorrupt, WorkQueue, state_dir
from cimcime.usage_guard import DEFER_PCT

IDLE_MIN = 10
# Terminal output alone means busy until this long after the last transcript write. The longest legitimate
# silence is one foreground Bash call, 10 min at most (its result is a transcript write); the rest is margin.
# Override: CIMCIME_TERMINAL_BUSY_MIN or [continuity] terminal_busy_min in cimcime.toml.
TERMINAL_BUSY_MIN = 15.0
STALE_USAGE_IDLE_MIN = 30
COOLDOWN_S = 20 * 60
# A main session that waits silently for background work is normal for this long (88 min at most with an agent
# writing); after it the stall alarm's 30 min run, so the owner hears at about 2 h, before the restart at 2.5 h.
BACKGROUND_NORMAL_MIN = 90
BACKGROUND_ITEM_S = 4 * 3600  # the same item waited this long behind background work, main session alive or not
DAILY_MAX = 30  # was 8: exhausted by 23:30 and stalled the 12-03 night shift (owner m2429)
STARTUP_GRACE_S = 10 * 60
FAILED_STARTS_MAX = 3  # after this many nudges in a row without a session: tell the owner and slow down
FAILED_START_RETRY_S = 3600  # then one restart an hour (still under DAILY_MAX)
DEFER_FALLBACK_S = 30 * 60
STALL_ALARM_GAP_S = 6 * 3600  # minimum gap between two stall/queue alarms, whatever their cause
# A window's reset can never be further ahead than the window itself; the slack absorbs clock skew. A reset
# beyond this is garbage (an epoch in ms, a corrupt file) and must never park the queue (PR #199 review F1).
WINDOW_MAX_AHEAD_S = {"five_hour": 5 * 3600 + 30 * 60, "seven_day": 7 * 86400 + 6 * 3600}
STALE_INFER_MAX_AGE_S = 5 * 3600  # older stale readings are not inferred from (one five-hour window)


def _epoch(value) -> float | None:
    try:
        t = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return t if math.isfinite(t) and t > 0 else None


def _plausible_reset(key: str, value, now: float) -> float | None:
    """The reset time of window `key`, or None when it is missing, not a finite positive epoch in seconds,
    or further ahead of `now` than the window's length plus slack (WINDOW_MAX_AHEAD_S)."""
    t = _epoch(value)
    return t if t is not None and t - now <= WINDOW_MAX_AHEAD_S[key] else None


def _iso(t: float) -> str:
    """UTC ISO time for a log line; never raises on an odd value."""
    try:
        return f"{datetime.fromtimestamp(t, timezone.utc):%Y-%m-%dT%H:%M:%SZ}"
    except (OverflowError, OSError, ValueError, TypeError):
        return "invalid"


def defer_until_from(usage: dict, now: float) -> float:
    """Epoch to wake up after a 'defer' verdict: the reset of the window at or above the defer threshold.
    A missing, past or implausible reset (see _plausible_reset) falls back to now + DEFER_FALLBACK_S."""
    resets = usage.get("resets_at") or {}
    key = "five_hour" if (usage.get("five_hour") or 0) >= DEFER_PCT else "seven_day"
    t = _plausible_reset(key, resets.get(key), now)
    return t if t is not None and t > now else now + DEFER_FALLBACK_S


# At capture time a window's reset is always ahead of the capture; one earlier than this before the
# reading (e.g. seconds-until-reset stored instead of an epoch) is garbage.
RESET_BEFORE_READING_SLACK_S = 300


def infer_stale_verdict(usage: dict, now: float) -> tuple[str, float | None]:
    """Driver-only reading of an 'unknown' (stale) usage verdict from its last reading's reset times.

    Returns ("defer", until) when a window last seen at >= DEFER_PCT has not reset yet (wait for its reset),
    ("normal", None) when every window last seen at >= WATCH_PCT has reset since and no reset time is missing,
    and ("stale", None) otherwise: missing or garbage data, a reset time further ahead than its window allows
    (_plausible_reset) or further before the reading than RESET_BEFORE_READING_SLACK_S, a reading older than STALE_INFER_MAX_AGE_S, or a window last seen at watch level that
    has not reset (today's behaviour, STALE_USAGE_IDLE_MIN).

    A window last seen below WATCH_PCT counts as fine even if it has not reset. Usage may well have grown
    since (another session on the account, a broken statusline hook), but waking is still safe: the woken
    session runs usage-check itself and refuses large jobs while the verdict is unknown, and cooldown,
    startup grace and the daily cap still bound the wakes. The reading-age bound keeps this to recent data.
    "defer" only makes the driver skip this pass; it never writes to the queue (see _decide).
    Never shown or quoted (ADR-0018).
    """
    last, resets, age = usage.get("last_seen"), usage.get("_resets_at"), usage.get("age_s")
    if not isinstance(last, dict) or not isinstance(resets, dict):
        return "stale", None
    if not isinstance(age, (int, float)) or isinstance(age, bool) or not 0 <= age <= STALE_INFER_MAX_AGE_S:
        return "stale", None
    blocked: list[float] = []
    fine = True
    for key in ("five_hour", "seven_day"):
        pct, reset = last.get(key), _plausible_reset(key, resets.get(key), now)
        if not isinstance(pct, (int, float)) or isinstance(pct, bool) or reset is None:
            return "stale", None
        if reset < now - age - RESET_BEFORE_READING_SLACK_S:  # a reset is always ahead of its reading: garbage
            return "stale", None
        if reset <= now or pct < usage_guard.WATCH_PCT:
            continue
        if pct >= DEFER_PCT:
            blocked.append(reset)
        fine = False
    if blocked:
        return "defer", max(blocked)
    return ("normal", None) if fine else ("stale", None)


def newest_activity(files: list[Path]) -> float | None:
    mt = []
    for f in files:
        try:
            mt.append(f.stat().st_mtime)
        except OSError:
            continue
    return max(mt) if mt else None


def terminal_busy_min() -> float:
    """TERMINAL_BUSY_MIN or its override; a value that is not a finite number >= 0 keeps the default."""
    from cimcime.config import load_config

    try:
        value = os.environ.get("CIMCIME_TERMINAL_BUSY_MIN") or load_config()["continuity"]["terminal_busy_min"]
        minutes = float(value)
    except (OSError, ValueError, TypeError, KeyError):
        return TERMINAL_BUSY_MIN
    return minutes if math.isfinite(minutes) and minutes >= 0 else TERMINAL_BUSY_MIN


def _default_activity_files() -> list[Path]:
    return watchdog.activity_files(rotation.terminal_logs(), rotation.session_workdir())


def _load(path: Path) -> dict:
    """The state file; {} when it is missing or damaged, because a pass that crashes on it stops the driver."""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _between(value, start: float, end: float) -> bool:
    return isinstance(value, (int, float)) and start <= value <= end


def _last_day(state: dict, key: str, now: float) -> list[float]:
    """The times in state[key] within the last 24 h; anything else there is damage."""
    times = state.get(key)
    return [t for t in times if _between(t, now - 86400, now)] if isinstance(times, list) else []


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
    alarm: Callable[[str], bool] | None = None,
    feed: Callable[[], dict] | None = None,
    lag: Callable[[], object] | None = None,
    health: Callable[[], object] | None = None,
    brief: Callable[[Path, float], int] | None = None,
    blocker: Callable[[], str | None] | None = None,
    background: Callable[[], bg.Evidence] | None = None,
) -> str:
    d = directory or state_dir()
    now = time.time() if now is None else now
    # Rotation reads its own defaults (terminal log as the watchdog finds it): pass only what was injected.
    injected = {"unanswered": unanswered, "activity_files": activity_files}
    queue = WorkQueue(d)
    state_file = d / "continuity.state.json"
    state = _load(state_file)
    nudges = _last_day(state, "nudges", now)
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
    rotation_restarts = _last_day(state, "rotation_restarts", now)
    trace: dict[str, object] = {}
    queue_unreadable = False
    failed = failed_starts(nudges, activity_files(), now) if nudges else 0
    if failed:  # no session came up to look at the gap
        state.pop("gap_woken", None)
    try:
        decision, reason = _decide(queue, now, nudges, unanswered, activity_files, usage, running, trace,
                                   other_restarts=rotation_restarts, background=background, state=state)
    except QueueCorrupt:
        # Without this the pass crashed before the stall alarm ran: nothing told the owner until the drill.
        decision, reason, queue_unreadable = "error", "queue-unreadable", True
    brief_note = start_note = ""
    if not failed:
        state.pop("start_failure", None)
        state.pop("start_alarm_at", None)
    elif decision == "nudge" and not dry_run:
        decision, reason, start_note = _failed_start(
            failed, reason, nudges, now, state, blocker or startcheck.start_blocker, alarm or send_alarm)
    if decision == "nudge" and not dry_run:
        brief_note = " " + _store_brief(brief or store_handoff_brief, d, now)
        if restart():
            nudges.append(now)
            if trace.get("_gap"):  # also after a nudge for due work: the new session is told of the gap at its start
                watchdog.note_gap(trace["_gap"], state, "gap_woken")
        else:
            decision, reason = "skip", "restart-failed"
    elif decision == "nudge":
        reason = "dry-run"
    # A nudge already restarted the session this pass; after a failed start another restart cannot help.
    if decision != "nudge" and not reason.startswith("start-"):
        restarted = _rotation(trace, rotation_check or (lambda dry: rotation.tick(
            d, now, dry_run=dry, unanswered=injected["unanswered"], activity_files=injected["activity_files"], usage=usage,
            running=running, restart=restart)), dry_run or reason.startswith("background-"))
        if restarted:
            rotation_restarts.append(now)
            # PR #186 (stall alarm): its alarm fires only on decision=skip and runs after this block, so a pass
            # whose rotation just restarted the session can never page the owner. Keep it that way on merge.
            decision, reason = "rotate", f"session-rotated(driver:{reason.split()[0]})"
    state["nudges"] = nudges
    state["rotation_restarts"] = rotation_restarts
    stall = ""
    if not dry_run:
        stall = _stall_alarm(queue, now, decision, reason, trace, state, alarm or send_alarm, queue_unreadable)
        stall += _feed_index(feed or _default_feed, lag or _default_lag, state, now, alarm or send_alarm)
        if not queue_unreadable:
            stall += _health_alarm(health or _default_health, state, now, alarm or send_alarm, queue)
    d.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state), encoding="utf-8")

    due = "?" if queue_unreadable else len(queue.due(now))
    line = f"{datetime.fromtimestamp(now, timezone.utc):%Y-%m-%dT%H:%M:%SZ} decision={decision} reason={reason} due={due} preds[{_fmt_trace(trace)}] {refreshed}{brief_note}{start_note}{stall}"
    log = d / "continuity.log"
    with log.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    lines = log.read_text(encoding="utf-8").splitlines()
    if len(lines) > 5000:
        log.write_text("\n".join(lines[-2000:]) + "\n", encoding="utf-8")
    return line


def failed_starts(nudges: list[float], files: list[Path], now: float) -> int:
    """Nudges since any session last wrote a transcript, not counting one still in its startup grace.
    Transcripts only: a session stuck on a dialog can still write to the terminal log. 0 when no transcript
    is visible (nothing can be concluded)."""
    newest = newest_activity([f for f in files if f.suffix == ".jsonl"])
    if newest is None:
        return 0
    return sum(1 for t in nudges if t > newest and now - t >= STARTUP_GRACE_S)


def _failed_start(failed: int, reason: str, nudges: list[float], now: float, state: dict, blocker, send
                  ) -> tuple[str, str, str]:
    """The next step when earlier nudges brought no session up: (decision, reason, log suffix).

    A nudge is already a full service restart, so repeating it is not an escalation (2026-12-21: 16 in 6 h).
    - claude cannot start at all (startcheck): no restart. A start held by the macOS dialog continues by
      itself once approved; anything else is probed again next pass. The owner is told at once.
    - claude starts but FAILED_STARTS_MAX nudges gave no session: the owner is told, one restart an hour.
    - fewer failures than that: nudge again.
    The reason is kept in state `start_failure`; the alarm repeats every STALL_ALARM_GAP_S while it lasts."""
    try:
        why = blocker()
    except Exception as e:  # noqa: BLE001 - a broken probe must not stop the driver
        why, note = None, f" start-probe=error:{type(e).__name__}"
    else:
        note = f" start-probe={why or 'ok'}"
    if why is None and failed < FAILED_STARTS_MAX:
        return "nudge", reason, note
    blocked, why = why is not None, why or "session-never-started"
    state["start_failure"] = {"at": now, "why": why, "failed_nudges": failed}
    last = state.get("start_alarm_at")
    if not isinstance(last, (int, float)) or now - last >= STALL_ALARM_GAP_S:
        sent = _send(send, f"Cimcime is not running: {failed} restart(s) brought no session up. "
                           f"{startcheck.advice(why)}")
        if sent:
            state["start_alarm_at"] = state["last_alarm_at"] = now  # replaces the vaguer stall alarm
        note += " start-alarm=" + ("sent" if sent else "failed")
    if blocked:
        return "skip", f"start-blocked:{why} failed_nudges={failed}", note
    if now - max(nudges) < FAILED_START_RETRY_S:
        return "skip", f"start-failed:{why} failed_nudges={failed}", note
    return "nudge", f"{reason} failed_nudges={failed}", note


# Skips where waiting is intended or somebody else owns the case: the owner's usage rules
# (defer / stop_dev, and a stale reading inferred as defer), the watchdog's unanswered-message and
# service-down cases. A busy session is not exempt as such: it stops the stall clock (see _stall_alarm).
STALL_EXEMPT_USAGE = {"defer", "stop_dev"}
STALL_EXEMPT_INFERRED = {"defer"}
STALL_EXEMPT_REASONS = {"unanswered-owner-message", "service-not-running"}


def _session_busy(reason: str, trace: dict) -> bool:
    """The main session wrote within IDLE_MIN; terminal output or a subagent's write does not count (a hung turn
    would hold the stall clock back forever). With a stale usage verdict _decide logs
    `usage-unknown` below STALE_USAGE_IDLE_MIN, but under IDLE_MIN that session is just as busy."""
    idle = trace.get("_main_idle_min")
    return idle is not None and idle < IDLE_MIN and (reason.split()[0] == "busy" or reason.startswith("usage-unknown"))


def _background_normal(reason: str, trace: dict) -> bool:
    """Held for background work or a subagent that writes, and not yet for unusually long."""
    writing = trace.get("_transcript_idle_min", IDLE_MIN) < IDLE_MIN and reason.startswith(("busy", "usage-unknown"))
    return (writing or reason.startswith("background-")) and trace.get("_main_idle_min", 0) < BACKGROUND_NORMAL_MIN


def _held_too_long(oldest: dict, reason: str, state: dict, now: float) -> bool:
    """The same item has been first in line behind background work for BACKGROUND_ITEM_S."""
    held = state.get("background_item")
    if not (isinstance(held, dict) and held.get("id") == oldest["id"] and _between(held.get("since"), 0, now)):
        if not reason.startswith("background-"):
            return False
        state["background_item"] = held = {"id": oldest["id"], "since": now}
    return reason.startswith("background-") and now - held["since"] >= BACKGROUND_ITEM_S


def _alarm_gap_open(state: dict, now: float) -> bool:
    last = state.get("last_alarm_at")
    return not _between(last, now - STALL_ALARM_GAP_S + 1e-3, now)


def _send(send, text: str) -> bool:
    try:
        return bool(send(text))
    except Exception:  # noqa: BLE001 - an alarm failure must never break the driver pass
        return False


def _stall_alarm(queue, now, decision, reason, trace, state, send, queue_unreadable=False) -> str:
    """Tell the owner once per stall: a due item unclaimed for more than STALL_AFTER_S, or a queue the
    driver cannot read. Returns a log suffix.

    Once per stall: `stall_alarm_sent_at` is set when the alarm goes out and cleared only when nothing is
    due or the queue is paused (an item claimed while others are still overdue is the same stall);
    `queue_alarm_sent_at` likewise until the queue reads again. On top, no two alarms within
    STALL_ALARM_GAP_S (`last_alarm_at`, never cleared).

    The wait clock starts at the later of the item's due time and the last pass that saw the session busy
    or, for less than BACKGROUND_NORMAL_MIN, waiting for background work
    (`stall_busy_at`), so time the session spent legitimately working is not counted. This was chosen over
    exempting `cooldown-20m` / `awaiting-session-start`: a session that is restarted and never comes up
    produces only nudge / awaiting-session-start / cooldown passes, which an exemption would hide until
    the daily cap (about 10 h); the busy clock still pages after 30 min because that session never shows
    activity.

    No quiet hours on purpose: a stall at night is when work should continue.

    Known gaps, not covered here: (1) another Claude session writing transcripts in the same project
    directory keeps the session "busy" forever, so the clock never runs; (2) if the driver job itself is not
    running, nothing here runs at all (the daily drill exercises the decision, not the job's schedule).
    """
    state.pop("stall_alarm_item", None)  # marker of the first version, keyed on an item id
    if queue_unreadable:
        if state.get("queue_alarm_sent_at") or not _alarm_gap_open(state, now):
            return ""
        sent = _send(send, "Cimcime: the work queue (queue.json) is unreadable, so the continuity driver cannot "
                           "see or start due work. A copy is kept as queue.json.corrupt-*; fix or restore the file.")
        if sent:
            state["queue_alarm_sent_at"] = state["last_alarm_at"] = now
        return " stall-alarm=sent" if sent else " stall-alarm=failed"
    state.pop("queue_alarm_sent_at", None)
    due = queue.due(now)
    if queue.paused() or not due:
        state.pop("stall_alarm_sent_at", None)
        state.pop("stall_busy_at", None)
        state.pop("background_item", None)
        return ""
    if decision != "skip":
        state.pop("background_item", None)
    oldest = min(due, key=lambda i: queue.due_at(i, now))
    held = _held_too_long(oldest, reason, state, now)
    if not held and (_session_busy(reason, trace) or _background_normal(reason, trace)):
        state["stall_busy_at"] = now
        return ""
    if (decision != "skip" or trace.get("usage") in STALL_EXEMPT_USAGE
            or trace.get("usage_inferred") in STALL_EXEMPT_INFERRED or reason.split()[0] in STALL_EXEMPT_REASONS):
        return ""
    if state.get("stall_alarm_sent_at") or not _alarm_gap_open(state, now):
        return ""
    due_since = queue.due_at(oldest, now)
    busy_at = state.get("stall_busy_at")
    clock_start = max(due_since, busy_at) if _between(busy_at, 0, now) else due_since
    if not held and now - clock_start <= STALL_AFTER_S:
        return ""
    text = (f"Cimcime: queue item {oldest['id']} has been due for {(now - due_since) / 60:.0f} min and nothing has "
            f"claimed it (driver is skipping: {reason.split()[0]}).")
    if reason.startswith("background-"):
        text += (" The session is waiting for background work that is still running; it is restarted once the main "
                 f"session has written nothing for {bg.MAIN_MAX_S / 3600:.1f} h.")
    sent = _send(send, text)
    if sent:
        state["stall_alarm_sent_at"] = state["last_alarm_at"] = now
    return " stall-alarm=sent" if sent else " stall-alarm=failed"


INDEX_ALARM_GAP_S = 86400  # memory plan 1.2: one index alarm a day at most


def _default_feed() -> dict:
    from cimcime import memory

    # Unattended: never prune (deletion stays with the manual `cimcime memory-index`), short lock wait.
    return memory.feed(memory.default_path(), default_path(), prune=False, busy_timeout_ms=2000)


def _default_lag():
    from cimcime import memory

    return memory.index_lag(memory.default_path(), default_path())


def _feed_index(feed, lag, state: dict, now: float, send) -> str:
    """Feed the memory index (memory plan 1.2: a running, monitored process feeds it), then alarm once a
    day when lag still exceeds LAG_ALARM_S. Returns a log suffix. Never breaks the pass."""
    from cimcime import memory

    try:
        fed = feed()
        out = " index=busy" if fed.get("busy") else f" index=+{int(fed.get('added', 0))}"
    except Exception as e:  # noqa: BLE001
        out = f" index=error {type(e).__name__}"
    try:
        current = lag()
    except Exception as e:  # noqa: BLE001
        return out + f" lag=error {type(e).__name__}"
    out += f" lag={current.lag_s / 60:.0f}m"
    if current.lag_s <= memory.LAG_ALARM_S:
        return out
    last = state.get("index_alarm_at")
    if isinstance(last, (int, float)) and now - last < INDEX_ALARM_GAP_S:
        return out
    sent = _send(send, f"Cimcime: memory index stale: {current.rows_behind} rows not indexed, the oldest "
                       f"{current.lag_s / 3600:.1f} h old (last fed {current.last_fed_at or 'never recorded'}). "
                       "The continuity driver feeds it every 5 minutes; see `cimcime doctor`.")
    if sent:
        state["index_alarm_at"] = now
    return out + (" index-alarm=sent" if sent else " index-alarm=failed")


HEALTH_CHECK_GAP_S = 3600  # the transcript scan behind the compaction-health check runs at most hourly
HEALTH_ALARM_GAP_S = 86400


def _default_health():
    """None in legacy mode: nothing to judge, and no transcript scan."""
    from cimcime import doctor, memory
    from cimcime.config import memory_mode

    mode = memory_mode()[0]
    memory.note_mode(mode)  # the first tick in a new mode starts the 24 h warn-only window
    if mode == "legacy":
        return None
    return doctor.compaction_health_check()


def _health_alarm(health, state: dict, now: float, send, queue) -> str:
    """Gate (a): when the compaction-health check fails (mode compact/budget only), alarm the owner once a
    day and open a queue item, so the live session owns the response (plan section 9 kill rules) and the
    weekly workflow review sees it. Never breaks the pass."""
    last = state.get("health_checked_at")
    if isinstance(last, (int, float)) and now - last < HEALTH_CHECK_GAP_S:
        return ""
    state["health_checked_at"] = now
    try:
        check = health()
    except Exception as e:  # noqa: BLE001
        return f" health=error {type(e).__name__}"
    if check is None:
        return ""
    if check.ok or not check.required:
        return " health=ok"
    sent_at = state.get("health_alarm_at")
    if isinstance(sent_at, (int, float)) and now - sent_at < HEALTH_ALARM_GAP_S:
        return " health=bad"
    text = f"Cimcime: memory health check failed: {check.detail[:400]}"
    try:
        queue.add(f"Memory health alarm: {check.detail[:300]}. Diagnose with `cimcime doctor` and "
                  "`cimcime context-report`; apply the memory plan section 9 kill rules (roll back to legacy "
                  "if one fired).", priority=1, project="cimcime", now=now, source="cimcime:continuity")
    except Exception:  # noqa: BLE001 - the alarm still goes out
        pass
    sent = _send(send, text)
    if sent:
        state["health_alarm_at"] = now
    return " health=bad health-alarm=" + ("sent" if sent else "failed")


def send_alarm(text: str) -> bool:
    """Plain Telegram text to the owner through the watchdog's own sender (same token, chat and transport)."""
    token, chat = watchdog.read_token(), watchdog.owner_chat_id()
    return bool(token and chat and watchdog.send_alert(token, chat, text))


def drill(directory: Path | None = None, now: float | None = None, *, unanswered=None, activity_files=None,
          usage=None, running=None, background=None) -> tuple[bool, str]:
    """Dry run of the driver's decision on the real queue and state. Changes nothing: no nudge, no state or
    log file, no queue write (the decision runs on a temp copy of the queue, so a 'defer' verdict cannot
    reschedule real items). Fails when the driver could not decide or cannot see the session at all
    (no-activity-data); a skip for any other reason is ok."""
    d = directory or state_dir()
    now = time.time() if now is None else now
    try:
        queue_file, state_file = d / "queue.json", d / "continuity.state.json"
        with tempfile.TemporaryDirectory() as tmp:
            if queue_file.exists():
                json.loads(queue_file.read_text(encoding="utf-8"))  # strict: unreadable is a failure
                (Path(tmp) / "queue.json").write_text(queue_file.read_text(encoding="utf-8"), encoding="utf-8")
            state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
            nudges, rotation_restarts = _last_day(state, "nudges", now), _last_day(state, "rotation_restarts", now)
            decision, reason = _decide(
                WorkQueue(Path(tmp)), now, nudges,
                unanswered or (lambda: watchdog.oldest_unanswered(default_path())),
                activity_files or _default_activity_files,
                usage or (lambda: usage_guard.check(d, now)),
                running or service.is_running, other_restarts=rotation_restarts, background=background, state=state)
        # Blind driver: no terminal log and no transcript visible (the 12-04 template had no WorkingDirectory,
        # so from / it found nothing and still said ok). Checked even when nothing is due.
        if reason != "no-activity-data" and newest_activity((activity_files or _default_activity_files)()) is None:
            decision, reason = "skip", "no-activity-data"
    except Exception as e:  # noqa: BLE001 - unreadable queue/state or any crash in the decision path is a drill failure
        return False, f"cannot decide: {type(e).__name__}: {e}"
    if reason == "no-activity-data":
        return False, f"driver is blind: decision={decision} reason=no-activity-data (no terminal log or session transcript found from {Path.cwd()})"
    return True, f"decision={decision} reason={reason.split()[0]}"


def store_handoff_brief(directory: Path, now: float) -> int:
    """Store a handoff brief exactly as `cimcime handoff` does (same sources, settings and memory.db),
    stamped with `now` so the nudge that follows is the restart it was written for. Returns the summary id."""
    from cimcime import handoff, memory

    s = rotation.Settings.load()
    path = rotation.main_transcript()
    st = handoff.gather(directory, default_path(), path, now,
                        session_id=rotation.session_id_of(path) if path else None,
                        context_tokens=rotation.context_tokens(path) if path else None,
                        outbound_count=s.outbound_count, promise_window_h=s.promise_window_h)
    return int(handoff.write(memory.default_path(), st, s.brief_max_tokens)["summary_id"])


def _store_brief(store: Callable[[Path, float], int], directory: Path, now: float) -> str:
    """Log fragment for the brief stored before a nudge. Never raises: the restart must go on."""
    try:
        return f"brief=summaries#{store(directory, now)}"
    except Exception as e:  # noqa: BLE001 - a brief failure must never block the restart
        return f"brief=error:{type(e).__name__}"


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
    return " ".join(f"{k}={v}" for k, v in trace.items() if not k.startswith("_"))


def _decide(queue, now, nudges, unanswered, activity_files, usage, running, trace=None,
            other_restarts=(), background=None, state=None) -> tuple[str, str]:
    trace = {} if trace is None else trace
    trace["paused"] = queue.paused()
    if trace["paused"]:
        return "skip", "paused"
    trace["due"] = len(queue.due(now))
    waiting = unanswered() if not trace["due"] else None
    # An owner message (or an unseen-id gap, cimcime.missed) that waited IDLE_MIN+ wakes the session even with
    # an empty queue: 12-21 two owner messages sat 16 h because only due work could wake it.
    # A gap does so once: it stays open until a session acknowledges it.
    owner_wait = bool(waiting) and getattr(waiting, "age_min", 0) >= IDLE_MIN and (
        not watchdog.is_gap(waiting) or watchdog.gap_is_new(waiting, state or {}, "gap_woken"))
    if not trace["due"] and not owner_wait:
        return "skip", "no-due-items"
    waiting = waiting or unanswered()
    trace["unanswered_age_min"] = f"{getattr(waiting, 'age_min', 0):.0f}" if waiting else "none"
    # A fresh message belongs to the live session/watchdog; one unanswered for IDLE_MIN+ means
    # the session missed it, so waking it is exactly what is needed (owner m2367). A gap is no known message.
    gap = bool(waiting) and watchdog.is_gap(waiting)
    trace["_gap"] = waiting if gap else None
    if waiting and not gap and getattr(waiting, "age_min", 0) < IDLE_MIN:
        return "skip", "unanswered-owner-message"
    trace["running"] = running()
    if not trace["running"]:
        return "skip", "service-not-running"
    u = usage()
    verdict = u.get("verdict")
    trace["usage"] = verdict
    if verdict == "defer":
        until = defer_until_from(u, now)
        until_s = _iso(until)  # built before the queue write so a formatting error can never follow it
        n = queue.defer_due(until, now)
        return "skip", f"usage-defer deferred={n} until={until_s}"
    # "unknown" means the usage data is stale. Only a running session refreshes it, so blocking on it
    # deadlocks (12-03 4h stall): a long-idle session may be woken anyway; the woken session itself
    # refuses large jobs while usage is unknown (usage-check rule).
    stale_ok = verdict == "unknown"
    if verdict not in ("normal", "watch") and not stale_ok:
        return "skip", f"usage-{verdict}"
    if stale_ok:  # the last reading's reset times may settle it (driver only, never quoted)
        inferred, until = infer_stale_verdict(u, now)
        trace["usage_inferred"] = inferred
        if inferred == "defer":  # like stop_dev: skip and re-evaluate next pass; the queue is never touched
            return "skip", f"usage-unknown inferred=defer until={_iso(until)}"
        stale_ok = inferred == "stale"
    files = activity_files()
    newest, transcript = newest_activity(files), newest_activity([f for f in files if f.suffix == ".jsonl"])
    if newest is None:
        return "skip", "no-activity-data"
    terminal_idle = (now - newest) / 60
    main_at = bg.main_write_at()
    main_at = main_at if main_at is not None else transcript if transcript is not None else newest
    # The watchdog reads a gap in the message ids as a message too; nobody is known to wait for an answer there.
    owner_age_s = waiting.age_min * 60 if waiting and not watchdog.is_gap(waiting) else None
    over = bg.over_limit(now, main_at, owner_age_s)
    trace["_main_idle_min"] = (now - main_at) / 60
    if transcript is not None:
        transcript_idle = (now - transcript) / 60
        trace["_transcript_idle_min"] = transcript_idle  # exact value for the stall alarm; not logged
        if transcript_idle >= terminal_busy_min():
            newest = transcript
    idle_min = (now - newest) / 60
    trace["idle_min"] = f"{idle_min:.0f}"
    if transcript is not None and idle_min < transcript_idle:  # busy on terminal output alone
        trace["transcript_idle_min"] = f"{transcript_idle:.0f}"
    elif terminal_idle < idle_min:  # output goes on, but nothing has been written for too long: a hung turn
        trace["terminal_idle_min"] = f"{terminal_idle:.0f}"
    if over:  # only others write: a subagent, a spinner, an event queued for a hung turn
        idle_min = max(idle_min, trace["_main_idle_min"])
    trace["main_idle_min"] = f"{trace['_main_idle_min']:.0f}"
    if idle_min < (STALE_USAGE_IDLE_MIN if stale_ok else IDLE_MIN):
        return "skip", f"busy idle_min={idle_min:.0f}" if not stale_ok else f"usage-unknown idle_min={idle_min:.0f}"
    last = max([*nudges, *other_restarts], default=None)  # any restart starts grace and cooldown
    if last is not None:
        if now - last < STARTUP_GRACE_S and newest <= last:
            return "skip", "awaiting-session-start"
        if now - last < COOLDOWN_S:
            return "skip", "cooldown-20m"
    try:
        evidence = (background or bg.gather)()
    except Exception:  # noqa: BLE001 - judged as unreadable, for a limited time
        evidence = bg.Evidence(readable=False)
    hold, trace["background"] = bg.check(evidence, transcript or newest, {} if state is None else state, now, over)
    if hold:
        return "skip", f"background-{hold} idle_min={idle_min:.0f}"
    if len(nudges) >= DAILY_MAX:  # driver nudges only
        return "skip", "daily-cap"
    return "nudge", f"{'due-work' if trace['due'] else 'owner-message'} idle_min={idle_min:.0f}"
