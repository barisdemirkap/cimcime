from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

from cimcime.approval_gate import ActionType
from cimcime.config import ConfigError, get_repo
from cimcime.delegation import (
    Backend,
    DelegationLog,
    default_log_path,
    delegate_summarize,
    log_external_delegation,
)
from cimcime.decision_log import DecisionLog
from cimcime.message_log import Direction, MessageLog, default_path
from cimcime.roadmap import DEFAULT_RESEARCH_DOC_PATH, expected_topics, parked_agents, topic_entries, unpark_agents
from cimcime.state_store import (
    GitHubIssuesStore,
    Phase,
    StateStore,
    TopicRecord,
    TopicStatus,
    category_breakdown,
    summarize_category,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cimcime")
    subparsers = parser.add_subparsers(dest="command", required=True)

    get_topic = subparsers.add_parser("get-topic")
    get_topic.add_argument("topic_id")

    update_status = subparsers.add_parser("update-status")
    update_status.add_argument("topic_id")
    update_status.add_argument("status", choices=[status.value for status in TopicStatus])

    add_finding = subparsers.add_parser("add-finding")
    add_finding.add_argument("topic_id")
    add_finding.add_argument("finding")

    flag_needs_better_sources = subparsers.add_parser("flag-needs-better-sources")
    flag_needs_better_sources.add_argument("topic_id")

    category_status = subparsers.add_parser("category-status")
    category_status.add_argument("category")

    category_rollup = subparsers.add_parser("category-rollup")
    category_rollup.add_argument("category")

    subparsers.add_parser("phase-check")

    subparsers.add_parser("get-phase")

    set_phase = subparsers.add_parser("set-phase")
    set_phase.add_argument("phase", choices=[phase.value for phase in Phase])

    seed_parser = subparsers.add_parser("seed")
    seed_parser.add_argument("--doc", default=None, help="research doc to seed from (default: the original roadmap doc)")
    seed_parser.add_argument("--dry-run", action="store_true", help="report what would be created without creating it")

    log_message = subparsers.add_parser("log-message")
    log_message.add_argument("chat_id")
    log_message.add_argument("direction", choices=[d.value for d in Direction])
    log_message.add_argument("text")
    log_message.add_argument("--message-id")
    log_message.add_argument("--sent-at")
    log_message.add_argument("-q", "--quiet", action="store_true", help='print only {"ok":true,"id":N}')

    stage_en = subparsers.add_parser("stage-english", help="English copy of the next Telegram reply, logged by the reply hook instead of the sent text")
    stage_en.add_argument("chat_id")
    stage_en.add_argument("text")
    stage_en.add_argument("-q", "--quiet", action="store_true", help='print only {"ok":true}')

    recent_messages = subparsers.add_parser("recent-messages")
    recent_messages.add_argument("chat_id")
    recent_messages.add_argument("--limit", type=int, default=20)

    log_decision = subparsers.add_parser("log-decision")
    log_decision.add_argument("project")
    log_decision.add_argument("decision")
    log_decision.add_argument("--rationale", default="")
    log_decision.add_argument("--decided-at")
    log_decision.add_argument("--action", help="the work this decision requires: records it 'open' and queues the task")
    log_decision.add_argument("--priority", type=int, default=0, help="queue priority for --action")
    log_decision.add_argument("--not-before", dest="not_before", help="queue not_before for --action (iso|epoch)")
    log_decision.add_argument("--source", help="queue item provenance for --action (default decision:<id>)")

    recent_decisions = subparsers.add_parser("recent-decisions")
    recent_decisions.add_argument("--project")
    recent_decisions.add_argument("--limit", type=int, default=50)

    ack_missed = subparsers.add_parser("ack-missed", help="acknowledge possible unseen messages (id gaps)")
    ack_missed.add_argument("chat_id", nargs="?", default=None)
    unanswered_messages = subparsers.add_parser("unanswered-messages")
    unanswered_messages.add_argument("chat_id")
    unanswered_messages.add_argument("--limit", type=int, default=50)

    delegate_summarize_parser = subparsers.add_parser("delegate-summarize")
    delegate_summarize_parser.add_argument("text", help="the tool output to summarize, or '-' to read it from stdin")
    delegate_summarize_parser.add_argument(
        "--action-type", default=ActionType.ROUTINE_WORK.value, choices=[a.value for a in ActionType]
    )
    delegate_summarize_parser.add_argument("--qwen-url")

    log_delegation_parser = subparsers.add_parser("log-delegation")
    log_delegation_parser.add_argument("backend", choices=[b.value for b in Backend])
    log_delegation_parser.add_argument("--outcome", default="ok")
    log_delegation_parser.add_argument("--detail")

    recent_delegations = subparsers.add_parser("recent-delegations")
    recent_delegations.add_argument("--limit", type=int, default=20)

    return parser


def _handle_get_topic(store: StateStore, args: argparse.Namespace) -> dict:
    return _topic_to_dict(store.get_topic(args.topic_id))


def _handle_update_status(store: StateStore, args: argparse.Namespace) -> dict:
    return _topic_to_dict(store.update_status(args.topic_id, TopicStatus(args.status)))


def _handle_add_finding(store: StateStore, args: argparse.Namespace) -> dict:
    return _topic_to_dict(store.add_finding(args.topic_id, args.finding))


def _handle_flag_needs_better_sources(store: StateStore, args: argparse.Namespace) -> dict:
    return _topic_to_dict(store.flag_needs_better_sources(args.topic_id))


def _handle_category_status(store: StateStore, args: argparse.Namespace) -> dict:
    """Read-only: tallies and returns the summary, posts nothing."""
    return _category_tally(store, args.category)


def _handle_category_rollup(store: StateStore, args: argparse.Namespace) -> dict:
    """Posts the tally as a comment on the category's tracking issue. Not read-only -
    call `category-status` instead if you just want to check without writing anywhere."""
    result = _category_tally(store, args.category)
    store.post_category_rollup(args.category, result["summary"])
    return result


def _category_tally(store: StateStore, category: str) -> dict:
    topics = store.query_by_category(category)
    return {
        "category": category,
        "total": len(topics),
        "researched": sum(1 for t in topics if t.status == TopicStatus.RESEARCHED),
        "summary": summarize_category(topics),
    }


def _handle_phase_check(store: StateStore, args: argparse.Namespace) -> dict:
    """Read-only: checks Learning Phase completion against the real roadmap research doc's
    expected topic roster, by identity not just count (ADR-0007: needs-better-sources counts
    as settled). Builds on the same `category_breakdown` `is_learning_phase_complete` uses, so
    the two can't drift."""
    breakdown = category_breakdown(store, expected_topics(DEFAULT_RESEARCH_DOC_PATH))
    complete = all(not category["unsettled_topic_ids"] for category in breakdown.values())
    result: dict = {"complete": complete, "breakdown": breakdown}
    parked = parked_agents()
    result["parked_agents"] = parked
    if parked:
        result["hint"] = (
            "The Learning-phase category agents are parked (.claude/agents-parked/), so they cannot be "
            "dispatched. Owner-initiated only: `uv run python -m cimcime.cli unpark-agents`, then restart the session."
        )
    return result


def _handle_get_phase(store: StateStore, args: argparse.Namespace) -> dict:
    return {"phase": store.get_phase().value}


def _handle_set_phase(store: StateStore, args: argparse.Namespace) -> dict:
    store.set_phase(Phase(args.phase))
    return {"phase": store.get_phase().value}


def _handle_seed(store: StateStore, args: argparse.Namespace) -> dict:
    """Idempotent: a topic already tracked (by topic_id) is skipped, never duplicated."""
    created = skipped = 0
    would_create: list[str] = []
    doc = Path(args.doc) if args.doc else DEFAULT_RESEARCH_DOC_PATH
    for entry in topic_entries(doc):
        try:
            store.get_topic(entry.topic_id)  # ValueError here means "not tracked yet"
            skipped += 1
        except ValueError:
            if args.dry_run:
                would_create.append(entry.topic_id)
            else:
                store.create_topic(entry.topic_id, entry.category, entry.title, entry.resources)
            created += 1
    result = {"created": created, "skipped": skipped}
    if args.dry_run:
        result = {"dry_run": True, "would_create": would_create, "skipped": skipped}
    return result


def _handle_log_message(store: StateStore, args: argparse.Namespace) -> dict:
    """Appends one Telegram message to the local message log (not the GitHub-backed store).
    --quiet: {"ok": true, "id": <row id, null when the message was already logged>}."""
    row_id = MessageLog(default_path()).log(
        args.chat_id,
        Direction(args.direction),
        args.text,
        message_id=args.message_id,
        sent_at=args.sent_at,
    )
    if getattr(args, "quiet", False):
        return {"ok": True, "id": row_id}
    return {"logged": True}


def _handle_stage_english(store: StateStore, args: argparse.Namespace) -> dict:
    """Stages the English version of the next reply; the PostToolUse reply hook logs it instead."""
    from cimcime.telegram_reply_hook import STAGE_TTL_S, stage_english
    staged = stage_english(args.chat_id, args.text)
    if getattr(args, "quiet", False):
        return {"ok": True}
    return {"staged": str(staged), "ttl_s": STAGE_TTL_S}


def _handle_recent_messages(store: StateStore, args: argparse.Namespace) -> dict:
    """Read-only: the last `limit` messages with this chat, oldest first."""
    messages = MessageLog(default_path()).recent(args.chat_id, args.limit)
    return {
        "messages": [
            {
                "direction": m.direction.value,
                "message_id": m.message_id,
                "sent_at": m.sent_at,
                "text": m.text,
            }
            for m in messages
        ]
    }


def _handle_delegate_summarize(store: StateStore, args: argparse.Namespace) -> dict:
    """Delegates a tool-output summary to the local Qwen backend (ADR-0012 - the
    only task type currently in scope). Reads from stdin when text is '-', since a
    real tool output can be far larger than a shell is comfortable passing as an arg."""
    text = sys.stdin.read() if args.text == "-" else args.text
    log = DelegationLog(default_log_path())
    summary = delegate_summarize(text, log=log, action_type=ActionType(args.action_type), base_url=args.qwen_url)
    return {"summary": summary}


def _handle_log_delegation(store: StateStore, args: argparse.Namespace) -> dict:
    """Records a Haiku/Sonnet delegation that already happened through the existing
    Agent tool (ADR-0012) - no inference call here, this is just the log entry."""
    log_external_delegation(DelegationLog(default_log_path()), Backend(args.backend), args.outcome, args.detail)
    return {"logged": True}


def _handle_recent_delegations(store: StateStore, args: argparse.Namespace) -> dict:
    """Read-only: the last `limit` delegation decisions, newest first."""
    return {"delegations": DelegationLog(default_log_path()).recent(args.limit)}


def _handle_unanswered_messages(store: StateStore, args: argparse.Namespace) -> dict:
    """Read-only: inbound messages since the last reply - usage-limit recovery
    check, see MessageLog.unanswered's docstring for why this exists."""
    messages = MessageLog(default_path()).unanswered(args.chat_id, args.limit)
    from cimcime import missed

    return {
        "messages": [
            {"direction": m.direction.value, "message_id": m.message_id, "sent_at": m.sent_at, "text": m.text}
            for m in messages
        ],
        "missed": [
            {"start": g.start, "end": g.end, "count": g.count, "next_sent_at": g.next_sent_at, "action": missed.describe(g)}
            for g in missed.check(default_path()) if g.chat_id == str(args.chat_id)
        ],
    }


def _handle_ack_missed(store: StateStore, args: argparse.Namespace) -> dict:
    """The session has handled possible unseen messages (see cimcime.missed)."""
    from cimcime import missed

    return {"acknowledged": missed.acknowledge(default_path(), args.chat_id)}


def _handle_log_decision(store: StateStore, args: argparse.Namespace) -> dict:
    """With --action (ADR-0019): an 'open' decision plus a linked queue item, both ids returned."""
    from cimcime import followthrough
    from cimcime.workqueue import WorkQueue, parse_when

    if args.action is None:
        return followthrough.log_decision(DecisionLog(), None, args.project, args.decision, args.rationale,
                                          args.decided_at)
    nb = parse_when(args.not_before) if args.not_before else None  # parse before writing anything
    return followthrough.log_decision(DecisionLog(), WorkQueue(), args.project, args.decision, args.rationale,
                                      args.decided_at, action=args.action, priority=args.priority,
                                      not_before=nb, source=args.source)


def _handle_recent_decisions(store: StateStore, args: argparse.Namespace) -> dict:
    decisions = DecisionLog().recent(args.project, args.limit)
    return {"decisions": [d.__dict__ for d in decisions]}


_HANDLERS = {
    "get-topic": _handle_get_topic,
    "update-status": _handle_update_status,
    "add-finding": _handle_add_finding,
    "flag-needs-better-sources": _handle_flag_needs_better_sources,
    "category-status": _handle_category_status,
    "category-rollup": _handle_category_rollup,
    "phase-check": _handle_phase_check,
    "get-phase": _handle_get_phase,
    "set-phase": _handle_set_phase,
    "seed": _handle_seed,
    "log-message": _handle_log_message,
    "stage-english": _handle_stage_english,
    "recent-messages": _handle_recent_messages,
    "log-decision": _handle_log_decision,
    "recent-decisions": _handle_recent_decisions,
    "unanswered-messages": _handle_unanswered_messages,
    "ack-missed": _handle_ack_missed,
    "delegate-summarize": _handle_delegate_summarize,
    "log-delegation": _handle_log_delegation,
    "recent-delegations": _handle_recent_delegations,
}


# Main-parser commands whose handlers never touch the store: they run with no repo configured (the translator
# stages a reply from whatever folder it is in). A command not named here gets the GitHub store.
_NO_STORE_COMMANDS = {
    "log-message", "stage-english", "recent-messages", "unanswered-messages", "ack-missed",
    "log-decision", "recent-decisions", "delegate-summarize", "log-delegation", "recent-delegations",
}


def run(argv: list[str], store: StateStore | None) -> str:
    args = build_parser().parse_args(argv)
    return json.dumps(_HANDLERS[args.command](store, args))


def _topic_to_dict(record: TopicRecord) -> dict:
    return {
        "topic_id": record.topic_id,
        "category": record.category,
        "title": record.title,
        "status": record.status.value,
        "resources": list(record.resources),
        "findings": list(record.findings),
        "needs_better_sources": record.needs_better_sources,
    }


def _queue_parser() -> argparse.ArgumentParser:
    """Pure parser for `cimcime queue` (also used by validate_args)."""
    p = argparse.ArgumentParser(prog="cimcime queue")
    sub = p.add_subparsers(dest="action", required=True)
    # --quiet on the writes: {"ok": true, "id": N} instead of the whole item (token budget, audit item 2)
    quiet = argparse.ArgumentParser(add_help=False)
    quiet.add_argument("-q", "--quiet", action="store_true", help='print only {"ok":true,"id":N}')
    a = sub.add_parser("add", parents=[quiet])
    a.add_argument("task")
    a.add_argument("--priority", type=int, default=0)
    a.add_argument("--not-before", dest="not_before", help="iso | epoch | +30m / +2h | '21:30 local' (owner's time zone) | '21:30 TR'")
    a.add_argument("--project")
    a.add_argument("--source", help="provenance only, e.g. owner:m2309, cimcime, agent:<name> (default unknown)")
    ls = sub.add_parser("list")
    ls.add_argument("--all", action="store_true")
    sh = sub.add_parser("show", help="one item in full (also a done one)")
    sh.add_argument("id", type=int)
    sub.add_parser("next")

    def note_args(parser: argparse.ArgumentParser, help: str | None = None) -> None:
        g = parser.add_mutually_exclusive_group()
        g.add_argument("--note", help=help or "replaces the item's note")
        g.add_argument("--append-note", dest="append_note", help="added after the existing note (' | ')")

    d = sub.add_parser("done", parents=[quiet])
    d.add_argument("id", type=int)
    note_args(d)
    df = sub.add_parser("defer", parents=[quiet])
    df.add_argument("id", type=int)
    df.add_argument("--until", required=True, help="iso | epoch | +30m / +2h / +1h30m / +1d | '21:30 local' (owner's time zone) | '21:30 TR'")
    note_args(df)
    aw = sub.add_parser("await", parents=[quiet], help="blocked on the owner: never due, never nudged, listed apart (ADR-0023)")
    aw.add_argument("id", type=int)
    note_args(aw, "what the owner has to answer, e.g. the decision or message id")
    rl = sub.add_parser("release", parents=[quiet], help="the owner answered: an awaiting item goes back to pending")
    rl.add_argument("id", type=int)
    note_args(rl)
    sub.add_parser("pause")
    sub.add_parser("resume")
    return p


def _queue_command(argv: list[str]) -> int:
    """queue add|list|show|next|done|defer|await|release|pause|resume. Always prints JSON (ADR-0018, ADR-0023)."""
    import time

    from cimcime.workqueue import AWAITING_OWNER, WorkQueue, awaiting_age, parse_when

    args = _queue_parser().parse_args(argv)
    q = WorkQueue()
    try:
        if args.action == "add":
            nb = parse_when(args.not_before) if args.not_before else None
            out = q.add(args.task, args.priority, nb, args.project, source=args.source)
        elif args.action == "list":
            # Each item appears once: awaiting ones only under `awaiting_owner`, with their age, so a stale
            # ask is visible; `items` holds the rest (it used to repeat the awaiting rows).
            items = q.list(args.all)
            now = time.time()
            out = {"paused": q.paused(), "items": [i for i in items if i["status"] != AWAITING_OWNER],
                   "awaiting_owner": [{**i, "age": awaiting_age(i, now)} for i in items if i["status"] == AWAITING_OWNER]}
        elif args.action == "show":
            out = q.get(args.id)
            if out is None:
                raise KeyError(f"no queue item {args.id}")
            if out["status"] == AWAITING_OWNER:
                out = {**out, "age": awaiting_age(out, time.time())}
        elif args.action == "next":
            out = q.next() or {"item": None, "paused": q.paused()}
        elif args.action == "done":
            note, append = _note_of(args)
            out = q.done(args.id, note, append=append)
            if out.get("decision_id") is not None:  # only a linked item touches the decision log
                out = {**out, "decision": _close_linked_decision(out, note)}
        elif args.action == "defer":
            note, append = _note_of(args)
            out = q.defer(args.id, parse_when(args.until), note, append=append)
        elif args.action == "await":
            note, append = _note_of(args)
            out = q.await_owner(args.id, note, append=append)
        elif args.action == "release":
            note, append = _note_of(args)
            out = q.release(args.id, note, append=append)
        else:
            q.set_paused(args.action == "pause")
            out = {"paused": args.action == "pause"}
    except (KeyError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if getattr(args, "quiet", False):
        out = _quiet_item(out)
    print(json.dumps(out))
    return 0


def _note_of(args: argparse.Namespace) -> tuple[str | None, bool]:
    """(note, append) from --note / --append-note (mutually exclusive)."""
    if getattr(args, "append_note", None) is not None:
        return args.append_note, True
    return args.note, False


def _quiet_item(item: dict) -> dict:
    """The short form of a queue write: id and status, plus the linked decision's id and status."""
    short = {"ok": True, "id": item.get("id"), "status": item.get("status")}
    decision = item.get("decision")
    if isinstance(decision, dict):
        short["decision"] = {k: decision.get(k) for k in ("id", "status", "error") if decision.get(k) is not None}
    return short


def _close_linked_decision(item: dict, note: str | None) -> dict:
    """The queue item is already done; a decision-log failure is reported, not raised, and leaves
    the decision open, which `open-decisions` then flags as inconsistent."""
    from cimcime import followthrough

    try:
        return followthrough.on_queue_done(DecisionLog(), item, note)
    except Exception as exc:  # noqa: BLE001
        return {"id": item["decision_id"], "error": f"{type(exc).__name__}: {exc}"}


def _decision_command(argv: list[str]) -> int:
    """open-decisions [--project p] | decision close <id> --evidence ... | decision drop <id> --reason ...
    (ADR-0019). Needs no GitHub store. Always prints JSON; exit 1 on an unknown or non-open decision."""
    from cimcime import followthrough
    from cimcime.workqueue import WorkQueue

    p = argparse.ArgumentParser(prog="cimcime")
    sub = p.add_subparsers(dest="command", required=True)
    o = sub.add_parser("open-decisions", help="open decisions, oldest first, with their queue item state")
    o.add_argument("--project")
    o.add_argument("--compact", action="store_true",
                   help="inconsistent rows in full, the rest as id, project, queue state and the first 100 chars")
    d = sub.add_parser("decision")
    dsub = d.add_subparsers(dest="action", required=True)
    c = dsub.add_parser("close", help="mark an open decision done by other means")
    c.add_argument("id", type=int)
    c.add_argument("--evidence", required=True)
    dr = dsub.add_parser("drop", help="drop an open decision (closes its queue item)")
    dr.add_argument("id", type=int)
    dr.add_argument("--reason", required=True)
    args = p.parse_args(argv)
    log, q = DecisionLog(), WorkQueue()
    try:
        if args.command == "open-decisions":
            rows = followthrough.open_decisions(log, q, args.project)
            out: dict = {"decisions": followthrough.compact_rows(rows) if args.compact else rows,
                         "inconsistent": sum(1 for r in rows if r["inconsistent"])}
        elif args.action == "close":
            out = followthrough.close_decision(log, q, args.id, args.evidence)
        else:
            out = followthrough.drop_decision(log, q, args.id, args.reason)
    except (KeyError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False))
    return 0


def _continuity_parser() -> argparse.ArgumentParser:
    """Pure parser for `cimcime continuity` (also used by validate_args)."""
    cp = argparse.ArgumentParser(prog="cimcime continuity")
    cp.add_argument("--dry-run", action="store_true", help="decide and log, never restart the session")
    cp.add_argument("--drill", action="store_true",
                    help="dry run of the driver's decision that changes nothing; exit 1 if it cannot decide")
    cp.add_argument("--alarm-on-fail", action="store_true", help="with --drill: tell the owner on Telegram when the drill fails")
    return cp


def _continuity_rule_error(args: argparse.Namespace) -> str | None:
    """Rules argparse cannot express, shared by the command and validate_args."""
    if args.alarm_on_fail and not args.drill:
        return "--alarm-on-fail needs --drill"
    return None


def _local_command(argv: list[str]) -> int | None:
    """Commands that need no GitHub store (and so no configured repo). Only names in _LOCAL_COMMANDS
    are handled here; anything else goes to the main parser."""
    if not argv or argv[0] not in _LOCAL_COMMANDS:
        return None
    if argv[0] in _MEMORY_COMMANDS:
        return _memory_command(argv)
    if argv[0] == "model-hook":  # the PreToolUse hook on Agent, for installs without a checkout or a `python3`
        from cimcime import model_hook

        return model_hook.main()
    if argv and argv[0] == "usage-report":
        from cimcime import usage_report

        return usage_report.run(argv[1:])
    if argv[0] == "unpark-agents":
        try:
            moved = unpark_agents()
        except FileExistsError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}))
            return 1
        print(json.dumps({"ok": True, "unparked": moved, "note": "restart the session to load them"}))
        return 0
    if argv[0] == "jobs":
        from cimcime import job_log

        return job_log.run(argv[1:])
    if argv[0] == "cleanup":  # a report: it deletes nothing
        from cimcime import cleanup

        return cleanup.run(argv[1:])
    if argv[0] == "meter":  # a report: it writes nothing
        from cimcime import meter

        return meter.run(argv[1:])
    if argv[0] == "plan-budget":
        from cimcime import plan_budget

        return plan_budget.run(argv[1:])
    if argv[0] == "worker-meter":
        from cimcime import worker_meter

        return worker_meter.run(argv[1:])
    # Repeated jobs as plain scripts, no model (script audit 2026-12-08): all read-only.
    if argv[0] in ("pr-wait", "deploy-verify"):
        from cimcime import ci_wait

        return (ci_wait.run_pr_wait if argv[0] == "pr-wait" else ci_wait.run_deploy_verify)(argv[1:])
    if argv[0] == "deploy-restart":
        from cimcime import deploy_guard

        return deploy_guard.run(argv[1:])
    if argv[0] == "update-restart":
        from cimcime import deploy_guard

        return deploy_guard.run_update(argv[1:])
    if argv[0] == "verify-work":
        from cimcime import verify_work

        return verify_work.run(argv[1:])
    if argv[0] == "health":
        from cimcime import health

        return health.run(argv[1:])
    if argv[0] == "ci-audit":
        from cimcime import ci_audit

        return ci_audit.run(argv[1:])
    if argv[0] == "council":
        from cimcime import council

        return council.run(argv[1:])
    if argv[0] == "profile":
        from cimcime import profile

        return profile.run(argv[1:])
    if argv[0] == "context-report":
        from cimcime import context_report

        return context_report.run(argv[1:])
    if argv[0] == "usage-calibrate":
        from cimcime import usage_calibrate

        return usage_calibrate.run(argv[1:])
    if argv and argv[0] == "handoff":
        return _handoff_command(argv[1:])
    if argv and argv[0] == "remote":
        from cimcime import remote

        return remote.run(argv[1:])
    if argv and argv[0] == "eval-memory":
        return _eval_memory_command(argv[1:])
    if argv and argv[0] in {"export-data", "delete-data"}:
        return _owner_data_command(argv)
    if argv and argv[0] in {"open-decisions", "decision"}:
        return _decision_command(argv)
    if argv[0] == "owner-settings":
        from cimcime.config import owner_settings

        print(json.dumps(owner_settings()))
        return 0
    if argv[0] == "voice":
        return _voice_command(argv[1:])
    if argv[0] == "learning-lock":
        from cimcime import learning_lock

        return learning_lock.run(argv[1:])
    if argv[0] == "heavy":
        from cimcime import heavy

        return heavy.run(argv[1:])
    if argv[0] == "usage-check":
        from cimcime import usage_guard

        up = argparse.ArgumentParser(prog="cimcime usage-check", allow_abbrev=False)
        up.add_argument("--learner", default=None,
                        help="learner whose ceiling applies (e.g. carmack); without it the normal learning ceiling applies")
        ua, _ = up.parse_known_args(argv[1:])  # other arguments were always ignored here
        # "_"-prefixed keys are driver-only (stale reset times): never print them.
        print(json.dumps({k: v for k, v in usage_guard.check(learner=ua.learner).items() if not k.startswith("_")}))
        return 0
    if argv[0] == "model-select":
        from cimcime.model_selector import COMPLEXITY, RISK, VERDICTS

        mp = argparse.ArgumentParser(prog="cimcime model-select")
        mp.add_argument("kind")
        mp.add_argument("--complexity", choices=COMPLEXITY, default="med")
        mp.add_argument("--risk", choices=RISK, default="low")
        mp.add_argument("--verdict", choices=VERDICTS, default=None, help="default: the live usage-check verdict")
        mp.add_argument("--built-by", default=None, help="model that built the work under review; result differs")
        mp.add_argument("-q", "--quiet", action="store_true",
                        help='print only {"model": ...} when not refused (a refusal still prints everything)')
        mp.add_argument("--written", action="store_true",
                        help="the job's output is a written result (no build, test or render): needed for fable")
        a = mp.parse_args(argv[1:])
        try:
            out, refused = pick_model(a.kind, a.complexity, a.risk, a.verdict, a.built_by, a.quiet, written=a.written)
        except ValueError as e:
            print(json.dumps({"error": str(e), "verdict": e.args[1] if len(e.args) > 1 else None}))
            return 2
        print(json.dumps(out))
        return 1 if refused else 0
    if argv[0] == "continuity":
        from cimcime import continuity

        cp = _continuity_parser()
        cargs = cp.parse_args(argv[1:])
        rule = _continuity_rule_error(cargs)
        if rule:
            cp.error(rule)
        if cargs.drill:
            ok, detail = continuity.drill()
            if ok:
                print(f"drill ok: {detail}")
                return 0
            print(f"drill FAILED: {detail}", file=sys.stderr)
            if cargs.alarm_on_fail:
                try:
                    continuity.send_alarm(f"Cimcime: the daily continuity drill failed, due work may be waiting unseen ({detail})")
                except Exception as exc:  # noqa: BLE001 - the failure exit code still has to come out
                    print(f"drill alarm not sent: {type(exc).__name__}", file=sys.stderr)
            return 1
        print(continuity.run_once(dry_run=cargs.dry_run))
        return 0
    if argv[0] == "queue":
        return _queue_command(argv[1:])
    if argv[0] == "session-start":
        return _session_start_command(argv[1:])
    if argv[0] == "status":
        from cimcime.monitor import snapshot

        print(snapshot())
        return 0
    if argv[0] == "watchdog":
        from cimcime.watchdog import run_once

        print(run_once())
        return 0
    if argv[0] == "service":
        from cimcime import service

        sp = argparse.ArgumentParser(prog="cimcime service")
        sp.add_argument("action", choices=["install", "uninstall", "status", "restart", "drill", "memory-flags", "verify"])
        sp.add_argument("--dir", default=None, help="drill: scratch directory for the non-live drill unit (spike S6)")
        sp.add_argument("--cimcime", default=None,
                        help="memory-flags: absolute cimcime path the compaction hooks call (default: this executable)")
        sp.add_argument("--timeout", type=float, default=None,
                        help="verify: seconds to wait for a live session (macOS; run it in the live checkout)")
        a = sp.parse_args(argv[1:])
        if a.action == "verify":
            from cimcime import startcheck

            why = startcheck.wait_alive(startcheck.ALIVE_TIMEOUT_S if a.timeout is None else a.timeout)
            if why is None:
                print("telegram-channel session is alive")
                return 0
            print(f"telegram-channel is not alive: {why}", file=sys.stderr)
            try:
                blocker = startcheck.start_blocker()
            except OSError:
                blocker = None
            if blocker:
                print(startcheck.advice(blocker), file=sys.stderr)
            return 1
        if a.action == "memory-flags":
            # One line, tab-separated: settings JSON, extra claude arguments ("" in legacy). Read by
            # scripts/install_telegram_launchd.sh; config is looked up from the working directory like the service.
            import shutil
            from pathlib import Path

            cim = a.cimcime or shutil.which("cimcime") or str(Path(sys.argv[0]).resolve())
            try:
                settings, extra = service.channel_memory_flags(cim)
            except service.ServiceError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            print(f"{settings}\t{extra}")
            return 0
        if a.action == "drill":
            from pathlib import Path

            from cimcime import drill

            if not a.dir:
                sp.error("drill needs --dir <scratch directory>")
            try:
                ok, log = drill.rollback_drill(Path(a.dir).resolve(), service.build_spec())
            except service.ServiceError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            print(f"drill {'PASS' if ok else 'FAIL'}: log {log}")
            return 0 if ok else 1
        try:
            if a.action == "install":
                for item in service.install():
                    print(f"installed {item}")
            elif a.action == "uninstall":
                service.uninstall()
                print("uninstalled")
            elif a.action == "restart":
                print("restarted" if service.restart() else "restart failed")
            else:
                print("running" if service.is_running() else "not running")
        except service.ServiceError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0
    if argv[0] == "doctor":
        from cimcime.doctor import all_required_ok, format_report, run_checks

        checks = run_checks()
        print(format_report(checks))
        return 0 if all_required_ok(checks) else 1
    from cimcime.init_cmd import write_config

    p = argparse.ArgumentParser(prog="cimcime init")
    p.add_argument("repo", help="GitHub repo owner/name that tracks Cimcime's issues")
    p.add_argument("--local", action="store_true", help="write ./cimcime.toml instead of the user config dir")
    p.add_argument("--force", action="store_true")
    args = p.parse_args(argv[1:])
    try:
        print(f"Wrote {write_config(args.repo, local=args.local, force=args.force)}")
    except (ValueError, FileExistsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _session_start_command(argv: list[str]) -> int:
    from cimcime import session_start

    return session_start.run(argv)


def _handoff_command(argv: list[str]) -> int:
    """handoff [--latest] [--max-tokens N] [--json] (ADR-0022). Without --latest: build the brief from the
    queue, decision log, message log and current session transcript, store it in memory.db (idempotent)
    and print it. With --latest: print the newest stored brief and its age. No model call, no network."""
    from cimcime import handoff, inflight, memory, rotation
    from cimcime.workqueue import state_dir

    s = rotation.Settings.load()
    p = argparse.ArgumentParser(prog="cimcime handoff")
    p.add_argument("--latest", action="store_true", help="print the newest stored brief instead of writing one")
    p.add_argument("--max-tokens", type=int, default=s.brief_max_tokens, help="hard size cap of the brief")
    p.add_argument("--json", action="store_true", dest="as_json")
    p.add_argument("--hook", action="store_true",
                   help="with --latest: print the brief as SessionStart additionalContext (after a compaction); never fails")
    args = p.parse_args(argv)
    if args.hook:
        if not args.latest:
            p.error("--hook needs --latest")
        try:
            text = handoff.latest_text(memory.default_path(), stale_after_h=s.stale_brief_h, state_dir=state_dir())
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}},
                             ensure_ascii=False))
            memory.log_hook("SessionStart", True, f"brief {memory.estimate_tokens(text)} tokens")
        except Exception as exc:  # noqa: BLE001 - a hook must never take the session down
            print(f"cimcime handoff: {type(exc).__name__}: {exc}", file=sys.stderr)
            memory.log_hook("SessionStart", False, f"{type(exc).__name__}: {exc}")
        return 0
    if args.latest:
        text = handoff.latest_text(memory.default_path(), stale_after_h=s.stale_brief_h, state_dir=state_dir())
        print(json.dumps({"brief": text}, ensure_ascii=False) if args.as_json else text)
        return 0
    path = rotation.main_transcript()
    st = handoff.gather(state_dir(), default_path(), path, session_id=rotation.session_id_of(path) if path else None,
                        context_tokens=rotation.context_tokens(path) if path else None,
                        outbound_count=s.outbound_count, promise_window_h=s.promise_window_h,
                        projects_root=inflight.configured_root())
    out = handoff.write(memory.default_path(), st, args.max_tokens)
    print(json.dumps(out, ensure_ascii=False) if args.as_json else out["brief"])
    return 0


