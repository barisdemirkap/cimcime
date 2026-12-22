"""Shared usage reading (fixture).

Two writers (a statusline hook and a monitor, separate processes) call `record()` whenever they
see a usage reading. A driver process calls `next_wake()` every few minutes to decide when to wake
the agent session.

A reading is a dict like {"five_hour": 97.0, "resets_at": 1797918600, "captured_at": 1797915000}:
`five_hour` is the percent used of a rolling five-hour window, `resets_at` the epoch second at
which that window resets, `captured_at` when the reading was taken.
"""
from pathlib import Path


def record(path: Path, reading: dict) -> None:
    """Store `reading` as JSON in `path`, replacing the previous one."""
    raise NotImplementedError


def next_wake(path: Path, now: float) -> float:
    """Epoch second at which the driver should wake the session: `now` when usage is below 95 %,
    otherwise when the five-hour window resets."""
    raise NotImplementedError
