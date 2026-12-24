"""Heavy-job gate (ADR-0026): `cimcime heavy [--cores N] [--timeout S] -- <command...>`.

Four unit files in the Cimcime state dir, each held by a kernel flock of the wrapper process, so the kernel
frees a unit when the wrapper dies, however it dies. A job starts with as many units as are free (at least 1,
at most N). Its command runs in its own process group; the unit files name that group, so whoever gets a unit
of a killed wrapper ends what is left of the group first. The gate must never be the reason that a command
cannot run: without a usable state dir it runs the command directly, with a warning.
"""
from __future__ import annotations

import argparse
import calendar
import json
import os
import shlex
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
    import resource
except ImportError:  # Windows: no gate, commands run directly
    fcntl = resource = None  # type: ignore[assignment]

from cimcime.workqueue import state_dir

UNITS = 4  # one per fast core of the Mac mini
NICE = 5
GRACE_S = 10  # between TERM and KILL
TIMEOUT_S = 3 * 3600
POLL_S = 0.2
LOG_FILE = "heavy.log"
# scripts/heavy-run.sh: a file that is removed just before the command starts ("still there" = never started)
PENDING = "CIMCIME_HEAVY_PENDING"


def _say(text: str) -> None:
    try:
        print(f"cimcime heavy: {text}", file=sys.stderr, flush=True)
    except OSError:
        pass