def _owner_data_command(argv: list[str]) -> int:
    from pathlib import Path

    from cimcime import owner_data

    p = argparse.ArgumentParser(prog="cimcime")
    sub = p.add_subparsers(dest="command", required=True)
    e = sub.add_parser("export-data", help="write messages and decisions to a 0600 JSON file")
    e.add_argument("out")
    d = sub.add_parser("delete-data", help="delete one chat's messages (and optionally all decisions)")
    d.add_argument("--chat-id")
    d.add_argument("--decisions", action="store_true")
    d.add_argument("--yes", action="store_true")
    args = p.parse_args(argv)
    if args.command == "export-data":
        result = owner_data.export_data(Path(args.out))
    else:
        result = owner_data.delete_data(args.chat_id, args.decisions, args.yes)
    print(json.dumps(result))
    return 0


DEFAULT_EVAL_CONFIG = Path(__file__).resolve().parents[2] / "docs" / "memory-eval" / "thresholds.toml"


def _eval_memory_command(argv: list[str]) -> int:
    """Deterministic retrieval-first memory eval (ADR-0017, docs/memory-eval.md). Exit 0 when every
    pre-registered gate passes or is skipped, 1 when one fails, 2 on a bad or tampered fixture."""
    from cimcime import memory_eval

    p = argparse.ArgumentParser(prog="cimcime eval-memory")
    p.add_argument("--fixture", required=True, help="frozen fixture JSON (SHA-256 pinned in the config)")
    p.add_argument("--config", default=str(DEFAULT_EVAL_CONFIG), help="thresholds TOML")
    p.add_argument("--embedder", choices=["none", "hash", "ollama", "unavailable"], default="none",
                   help="none: keyword variants only; hash: stdlib stand-in (plumbing, not quality);"
                        " ollama: local nomic-embed-text; unavailable: simulate an outage")
    p.add_argument("--json", action="store_true", help="print the full JSON report instead of Markdown")
    p.add_argument("--out-dir", default=None, help="also write report.json and report.md here (outside the repo)")
    args = p.parse_args(argv)
    try:
        report = memory_eval.evaluate(Path(args.fixture), Path(args.config), args.embedder)
    except (memory_eval.FixtureError, memory_eval.ManifestError) as exc:
        print(f"cimcime eval-memory: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    text = memory_eval.render_markdown(report)
    if args.out_dir:
        out = Path(args.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        (out / "report.md").write_text(text, encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False) if args.json else text)
    return 0 if report["ok"] else 1


_MEMORY_COMMANDS = {"memory-index", "memory-search", "memory-snapshot", "memory-brief", "memory-embed", "memory-checkpoint", "memory-compact"}
# Every command _local_command handles. A new local command must be added here or it is never dispatched.
_LOCAL_COMMANDS = _MEMORY_COMMANDS | {
    "usage-report", "remote", "eval-memory", "export-data", "delete-data", "open-decisions", "decision",
    "doctor", "init", "service", "watchdog", "status", "voice", "usage-check", "continuity", "queue", "model-select",
    "handoff", "worker-meter", "jobs", "usage-calibrate", "council", "context-report", "session-start",
    "pr-wait", "deploy-verify", "deploy-restart", "update-restart", "verify-work", "health", "ci-audit", "profile",
    "unpark-agents", "learning-lock", "model-hook", "owner-settings", "plan-budget",
    "cleanup", "heavy", "meter",
}

# Claude Code hook event (slice 0 payloads, docs/memory.md) -> snapshot trigger.
_HOOK_TRIGGER = {"Stop": "stop", "PreCompact": "precompact"}


def _memory_command(argv: list[str]) -> int:
    """Context memory (ADR-E, docs/memory.md). Needs no GitHub store. Prints JSON, except in
    --hook mode, where output follows the Claude Code hook contract and errors never fail the
    session (they go to stderr, exit 0)."""
    from cimcime import memory

    p = argparse.ArgumentParser(prog="cimcime")
    sub = p.add_subparsers(dest="command", required=True)
    index = sub.add_parser("memory-index", help="ingest Telegram messages and decisions")
    index.add_argument("--source", default=None, help="message log db (default: the message log path)")
    sub.add_parser("memory-embed", help="embed chunks that have no vector yet (needs local Ollama; optional)")
    search = sub.add_parser("memory-search", help="hybrid (FTS5 + vector) search; keyword-only without embeddings")
    search.add_argument("--no-embed", action="store_true", help="skip the vector side")
    search.add_argument("query")
    search.add_argument("--scope", action="append", help="repeatable; sensitive scopes only when named")
    search.add_argument("--limit", type=int, default=10)
    snap = sub.add_parser("memory-snapshot", help="archive the transcript and store a handoff summary")
    snap.add_argument("--hook", action="store_true", help="read a Stop/PreCompact hook payload from stdin")
    snap.add_argument("--session-id")
    snap.add_argument("--transcript")
    snap.add_argument("--trigger", choices=["manual", "stop", "precompact"], default="manual")
    snap.add_argument("--if-due", action="store_true", help="only when the snapshot interval is reached")
    snap.add_argument("--interval", type=int, default=memory.SNAPSHOT_INTERVAL_TOKENS)
    snap.add_argument("--scope", default=memory.DEFAULT_SCOPE)
    snap.add_argument("--max-age-minutes", type=float, default=None, help="also snapshot when this old (with --if-due)")
    comp = sub.add_parser("memory-compact", help="store the PostCompact compact_summary as a summary entry")
    comp.add_argument("--hook", action="store_true", help="read a PostCompact payload from stdin")
    comp.add_argument("--scope", default=memory.DEFAULT_SCOPE)
    cp = sub.add_parser("memory-checkpoint", help="checkpoint-and-rotate: archive, embed, print the handoff brief")
    cp.add_argument("--session-id", required=True)
    cp.add_argument("--transcript", required=True)
    cp.add_argument("--if-due", action="store_true", help="only past the token interval or --max-age-minutes")
    cp.add_argument("--interval", type=int, default=memory.SNAPSHOT_INTERVAL_TOKENS)
    cp.add_argument("--max-age-minutes", type=float, default=None)
    cp.add_argument("--scope", default=memory.DEFAULT_SCOPE)
    cp.add_argument("--max-tokens", type=int, default=memory.BRIEF_MAX_TOKENS)
    brief = sub.add_parser("memory-brief", help="the handoff brief a new session starts from")
    brief.add_argument("--hook", action="store_true", help="emit SessionStart additionalContext JSON")
    brief.add_argument("--scope", default=memory.DEFAULT_SCOPE)
    brief.add_argument("--max-tokens", type=int, default=memory.BRIEF_MAX_TOKENS)
    args = p.parse_args(argv)

    def _age(a):
        m = getattr(a, "max_age_minutes", None)
        return timedelta(minutes=m) if m is not None else None

    hook_event = None  # hook runs are logged for `doctor` (board 20261207-134425-e965, gate a)
    try:
        embedder = None if getattr(args, "no_embed", False) else memory.OllamaEmbedder(timeout=10)
        mem = memory.Memory(memory.default_path(), embedder=embedder)
        if args.command == "memory-index":
            result: dict = mem.index(Path(args.source) if args.source else default_path())
            result["embedding"] = mem.embed_pending()
        elif args.command == "memory-embed":
            result = mem.embed_pending()
        elif args.command == "memory-checkpoint":
            age = timedelta(minutes=args.max_age_minutes) if args.max_age_minutes is not None else None
            result = mem.checkpoint(args.session_id, Path(args.transcript), scope=args.scope,
                                    if_due=args.if_due, interval=args.interval, max_age=age,
                                    max_tokens=args.max_tokens)
        elif args.command == "memory-search":
            found = mem.search(args.query, args.scope, args.limit)
            result = {"mode": found.mode, "note": found.note, "hits": [h.__dict__ for h in found.hits]}
        elif args.command == "memory-compact":
            # [U] payload shape: slice 0 captured compact_summary on PostCompact; a missing field is a no-op.
            payload = json.loads(sys.stdin.read() or "{}")
            payload = payload if isinstance(payload, dict) else {}
            hook_event = payload.get("hook_event_name") or "PostCompact"
            result = mem.store_compact_summary(payload.get("session_id"), payload.get("compact_summary"),
                                               scope=args.scope, cwd=payload.get("cwd"),
                                               trigger=payload.get("trigger"))
            if args.hook:
                memory.log_hook(hook_event, True, json.dumps(result, ensure_ascii=False)[:200])
                return 0
        elif args.command == "memory-snapshot":
            if args.hook:
                payload = json.loads(sys.stdin.read() or "{}")
                hook_event = payload.get("hook_event_name") or "memory-snapshot"
                trigger = _HOOK_TRIGGER.get(payload.get("hook_event_name"), "manual")
                out = mem.snapshot(payload["session_id"], Path(payload["transcript_path"]), trigger,
                                   scope=args.scope, if_due=trigger == "stop", interval=args.interval, max_age=_age(args))
                memory.log_hook(hook_event, True, json.dumps(out, ensure_ascii=False, default=str)[:200])
                return 0
            if not (args.session_id and args.transcript):
                p.error("memory-snapshot needs --session-id and --transcript (or --hook)")
            result = mem.snapshot(args.session_id, Path(args.transcript), args.trigger, scope=args.scope,
                                  if_due=args.if_due, interval=args.interval, max_age=_age(args))
        else:
            text = mem.brief(args.scope, args.max_tokens)
            if args.hook:
                if text:
                    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                             "additionalContext": text}}))
                memory.log_hook("SessionStart", True, f"brief {memory.estimate_tokens(text)} tokens")
                return 0
            result = {"brief": text, "tokens": memory.estimate_tokens(text)}
    except Exception as exc:  # noqa: BLE001 - a hook must never take the session down
        print(f"cimcime memory: {type(exc).__name__}: {exc}", file=sys.stderr)
        if getattr(args, "hook", False):
            memory.log_hook(hook_event or args.command, False, f"{type(exc).__name__}: {exc}")
            return 0
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


