"""Did a restarted channel session come up (wait_alive, the deploy's last check), and if not, why
(start_blocker, also used by the continuity driver after a failed nudge)?

2026-12-21: after a power cut macOS (Gatekeeper) held every start of the claude binary, upgraded two days
earlier by Homebrew, behind an "are you sure you want to open it?" dialog on a screen nobody was looking at.
The service had a PID, so it counted as running, and 16 restarts in 6 h each hung on the same dialog.
`claude --version` hangs in exactly the same way, so it tells a held binary from any other failure.

Nothing here approves the dialog or removes the quarantine flag: that is the owner's decision.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from cimcime.ci_wait import Runner, run_cmd

PROBE_TIMEOUT_S = 20
QTN_USER_APPROVED = 0x0040  # set in com.apple.quarantine once the user has pressed Open
MACOS_APPROVAL = "macos-approval"
ALIVE_TIMEOUT_S = 180  # a healthy start writes its first turn within about 2 s (2026-12-22)
ALIVE_POLL_S = 5
MIN_UP_S = 15  # a claude younger than this may be one round of a crash loop
START_SLACK_S = 2  # `ps` gives the age in whole seconds


def quarantine_unapproved(binary: str) -> bool:
    """The file carries a quarantine flag the user has not approved. On its own this does not mean blocked:
    macOS usually lets a notarized binary start without asking."""
    if sys.platform != "darwin":
        return False
    try:
        out = subprocess.run(["/usr/bin/xattr", "-p", "com.apple.quarantine", str(Path(binary).resolve())],
                             capture_output=True, text=True, timeout=10)
        return out.returncode == 0 and not int(out.stdout.split(";")[0], 16) & QTN_USER_APPROVED
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def start_blocker(binary: str | None = None, timeout: float = PROBE_TIMEOUT_S) -> str | None:
    """None when claude can start; otherwise one word for the log: `macos-approval` (held behind the macOS
    dialog), `claude-hangs`, `claude-exits-<code>` or `claude-unrunnable`.
    Raises when there is no claude to probe: the caller then restarts as before."""
    binary = binary or shutil.which("claude")
    if not binary:  # the channel service has its own absolute path: this says nothing about it
        raise FileNotFoundError("claude is not on this job's PATH")
    try:
        rc = subprocess.run([binary, "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        return MACOS_APPROVAL if quarantine_unapproved(binary) else "claude-hangs"
    except OSError:
        return "claude-unrunnable"
    return None if rc == 0 else f"claude-exits-{rc}"


def advice(why: str) -> str:
    if why == MACOS_APPROVAL:
        return ("macOS is asking for approval to open the updated claude program. Connect to the Cimcime computer's "
                "screen and press Open on the dialog; the session then starts by itself.")
    if why == "session-never-started":
        return "claude itself starts, but no session came up. Look at the Cimcime computer's screen and the channel log."
    return f"The claude program does not run ({why}). It needs a look on the computer that runs Cimcime."


def _etime_s(text: str) -> int:
    """Seconds in the `[[dd-]hh:]mm:ss` of ps."""
    days, _, clock = text.rpartition("-")
    total = 0
    for part in clock.split(":"):
        total = total * 60 + int(part)
    return total + int(days or 0) * 86400


def _descendants(pid: int, runner: Runner) -> list[tuple[str, str]] | None:
    """(etime, process name) of everything under `pid`, nearest first; None when ps fails or shows no such process."""
    rc, out, _ = runner(["ps", "-axo", "pid=,ppid=,etime=,comm="])
    if rc:
        return None
    children: dict[int, list[tuple[int, str, str]]] = {}
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4:
            children.setdefault(int(parts[1]), []).append((int(parts[0]), parts[2], parts[3]))
    if not any(c[0] == pid for cs in children.values() for c in cs):
        return None
    below, level = [], [pid]
    while level:
        found = [c for p in level for c in children.get(p, [])]
        below += [(etime, Path(comm.strip()).name) for _, etime, comm in found]
        level = [c[0] for c in found]
    return below


def _claude_age_s(pid: int, runner: Runner) -> int | None:
    """Age of the claude process under the launchd job's shell; None when there is none. The shell itself
    proves nothing: its `tail -f /dev/null` can outlive claude."""
    return next((_etime_s(etime) for etime, name in _descendants(pid, runner) or [] if name == "claude"), None)


HELPERS = ("sh", "tail", "script", "pkill")  # what the channel unit itself runs around claude


def session_age_s(runner: Runner = run_cmd) -> int | None:
    """Age of the session under the channel job: 0 when there is no job or nothing but its helpers runs, None when
    that cannot be told. As in sessionless_shell, any other process counts as the session."""
    from cimcime import health, service

    if sys.platform != "darwin":
        return None
    table = health.launchctl_table(runner)
    if not table:
        return None
    pid = table.get(service.CHANNEL_LABEL, (None, None))[0]
    if pid is None:
        return 0
    below = _descendants(pid, runner)
    if below is None:
        # The job may have ended in between: only a working ps proves that.
        return None if runner(["ps", "-axo", "pid="])[0] else 0
    return max((_etime_s(etime) for etime, name in below if name not in HELPERS), default=0)


def job(runner: Runner = run_cmd) -> tuple[bool, int | None] | None:
    """(is the channel job loaded in launchd, its PID); None when that cannot be told."""
    from cimcime import health, service

    table = health.launchctl_table(runner) if sys.platform == "darwin" else None
    return (service.CHANNEL_LABEL in table, table.get(service.CHANNEL_LABEL, (None, None))[0]) if table else None


def sessionless_shell(runner: Runner = run_cmd) -> int | None:
    """PID of the channel job's shell when only its own helpers run under it, so claude is gone; None when a
    session runs, or when that cannot be told (no job, ps failed). Any other process counts as the session:
    a renamed claude binary must not read as a dead one."""
    from cimcime import health, service

    pid = health.launchctl_table(runner).get(service.CHANNEL_LABEL, (None, None))[0]
    below = None if pid is None else _descendants(pid, runner)
    return pid if below is not None and all(name in HELPERS for _, name in below) else None


def _first_turn_at(transcript: Path) -> float | None:
    """Epoch of the first conversation record, None when there is none (yet)."""
    try:
        with transcript.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                    if rec.get("type") in ("user", "assistant"):
                        return datetime.fromisoformat(rec["timestamp"].replace("Z", "+00:00")).timestamp()
                except (ValueError, KeyError, AttributeError):
                    continue
    except OSError:
        pass
    return None


def _took_a_turn(root: Path, started: float) -> bool:
    """Has a channel session that began after `started` written a turn? The time comes from the record, not
    the file's mtime: a killed session can still write its transcript after its successor has started."""
    from cimcime import rotation

    for f in root.glob("*.jsonl"):
        try:
            if f.stat().st_mtime < started:
                continue
        except OSError:
            continue
        first = _first_turn_at(f)
        if first is not None and first >= started and rotation._has_marker(f):
            return True
    return False


