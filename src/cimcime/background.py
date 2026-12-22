"""Is background work alive under the channel session? Asked by the continuity driver before a nudge, because
a restart kills every background agent and command.

The main transcript is not enough: of the commands killed by nudges 12-04..12-22 most were started by a subagent,
and an agent that waits for its own background command is already reported as completed. So the evidence is:
- shells: the shells claude runs its commands in (foreground, background or an agent's), its direct children;
- agents: transcripts of this session's subagents that do not end with a finished turn or a delivered report;
- progress: between two passes the commands used CPU (children that already finished included) or a task's output
  file grew.

Every hold ends (`over_limit`). That clock runs from the last thing the MAIN session wrote, because a subagent, or
an event queued for a main turn that hangs, would otherwise renew the hold for ever.

Below the limits (`check`), counting silence from the newest write to any transcript:
- progress: `working`. A test gate is silent for 30-60 min but burns CPU.
- shells or unfinished agents without progress: `quiet`, held for QUIET_MAX_S after the last progress. A remote
  job, a `sleep` or a long model call looks like this, but so does a hung `find ~` (0.03 s CPU in 28 min).
- first look in this silence: nothing to compare with, `measuring`, held for one pass.
- processes unreadable: `unknown`, held like `quiet`.
- otherwise None. That covers a finished agent whose result nobody picked up (it is on disk), and records of an
  earlier session: another session's directory, or last written before this claude started.
"""
from __future__ import annotations

import ctypes
import functools
import json
import math
import os
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from cimcime.ci_wait import Runner, run_cmd

QUIET_MAX_S = 45 * 60  # the longest useful wait without any progress, 11-25..12-22, was 39 min
# The main session writes nothing while it rightly waits for agents. 11-05..12-22 it did so for 88 min at most with an
# agent writing (112 with a silent command), and the longest completed agent run was 135 min (next: 92). A hung main
# turn, a forgotten server or an endless loop looks the same and costs this much.
MAIN_MAX_S = 150 * 60
OWNER_MAX_S = 30 * 60  # for an owner message, when the main session wrote nothing either for this long
OWNER_AGE_MAX_S = 45 * 60  # for an owner message this old, even if the main session has written since it came
MAIN_CALL_S = 15 * 60  # but not within one foreground call: 10 min at most, the rest is margin
CPU_PROGRESS_S = 1.0  # in PASS_S, more after a longer gap; a loop around `sleep` uses about 0.1 s in 5 min, a gate minutes
PASS_S = 300
SHELLS = ("sh", "bash", "zsh", "dash", "fish")
_CHUNK = 512 * 1024  # one read from the end of a transcript; almost always the only one
_SCAN_MAX = 64 * 1024 * 1024  # no further back than this; the longest transcript, 11-05..12-22, had 19 MB


@dataclass(frozen=True)
class Evidence:
    shells: int = 0
    agents: int = 0
    cpu: dict[str, float] = field(default_factory=dict)  # pid -> CPU seconds of everything under the shells
    output_at: float | None = None  # newest write to one of the session's task output files
    readable: bool = True


def _seconds(text: str) -> float:
    """The `[[dd-]hh:]mm:ss[.cc]` of ps."""
    days, _, clock = text.rpartition("-")
    total = 0.0
    for part in clock.split(":"):
        total = total * 60 + float(part)
    return total + int(days or 0) * 86400


class _Rusage(ctypes.Structure):  # struct rusage_info_v1 of <sys/resource.h>
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in (
        "user system pkg_wkups interrupt_wkups pageins wired resident footprint start exit child_user child_system "
        "child_pkg_wkups child_interrupt_wkups child_pageins child_elapsed").split()]


@functools.lru_cache(maxsize=1)
def _libsystem() -> tuple[ctypes.CDLL, float]:
    """The library and the seconds in one tick of its clock."""
    lib, base = ctypes.CDLL("/usr/lib/libSystem.B.dylib"), (ctypes.c_uint32 * 2)()
    lib.mach_timebase_info(base)
    return lib, base[0] / base[1] / 1e9