def _voice_command(argv: list[str]) -> int:
    """voice transcribe <file> | voice speak <chat_id> <text> | voice doctor. Always prints JSON;
    exit code 1 with {"ok": false, "error": ...} so the caller can answer in text instead."""
    from pathlib import Path

    from cimcime import voice

    p = argparse.ArgumentParser(prog="cimcime voice")
    sub = p.add_subparsers(dest="action", required=True)
    t = sub.add_parser("transcribe")
    t.add_argument("file")
    t.add_argument("--language", default=None, help="default: the owner's language (`cimcime owner-settings`)")
    s = sub.add_parser("speak")
    s.add_argument("chat_id")
    s.add_argument("text")
    s.add_argument("--caption", default=None)
    sub.add_parser("doctor")
    args = p.parse_args(argv)
    try:
        if args.action == "doctor":
            checks = voice.doctor()
            print(json.dumps({"ok": all(ok for _, ok, _ in checks), "checks": [
                {"name": n, "ok": ok, "detail": d} for n, ok, d in checks]}))
            return 0 if all(ok for _, ok, _ in checks) else 1
        if args.action == "transcribe":
            print(json.dumps({"ok": True, "transcript": voice.transcribe(Path(args.file), args.language)},
                             ensure_ascii=False))
            return 0
        result = voice.speak(args.chat_id, args.text, caption=args.caption)
        MessageLog(default_path()).log(
            args.chat_id, Direction.OUTBOUND, f"[voice] {args.text}", message_id=result["message_id"]
        )
        print(json.dumps({"ok": True, **result}))
        return 0
    except voice.VoiceError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1


