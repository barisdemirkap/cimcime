"""`cimcime session-start [chat_id] [--full]`: the whole startup protocol in one call (token audit 2026-12-07,
item 6; script audit 2026-12-08, item 6).

Runs, in this order, what a fresh session used to run as four commands:

1. unanswered-messages for the chat (default: the first allowlisted Telegram chat),
2. handoff --latest (the stored brief, ADR-0022),
3. open-decisions --compact (inconsistent rows in full, the rest as id + first 100 chars, ADR-0019),
4. queue next: it CLAIMS the item exactly like `queue next` (marks it active, writes the ledger row).
   The output says so. Section 1 also logs messages that arrived but were never logged (arrivals.py).

`--full` adds the two reads the owner rule requires before answering anything, in compact form:

5. recent-messages (last 30; each text cut at 300 chars, `recent-messages` has the full text),
6. recent-decisions (last 30; id, date, status, project and the first 100 chars).

The last line names the owner's language and time zone (`owner-settings`).

A section that fails prints its error and the others still run; the exit code is then 1.
"""
from __future__ import annotations

import argparse
import json
import sys

FULL_MESSAGES = 30
FULL_DECISIONS = 30
MESSAGE_CHARS = 300
DECISION_CHARS = 100


def _cut(text: str | None, n: int) -> str:
    text = (text or "").replace("\n", " ")
    return text if len(text) <= n else text[:n] + "..."


NO_TELEGRAM = "Telegram is not set up"


def _telegram_set_up() -> bool:
    from cimcime import watchdog

    return watchdog.ACCESS_FILE.exists()


def _unanswered(chat_id: str | None, limit: int) -> dict:
    from cimcime import arrivals
    from cimcime.message_log import MessageLog, default_path

    if not chat_id:
        if not _telegram_set_up():
            return {"chat_id": None, "skipped": NO_TELEGRAM}
        return {"chat_id": None, "error": "no chat id given and no allowlisted Telegram chat found"}
    arrivals.ingest_quietly()  # what reached the previous session but was never logged
    msgs = MessageLog(default_path()).unanswered(chat_id, limit)
    return {"chat_id": chat_id, "messages": [{"message_id": m.message_id, "sent_at": m.sent_at, "text": m.text}
                                             for m in msgs], "missed": _missed(chat_id)}


def _missed(chat_id: str) -> list[dict]:
    from cimcime import missed
    from cimcime.message_log import default_path

    return [{"start": g.start, "end": g.end, "count": g.count, "next_sent_at": g.next_sent_at}
            for g in missed.check(default_path()) if g.chat_id == str(chat_id)]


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


def _recent_messages(chat_id: str | None, limit: int = FULL_MESSAGES) -> dict:
    from cimcime.message_log import MessageLog, default_path

    if not chat_id:
        if not _telegram_set_up():
            return {"skipped": NO_TELEGRAM}
        return {"error": "no chat id given and no allowlisted Telegram chat found"}
    return {"chat_id": chat_id, "messages": [
        {"dir": "in" if m.direction.value == "inbound" else "out", "message_id": m.message_id,
         "sent_at": (m.sent_at or "")[:16], "text": _cut(m.text, MESSAGE_CHARS)}
        for m in MessageLog(default_path()).recent(chat_id, limit)]}


def _recent_decisions(limit: int = FULL_DECISIONS) -> dict:
    from cimcime.decision_log import DecisionLog

    return {"decisions": [{"id": d.id, "date": (d.decided_at or "")[:10], "status": d.status, "project": d.project,
                           "decision": _cut(d.decision, DECISION_CHARS)} for d in DecisionLog().recent(None, limit)]}


def _owner() -> dict:
    from cimcime.config import owner_settings

    return owner_settings()


