"""`cimcime session-start [chat_id]`: the whole startup protocol in one call (token audit 2026-12-07, item 6).

Runs, in this order, what a fresh session used to run as four commands:

1. unanswered-messages for the chat (default: the first allowlisted Telegram chat),
2. handoff --latest (the stored brief, ADR-0022),
3. open-decisions --compact (inconsistent rows in full, the rest as id + first 100 chars, ADR-0019),
4. queue next: it CLAIMS the item exactly like `queue next` (marks it active, writes the ledger row).
   The output says so. Nothing else is written.

A section that fails prints its error and the others still run; the exit code is then 1.
"""
from __future__ import annotations

import argparse
import json
import sys


def _unanswered(chat_id: str | None, limit: int) -> dict:
    from cimcime.message_log import MessageLog, default_path

    if not chat_id:
        return {"chat_id": None, "error": "no chat id given and no allowlisted Telegram chat found"}
    msgs = MessageLog(default_path()).unanswered(chat_id, limit)
    return {"chat_id": chat_id, "messages": [{"message_id": m.message_id, "sent_at": m.sent_at, "text": m.text}
                                             for m in msgs]}


def _brief() -> str:
    from cimcime import handoff, memory, rotation
    from cimcime.workqueue import state_dir

    s = rotation.Settings.load()
    return handoff.latest_text(memory.default_path(), stale_after_h=s.stale_brief_h, state_dir=state_dir())


def _decisions() -> dict:
    from cimcime import followthrough
    from cimcime.decision_log import DecisionLog
    from cimcime.workqueue import WorkQueue

    rows = followthrough.open_decisions(DecisionLog(), WorkQueue())
    return {"inconsistent": sum(1 for r in rows if r["inconsistent"]), "decisions": followthrough.compact_rows(rows)}


def _next() -> dict:
    from cimcime.workqueue import WorkQueue

    q = WorkQueue()
    item = q.next()
    return {"claimed": item is not None, "item": item, "paused": q.paused()}


def gather(chat_id: str | None, limit: int = 50) -> tuple[dict, bool]:
    """(sections, ok). Each section is its value or {"error": ...}."""
    ok = True
    out: dict = {}
    for name, fn in (("unanswered", lambda: _unanswered(chat_id, limit)), ("handoff", _brief),
                     ("open_decisions", _decisions), ("queue_next", _next)):
        try:
            out[name] = fn()
        except Exception as exc:  # noqa: BLE001 - one broken store must not hide the other sections
            out[name] = {"error": f"{type(exc).__name__}: {exc}"}
            ok = False
    if isinstance(out["unanswered"], dict) and out["unanswered"].get("error"):
        ok = False
    return out, ok


def render(out: dict) -> str:
    lines: list[str] = []
    u = out["unanswered"]
    if u.get("error"):
        lines.append(f"== unanswered messages: unavailable ({u['error']})")
    else:
        lines.append(f"== unanswered messages (chat {u['chat_id']}): {len(u['messages'])}, oldest first")
        lines += [f"m{m['message_id']} [{(m['sent_at'] or '')[:19]}] {m['text']}" for m in u["messages"]]
    b = out["handoff"]
    lines.append("== handoff brief (handoff --latest)")
    lines.append(b if isinstance(b, str) else f"unavailable ({b['error']})")
    d = out["open_decisions"]
    if d.get("error"):
        lines.append(f"== open decisions: unavailable ({d['error']})")
    else:
        lines.append(f"== open decisions: {len(d['decisions'])} ({d['inconsistent']} inconsistent: repair these)")
        for row in d["decisions"]:
            if row.get("inconsistent"):
                lines.append("INCONSISTENT " + json.dumps(row, ensure_ascii=False))
            else:
                lines.append(f"#{row['id']} [{row['project']}] ({row['queue_state']}) {row['decision']}")
    n = out["queue_next"]
    if n.get("error"):
        lines.append(f"== queue next: unavailable ({n['error']})")
    elif n["claimed"]:
        lines.append("== queue next: CLAIMED (the item is now active, as with `queue next`)")
        lines.append(json.dumps(n["item"], ensure_ascii=False))
    else:
        lines.append("== queue next: nothing claimed (" + ("queue paused" if n["paused"] else "no item due") + ")")
    return "\n".join(lines)


def run(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="cimcime session-start",
                                description="unanswered messages, handoff brief, open decisions (compact) and "
                                            "queue next (claims the item) in one call")
    p.add_argument("chat_id", nargs="?", default=None, help="Telegram chat (default: the first allowlisted chat)")
    p.add_argument("--limit", type=int, default=50, help="unanswered messages to read")
    p.add_argument("--json", action="store_true", dest="as_json")
    a = p.parse_args(argv)
    chat_id = a.chat_id
    if chat_id is None:
        from cimcime import watchdog

        chat_id = watchdog.owner_chat_id()
    out, ok = gather(chat_id, a.limit)
    print(json.dumps(out, ensure_ascii=False) if a.as_json else render(out))
    if not ok:
        print("session-start: a section failed; run that command on its own", file=sys.stderr)
    return 0 if ok else 1
