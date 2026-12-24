"""Freshness-checked usage verdict (owner-critical: never act on or quote stale limit data)."""
from __future__ import annotations

import json
import math
import time
from datetime import datetime
from pathlib import Path

from cimcime import usage_history

STATE_DIR = Path.home() / ".local" / "state" / "cimcime"
MAX_AGE_S = 15 * 60
# Thresholds (percent used). Owner msg 2317 (2026-12-03): watch 80 -> 85, defer/stop_dev 90 -> 95.
# Owner decision 1195 (2026-12-22): defer/stop_dev 95 -> 98; only the last 2% is reserved for answering the owner.
# Work already running keeps using quota after the stop, so start no large job from about 95%.
WATCH_PCT = 85
DEFER_PCT = 98
# Learning siblings (Carmack, Leonardo, Columbus) read their start decision from here, never from their own
# constants (Carmack retro P7, 2026-12-16). Ceiling = WATCH_PCT; tiers per decision 987 / tg 3910/3912.
LEARNING_CEILING_PCT = WATCH_PCT
LOW_USAGE_PCT = 60
# Learners exempt from the 7-day learning ceiling (owner decision 1131, 2026-12-16): Leonardo has no learning ceiling
# (only Leonardo and Cimcime use usage resources) and stops only on defer/stop_dev/unknown. Everyone else keeps it.
CEILING_EXEMPT_LEARNERS = frozenset({"leonardo"})
# Temporary exemption (queue 613, owner 2026-12-22: use the full weekly limit within three days): these learners may
# learn above the ceiling, up to the DEFER_PCT stop, strictly before this time (04:00 Europe/Istanbul). It ends by
# itself; an expiry that is missing, malformed or without a UTC offset means no exemption.
TEMP_EXEMPT_LEARNERS = frozenset({"carmack", "columbus", "medici"})
TEMP_EXEMPT_UNTIL: str | None = "2026-12-25T04:00:00+03:00"


def _expiry_ts(value: object) -> float | None:
    """Epoch seconds of an ISO time with a UTC offset; None for anything else."""
    if not isinstance(value, str):
        return None
    try:
        t = datetime.fromisoformat(value)
        return t.timestamp() if t.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _ceiling(learner: str | None, now: float) -> tuple[int, str, bool]:
    """(percent at which learning stops, why, exempt from the normal ceiling) for a learner at `now`."""
    if learner in CEILING_EXEMPT_LEARNERS:
        return DEFER_PCT, f"{learner} has no learning ceiling (decision 1131), only the {DEFER_PCT}% stop", True
    if learner in TEMP_EXEMPT_LEARNERS:
        until = _expiry_ts(TEMP_EXEMPT_UNTIL)
        if until is None:
            return LEARNING_CEILING_PCT, f"normal ceiling: temporary exemption of {learner} has no valid expiry", False
        if now < until:
            return DEFER_PCT, f"{learner} is exempt from the {LEARNING_CEILING_PCT}% ceiling until {TEMP_EXEMPT_UNTIL} (queue 613)", True
        return LEARNING_CEILING_PCT, f"normal ceiling: temporary exemption of {learner} ended {TEMP_EXEMPT_UNTIL}", False
    who = learner or "a caller that names no learner"
    return LEARNING_CEILING_PCT, f"normal ceiling: no exemption for {who}", False


def learning(verdict: dict, learner: str | None = None, now: float | None = None) -> dict:
    """The learning decision for a usage verdict: learning_allowed, learning_ceiling_pct and
    learning_ceiling_reason (which ceiling applies to this learner and why), concurrency_tier (low = up to two
    holders, single = one, closed = none) and learning_reason. An exempt learner (CEILING_EXEMPT_LEARNERS, or
    TEMP_EXEMPT_LEARNERS before TEMP_EXEMPT_UNTIL) is refused only on defer/stop_dev/unknown."""
    pct, why, exempt = _ceiling(learner, time.time() if now is None else now)
    out = {"learning_ceiling_pct": pct, "learning_ceiling_reason": why}

    def closed(reason: str) -> dict:
        return {**out, "learning_allowed": False, "concurrency_tier": "closed", "learning_reason": reason}

    v = verdict.get("verdict")
    seven = verdict.get("seven_day")
    if exempt:
        if v not in ("normal", "watch"):
            return closed(f"usage verdict is {v}, {learner} stops on defer/stop_dev/unknown")
        if not isinstance(seven, (int, float)):
            return closed("7-day usage is unknown")
        tier = "low" if seven < LOW_USAGE_PCT else "single"
        return {**out, "learning_allowed": True, "concurrency_tier": tier,
                "learning_reason": f"usage {v}, {why}, tier {tier}"}
    if v != "normal":
        return closed(f"usage verdict is {v}, learning starts only on normal")
    if not isinstance(seven, (int, float)):
        return closed("7-day usage is unknown")
    if seven >= LEARNING_CEILING_PCT:
        return closed(f"7-day usage {seven}% is at or above the {LEARNING_CEILING_PCT}% learning ceiling")
    tier = "single" if seven >= LOW_USAGE_PCT else "low"
    return {**out, "learning_allowed": True, "concurrency_tier": tier, "learning_reason": f"usage normal, tier {tier}"}


