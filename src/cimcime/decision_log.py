from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from cimcime.message_log import default_path

# Decision status (ADR-0019). 'noted' needs no action; 'open' is owed work bound to a queue item.
NOTED, OPEN, DONE, DROPPED = "noted", "open", "done", "dropped"
STATUSES = (NOTED, OPEN, DONE, DROPPED)

# Columns added after the original table. Additive only (never rename or drop): old code that
# selects the original four columns keeps working on a migrated database, and old rows read
# back with these defaults.
_ADDED_COLUMNS = (
    ("status", f"TEXT NOT NULL DEFAULT '{NOTED}'"),
    ("queue_id", "INTEGER"),
    ("evidence", "TEXT"),
    ("closed_at", "TEXT"),
)
_COLUMNS = "id, decided_at, project, decision, rationale, status, queue_id, evidence, closed_at"


@dataclass(frozen=True)
class Decision:
    decided_at: str
    project: str
    decision: str
    rationale: str
    id: int | None = None
    status: str = NOTED
    queue_id: int | None = None
    evidence: str | None = None
    closed_at: str | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row(r: tuple) -> Decision:
    rid, decided_at, project, decision, rationale, status, queue_id, evidence, closed_at = r
    return Decision(decided_at, project, decision, rationale, rid, status, queue_id, evidence, closed_at)


class DecisionLog:
    """Record of important user decisions and project requirements, kept next to the message log
    (private, outside the repo) so a lost session never loses 'what was decided'. Rows are never
    deleted here; a decision that requires action is 'open' until closed as 'done' or 'dropped'."""

    def __init__(self, path: Path | None = None) -> None:
        path = path or default_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                decided_at TEXT NOT NULL,
                project TEXT NOT NULL,
                decision TEXT NOT NULL,
                rationale TEXT NOT NULL DEFAULT ''
            )
            """
        )
        self._conn.commit()
        self._migrate()

    def _columns(self) -> set[str]:
        return {r[1] for r in self._conn.execute("PRAGMA table_info(decisions)")}

    def _migrate(self) -> None:
        """Lazily add the follow-through columns (ADR-0019). Idempotent: an existing column is
        skipped, and a concurrent opener that added it first ('duplicate column name') is fine."""
        have = self._columns()
        for name, ddl in _ADDED_COLUMNS:
            if name in have:
                continue
            try:
                self._conn.execute(f"ALTER TABLE decisions ADD COLUMN {name} {ddl}")
                self._conn.commit()
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc).lower():
                    raise

    def log(self, project: str, decision: str, rationale: str = "", decided_at: str | None = None,
            status: str = NOTED) -> int:
        if status not in (NOTED, OPEN):
            raise ValueError(f"a new decision is 'noted' or 'open', not {status!r}")
        cur = self._conn.execute(
            "INSERT INTO decisions (decided_at, project, decision, rationale, status) VALUES (?, ?, ?, ?, ?)",
            (decided_at or _now(), project, decision, rationale, status),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def get(self, decision_id: int) -> Decision:
        r = self._conn.execute(f"SELECT {_COLUMNS} FROM decisions WHERE id = ?", (decision_id,)).fetchone()
        if r is None:
            raise KeyError(f"no decision {decision_id}")
        return _row(r)

    def link(self, decision_id: int, queue_id: int) -> None:
        self._conn.execute("UPDATE decisions SET queue_id = ? WHERE id = ?", (queue_id, decision_id))
        self._conn.commit()

    def close(self, decision_id: int, status: str, evidence: str | None, closed_at: str | None = None) -> Decision:
        """Move an 'open' decision to 'done' or 'dropped'. Anything else raises ValueError, so a
        repeated or mistaken close is reported instead of silently rewriting history."""
        if status not in (DONE, DROPPED):
            raise ValueError(f"close to 'done' or 'dropped', not {status!r}")
        current = self.get(decision_id)
        if current.status != OPEN:
            raise ValueError(f"decision {decision_id} is {current.status!r}, not 'open'")
        self._conn.execute(
            "UPDATE decisions SET status = ?, evidence = ?, closed_at = ? WHERE id = ? AND status = ?",
            (status, evidence, closed_at or _now(), decision_id, OPEN),
        )
        self._conn.commit()
        return self.get(decision_id)

    def recent(self, project: str | None = None, limit: int = 50) -> list[Decision]:
        query = f"SELECT {_COLUMNS} FROM decisions"
        params: list = []
        if project:
            query += " WHERE project = ?"
            params.append(project)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = self._conn.execute(query, params).fetchall()
        return [_row(r) for r in reversed(rows)]

    def open_decisions(self, project: str | None = None) -> list[Decision]:
        """Every 'open' decision, oldest first."""
        query = f"SELECT {_COLUMNS} FROM decisions WHERE status = ?"
        params: list = [OPEN]
        if project:
            query += " AND project = ?"
            params.append(project)
        rows = self._conn.execute(query + " ORDER BY id", params).fetchall()
        return [_row(r) for r in rows]
