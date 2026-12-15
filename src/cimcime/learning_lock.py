"""Sibling learning lock (ADR-0025): background learning batches (1, or 2 at low usage; ADR-0025) across Leonardo, Carmack, Columbus.

State is one JSON file `learning-lock.json` in the Cimcime state dir, guarded by an flock on
`learning-lock.lock` (same pattern as workqueue.queue.lock). Every operation is one locked
read-modify-write, so racing acquires cannot exceed the slot count. State holds a `holders` map (system -> pid, times).
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: no flock; the lock degrades to best effort
    fcntl = None  # type: ignore[assignment]

from cimcime import usage_guard
from cimcime.workqueue import state_dir

LOCK_FILE = "learning-lock.json"
FLOCK_FILE = "learning-lock.lock"
STALE_AFTER_S = 30 * 60  # no heartbeat for 30 min: any sibling may reclaim (docs/plan sketch)
WAITER_TTL_S = 60 * 60  # a waiter entry expires after 1 h
# Shared 7-day ceiling for learning batches (owner tg 3910/3912: 60/85). Matches usage_guard WATCH_PCT; owner work keeps the rest.
LEARNING_CEILING_PCT = 85
# Tiers (decision 987, final 60/85 per tg 3910/3912): 7-day below LOW_USAGE_PCT allows MAX_CONCURRENT holders, up to the ceiling one holder.
LOW_USAGE_PCT = 60
MAX_CONCURRENT = 2
# A learner may run parallel category "arms" (ADR-0025 amendment): holder key "<learner>:<arm>", each arm takes its own
# slot under the tier rules; at most MAX_ARMS_PER_LEARNER holders per learner (the plain "<learner>" holder counts as one).
MAX_ARMS_PER_LEARNER = 2


def holder_key(system: str, arm: str | None = None) -> str:
    """Holder name for a learner and optional arm: "leonardo" or "leonardo:practice-strategy"."""
    if ":" in system:
        raise ValueError(f"system name must not contain ':' ({system!r}); pass the arm separately")
    if arm is None or arm == "":
        return system
    if ":" in arm or not arm.strip():
        raise ValueError(f"invalid arm name {arm!r}")
    return f"{system}:{arm}"


def learner_of(key: str) -> str:
    return key.split(":", 1)[0]


def _path(directory: Path | None) -> Path:
    return (directory or state_dir()) / LOCK_FILE


@contextlib.contextmanager
def _locked(directory: Path | None):
    d = directory or state_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / FLOCK_FILE, "w") as lk:
        if fcntl:
            fcntl.flock(lk, fcntl.LOCK_EX)
        yield


def _load(directory: Path | None) -> dict:
    """Read state; migrates the old single-holder format (holder/pid/acquired_at/heartbeat_at) to the holders map."""
    try:
        data = json.loads(_path(directory).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            if isinstance(data.get("holders"), dict):
                holders = {k: dict(v) for k, v in data["holders"].items() if isinstance(v, dict)}
            elif data.get("holder"):
                holders = {data["holder"]: {"pid": data.get("pid"), "acquired_at": data.get("acquired_at"),
                                            "heartbeat_at": data.get("heartbeat_at")}}
            else:
                holders = {}
            return {"holders": holders, "last_holder": data.get("last_holder"), "waiters": dict(data.get("waiters") or {})}
    except (OSError, ValueError):
        pass
    return {"holders": {}, "last_holder": None, "waiters": {}}


def _save(directory: Path | None, data: dict) -> None:
    p = _path(directory)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _usage(directory: Path | None) -> dict:
    return usage_guard.check(directory or state_dir())


def _tier(directory: Path | None) -> tuple[str, str | None]:
    """(tier, refusal reason). Tier: low (2 holders), single (1 holder), closed (none)."""
    u = _usage(directory)
    if u.get("verdict") != "normal":
        return "closed", f"usage verdict is {u.get('verdict')}, learning starts only on normal"
    seven = u.get("seven_day", 0)
    if seven >= LEARNING_CEILING_PCT:
        return "closed", f"7-day usage {seven}% is at or above the {LEARNING_CEILING_PCT}% learning ceiling"
    if seven >= LOW_USAGE_PCT:
        return "single", None
    return "low", None


def _holder_state(h: dict, now: float) -> str:
    """held | stale-heartbeat | stale-pid"""
    if now - float(h.get("heartbeat_at") or 0) > STALE_AFTER_S:
        return "stale-heartbeat"
    if not pid_alive(h.get("pid")):
        return "stale-pid"
    return "held"


def _view(d: dict, now: float, tier: str | None = None) -> dict:
    holders = {k: {**h, "state": _holder_state(h, now)} for k, h in d["holders"].items()}
    first = next(iter(holders), None)  # legacy single-holder fields mirror the first holder
    fh = holders.get(first, {})
    return {"holders": holders, "tier": tier, "holder": first, "pid": fh.get("pid"), "acquired_at": fh.get("acquired_at"),
            "heartbeat_at": fh.get("heartbeat_at"), "state": fh.get("state", "free"), "last_holder": d["last_holder"],
            "waiters": {k: v for k, v in d["waiters"].items() if now - v <= WAITER_TTL_S}}


def acquire(system: str, pid: int, directory: Path | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    with _locked(directory):
        d = _load(directory)
        d["waiters"] = {k: v for k, v in d["waiters"].items() if now - v <= WAITER_TTL_S}
        tier, refusal = _tier(directory)
        mine = d["holders"].get(system)
        if mine and mine.get("pid") == pid and _holder_state(mine, now) == "held":
            mine["heartbeat_at"] = now
            _save(directory, d)
            return {"granted": True, "reason": "already held; heartbeat refreshed", **_view(d, now, tier)}
        # drop stale holders (per holder); the last reclaimed one counts as last_holder
        reclaimed = []
        for k in list(d["holders"]):
            if _holder_state(d["holders"][k], now) != "held":
                reclaimed.append((k, _holder_state(d["holders"][k], now)))
                del d["holders"][k]
        if reclaimed:
            d["last_holder"] = reclaimed[-1][0]
        if refusal:
            _save(directory, d)  # persists waiter expiry and stale removal only; a usage refusal is not a queue entry
            return {"granted": False, "reason": refusal, **_view(d, now, tier)}
        cap = MAX_CONCURRENT if tier == "low" else 1
        if system in d["holders"]:
            d["waiters"][system] = now
            _save(directory, d)
            return {"granted": False, "reason": f"busy: {system} already holds with pid {d['holders'][system].get('pid')}",
                    **_view(d, now, tier)}
        if sum(1 for k in d["holders"] if learner_of(k) == learner_of(system)) >= MAX_ARMS_PER_LEARNER:
            d["waiters"][system] = now
            _save(directory, d)
            return {"granted": False, "reason": f"arm-limit: {learner_of(system)} already runs {MAX_ARMS_PER_LEARNER} arms ({', '.join(sorted(k for k in d['holders'] if learner_of(k) == learner_of(system)))})",
                    **_view(d, now, tier)}
        if len(d["holders"]) >= cap:
            d["waiters"][system] = now
            _save(directory, d)
            names = ", ".join(sorted(d["holders"]))
            reason = (f"tier-single: 7-day usage is in the {LOW_USAGE_PCT}-{LEARNING_CEILING_PCT}% band, one holder only (held by {names})"
                      if tier == "single" else f"busy: held by {names}")
            return {"granted": False, "reason": reason, **_view(d, now, tier)}
        others = [k for k in d["waiters"] if learner_of(k) != learner_of(system)]
        if others and d["last_holder"] == system:
            d["waiters"][system] = now
            _save(directory, d)
            return {"granted": False, "reason": f"round-robin: {system} held last, {', '.join(sorted(others))} waiting",
                    **_view(d, now, tier)}
        d["holders"][system] = {"pid": pid, "acquired_at": now, "heartbeat_at": now}
        d["waiters"].pop(system, None)
        _save(directory, d)
        why = "granted" if not reclaimed else "granted; reclaimed " + ", ".join(f"{s} lock of {k}" for k, s in reclaimed)
        return {"granted": True, "reason": why, **_view(d, now, tier)}


def heartbeat(system: str, pid: int, directory: Path | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    with _locked(directory):
        d = _load(directory)
        h = d["holders"].get(system)
        if not h or h.get("pid") != pid:
            return {"ok": False, "reason": f"not a holder ({system}); holders: {', '.join(d['holders']) or 'none'}", **_view(d, now)}
        h["heartbeat_at"] = now
        _save(directory, d)
        return {"ok": True, "reason": "heartbeat", **_view(d, now, _tier(directory)[0])}


def release(system: str, pid: int, directory: Path | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    with _locked(directory):
        d = _load(directory)
        h = d["holders"].get(system)
        if not h or h.get("pid") != pid:
            return {"ok": False, "reason": f"not a holder ({system}); holders: {', '.join(d['holders']) or 'none'}", **_view(d, now)}
        del d["holders"][system]
        d["last_holder"] = system
        _save(directory, d)
        return {"ok": True, "reason": "released", **_view(d, now, _tier(directory)[0])}


def status(directory: Path | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    with _locked(directory):
        return _view(_load(directory), now, _tier(directory)[0])


def run(argv: list[str]) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="cimcime learning-lock", description="Learning batches across sibling systems: 1 holder, or 2 at low usage (ADR-0025)")
    p.add_argument("action", choices=["acquire", "heartbeat", "release", "status"])
    p.add_argument("--system", help="holder name, e.g. leonardo, carmack, columbus")
    p.add_argument("--arm", default=None,
                   help="optional parallel arm of the same learner (e.g. practice-strategy); holder becomes <system>:<arm>, counted against the same tiers; max 2 arms per learner")
    p.add_argument("--pid", type=int, default=None,
                   help="required for acquire/heartbeat/release: the long-lived caller's pid (a default parent would be a short-lived `uv run` process)")
    p.add_argument("--state-dir", type=Path, default=None)
    a = p.parse_args(argv)
    if a.action == "status":
        print(json.dumps(status(a.state_dir)))
        return 0
    if not a.system:
        p.error("--system is required")
    if a.pid is None:
        p.error("--pid is required for acquire, heartbeat and release (pass the long-lived caller's pid)")
    pid = a.pid
    try:
        key = holder_key(a.system, a.arm)
    except ValueError as e:
        p.error(str(e))
    res = {"acquire": acquire, "heartbeat": heartbeat, "release": release}[a.action](key, pid, a.state_dir)
    print(json.dumps(res))
    return 0 if res.get("granted", res.get("ok")) else 3