def check(state_dir: Path = STATE_DIR, now: float | None = None, *, learner: str | None = None) -> dict:
    """Usage verdict plus the learning decision (`learning`) for `learner`."""
    out = _verdict(state_dir, now)
    return {**out, **learning(out, learner, now)}


NO_DATA = {
    "verdict": "unknown", "reason": "no usage data; do not start large jobs, do not quote numbers",
    "next_step": "No reading exists on this computer yet. For now look at `/usage` in Claude Code. `cimcime service "
                 "install` starts the background check that takes a reading every few minutes (Claude subscription "
                 "only: an API key has no usage windows).",
}


def _numbers(*values: object) -> None:
    """Raises unless every value is a finite number: half a reading is no reading."""
    for v in values:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ValueError(f"not a number: {v!r}")


def _verdict(state_dir: Path, now: float | None) -> dict:
    now = time.time() if now is None else now
    best: dict | None = None
    measured: list[dict] = []  # for the history; without usage.json, a copy of the statusline reading (no reset times)
    try:
        sl = json.loads((state_dir / "statusline.json").read_text())
        rl = sl["data"]["rate_limits"]
        _numbers(float(sl["captured_at"]), rl["five_hour"]["used_percentage"], rl["seven_day"]["used_percentage"])
        best = {
            "source": "statusline", "t": float(sl["captured_at"]),
            "five_hour": rl["five_hour"]["used_percentage"], "seven_day": rl["seven_day"]["used_percentage"],
            "resets": {"five_hour": rl["five_hour"].get("resets_at"), "seven_day": rl["seven_day"].get("resets_at")},
        }
        measured.append(best)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    try:
        u = json.loads((state_dir / "usage.json").read_text())
        # checked_at is the monitor's own run time; data_age_s is how old the underlying reading already was.
        t = float(u["checked_at"]) - max(0.0, float(u.get("data_age_s") or 0))
        _numbers(t, u["percent"]["five_hour"], u["percent"]["seven_day"])
        if best is None or t > best["t"]:
            best = {"source": "usage.json", "t": t, "five_hour": u["percent"]["five_hour"],
                    "seven_day": u["percent"]["seven_day"], "resets": {}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    try:
        u = json.loads((state_dir / "usage-probe.json").read_text())
        t = float(u["checked_at"])
        _numbers(t, u["five_hour"], u["seven_day"])
        probe = {"source": "probe", "t": t, "five_hour": u["five_hour"], "seven_day": u["seven_day"],
                 "resets": {"five_hour": u.get("five_hour_resets_at"), "seven_day": u.get("seven_day_resets_at")}}
        measured.append(probe)
        if best is None or t > best["t"]:
            best = probe
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    usage_history.record(state_dir, measured, now, MAX_AGE_S)
    if best is None:
        return dict(NO_DATA)
    age = int(now - best["t"])
    if age > MAX_AGE_S:
        # `_resets_at` is for the continuity driver's inference only (continuity.infer_stale_verdict). Keys starting
        # with "_" are internal: `cimcime usage-check` strips them so a stale reset time is never shown or quoted.
        return {"verdict": "unknown", "age_s": age, "last_seen": {"five_hour": best["five_hour"], "seven_day": best["seven_day"]},
                "_resets_at": best["resets"],
                "reason": f"data is {age}s old (> {MAX_AGE_S}s): NOT current. Never quote these numbers or any reset time derived from them as current; say the limit is unknown."}
    peak = max(best["five_hour"], best["seven_day"])
    if best["seven_day"] >= DEFER_PCT:
        return {"verdict": "stop_dev", "age_s": age, "source": best["source"], "five_hour": best["five_hour"],
                "seven_day": best["seven_day"], "reason": f"weekly limit >= {DEFER_PCT}%: stop all development work until it resets (owner msg 975, decision 1195)"}
    mode = "defer" if peak >= DEFER_PCT else "watch" if peak >= WATCH_PCT else "normal"
    return {"verdict": mode, "age_s": age, "source": best["source"],
            "five_hour": best["five_hour"], "seven_day": best["seven_day"], "resets_at": best["resets"]}


# --- Idle refresh (queue 135, owner m2427) -------------------------------------------------------
# The statusLine hook only rewrites statusline.json while a Claude session renders. When idle the data
# goes stale and the verdict becomes "unknown". A minimal `claude -p` turn makes the hook fire again.
# No OAuth token / keychain access: we only spawn the normal CLI and let it do its own auth.
REFRESH_AFTER_S = 10 * 60
REFRESH_MIN_GAP_S = 10 * 60
# `claude -p` never runs the statusLine hook, but stream-json emits a rate_limit_event carrying both windows'
# utilization (fraction 0..1). We parse that and write usage-probe.json, which check() reads as a source.
REFRESH_CMD = ["claude", "-p", "ok", "--model", "haiku", "--tools", "", "--no-session-persistence",
               "--output-format", "stream-json", "--verbose"]


def parse_rate_limit_events(stdout: str) -> dict | None:
    """Extract {five_hour, seven_day (percent), *_resets_at} from stream-json output, or None."""
    found: dict = {}
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("type") != "rate_limit_event":
            continue
        wins = (ev.get("rate_limit_info") or {}).get("unifiedWindows") or {}
        for key in ("five_hour", "seven_day"):
            w = wins.get(key)
            if isinstance(w, dict) and isinstance(w.get("utilization"), (int, float)):
                found[key] = round(w["utilization"] * 100, 1)
                found[key + "_resets_at"] = w.get("resetsAt")
    return found if "five_hour" in found and "seven_day" in found else None


def _spawn_refresh() -> str:
    """Run the minimal turn; return its stdout ('' on any failure)."""
    import subprocess

    try:
        r = subprocess.run(REFRESH_CMD, capture_output=True, text=True, timeout=120, check=False,
                           stdin=subprocess.DEVNULL)
        return r.stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def refresh_if_stale(state_dir: Path = STATE_DIR, now: float | None = None, *, paused: bool = False,
                     spawn=None) -> str:
    """Probe usage with a minimal turn when the snapshot is older than REFRESH_AFTER_S. Returns a short status string.

    Skips when the queue is paused, when the last known verdict is defer/stop_dev (never spend quota at the
    limit), or when the last attempt was < REFRESH_MIN_GAP_S ago (attempts are rate-limited, even failed ones).
    """
    now = time.time() if now is None else now
    if paused:
        return "refresh-skip-paused"
    verdict = check(state_dir, now)
    if verdict["verdict"] != "unknown" and verdict.get("age_s", 0) <= REFRESH_AFTER_S:
        return "refresh-skip-fresh"
    last = verdict.get("last_seen")
    if last and max(last["five_hour"], last["seven_day"]) >= DEFER_PCT:
        return "refresh-skip-at-limit"
    stamp = state_dir / "usage-refresh.json"
    try:
        last_try = float(json.loads(stamp.read_text())["attempted_at"])
    except (OSError, ValueError, KeyError, TypeError):
        last_try = None
    if last_try is not None and 0 <= now - last_try < REFRESH_MIN_GAP_S:
        return "refresh-skip-rate-limited"
    state_dir.mkdir(parents=True, exist_ok=True)
    stamp.write_text(json.dumps({"attempted_at": now}))
    parsed = parse_rate_limit_events((spawn or _spawn_refresh)())
    if parsed is None:
        return "refresh-failed"
    (state_dir / "usage-probe.json.tmp").write_text(json.dumps({"checked_at": now, **parsed}))
    (state_dir / "usage-probe.json.tmp").replace(state_dir / "usage-probe.json")
    check(state_dir, now)  # stores the new reading in the history
    return "refresh-ok"
