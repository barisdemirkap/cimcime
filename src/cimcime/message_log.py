from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path

# Lives outside the repo on purpose: these are the user's private chat messages.
DEFAULT_MESSAGE_LOG_PATH = Path.home() / ".claude" / "channels" / "telegram" / "messages.db"
MESSAGE_LOG_ENV_VAR = "CIMCIME_MESSAGE_LOG"
# An inbound row logged at least this long after it was sent, behind a reply sent after it, is a backfill.
BACKFILL_AFTER = timedelta(days=1)


class Direction(Enum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


@dataclass(frozen=True)
class LoggedMessage:
    chat_id: str
    direction: Direction
    message_id: str | None
    sent_at: str
    text: str


def default_path() -> Path:
    override = os.environ.get(MESSAGE_LOG_ENV_VAR)
    return Path(override) if override else DEFAULT_MESSAGE_LOG_PATH


def _time(sent_at: str) -> datetime | None:
    try:
        at = datetime.fromisoformat(sent_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def raw_rows(conn: sqlite3.Connection, now: datetime | None = None) -> set[int]:
    """Rows still holding the raw arrival text, for readers that copy the text once (the memory index): the
    session is about to replace it. After a day it is taken as it is."""
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=1)).astimezone(timezone.utc).isoformat()
    try:
        return {r[0] for r in conn.execute("SELECT row_id FROM arrivals WHERE at > ?", (since,))}
    except sqlite3.OperationalError:  # a log from before the arrivals table
        return set()


