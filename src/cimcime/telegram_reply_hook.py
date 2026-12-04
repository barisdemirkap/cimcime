#!/usr/bin/env python3
"""Claude Code PostToolUse hook for the Telegram `reply` tool: logs every outbound reply to the
message log automatically, so Cimcime cannot forget to (WP1c).

Contract: the tool call arrives as JSON on stdin. The hook never blocks: it always exits 0, and
any problem is reported on stderr only. Logging is idempotent per (chat_id, outbound, message_id).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

try:
    from cimcime.message_log import Direction, MessageLog, default_path
except ImportError:  # run as a bare script, package not installed
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from cimcime.message_log import Direction, MessageLog, default_path

REPLY_TOOL = "mcp__plugin_telegram_telegram__reply"
_ID = re.compile(r"\(id:\s*(\d+)")


def _flatten(response: object) -> str:
    if isinstance(response, str):
        return response
    if isinstance(response, dict):
        return " ".join(_flatten(v) for v in response.values())
    if isinstance(response, list):
        return " ".join(_flatten(v) for v in response)
    return ""


def message_id_of(response: object) -> str | None:
    """The reply tool answers like 'sent (id: 123)'; None when no id can be found."""
    match = _ID.search(_flatten(response))
    return match.group(1) if match else None


def handle(payload: dict, log: MessageLog) -> bool:
    if payload.get("tool_name") != REPLY_TOOL:
        return False
    tool_input = payload.get("tool_input") or {}
    chat_id, text = tool_input.get("chat_id"), tool_input.get("text")
    if not chat_id or not isinstance(text, str):
        return False
    log.log(str(chat_id), Direction.OUTBOUND, text, message_id=message_id_of(payload.get("tool_response")))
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
