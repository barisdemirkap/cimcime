"""Sibling learning lock (ADR-0025): one background learning batch at a time across Leonardo, Carmack, Columbus.

State is one JSON file `learning-lock.json` in the Cimcime state dir, guarded by an flock on
`learning-lock.lock` (same pattern as workqueue.queue.lock). Every operation is one locked
read-modify-write, so two processes racing for acquire cannot both win.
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
# Shared 7-day ceiling for learning batches (Leonardo's plan, Carmack plan section 4). Owner work keeps the rest.
LEARNING_CEILING_PCT = 60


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
    try:
        data = json.loads(_path(directory).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {"holder": data.get("holder"), "pid": data.get("pid"), "acquired_at": data.get("acquired_at"),
                    "heartbeat_at": data.get("heartbeat_at"), "last_holder": data.get("last_holder"),
                    "waiters": dict(data.get("waiters") or {})}
    except (OSError, ValueError):
        pass
    return {"holder": None, "pid": None, "acquired_at": None, "heartbeat_at": None, "last_holder": None, "waiters": {}}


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


def _usage_refusal(directory: Path | None) -> str | None:
    u = _usage(directory)
    if u.get("verdict") != "normal":
        return f"usage verdict is {u.get('verdict')}, learning starts only on normal"
    if u.get("seven_day", 0) >= LEARNING_CEILING_PCT:
        return f"7-day usage {u.get('seven_day')}% is at or above the {LEARNING_CEILING_PCT}% learning ceiling"
    return None


def _holder_state(d: dict, now: float) -> str:
    """free | held | stale-heartbeat | stale-pid"""
    if not d["holder"]:
        return "free"
    if now - float(d["heartbeat_at"] or 0) > STALE_AFTER_S:
        return "stale-heartbeat"
    if not pid_alive(d["pid"]):
        return "stale-pid"
    return "held"


def _view(d: dict, now: float) -> dict:
    return {"holder": d["holder"], "pid": d["pid"], "acquired_at": d["acquired_at"], "heartbeat_at": d["heartbeat_at"],
            "last_holder": d["last_holder"], "state": _holder_state(d, now),
            "waiters": {k: v for k, v in d["waiters"].items() if now - v <= WAITER_TTL_S}}


def acquire(system: str, pid: int, directory: Path | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    with _locked(directory):
        d = _load(directory)
        d["waiters"] = {k: v for k, v in d["waiters"].items() if now - v <= WAITER_TTL_S}
        state = _holder_state(d, now)
        if state == "held":
            if d["holder"] == system and d["pid"] == pid:
                d["heartbeat_at"] = now
                _save(directory, d)
                return {"granted": True, "reason": "already held; heartbeat refreshed", **_view(d, now)}
            d["waiters"][system] = now
            _save(directory, d)
            return {"granted": False, "reason": f"busy: held by {d['holder']} (pid {d['pid']})", **_view(d, now)}
        others = [k for k in d["waiters"] if k != system]
        last = d["holder"] if state != "free" else d["last_holder"]
        if others and last == system:
            d["waiters"][system] = now
            _save(directory, d)
            return {"granted": False, "reason": f"round-robin: {system} held last, {', '.join(sorted(others))} waiting",
                    **_view(d, now)}
        refusal = _usage_refusal(directory)
        if refusal:
            _save(directory, d)  # persists the waiter-expiry only; a usage refusal is not a queue entry
            return {"granted": False, "reason": refusal, **_view(d, now)}
        reclaimed = d["holder"] if state != "free" else None
        d.update(holder=system, pid=pid, acquired_at=now, heartbeat_at=now,
                 last_holder=d["last_holder"] if reclaimed is None else reclaimed)
        d["waiters"].pop(system, None)
        _save(directory, d)
        out = {"granted": True, "reason": "granted" if reclaimed is None else f"granted; reclaimed {state} lock of {reclaimed}"}
        return {**out, **_view(d, now)}


def heartbeat(system: str, pid: int, directory: Path | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    with _locked(directory):
        d = _load(directory)
        if d["holder"] != system or d["pid"] != pid:
            return {"ok": False, "reason": f"not the holder (holder: {d['holder']})", **_view(d, now)}
        d["heartbeat_at"] = now
        _save(directory, d)
        return {"ok": True, "reason": "heartbeat", **_view(d, now)}


def release(system: str, pid: int, directory: Path | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    with _locked(directory):
        d = _load(directory)
        if d["holder"] != system or d["pid"] != pid:
            return {"ok": False, "reason": f"not the holder (holder: {d['holder']})", **_view(d, now)}
        d.update(holder=None, pid=None, acquired_at=None, heartbeat_at=None, last_holder=system)
        _save(directory, d)
        return {"ok": True, "reason": "released", **_view(d, now)}


def status(directory: Path | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    with _locked(directory):
        return _view(_load(directory), now)


def run(argv: list[str]) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="cimcime learning-lock", description="One learning batch at a time across sibling systems (ADR-0025)")
    p.add_argument("action", choices=["acquire", "heartbeat", "release", "status"])
    p.add_argument("--system", help="holder name, e.g. leonardo, carmack, columbus")
    p.add_argument("--pid", type=int, default=None, help="default: the parent process (the caller)")
    p.add_argument("--state-dir", type=Path, default=None)
    a = p.parse_args(argv)
    if a.action == "status":
        print(json.dumps(status(a.state_dir)))
        return 0
    if not a.system:
        p.error("--system is required")
    pid = a.pid if a.pid is not None else os.getppid()
    res = {"acquire": acquire, "heartbeat": heartbeat, "release": release}[a.action](a.system, pid, a.state_dir)
    print(json.dumps(res))
    return 0 if res.get("granted", res.get("ok")) else 3
