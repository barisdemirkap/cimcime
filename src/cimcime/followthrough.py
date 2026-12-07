"""Decision follow-through (ADR-0019): a decision that requires action is bound to a work-queue item.

`log-decision --action` writes an 'open' decision and a queue item that point at each other, so the
continuity driver (ADR-0018), which wakes the session for due queue items, also covers decisions.
`queue done` on a linked item closes the decision; `decision close|drop` close it another way.
The two stores are separate files with no shared transaction; any half-written state (decision open,
queue item missing or already done) is reported by `open_decisions` as inconsistent, never hidden.
"""
from __future__ import annotations

import time

from cimcime.decision_log import DONE, DROPPED, NOTED, OPEN, Decision, DecisionLog
from cimcime.workqueue import WorkQueue


def decision_dict(d: Decision) -> dict:
    return dict(d.__dict__)


def log_decision(log: DecisionLog, queue: WorkQueue | None, project: str, decision: str, rationale: str = "",
                 decided_at: str | None = None, action: str | None = None, priority: int = 0,
                 not_before: float | None = None, source: str | None = None) -> dict:
    """Without `action`: a 'noted' decision, output exactly as before. With it: an 'open' decision plus
    a queue item for the action, linked both ways, in one call."""
    if action is None:
        log.log(project, decision, rationale, decided_at, status=NOTED)
        return {"logged": True}
    if queue is None:
        raise ValueError("an action needs a work queue")
    decision_id = log.log(project, decision, rationale, decided_at, status=OPEN)
    item = queue.add(action, priority, not_before, project, source=source or f"decision:{decision_id}",
                     decision_id=decision_id)
    log.link(decision_id, item["id"])
    return {"logged": True, "decision_id": decision_id, "queue_id": item["id"], "status": OPEN}


def on_queue_done(log: DecisionLog, item: dict, note: str | None) -> dict | None:
    """After `queue done`: close the linked decision with the note as evidence. Returns the decision
    (as it now stands) or None when the item is not linked. A decision that is no longer open is left
    as it is."""
    decision_id = item.get("decision_id")
    if decision_id is None:
        return None
    try:
        current = log.get(decision_id)
    except KeyError:
        return {"id": decision_id, "status": "missing"}
    if current.status != OPEN:
        return decision_dict(current)
    evidence = note if note else f"queue item {item['id']} done"
    return decision_dict(log.close(decision_id, DONE, evidence))


def _close_queue_item(queue: WorkQueue, decision: Decision, note: str, dropped: bool) -> dict | None:
    if decision.queue_id is None:
        return None
    item = queue.get(decision.queue_id)
    if item is None or item["status"] == "done":
        return item
    return queue.done(decision.queue_id, note=note, dropped=dropped)


def close_decision(log: DecisionLog, queue: WorkQueue, decision_id: int, evidence: str) -> dict:
    """Mark an open decision done by other means. Its queue item, if still pending/active, is closed
    too so the session does not redo the work."""
    d = log.close(decision_id, DONE, evidence)
    item = _close_queue_item(queue, d, f"closed with decision {decision_id}: {evidence}", dropped=False)
    return {"decision": decision_dict(d), "queue_item": item}


def drop_decision(log: DecisionLog, queue: WorkQueue, decision_id: int, reason: str) -> dict:
    """Drop an open decision. Its queue item, if still pending/active, is closed and marked dropped."""
    d = log.close(decision_id, DROPPED, reason)
    item = _close_queue_item(queue, d, f"dropped with decision {decision_id}: {reason}", dropped=True)
    return {"decision": decision_dict(d), "queue_item": item}


def queue_state(item: dict | None, now: float) -> str:
    """pending | active | deferred (pending with a future not_before) | awaiting_owner | done | missing."""
    if item is None:
        return "missing"
    if item["status"] == "pending" and item.get("not_before") is not None and item["not_before"] > now:
        return "deferred"
    return item["status"]


def open_decisions(log: DecisionLog, queue: WorkQueue, project: str | None = None,
                   now: float | None = None) -> list[dict]:
    """Every open decision, oldest first, with its queue item's state. An open decision whose item is
    missing or already done is flagged `inconsistent`: nothing will wake the session for it."""
    now = time.time() if now is None else now
    out = []
    for d in log.open_decisions(project):
        item = queue.get(d.queue_id) if d.queue_id is not None else None
        state = queue_state(item, now)
        row = decision_dict(d)
        row.update(queue_state=state, queue_task=item["task"] if item else None,
                   queue_not_before=item.get("not_before") if item else None,
                   inconsistent=state in ("missing", "done"))
        if state == "missing":
            row["issue"] = "no queue item" if d.queue_id is None else f"queue item {d.queue_id} not found"
        elif state == "done":
            row["issue"] = f"queue item {d.queue_id} is done but the decision is still open"
        else:
            row["issue"] = None
        out.append(row)
    return out


COMPACT_CHARS = 100


def compact_rows(rows: list[dict]) -> list[dict]:
    """`open-decisions --compact`: an inconsistent row stays whole (it needs repair now); every other row
    keeps its id, so `recent-decisions` or the decision log can still fetch it in full."""
    out = []
    for row in rows:
        if row["inconsistent"]:
            out.append(row)
            continue
        text = " ".join(str(row.get("decision") or "").split())
        out.append({"id": row["id"], "project": row.get("project"), "queue_state": row.get("queue_state"),
                    "decision": text if len(text) <= COMPACT_CHARS else text[:COMPACT_CHARS] + "..."})
    return out