# validate_args: local commands with an extracted pure parser (and their post-parse rules). Every other
# local command is "not validated": some act before parsing, and none may run inside `cimcime doctor`.
_ARG_PARSERS = {"continuity": _continuity_parser, "queue": _queue_parser}
_ARG_RULES = {"continuity": _continuity_rule_error}
NOT_VALIDATED_COMMANDS = _LOCAL_COMMANDS - set(_ARG_PARSERS)


def _main_commands() -> set[str]:
    """Subcommand names of the main (GitHub store) parser."""
    parser = build_parser()
    return {name for a in parser._actions if isinstance(a, argparse._SubParsersAction) for name in a.choices}


def _quiet(parser: argparse.ArgumentParser, errors: list[str]) -> argparse.ArgumentParser:
    """Make this parser and its subparsers record errors and print nothing (instance attributes only,
    so nothing global changes); argparse still raises SystemExit, which validate_args catches."""
    def error(message):
        errors.append(message)
        raise SystemExit(2)

    parser.error = error  # type: ignore[method-assign]
    parser._print_message = lambda message, file=None: None  # type: ignore[method-assign]
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for sub in action.choices.values():
                _quiet(sub, errors)
    return parser


def validate_args(argv: list[str]) -> tuple[str, str]:
    """Would the CLI accept `argv`? Returns ("accepted", ""), ("rejected", reason) or
    ("not validated", reason). Only builds parsers and parses: never dispatches or runs a command."""
    if not argv:
        return "rejected", "no command"
    cmd = argv[0]
    if cmd in _ARG_PARSERS:
        build, args = _ARG_PARSERS[cmd], argv[1:]
    elif cmd in _LOCAL_COMMANDS:
        return "not validated", "no extracted parser for this command"
    else:
        build, args = build_parser, argv
    errors: list[str] = []
    try:
        ns = _quiet(build(), errors).parse_args(args)
    except SystemExit as exc:
        if exc.code in (0, None):  # --help
            return "accepted", ""
        return "rejected", errors[-1] if errors else "rejected"
    rule = _ARG_RULES.get(cmd)
    problem = rule(ns) if rule else None
    return ("rejected", problem) if problem else ("accepted", "")


