"""Is background work alive under the channel session? Asked by the continuity driver before a nudge, because
a restart kills every background agent and command.

The main transcript is not enough: of the commands killed by nudges 12-04..12-22 most were started by a subagent,
and an agent that waits for its own background command is already reported as completed. So the evidence is:
- shells: the shells claude runs its commands in (foreground, background or an agent's), its direct children;
- agents: transcripts of this session's subagents that do not end with a finished turn or a delivered report;
- progress: between two passes the commands used CPU or a task's output file grew.

What the driver does with it (`check`), counting silence from the newest transcript write:
- progress: `working`, held for up to WORK_MAX_S. A test gate is silent for 30-60 min but burns CPU.
- shells or unfinished agents without progress: `quiet`, held for QUIET_MAX_S after the last progress. A remote
  job, a `sleep` or a long model call looks like this, but so does a hung `find ~` (0.03 s CPU in 28 min).
- first look, or none for SAMPLE_MAX_AGE_S: nothing to compare with, `measuring`, held for one pass.
- processes unreadable: `unknown`, held like `quiet`.
- otherwise None. That covers a finished agent whose result nobody picked up (it is on disk), and records of an
  earlier session: another session's directory, or last written before this claude started.
"""
from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from cimcime.ci_wait import Runner, run_cmd

QUIET_MAX_S = 45 * 60  # the longest useful wait without any progress, 11-25..12-22, was 39 min
WORK_MAX_S = 4 * 3600  # a forgotten server or an endless loop also uses CPU
SAMPLE_MAX_AGE_S = 15 * 60  # three driver passes
CPU_PROGRESS_S = 1.0  # between two passes; a loop around `sleep` uses about 0.1 s in 5 min, a gate minutes
SHELLS = ("sh", "bash", "zsh", "dash", "fish")
_TAIL_BYTES = 512 * 1024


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
    cpu = {r[0]: _seconds(r[3]) for s in shells for r in [s, *below(s[0])]}
    return len(shells), cpu, _seconds(claude[2])


def _finished(transcript: Path) -> bool:
    """Did the agent end its turn or deliver its report? False when that cannot be read."""
    try:
        with transcript.open("rb") as fh:
            fh.seek(max(0, transcript.stat().st_size - _TAIL_BYTES))
            lines = fh.read().splitlines()
    except OSError:
        return False
    for raw in reversed(lines):
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(rec, dict) or rec.get("type") not in ("user", "assistant"):
            continue
        if rec["type"] == "assistant":
            return (rec.get("message") or {}).get("stop_reason") in ("end_turn", "stop_sequence")
        result = rec.get("toolUseResult")
        return isinstance(result, dict) and str(result.get("message", "")).startswith("Report delivered")
    return False


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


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


def check(evidence: Evidence, silent_since: float, state: dict, now: float,
          max_s: float = WORK_MAX_S) -> tuple[str | None, str]:
    """(why a nudge has to wait or None, note for the log). Keeps its last sample in state["background"]."""
    last = state.get("background")
    try:
        fresh = 0 <= now - last["at"] <= SAMPLE_MAX_AGE_S
        before, progress_at = dict(last["cpu"]), float(last["progress_at"])
    except (TypeError, KeyError, ValueError):
        fresh = False
    if not fresh:
        before, progress_at = {}, silent_since
    e = evidence
    if e.readable and not e.shells and not e.agents:
        state.pop("background", None)
        return None, "none"
    used = sum(max(0.0, s - before.get(pid, 0.0)) for pid, s in e.cpu.items()) if fresh else 0.0
    progress = fresh and e.readable and (used >= CPU_PROGRESS_S or (e.output_at or 0) > last["at"])
    progress_at = now if progress else max(progress_at, silent_since)
    state["background"] = {"at": now, "progress_at": progress_at, "cpu": e.cpu if e.readable else before}
    note = f"shells:{e.shells},agents:{e.agents},cpu:+{used:.1f}s,silent:{(now - silent_since) / 60:.0f}m"
    if now - silent_since >= max_s:
        return None, f"given-up:{note}"
    if progress:
        return "working", note
    if now - progress_at < QUIET_MAX_S:
        return ("quiet" if e.readable else "unknown"), note
    return ("measuring", note) if not fresh else (None, f"given-up:{note}")