def session_problem(now: float | None = None, runner: Runner = run_cmd, root: Path | None = None) -> str | None:
    """Why the channel session does not count as alive; None when it does.

    Alive: launchd has a PID, a claude runs under it for MIN_UP_S, and that claude has taken a turn (every
    start passes a prompt, so a healthy one does at once; one held by a dialog never does). That turn may be
    days old, so a session busy with one long step passes. A later hang only counts on the watchdog's
    strongest reading: an unanswered message and a silent session with a prompt on its screen."""
    from cimcime import health, rotation, service, watchdog
    from cimcime.message_log import default_path

    now = time.time() if now is None else now
    pid = health.launchctl_table(runner).get(service.CHANNEL_LABEL, (None, None))[0]
    if pid is None:
        return "the service has no running process"
    age = _claude_age_s(pid, runner)
    if age is None:
        return f"no claude process runs under the service (PID {pid})"
    if age < MIN_UP_S:
        return f"claude has only been up for {age}s"
    if not _took_a_turn(root or rotation.transcript_root(), now - age - START_SLACK_S):
        return f"claude has been up for {age}s and has taken no turn"
    at = datetime.fromtimestamp(now, timezone.utc)
    waiting = watchdog.oldest_unanswered(default_path(), at)
    if waiting and waiting.age_min >= watchdog.FAST_AFTER_MIN:
        if watchdog.stuck_signal(watchdog.activity_files(rotation.terminal_logs()), at) == "prompt":
            return f"a prompt is on the screen and a message has waited {waiting.age_min} min"
    return None


def wait_alive(timeout: float = ALIVE_TIMEOUT_S, *, problem: Callable[[], str | None] = session_problem,
               sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> str | None:
    """None as soon as the session is alive, else the last problem once `timeout` seconds have passed."""
    end = clock() + timeout
    while (why := problem()) is not None and clock() < end:
        sleep(ALIVE_POLL_S)
    return why