def pick_model(kind: str, complexity: str = "med", risk: str = "low", verdict: str | None = None,
               built_by: str | None = None, quiet: bool = False, agent: str | None = None,
               written: bool = False) -> tuple[dict, bool]:
    """The model-select logic (also used by model_hook): returns (output dict, refused). Logs the pick.
    The active profile (config.active_profile) shapes the pick; agent is the dispatched agent's name (pins).
    Raises ValueError(message, verdict) for an unknown kind or bad argument."""
    from cimcime.model_selector import VERDICTS, select_model

    if verdict is None:
        from cimcime import usage_guard

        verdict = usage_guard.check().get("verdict", "unknown")
        if verdict not in VERDICTS:
            verdict = "unknown"
    from cimcime import worker_meter

    try:
        cap = worker_meter.cap_status()  # None when the cap is off (default): no behaviour change
    except Exception as exc:  # noqa: BLE001 - belt and braces: cap_status never raises by contract
        cap = {"cap": None, "used": None, "reached": None,
               "error": f"worker meter failed ({type(exc).__name__}): cap unknown, nothing refused"}
    for line in worker_meter.cap_warnings(cap):
        print(line, file=sys.stderr)
    from cimcime.config import active_profile, fable_setting

    fable_on, fable_warning = fable_setting()
    if fable_warning:
        print(f"warning: {fable_warning}", file=sys.stderr)
    profile, _, profile_warning = active_profile()
    if profile_warning:
        print(f"warning: {profile_warning}", file=sys.stderr)
    try:
        r = select_model(kind, complexity, risk, verdict, built_by=built_by,
                         worker_cap_reached=bool(cap and cap.get("reached")), fable_enabled=fable_on,
                         profile=profile, agent=agent, written=written)
    except ValueError as e:
        raise ValueError(str(e), verdict) from e
    worker_meter.log_pick(kind, complexity, risk, verdict, r.model, r.refused, built_by=built_by)
    from cimcime.delegation import log_model_pick

    log_model_pick(kind, r.model, r.refused, complexity, risk, verdict)
    out = {"model": r.model, "reason": r.reason, "refused": r.refused, "verdict": verdict, "fable": fable_on,
           "profile": profile}
    if cap is not None:
        out["worker_cap"] = cap
    if r.refused and r.reason.startswith(worker_meter.CAP_REASON) and cap:
        # queue the job with --not-before <resets_at>: nothing is due again before the cap resets
        out["resets_at"], out["resets_at_epoch"] = cap["resets_at"], cap["resets_at_epoch"]
    if quiet and not r.refused:
        out = {"model": r.model}
    return out, r.refused


