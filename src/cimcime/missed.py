"""Missed-message detector that does not depend on the live session logging inbound messages.

Telegram message ids in a private chat are one sequence shared by both sides. When the ids we have seen
(logged messages in either direction, plus every part id of a long reply) skip a number, something was
sent that no log row explains: usually an owner message that arrived while no session was handling the
channel. On 2026-12-21 outbound id 4689 was followed by inbound 4702, and `unanswered-messages` showed
nothing for 16 h because the watchdog reads only logged rows. This gap check needs no extra Telegram
consumer: it reads ids the log already holds.

A gap is reported until acknowledged (`cimcime ack-missed`); the first look at a chat sets a baseline so
history from before this check never raises an alarm.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

ACK_NAME = "missed-ack.json"


@dataclass(frozen=True)
class Gap:
    chat_id: str
    start: int  # first unseen id
    end: int  # last unseen id
    next_sent_at: str  # when the next id with a known time was sent; without one, the last such id before the gap

    @property
    def key(self) -> str:
        return f"gap:{self.chat_id}:{self.start}-{self.end}"

    @property
    def count(self) -> int:
        return self.end - self.start + 1


def _ack_path(db: Path) -> Path:
    return db.parent / ACK_NAME


def _load_ack(db: Path) -> dict:
    try:
        data = json.loads(_ack_path(db).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_ack(db: Path, ack: dict) -> None:
    _ack_path(db).write_text(json.dumps(ack), encoding="utf-8")


def _rows(db: Path, strict: bool) -> list[tuple[str, int, str]]:
    """(chat_id, numeric message id, sent_at) from the log. strict raises MessageLogUnreadable."""
    from cimcime.watchdog import MessageLogUnreadable, read_messages_checked

    try:
        rows = read_messages_checked(db, "SELECT chat_id, message_id, sent_at FROM messages WHERE message_id IS NOT NULL")
    except MessageLogUnreadable:
        if strict:
            raise
        return []
    out = [(str(c), int(m), s) for c, m, s in rows if str(m).isdigit()]
    # Extra ids (parts of long replies, the watchdog's notices); an older log has no time for them, or no table.
    for column in ("seen_at", "NULL"):
        try:
            extra = read_messages_checked(db, f"SELECT chat_id, message_id, {column} FROM seen_ids")
        except MessageLogUnreadable:
            continue
        out += [(str(c), int(m), s or "") for c, m, s in extra if str(m).isdigit()]
        break
    return out


def _gaps(rows: list[tuple[str, int, str]], ack: dict) -> list[Gap]:
    by_chat: dict[str, dict[int, str]] = {}
    for chat, mid, sent in rows:
        d = by_chat.setdefault(chat, {})
        if sent or mid not in d:
            d[mid] = sent
    found: list[Gap] = []
    for chat, ids in by_chat.items():
        if chat not in ack:
            continue
        ordered = sorted(ids)
        for a, b in zip(ordered, ordered[1:]):
            if b - a > 1 and b > int(ack[chat]):
                near = [m for m in ordered if m >= b] + [m for m in reversed(ordered) if m <= a]
                found.append(Gap(chat, a + 1, b - 1, next((ids[m] for m in near if ids[m]), "")))
    return found


def check(db: Path, *, strict: bool = False, write: bool = True) -> list[Gap]:
    """Unacknowledged id gaps, oldest first. A chat seen for the first time gets a baseline (nothing
    reported). strict: raise MessageLogUnreadable instead of returning [] for an unreadable log."""
    if not db.is_file():
        return []
    rows = _rows(db, strict)
    ack = _load_ack(db)
    new = {c: max(m for cc, m, _ in rows if cc == c) for c in {r[0] for r in rows} if c not in ack}
    if new:
        ack.update(new)
        if write:
            try:
                _save_ack(db, ack)
            except OSError:
                pass
    return sorted(_gaps(rows, ack), key=lambda g: (g.chat_id, g.start))


def acknowledge(db: Path, chat_id: str | None = None) -> dict:
    """The session has looked at the gaps: ack everything seen so far (for chat_id, or every chat)."""
    rows = _rows(db, True)
    ack = _load_ack(db)
    for c in {r[0] for r in rows}:
        if chat_id is None or c == str(chat_id):
            ack[c] = max(m for cc, m, _ in rows if cc == c)
    _save_ack(db, ack)
    return ack


def age_min(gap: Gap, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(gap.next_sent_at.replace("Z", "+00:00"))
        dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        return max(0, int((now - dt).total_seconds() // 60))
    except ValueError:
        return 0


def describe(gap: Gap) -> str:
    return (f"{gap.count} Telegram message id(s) {gap.start}-{gap.end} were never logged: possible owner "
            "message(s) that arrived while no session was handling the channel. Ask the owner or check the "
            "chat, then run `cimcime ack-missed`.")
