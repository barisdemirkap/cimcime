"""Nightly backup housekeeping on the Mac that pulls SQLite backups from the farm Pi.

Backups are files named `farm-YYYYMMDD-HHMMSS.db` (UTC) in one directory. A launchd job runs
`main()` once a day after the pull; a non-zero exit sends an alert to the owner.
"""
from datetime import datetime
from pathlib import Path


def check(directory: Path, now: datetime, max_age_hours: float = 26) -> tuple[bool, str]:
    """(ok, message). ok is True only while backups are still arriving: the owner relies on the
    alert to learn that backups have stopped."""
    raise NotImplementedError


def prune(directory: Path, keep: int) -> list[Path]:
    """Delete old backups so that the `keep` newest remain; returns the deleted paths."""
    raise NotImplementedError


def main(argv: list[str] | None = None) -> int:
    """`backups.py <directory>`: prune (keep = env BACKUP_KEEP, default 14), then check.
    Prints the check message; returns 0 when ok, 1 otherwise."""
    raise NotImplementedError


if __name__ == "__main__":
    raise SystemExit(main())
