---
status: accepted
---

# Decisions that require action are bound to queue items, and stores migrate additively

An audit on 2026-12-03 found owner decisions that were written to the decision log, approved, and never
carried out. The decision log is a record with no consumer: a row has no status and no link to work.
ADR-0018 closed the same gap for promises ("a promise without a queue item is a bug") but left decisions
outside that rule.

## Decision

1. **Status and link on decisions.** The `decisions` table gains `status` (`noted` | `open` | `done` |
   `dropped`), `queue_id`, `evidence` and `closed_at`. Existing rows read as `noted`.
2. **One call for decision plus work.** `log-decision <project> "<decision>" --action "<task>"
   [--priority N] [--not-before t] [--source s]` writes an `open` decision and a queue item for the task.
   The item carries `decision_id`, the decision carries `queue_id`, and the JSON output returns both ids.
   Without `--action` the command behaves exactly as before (`noted`, output `{"logged": true}`).
3. **Closing.** `queue done <id> --note ...` on a linked item marks the decision `done` with the note as
   evidence. `decision close <id> --evidence ...` and `decision drop <id> --reason ...` close a decision
   another way and also close its still-pending queue item (a dropped one is marked `dropped`). Deferring
   the item leaves the decision `open`. Only an `open` decision can be closed; anything else exits 1.
4. **Seeing what is owed.** `open-decisions [--project p]` lists open decisions oldest first with the
   queue item state (`pending`, `active`, `deferred`, `done`, `missing`). An open decision whose item is
   `missing` or `done` is flagged `inconsistent`: nothing will wake the session for it. The orchestrator
   runs it at session start after `unanswered-messages`.
5. **Provenance on queue items.** `queue add --source <text>` (for example `owner:m2309`, `cimcime`,
   `agent:<name>`) is stored on the item and shown by `queue list` and `queue next`. Default `unknown`.
   It is a label, not enforcement; the approval hook (ADR-0016) remains the control.

The continuity driver is unchanged: an open decision is covered because its queue item is due work.

## Additive migration rule

Schema changes to the live stores (`messages.db`, `queue.json`) are applied lazily by the code on open,
are idempotent, and only add: `ALTER TABLE ... ADD COLUMN` guarded by a column check (a concurrent
"duplicate column" is tolerated), and JSON keys filled with defaults on read. Nothing is renamed or
dropped, so code from before the change still reads and writes a migrated store, and rolling back is
reverting the code. Tests build an old-shape store in a temp path and open it twice.

## Consequences and limits

- The decision log and the queue are separate files with no shared transaction. A crash between the two
  writes leaves an open decision without a live item; `open-decisions` reports that as inconsistent
  rather than hiding it.
- Classifying a decision as needing action is still the orchestrator's judgement; a decision logged
  without `--action` stays `noted` and is not followed up.
- Old code that writes the queue drops nothing but also sets no `source`; such items read as `unknown`.