def _log(row: dict) -> None:
    line = json.dumps({"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), **row}, ensure_ascii=False)
    try:
        fd = os.open(state_dir() / LOG_FILE, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with open(fd, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError as exc:
        _say(f"warning: log line not written ({exc})")


def _mark_started() -> None:
    """Raises when the file cannot be removed: better not started than started twice."""
    path = os.environ.get(PENDING)
    if path:
        Path(path).unlink(missing_ok=True)


def _direct(cmd: list[str]) -> int:
    """Become the command (no gate, no child to look after)."""
    _mark_started()
    os.environ.pop(PENDING, None)
    if sys.platform == "win32":
        return subprocess.call(cmd)
    try:
        os.execvp(cmd[0], cmd)
    except OSError as exc:
        return _cannot_run(cmd, exc)


def _cannot_run(cmd: list[str], exc: OSError) -> int:
    _say(f"cannot run {cmd[0]}: {exc.strerror}")
    return 127 if isinstance(exc, FileNotFoundError) else 126


# --- process groups -------------------------------------------------------------------------------

def _ps(*args: str) -> str | None:
    try:
        r = subprocess.run(["ps", *args], capture_output=True, text=True, errors="replace", timeout=60,
                           env={**os.environ, "LC_ALL": "C", "TZ": "UTC"})
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.stdout.strip() else None


def _members(pgid: int) -> dict[int, float] | None:
    """Live processes of the group -> start time (epoch). None: could not find out."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return {}
    except PermissionError:  # macOS also says this for a group of zombies: ps decides
        pass
    out = _ps("-A", "-o", "pid=,pgid=,stat=,lstart=")
    if out is None:
        return None
    found = {}
    for line in out.splitlines():
        f = line.split()
        if len(f) == 8 and f[1] == str(pgid) and not f[2].startswith("Z"):
            found[int(f[0])] = calendar.timegm(time.strptime(" ".join(f[3:]), "%a %b %d %H:%M:%S %Y"))
    return found


def _end_group(pgid: int, reap=lambda: None) -> bool:
    """TERM, then KILL after GRACE_S. True when no live process is left."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        deadline = time.monotonic() + GRACE_S
        while True:
            reap()
            if _members(pgid) == {}:
                return True
            if time.monotonic() >= deadline:
                break
            time.sleep(POLL_S)
    return False


def _is_same_group(rec: dict, members: dict[int, float]) -> bool:
    """Is this still the recorded group, or a later one that got the same number?"""
    pgid = rec["pgid"]
    if pgid in members:  # the leader lives: its start time decides (ps shows whole seconds)
        return rec["started"][0] - 1 <= members[pgid] <= rec["started"][1] + 1
    env_flag = ["-E", "-ww"] if sys.platform == "darwin" else ["eww"]
    out = _ps(*env_flag, "-o", "command=", "-p", ",".join(map(str, members)))
    return bool(out) and f"CIMCIME_HEAVY_JOB={rec['job']}" in out


def _clear_orphans(fd: int, seen: dict[tuple, bool]) -> None:
    """The unit is ours, so its last holder is gone. A record means that it did not end its job itself.
    A job of several units left the same record in each: `seen` (record -> settled) deals with it once."""
    try:
        rec = json.loads(os.pread(fd, 4096, 0))
        pgid = rec["pgid"]
        if not isinstance(pgid, int) or pgid <= 1:
            return
        key = (pgid, str(rec["job"]))
        if key in seen:
            if seen[key]:
                os.ftruncate(fd, 0)
            return
        members = _members(pgid)
        if members == {}:
            os.ftruncate(fd, 0)
            return
        event = {"pgid": pgid, "holder": rec["holder"], "pids": sorted(members or [])}
        if members is None or pgid == os.getpgrp() or not _is_same_group(rec, members):
            _say(f"warning: process group {pgid} may be left from a killed job; not sure, so not ended")
            _log({"event": "not-killed", **event})
            seen[key] = members is not None
            if seen[key]:  # decided: without this every later job would say it again
                os.ftruncate(fd, 0)
            return
    except (ValueError, KeyError, TypeError, IndexError):
        return  # empty (the normal case) or damaged: nothing to go by
    _say(f"ending process group {pgid}, left by a killed job")
    ended = seen[key] = _end_group(pgid)
    if ended:
        os.ftruncate(fd, 0)
    _log({"event": "ended-orphans" if ended else "orphans-still-alive", **event})


# --- the gate -------------------------------------------------------------------------------------

class _Stop:
    """TERM, INT or HUP to the wrapper: remembered here, acted on by the loops."""
    signum = 0

    def __init__(self):
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(s, self._set)

    def _set(self, signum, frame):
        self.signum = self.signum or signum


def _open_units() -> list[int]:
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    return [os.open(d / f"heavy-unit-{i}", os.O_RDWR | os.O_CREAT, 0o600) for i in range(UNITS)]


def _take(fds: list[int], want: int, stop: _Stop) -> list[int]:
    """Wait until at least one unit is free; return up to `want` locked ones ([]: stopped while waiting)."""
    said = False
    while not stop.signum:
        got: list[int] = []
        for fd in fds:
            if len(got) == want:
                break
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got.append(fd)
            except BlockingIOError:
                pass
        if got:
            return got
        if not said:
            _say(f"waiting, all {UNITS} units are busy")
            said = True
        time.sleep(POLL_S)
    return []


def _sweep(fds: list[int], seen: dict[tuple, bool]) -> None:
    """End orphans on the units that are not ours: a one-unit job may never get to them. Units without a
    record are not even locked, so this does not take a free unit away from another job."""
    for fd in fds:
        try:
            if not os.pread(fd, 1, 0):
                continue
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:  # BlockingIOError: its job is running
            continue
        try:
            _clear_orphans(fd, seen)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)


def _start(cmd: list[str], units: list[int]) -> subprocess.Popen:
    job, holder, before = uuid.uuid4().hex, os.getpid(), time.time()
    env = {**os.environ, "CIMCIME_HEAVY_CORES": str(len(units)), "CIMCIME_HEAVY_HOLDER": str(holder),
           "CIMCIME_HEAVY_JOB": job}
    env.pop(PENDING, None)

    def in_child():
        # The child writes the record itself, before the command starts: a wrapper killed at any moment
        # leaves no unrecorded group. The unit files close on exec, so the command never holds a lock.
        os.nice(max(0, NICE - os.nice(0)))
        rec = json.dumps({"holder": holder, "pgid": os.getpid(), "started": [before, time.time()], "job": job})
        for fd in units:
            try:
                os.ftruncate(fd, 0)
                os.pwrite(fd, rec.encode(), 0)
            except OSError:
                pass  # full disk: run without the record
        _mark_started()

    # A background group that reads the terminal is stopped by the kernel, which would look like a hang.
    stdin = subprocess.DEVNULL if sys.stdin and sys.stdin.isatty() else None
    return subprocess.Popen(cmd, env=env, process_group=0, preexec_fn=in_child, stdin=stdin)


def _repo() -> str:
    try:
        here = Path.cwd()
    except OSError:  # deleted: no reason not to run the command
        return "?"
    return str(next((p for p in (here, *here.parents) if (p / ".git").exists()), here))


def _cpu() -> float:
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return r.ru_utime + r.ru_stime


def gate(cmd: list[str], cores: int, timeout: float) -> int:
    if os.environ.get("CIMCIME_HEAVY_OFF") == "1":
        return _direct(cmd)
    if fcntl is None:
        _say("warning: no file locks on this system, running directly")
        return _direct(cmd)
    shown = {"repo": _repo(), "command": shlex.join(cmd)[:200], "cores_asked": cores}
    if _alive(os.environ.get("CIMCIME_HEAVY_HOLDER", "")):
        _log({**shown, "nested": True})
        return _direct(cmd)
    asked = time.monotonic()
    try:
        fds = _open_units()
        stop = _Stop()
        units = _take(fds, max(1, min(cores, UNITS)), stop)
    except OSError as exc:
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(s, signal.SIG_DFL)
        _say(f"warning: state dir not usable ({exc}), running directly")
        return _direct(cmd)
    seen: dict[tuple, bool] = {}
    for fd in units:
        _clear_orphans(fd, seen)
    if not stop.signum:
        _sweep([fd for fd in fds if fd not in units], seen)
    if stop.signum:
        return 128 + stop.signum
    granted, load, cpu = time.monotonic(), os.getloadavg()[0], _cpu()
    _say(f"granted {len(units)} of {UNITS} units after {granted - asked:.1f} s")
    timed_out = gone = False
    try:
        proc = _start(cmd, units)
    except OSError as exc:
        code, gone = _cannot_run(cmd, exc), True
    else:
        while proc.poll() is None and not stop.signum and not timed_out:
            time.sleep(POLL_S)
            timed_out = time.monotonic() - granted >= timeout
        timed_out = timed_out and proc.poll() is None
        # Also after a normal end: what the command left in its group would run on without a unit.
        left = _members(proc.pid)
        if left and not timed_out and not stop.signum:
            _say("ending processes that the command left in its group")
        # An empty group gets no signal: its number is free again and could be a stranger's by now.
        gone = left == {} or _end_group(proc.pid, proc.poll)
        code = proc.poll()
        if timed_out:
            _say(f"time limit of {timeout:g} s reached, ended")
            code = 124
        elif stop.signum:
            code = 128 + stop.signum
        elif code is None or code < 0:
            code = 128 - (code or -signal.SIGKILL)
    if gone:  # otherwise the record stays for the next holder of the unit
        for fd in units:
            os.ftruncate(fd, 0)
    _log({**shown, "cores": len(units), "wait_s": round(granted - asked, 1),
          "run_s": round(time.monotonic() - granted, 1), "cpu_s": round(_cpu() - cpu, 1), "exit": code,
          "timed_out": timed_out, "load_start": round(load, 1), "load_end": round(os.getloadavg()[0], 1)})
    return code


def _alive(pid: str) -> bool:
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (ValueError, OSError, OverflowError):
        return False
    return int(pid) > 0


def report(hours: float) -> str:
    since, groups, nested = time.time() - hours * 3600, {}, 0
    try:
        lines = (state_dir() / LOG_FILE).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            r = json.loads(line)
            if datetime.fromisoformat(r["time"]).timestamp() < since or "command" not in r:
                continue
            if r.get("nested"):
                nested += 1
                continue
            row = (r["wait_s"], r["run_s"], r["cpu_s"], r["run_s"] * r["cores"], r["exit"] != 0, r["timed_out"])
            groups.setdefault((Path(r["repo"]).name[:20], r["command"][:40]), []).append(row)
        except (ValueError, KeyError, TypeError):
            continue  # a damaged line must not hide the others
    out = [f"{'repo':20} {'command':40} {'jobs':>4} {'wait_s':>7} {'run_s':>7} {'eff':>5} {'fail':>4} {'late':>4}"]
    rows = sorted(groups.items(), key=lambda g: -sum(j[3] for j in g[1]))
    for (repo, command), jobs in [*rows, (("total", ""), [j for _, g in rows for j in g])]:
        wait, run, cpu, core_s, fail, late = (sum(c) for c in zip(*jobs)) if jobs else (0,) * 6
        eff = f"{cpu / core_s:.2f}" if core_s else "-"
        out.append(f"{repo:20} {command:40} {len(jobs):4} {wait:7.0f} {run:7.0f} {eff:>5} {fail:4} {late:4}")
    return "\n".join([*out, f"last {hours:g} h; eff = cpu_s / (run_s x cores); late = time limit; nested calls: {nested}"])


def run(argv: list[str]) -> int:
    if argv[:1] == ["report"]:
        p = argparse.ArgumentParser(prog="cimcime heavy report", allow_abbrev=False)
        p.add_argument("--hours", type=float, default=12)
        print(report(p.parse_args(argv[1:]).hours))
        return 0
    p = argparse.ArgumentParser(prog="cimcime heavy", allow_abbrev=False,
                                usage="cimcime heavy [--cores N] [--timeout S] -- <command...>\n"
                                      "       cimcime heavy report [--hours H]")
    p.add_argument("--cores", type=int, default=1, help=f"units wanted, 1 to {UNITS}; the job starts with what is free")
    p.add_argument("--timeout", type=float, default=TIMEOUT_S, help="seconds, counted from the grant")
    cut = argv.index("--") if "--" in argv else len(argv)
    args, cmd = p.parse_args(argv[:cut]), argv[cut + 1:]
    if not cmd:
        p.error("no command after --")
    return gate(cmd, args.cores, args.timeout)
