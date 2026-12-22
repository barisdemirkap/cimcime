"""Log inbound Telegram messages when they arrive, not when the model gets to them.

Claude Code writes every channel event to the session transcript the moment the plugin delivers it, as a
`queue-operation` / `enqueue` record, also while a turn is running. Checked 2026-12-22 against the live log:
every logged inbound message had such a record, and 83 arrived messages had never been logged by the session.
The watchdog (every minute) and `session-start` read the new part of each transcript and log those records.

The session's own `log-message` still runs: it replaces the raw text with the English version in the same
row (MessageLog.log), so there is one row per Telegram message whichever comes first.

Not covered: a message the plugin never received (no session, or Telegram dropped it). Telegram itself keeps
those for a while, and missed.py reports the gap in the message ids.
"""
from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cimcime.message_log import Direction, MessageLog, default_path

STATE_NAME = "arrivals.json"
MAX_AGE = timedelta(days=7)  # a resumed session copies old records into a new file: do not revive those
_TAG = re.compile(r'<channel source="plugin:telegram:telegram"((?: \w+="[^"]*")*)>\n?')
_ATTR = re.compile(r'(\w+)="([^"]*)"')
_MARK = b"plugin:telegram:telegram"


def parse(line: bytes) -> dict | None:
    """{chat_id, message_id, sent_at, at, text} of a Telegram arrival record, else None. Only the tag that
    opens the record counts: message text that quotes a channel tag is just text."""
    if _MARK not in line:
        return None
    try:
        rec = json.loads(line)
    except ValueError:
        return None
    if not isinstance(rec, dict) or rec.get("type") != "queue-operation" or rec.get("operation") != "enqueue":
        return None
    content = rec.get("content")
    tag = _TAG.match(content) if isinstance(content, str) else None
    if not tag:
        return None
    a = {k: html.unescape(v) for k, v in _ATTR.findall(tag[1])}
    if not a.get("chat_id") or not a.get("message_id"):
        return None
    text = content[tag.end():].removesuffix("</channel>").strip()
    if not text:
        text = f"[{a.get('attachment_kind') or ('image' if a.get('image_path') else 'empty message')}]"
    at = str(rec.get("timestamp") or "")
    return {"chat_id": a["chat_id"], "message_id": a["message_id"], "sent_at": a.get("ts") or at, "at": at,
            "text": text}


def _recent(at: str, now: datetime) -> bool:
    try:
        return now - datetime.fromisoformat(at.replace("Z", "+00:00")) <= MAX_AGE
    except (ValueError, TypeError):
        return False


def ingest(root: Path | None = None, db: Path | None = None, now: datetime | None = None) -> int:
    """Log the arrivals written since the last call; returns how many rows were new. The first call only
    notes where each transcript ends, so old history is not logged as new. Raises when the log cannot be
    written, without moving the offsets: the next call tries again."""
    from cimcime.rotation import transcript_root

    root, db, now = root or transcript_root(), db or default_path(), now or datetime.now(timezone.utc)
    state_file = db.parent / STATE_NAME
    try:
        old = json.loads(state_file.read_text(encoding="utf-8"))
        old = old if isinstance(old, dict) else None
    except (OSError, ValueError):
        old = None
    offsets: dict[str, int] = {}
    found: list[dict] = []
    for path in sorted(root.glob("*.jsonl")):
        try:
            size = path.stat().st_size
            start = size if old is None else old.get(str(path), 0)
            if start > size:  # rewritten: read it again, logged messages are ignored
                start = 0
            if size > start:
                with path.open("rb") as fh:
                    fh.seek(start)
                    data = fh.read(size - start)
                end = data.rfind(b"\n") + 1  # a line still being written waits for the next call
                found += [m for m in map(parse, data[:end].splitlines()) if m and _recent(m["at"], now)]
                start += end
            offsets[str(path)] = start
        except OSError:
            if old and str(path) in old:
                offsets[str(path)] = old[str(path)]
    added = 0
    if found:
        log = MessageLog(db)
        try:
            for m in sorted(found, key=lambda m: m["at"]):
                added += log.log(m["chat_id"], Direction.INBOUND, m["text"], m["message_id"], m["sent_at"],
                                 arrival=True) is not None
        finally:
            log.close()
    if offsets != old:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_file.with_name(f"{STATE_NAME}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(offsets), encoding="utf-8")
        tmp.replace(state_file)
    return added


def ingest_quietly() -> str:
    """For the watchdog and session-start, which must go on whatever happens here: '' or a log suffix."""
    try:
        n = ingest()
        return f" arrivals={n}" if n else ""
    except Exception as e:  # noqa: BLE001
        return f" arrivals=error:{type(e).__name__}"