def gather(chat_id: str | None, limit: int = 50, full: bool = False) -> tuple[dict, bool]:
    """(sections, ok). Each section is its value or {"error": ...}."""
    ok = True
    out: dict = {}
    sections = [("unanswered", lambda: _unanswered(chat_id, limit)), ("handoff", _brief),
                ("open_decisions", _decisions), ("queue_next", _next), ("owner", _owner)]
    if full:
        sections += [("recent_messages", lambda: _recent_messages(chat_id)), ("recent_decisions", _recent_decisions)]
    for name, fn in sections:
        try:
            out[name] = fn()
        except Exception as exc:  # noqa: BLE001 - one broken store must not hide the other sections
            out[name] = {"error": f"{type(exc).__name__}: {exc}"}
            ok = False
    for name in ("unanswered", "recent_messages"):
        if isinstance(out.get(name), dict) and out[name].get("error"):
            ok = False
    return out, ok


def render(out: dict) -> str:
    lines: list[str] = []
    u = out["unanswered"]
    if u.get("skipped"):
        lines.append(f"== unanswered messages: skipped ({u['skipped']})")
    elif u.get("error"):
        lines.append(f"== unanswered messages: unavailable ({u['error']})")
    else:
        lines.append(f"== unanswered messages (chat {u['chat_id']}): {len(u['messages'])}, oldest first")
        lines += [f"m{m['message_id']} [{(m['sent_at'] or '')[:19]}] {m['text']}" for m in u["messages"]]
        for g in u.get("missed", []):
            lines.append(f"!! possible unseen owner message(s): {g['count']} Telegram id(s) {g['start']}-{g['end']} "
                         "were never logged (sent while no session handled the channel). Ask the owner what they "
                         "sent, answer, then run `cimcime ack-missed`.")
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
    if "recent_messages" in out:
        r = out["recent_messages"]
        if r.get("skipped"):
            lines.append(f"== recent messages: skipped ({r['skipped']})")
        elif r.get("error"):
            lines.append(f"== recent messages: unavailable ({r['error']})")
        else:
            lines.append(f"== recent messages: last {len(r['messages'])}, oldest first (cut at {MESSAGE_CHARS} chars)")
            lines += [f"{m['dir']} m{m['message_id']} [{m['sent_at']}] {m['text']}" for m in r["messages"]]
    if "recent_decisions" in out:
        r = out["recent_decisions"]
        if r.get("error"):
            lines.append(f"== recent decisions: unavailable ({r['error']})")
        else:
            lines.append(f"== recent decisions: last {len(r['decisions'])}, oldest first")
            lines += [f"#{x['id']} {x['date']} [{x['project']}] ({x['status']}) {x['decision']}" for x in r["decisions"]]
    o = out.get("owner")
    if o:
        lines.append(f"== owner settings: unavailable ({o['error']})" if o.get("error") else
                     f"== owner settings: language {o['language']}, time zone {o['time_zone']}, now {o['now']}"
                     + "".join(f"\n!! {w}" for w in o["warnings"]))
    return "\n".join(lines)


def run(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="cimcime session-start",
                                description="unanswered messages, handoff brief, open decisions (compact) and "
                                            "queue next (claims the item) in one call")
    p.add_argument("chat_id", nargs="?", default=None, help="Telegram chat (default: the first allowlisted chat)")
    p.add_argument("--limit", type=int, default=50, help="unanswered messages to read")
    p.add_argument("--full", action="store_true",
                   help=f"also recent-messages (last {FULL_MESSAGES}) and recent-decisions (last {FULL_DECISIONS}), compact")
    p.add_argument("--json", action="store_true", dest="as_json")
    a = p.parse_args(argv)
    chat_id = a.chat_id
    if chat_id is None:
        from cimcime import watchdog

        chat_id = watchdog.owner_chat_id()
    out, ok = gather(chat_id, a.limit, full=a.full)
    print(json.dumps(out, ensure_ascii=False) if a.as_json else render(out))
    if not ok:
        print("session-start: a section failed; run that command on its own", file=sys.stderr)
    return 0 if ok else 1