def _finished_children_s(pid: int) -> float:
    """CPU seconds of the children `pid` has already waited for: a gate of many short processes shows up nowhere
    else (`ps -S` does not add them on macOS). 0 when that cannot be read."""
    try:
        (lib, tick), info = _libsystem(), _Rusage()
        if lib.proc_pid_rusage(pid, 1, ctypes.byref(info)):
            return 0.0
        return (info.child_user + info.child_system) * tick
    except (OSError, AttributeError, ZeroDivisionError):
        return 0.0


def _commands(runner: Runner) -> tuple[int, dict[str, float], float | None] | None:
    """(shells, CPU by pid, age of claude or None when there is no claude); None when it cannot be read."""
    from cimcime import health, service, startcheck

    table = health.launchctl_table(runner)
    rc, out, _ = runner(["ps", "-axo", "pid=,ppid=,etime=,time=,comm="])
    if not table or rc:
        return None
    children: dict[str, list[list[str]]] = {}
    for line in out.splitlines():
        row = line.split(None, 4)
        if len(row) == 5:
            row[4] = Path(row[4].strip()).name
            children.setdefault(row[1], []).append(row)

    def below(pid: str) -> list[list[str]]:
        found = list(children.get(pid, []))
        for row in found:  # grows while it is read: nearest first
            found += children.get(row[0], [])
        return found

    job = table.get(service.CHANNEL_LABEL, (None, None))[0]
    claude = next((r for r in below(str(job)) if r[4] not in startcheck.HELPERS), None)
    if claude is None:
        return 0, {}, None
    shells = [r for r in children.get(claude[0], []) if r[4] in SHELLS]
    cpu = {r[0]: _seconds(r[3]) + _finished_children_s(int(r[0])) for s in shells for r in [s, *below(s[0])]}
    return len(shells), cpu, _seconds(claude[2])


def _lines_backwards(path: Path, reads: list[int] | None = None) -> Iterator[bytes]:
    """The lines that are not empty, last first, read only as far as the caller goes and _SCAN_MAX at most; a line cut
    off there is left out. `reads` collects the size of each read. Raises OSError."""
    with path.open("rb") as fh:
        size = pos = fh.seek(0, os.SEEK_END)
        parts: list[bytes] = []  # of a line that began before the last read, last part first
        while pos and size - pos < _SCAN_MAX:
            step = min(_CHUNK, pos)
            pos -= step
            fh.seek(pos)
            first, *rest = fh.read(step).split(b"\n")
            if reads is not None:
                reads.append(step)
            if rest:
                rest[-1] += b"".join(reversed(parts))
                yield from filter(None, reversed(rest))
                parts = []
            parts.append(first)
        if not pos and any(parts):
            yield b"".join(reversed(parts))


def _record(raw: bytes) -> dict:
    try:
        rec = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    return rec if isinstance(rec, dict) else {}


def _turn(raw: bytes) -> dict | None:
    """The record if it is a turn. Most other lines are told by their bytes, without parsing them."""
    if b'"user"' not in raw and b'"assistant"' not in raw:
        return None
    rec = _record(raw)
    return rec if rec.get("type") in ("user", "assistant") else None


def _written_at(rec: dict) -> float | None:
    try:
        return datetime.fromisoformat(rec["timestamp"].replace("Z", "+00:00")).timestamp()
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def _finished(transcript: Path) -> bool:
    """Did the agent end its turn or deliver its report? False when that cannot be read."""
    try:
        rec = next(filter(None, map(_turn, _lines_backwards(transcript))), None)
    except OSError:
        return False
    if rec is None:
        return False
    if rec["type"] == "assistant":
        return (rec.get("message") or {}).get("stop_reason") in ("end_turn", "stop_sequence")
    result = rec.get("toolUseResult")
    return isinstance(result, dict) and str(result.get("message", "")).startswith("Report delivered")


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def main_write_at(root: Path | None = None) -> float | None:
    """When the main session last wrote a turn of its own; None without a transcript. Not the file's mtime: events
    for a hung turn are queued in the same file. When the last turn is out of reach (_SCAN_MAX), the oldest time seen on
    the way: the turn is older still."""
    from cimcime import rotation

    root = root or rotation.transcript_root()
    main = rotation.main_transcript(root) or max(root.glob("*.jsonl"), key=_mtime, default=None)
    if main is None:
        return None
    oldest = b""
    try:
        for raw in _lines_backwards(main):
            at = _written_at(_turn(raw) or {})
            if at is not None:
                return at
            if b'"timestamp"' in raw:
                oldest = raw
        whole = main.stat().st_size <= _SCAN_MAX
    except OSError:
        return None
    return (None if whole else _written_at(_record(oldest))) or _mtime(main) or None


