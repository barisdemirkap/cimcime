"""Freshness-checked usage verdict (owner-critical: never act on or quote stale limit data)."""
from __future__ import annotations

import json
import time
from pathlib import Path

STATE_DIR = Path.home() / ".local" / "state" / "cimcime"
MAX_AGE_S = 15 * 60
# Thresholds (percent used). Owner msg 2317 (2026-12-03): watch 80 -> 85, defer/stop_dev 90 -> 95.
WATCH_PCT = 85
DEFER_PCT = 95
# Learning siblings (Carmack, Leonardo, Columbus) read their start decision from here, never from their own
# constants (Carmack retro P7, 2026-12-16). Ceiling = WATCH_PCT; tiers per decision 987 / tg 3910/3912.
LEARNING_CEILING_PCT = WATCH_PCT
LOW_USAGE_PCT = 60
# Learners exempt from the 7-day learning ceiling (owner decision 1131, 2026-12-16): Leonardo has no learning ceiling
# (only Leonardo and Cimcime use usage resources) and stops only on defer/stop_dev/unknown. Everyone else keeps it.
CEILING_EXEMPT_LEARNERS = frozenset({"leonardo"})


def learning(verdict: dict, learner: str | None = None) -> dict:
    """The learning decision for a usage verdict: learning_allowed, learning_ceiling_pct, concurrency_tier
    (low = up to two holders, single = one, closed = none) and learning_reason. A learner in
    CEILING_EXEMPT_LEARNERS skips the ceiling and is refused only on defer/stop_dev/unknown (decision 1131)."""
    out = {"learning_ceiling_pct": LEARNING_CEILING_PCT}
    if learner in CEILING_EXEMPT_LEARNERS:
        v = verdict.get("verdict")
        if v not in ("normal", "watch"):
            return {**out, "learning_allowed": False, "concurrency_tier": "closed",
                    "learning_reason": f"usage verdict is {v}, {learner} stops on defer/stop_dev/unknown"}
        seven = verdict.get("seven_day")
        tier = "low" if isinstance(seven, (int, float)) and seven < LOW_USAGE_PCT else "single"
        return {**out, "learning_allowed": True, "concurrency_tier": tier,
                "learning_reason": f"usage {v}, {learner} has no learning ceiling (decision 1131), tier {tier}"}
    if verdict.get("verdict") != "normal":
        return {**out, "learning_allowed": False, "concurrency_tier": "closed",
                "learning_reason": f"usage verdict is {verdict.get('verdict')}, learning starts only on normal"}
    seven = verdict.get("seven_day")
    if not isinstance(seven, (int, float)):
        return {**out, "learning_allowed": False, "concurrency_tier": "closed",
                "learning_reason": "7-day usage is unknown"}
    if seven >= LEARNING_CEILING_PCT:
        return {**out, "learning_allowed": False, "concurrency_tier": "closed",
                "learning_reason": f"7-day usage {seven}% is at or above the {LEARNING_CEILING_PCT}% learning ceiling"}
    tier = "single" if seven >= LOW_USAGE_PCT else "low"
    return {**out, "learning_allowed": True, "concurrency_tier": tier, "learning_reason": f"usage normal, tier {tier}"}


def check(state_dir: Path = STATE_DIR, now: float | None = None) -> dict:
    """Usage verdict plus the learning decision (`learning`)."""
    out = _verdict(state_dir, now)
    return {**out, **learning(out)}


def _verdict(state_dir: Path, now: float | None) -> dict:
    now = time.time() if now is None else now
    best: dict | None = None
    try:
        sl = json.loads((state_dir / "statusline.json").read_text())
        rl = sl["data"]["rate_limits"]
        best = {
            "source": "statusline", "t": float(sl["captured_at"]),
            "five_hour": rl["five_hour"]["used_percentage"], "seven_day": rl["seven_day"]["used_percentage"],
            "resets": {"five_hour": rl["five_hour"].get("resets_at"), "seven_day": rl["seven_day"].get("resets_at")},
        }
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        u = json.loads((state_dir / "usage.json").read_text())
        # checked_at is the monitor's own run time; data_age_s is how old the underlying reading already was.
        t = float(u["checked_at"]) - max(0.0, float(u.get("data_age_s") or 0))
        if best is None or t > best["t"]:
            best = {"source": "usage.json", "t": t, "five_hour": u["percent"]["five_hour"],
                    "seven_day": u["percent"]["seven_day"], "resets": {}}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        u = json.loads((state_dir / "usage-probe.json").read_text())
        t = float(u["checked_at"])
        if best is None or t > best["t"]:
            best = {"source": "probe", "t": t, "five_hour": u["five_hour"], "seven_day": u["seven_day"],
                    "resets": {"five_hour": u.get("five_hour_resets_at"), "seven_day": u.get("seven_day_resets_at")}}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if best is None:
        return {"verdict": "unknown", "reason": "no usage data; do not start large jobs, do not quote numbers"}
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
                "seven_day": best["seven_day"], "reason": f"weekly limit >= {DEFER_PCT}%: stop all development work until it resets (owner msgs 975, 2317)"}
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
    return "refresh-ok"
