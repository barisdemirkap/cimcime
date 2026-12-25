"""History of usage readings, so that "how does the limit weigh tokens" can be tested on good data.

`usage_guard` calls `record` with the readings it has just read anyway: nothing here polls or calls a service. One
row per value in ``<state dir>/usage-history.db`` ($CIMCIME_USAGE_HISTORY overrides):

t, last_t               first and last time (epoch) this reading was seen; unchanged readings only move `last_t`
five_hour, seven_day    percent used
*_resets_at             epoch when that window ends; NULL = the reading did not say
source                  statusline | probe

Not stored: a stale reading, one taken after the end of a window it reports (that percentage is no longer true), and
the usage monitor's usage.json, which is a copy of the statusline reading without its reset times. A percentage that
falls while the reset time stays the same comes from a session that showed an older value; it is kept as read.
"""
from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

HISTORY_ENV = "CIMCIME_USAGE_HISTORY"
HISTORY_FILE = "usage-history.db"
MAX_ROWS = 20_000  # the oldest go first; at 500 changes a day that is 40 days, about 2 MB
LOCK_WAIT_S = 0  # never wait for another process: SQLite applies a wait to each statement, and a verdict is waiting
_VALUES = ("five_hour", "seven_day", "five_hour_resets_at", "seven_day_resets_at")
_SCHEMA = """CREATE TABLE IF NOT EXISTS readings (
    t REAL NOT NULL, last_t REAL NOT NULL, five_hour REAL NOT NULL, seven_day REAL NOT NULL,
    five_hour_resets_at REAL, seven_day_resets_at REAL, source TEXT NOT NULL)"""


def history_path(state_dir: Path) -> Path:
    return Path(os.environ[HISTORY_ENV]) if os.environ.get(HISTORY_ENV) else state_dir / HISTORY_FILE


def record(state_dir: Path, readings: list[dict], now: float, max_age_s: float) -> None:
    """Add the fresh ones of `readings` ({source, t, five_hour, seven_day, resets}). Never raises: the caller is a
    usage verdict, which must not depend on this file. Never waits either: while another process holds the lock the
    readings are skipped, and the next check stores them if they are still the current ones."""
    try:
        fresh = sorted((r for r in readings if 0 <= now - r["t"] <= max_age_s), key=lambda r: r["t"])
        if not fresh:
            return
        with closing(sqlite3.connect(history_path(state_dir), timeout=LOCK_WAIT_S)) as db, db:
            db.execute(_SCHEMA)
            db.execute("BEGIN IMMEDIATE")  # two processes must not both add the same reading
            for r in fresh:
                _add(db, r)
    except Exception:  # noqa: BLE001
        pass


def _add(db: sqlite3.Connection, r: dict) -> None:
    ends = [r["resets"].get(w) for w in ("five_hour", "seven_day")]
    if any(end is not None and end <= r["t"] for end in ends):
        return
    values = (r["five_hour"], r["seven_day"], *ends)
    last = db.execute(f"SELECT rowid, last_t, {', '.join(_VALUES)} FROM readings ORDER BY rowid DESC LIMIT 1").fetchone()
    if last and r["t"] <= last[1]:
        return
    if last and last[2:] == values:
        db.execute("UPDATE readings SET last_t = ? WHERE rowid = ?", (r["t"], last[0]))
        return
    db.execute("INSERT INTO readings VALUES (?, ?, ?, ?, ?, ?, ?)", (r["t"], r["t"], *values, r["source"]))
    db.execute("DELETE FROM readings WHERE rowid <= (SELECT MAX(rowid) FROM readings) - ?", (MAX_ROWS,))


def load(state_dir: Path) -> list[dict]:
    """All rows, oldest first; empty when there is no history yet. Raises sqlite3.Error when it cannot be read."""
    path = history_path(state_dir)
    if not path.is_file():
        return []
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        return [dict(r) for r in db.execute("SELECT * FROM readings ORDER BY rowid")]