def _store_failure(exc: Exception) -> str | None:
    """What to tell the user when the GitHub store cannot be used; None when `exc` is something else."""
    if isinstance(exc, ConfigError):
        return f"cimcime: {exc} `cimcime init owner/name` writes that file."
    if isinstance(exc, FileNotFoundError):
        if exc.filename != "gh":
            return None
        return "cimcime: the GitHub CLI (gh) is not installed. Install it from https://cli.github.com, then run `gh auth login`."
    if not exc.cmd or exc.cmd[0] != "gh":
        return None
    said = (exc.stderr or "").strip()
    if exc.returncode == 4 or "gh auth login" in said or "HTTP 401" in said:  # 4: gh's own code for "log in first"
        return "cimcime: GitHub is not logged in on this computer. Run `gh auth login`, then try again."
    return (f"cimcime: GitHub refused the request: {said or f'gh exit code {exc.returncode}'}\n"
            "Check the repository name (`repo` in cimcime.toml or $CIMCIME_REPO), your access to it, and `gh auth status`.")


def main() -> None:
    code = _local_command(sys.argv[1:])
    if code is not None:
        sys.exit(code)
    try:
        no_store = sys.argv[1:2] and sys.argv[1] in _NO_STORE_COMMANDS
        store = None if no_store else GitHubIssuesStore(repo=get_repo())
        print(run(sys.argv[1:], store))
    except (ConfigError, subprocess.CalledProcessError, FileNotFoundError) as exc:
        message = _store_failure(exc)
        if message is None:
            raise
        print(message, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
