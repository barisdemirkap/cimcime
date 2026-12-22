"""Why does a restarted channel session never start? Used by the continuity driver after a failed nudge.

2026-12-21: after a power cut macOS (Gatekeeper) held every start of the claude binary, upgraded two days
earlier by Homebrew, behind an "are you sure you want to open it?" dialog on a screen nobody was looking at.
The service had a PID, so it counted as running, and 16 restarts in 6 h each hung on the same dialog.
`claude --version` hangs in exactly the same way, so it tells a held binary from any other failure.

Nothing here approves the dialog or removes the quarantine flag: that is the owner's decision.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

PROBE_TIMEOUT_S = 20
QTN_USER_APPROVED = 0x0040  # set in com.apple.quarantine once the user has pressed Open
MACOS_APPROVAL = "macos-approval"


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
        return ("macOS is asking for approval to open the updated claude program. Connect to the Mac mini's "
                "screen and press Open on the dialog; the session then starts by itself.")
    if why == "session-never-started":
        return "claude itself starts, but no session came up. Look at the Mac mini's screen and the channel log."
    return f"The claude program does not run ({why}). It needs a look on the Mac mini."