class MessageLog:
    """Append-only record of every Telegram message in or out, so a restarted or compacted
    session can recover the conversation. Idempotent per (chat_id, direction, message_id):
    logging the same Telegram message twice keeps one row. An inbound row logged on arrival (arrivals.py)
    holds the raw text until the session logs the same message; that call replaces the text."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                direction TEXT NOT NULL,
                message_id TEXT,
                sent_at TEXT NOT NULL,
                text TEXT NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS messages_unique_telegram_id
            ON messages (chat_id, direction, message_id) WHERE message_id IS NOT NULL
            """
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS seen_ids (chat_id TEXT NOT NULL, message_id TEXT NOT NULL,"
            " seen_at TEXT, PRIMARY KEY (chat_id, message_id))"
        )
        if "seen_at" not in {r[1] for r in self._conn.execute("PRAGMA table_info(seen_ids)")}:
            try:
                self._conn.execute("ALTER TABLE seen_ids ADD COLUMN seen_at TEXT")
            except sqlite3.OperationalError as exc:  # another process added it just now
                if "duplicate column" not in str(exc):
                    raise
        self._conn.execute("CREATE TABLE IF NOT EXISTS arrivals (row_id INTEGER PRIMARY KEY, at TEXT NOT NULL)")
        # Inbound rows logged before the last reply that the reply did not answer (see _hold_unseen).
        self._conn.execute("CREATE TABLE IF NOT EXISTS held (row_id INTEGER PRIMARY KEY)")
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def mark_seen(self, chat_id: str, message_ids: list[str]) -> None:
        """Ids known to be ours without a logged row (later parts of a long reply, the watchdog's notices): not gaps."""
        now = datetime.now(timezone.utc).isoformat()
        self._conn.executemany(
            "INSERT OR IGNORE INTO seen_ids (chat_id, message_id, seen_at) VALUES (?, ?, ?)",
            [(chat_id, str(m), now) for m in message_ids],
        )
        self._conn.commit()

    def log(
        self,
        chat_id: str,
        direction: Direction,
        text: str,
        message_id: str | None = None,
        sent_at: str | None = None,
        arrival: bool = False,
    ) -> int | None:
        """The row id, or None when this Telegram message was already logged (idempotent). `arrival`: raw
        text logged by arrivals.py, which the first later call for the same message replaces."""
        cur = self._conn.execute(
            "INSERT OR IGNORE INTO messages (chat_id, direction, message_id, sent_at, text)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                chat_id,
                direction.value,
                message_id,
                sent_at or datetime.now(timezone.utc).isoformat(),
                text,
            ),
        )
        row_id = cur.lastrowid if cur.rowcount else None
        if row_id is not None and arrival:
            self._conn.execute("INSERT INTO arrivals (row_id, at) VALUES (?, ?)",
                               (row_id, datetime.now(timezone.utc).isoformat()))
        elif row_id is not None and direction is Direction.OUTBOUND and sent_at is None:  # live, not a backfill
            self._hold_unseen(chat_id, row_id)
        elif row_id is None and not arrival and direction is Direction.INBOUND:
            raw = self._conn.execute(
                "SELECT m.id FROM messages m JOIN arrivals a ON a.row_id = m.id"
                " WHERE m.chat_id = ? AND m.direction = ? AND m.message_id = ?",
                (chat_id, direction.value, message_id)).fetchone()
            if raw:
                row_id = raw[0]
                self._conn.execute("UPDATE messages SET text = ? WHERE id = ?", (text, row_id))
                self._conn.execute("DELETE FROM arrivals WHERE row_id = ?", (row_id,))
        self._conn.commit()
        return row_id

    def _hold_unseen(self, chat_id: str, reply_row: int) -> None:
        """A row still holding the raw arrival text was never logged by the session, so a reply written now
        does not know it (it arrived mid turn). Each is held for one reply only: the next one releases it,
        so a session that never logs a message it did read cannot leave it unanswered for good."""
        self._conn.execute("DELETE FROM held WHERE row_id IN (SELECT id FROM messages WHERE chat_id = ?)",
                           (chat_id,))
        self._conn.execute(
            "INSERT INTO held (row_id) SELECT m.id FROM messages m JOIN arrivals a ON a.row_id = m.id"
            " WHERE m.chat_id = ? AND m.direction = ? AND m.id > COALESCE((SELECT MAX(id) FROM messages"
            " WHERE chat_id = ? AND direction = ? AND id < ?), 0)",
            (chat_id, Direction.INBOUND.value, chat_id, Direction.OUTBOUND.value, reply_row),
        )

    def _held(self, chat_id: str) -> list[LoggedMessage]:
        rows = self._conn.execute(
            "SELECT m.chat_id, m.direction, m.message_id, m.sent_at, m.text FROM messages m"
            " JOIN held h ON h.row_id = m.id WHERE m.chat_id = ? ORDER BY m.id",
            (chat_id,),
        ).fetchall()
        return [LoggedMessage(chat, Direction(d), message_id, sent_at, text)
                for chat, d, message_id, sent_at, text in rows]

    def _rows(self, chat_id: str) -> list[LoggedMessage]:
        """In insertion order, which is not send order once a row is backfilled."""
        rows = self._conn.execute(
            "SELECT chat_id, direction, message_id, sent_at, text FROM messages WHERE chat_id = ? ORDER BY id",
            (chat_id,),
        ).fetchall()
        return [
            LoggedMessage(chat, Direction(direction), message_id, sent_at, text)
            for chat, direction, message_id, sent_at, text in rows
        ]

    def recent(self, chat_id: str, limit: int = 20) -> list[LoggedMessage]:
        """The last `limit` messages in send order, so the result reads as a conversation. A row without a
        readable time stays behind the row logged before it; equal times keep insertion order."""
        at = datetime.min.replace(tzinfo=timezone.utc)
        keyed = []
        for message in self._rows(chat_id):
            at = _time(message.sent_at) or at
            keyed.append((at, message))
        keyed.sort(key=lambda pair: pair[0])  # stable
        return [message for _, message in keyed][-limit:]

    def unanswered(self, chat_id: str, limit: int = 50) -> list[LoggedMessage]:
        """Every inbound message after the last outbound one, preceded by those that reply was written
        without knowing (_hold_unseen) - oldest-first. Empty when fully caught up.

        Exists for usage-limit recovery: whether or not a --channels session queues
        a Telegram message while Claude Code's own usage limit has it paused is not
        documented (checked directly against code.claude.com) - this log already
        records every inbound message regardless, so on resume Cimcime can check
        this instead of trusting undocumented platform behavior to not have
        dropped anything.

        "After" means logged after, not sent after: a message that arrived while a reply was being written has
        the earlier send time and still waits. Only backfills are left out. The table has no logging time, but a
        row was logged no earlier than any reply logged before it (a reply's sent_at is when it was logged), so a
        reply sent BACKFILL_AFTER later than the message proves it was logged at least that late."""
        pending: list[LoggedMessage] = []
        last_reply: datetime | None = None  # newest send time among the replies logged so far
        for message in self._rows(chat_id):
            at = _time(message.sent_at)
            if message.direction == Direction.OUTBOUND:
                pending = []
                if at and (last_reply is None or at > last_reply):
                    last_reply = at
            elif not (at and last_reply and last_reply - at >= BACKFILL_AFTER):
                pending.append(message)
        return self._held(chat_id) + pending[-limit:]