def over_limit(now: float, main_at: float, message_age_s: float | None = None) -> bool:
    """Is waiting over, whatever still runs? `message_age_s`: the age of an owner message known to be waiting."""
    silent = now - main_at
    if silent >= MAIN_MAX_S:
        return True
    if message_age_s is None:
        return False
    return min(silent, message_age_s) >= OWNER_MAX_S or (message_age_s >= OWNER_AGE_MAX_S and silent >= MAIN_CALL_S)


def gather(now: float | None = None, runner: Runner = run_cmd, root: Path | None = None,
           tmp: Path = Path("/private/tmp")) -> Evidence:
    from cimcime import rotation

    now = time.time() if now is None else now
    root = root or rotation.transcript_root()
    # Only launchd names the session's process; elsewhere the agents' transcripts are all there is.
    commands = _commands(runner) if sys.platform == "darwin" else (0, {}, float("inf"))
    shells, cpu, age = commands or (0, {}, float("inf"))
    main = rotation.main_transcript(root)
    if main is None or age is None:
        return Evidence(shells, 0, cpu, None, commands is not None)
    since = max(now - age, now - QUIET_MAX_S)
    agents = [f for f in (root / main.stem / "subagents").rglob("*.jsonl") if _mtime(f) >= since and not _finished(f)]
    outputs = (tmp / f"claude-{os.getuid()}" / root.name / main.stem / "tasks").glob("*.output")
    return Evidence(shells, len(agents), cpu, max(map(_mtime, outputs), default=None), commands is not None)


def _sample(state: dict, silent_since: float, now: float) -> tuple[float, float, dict[str, float]] | None:
    """(at, progress_at, cpu) of the last look; None when there is none from this silence or it is damaged."""
    last = state.get("background")
    try:
        at, progress_at = float(last["at"]), float(last["progress_at"])
        cpu = {pid: float(used) for pid, used in last["cpu"].items()}
    except (TypeError, KeyError, ValueError, AttributeError):
        return None
    sound = silent_since <= at <= now and progress_at <= at and all(map(math.isfinite, cpu.values()))
    return (at, progress_at, cpu) if sound else None


def check(evidence: Evidence, silent_since: float, state: dict, now: float,
          over: bool = False) -> tuple[str | None, str]:
    """(why a nudge has to wait or None, note for the log). `over`: see over_limit. Keeps its last sample in state["background"]."""
    silent_since = min(silent_since, now)
    last = _sample(state, silent_since, now)
    at, progress_at, before = last or (now, silent_since, {})
    e = evidence
    if e.readable and not e.shells and not e.agents:
        state.pop("background", None)
        return None, "none"
    used = sum(max(0.0, s - before.get(pid, 0.0)) for pid, s in e.cpu.items()) if last else 0.0
    enough = CPU_PROGRESS_S * max(1.0, (now - at) / PASS_S)
    progress = bool(last) and e.readable and (used >= enough or (e.output_at or 0) > at)
    progress_at = now if progress else max(progress_at, silent_since)
    state["background"] = {"at": now, "progress_at": progress_at, "cpu": e.cpu if e.readable else before}
    note = f"shells:{e.shells},agents:{e.agents},cpu:+{used:.1f}s,silent:{(now - silent_since) / 60:.0f}m"
    if over:
        return None, f"given-up:{note}"
    if progress:
        return "working", note
    if now - progress_at < QUIET_MAX_S:
        return ("quiet" if e.readable else "unknown"), note
    return ("measuring", note) if not last else (None, f"given-up:{note}")
