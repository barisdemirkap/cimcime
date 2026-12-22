#!/usr/bin/env python3
"""Claude Code PostToolUse hook for the Telegram `reply` tool: logs every outbound reply to the
message log automatically, so Cimcime cannot forget to (WP1c).

Contract: the tool call arrives as JSON on stdin. The hook never blocks: it always exits 0, and
any problem is reported on stderr only. Logging is idempotent per (chat_id, outbound, message_id).

English copy: the log keeps the language Cimcime reasons in, but the reply that goes out is often
Turkish. Run `cimcime stage-english <chat_id> "<english>"` before sending; the hook then logs that
staged text instead of the sent text, once, if it is younger than STAGE_TTL_S. Without a fresh stage
it logs what was sent.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

try:
    from cimcime.message_log import Direction, MessageLog, default_path
except ImportError:  # run as a bare script, package not installed
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from cimcime.message_log import Direction, MessageLog, default_path

REPLY_TOOL = "mcp__plugin_telegram_telegram__reply"
_ID = re.compile(r"\(ids?:\s*(\d+)")
STAGE_TTL_S = 600


def stage_dir() -> Path:
    return default_path().parent / "reply-english"


def _stage_file(chat_id: str) -> Path:
    return stage_dir() / f"{re.sub(r'[^0-9A-Za-z_-]', '_', str(chat_id))}.json"


def stage_english(chat_id: str, text: str, now: float | None = None) -> Path:
    """Records the English version of the next reply to chat_id, for the hook to log instead."""
    path = _stage_file(chat_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"text": text, "staged_at": time.time() if now is None else now}))
    path.chmod(0o600)
    return path


def take_staged_english(chat_id: str, now: float | None = None) -> str | None:
    """Consumes the staged English text for chat_id; None when absent or older than STAGE_TTL_S."""
    path = _stage_file(chat_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    finally:
        path.unlink(missing_ok=True)
    now = time.time() if now is None else now
    text = data.get("text")
    if not isinstance(text, str) or now - float(data.get("staged_at", 0)) > STAGE_TTL_S:
        return None
    return text


def _flatten(response: object) -> str:
    if isinstance(response, str):
        return response
    if isinstance(response, dict):
        return " ".join(_flatten(v) for v in response.values())
    if isinstance(response, list):
        return " ".join(_flatten(v) for v in response)
    return ""


def message_ids_of(response: object) -> list[str]:
    """Every id in 'sent 2 parts (ids: 123, 124)'; [] when none."""
    m = re.search(r"\(ids?:\s*([\d,\s]+)", _flatten(response))
    return re.findall(r"\d+", m.group(1)) if m else []


def message_id_of(response: object) -> str | None:
    """The reply tool answers like 'sent (id: 123)', or 'sent 2 parts (ids: 123, 124)' for a long
    text; the first part's id is returned. None when no id can be found."""
    match = _ID.search(_flatten(response))
    return match.group(1) if match else None


def handle(payload: dict, log: MessageLog) -> bool:
    if payload.get("tool_name") != REPLY_TOOL:
        return False
    tool_input = payload.get("tool_input") or {}
    chat_id, text = tool_input.get("chat_id"), tool_input.get("text")
    if not chat_id or not isinstance(text, str):
        return False
    text = take_staged_english(str(chat_id)) or text
    log.log(str(chat_id), Direction.OUTBOUND, text, message_id=message_id_of(payload.get("tool_response")))
    log.mark_seen(str(chat_id), message_ids_of(payload.get("tool_response")))
    return True


def main(stdin=None) -> int:
    try:
        payload = json.load(stdin or sys.stdin)
        if payload.get("tool_name") == REPLY_TOOL:
            handle(payload, MessageLog(default_path()))
    except Exception as exc:  # a logging hook must never break a reply
        print(f"telegram_reply_hook: not logged ({exc})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
