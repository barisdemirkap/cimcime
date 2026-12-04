---
status: proposed
---

# The main session rotates at about 150k context, at a safe point, starting the next session from a deterministic handoff brief

The main session re-reads its whole context on every model call. Measured from this project's
transcripts, 2026-11-07 to 12-03 (plan section 1, finding A): 5,709 main-session calls re-read about
979M cached tokens, mean about 175k per call, p50 101k, p90 463k, max 951k, and Claude compacted only
once in 27 days. Context size is the largest single lever on usage. The plan's fix A: end the session
at about 150k context and start the next one from a brief (work package 2).

## Decision

1. **Handoff brief** (`cimcime handoff`): built from durable state only, with no model call and no
   network: active and due queue items with their notes, open decisions, unanswered inbound messages,
   the last outbound messages, queue items created in the last 24 h, deferred items, and the
   background work the current session started that has no result yet (read from its transcript).
   Promises are not detected, because that is unreliable on free text; the brief lists the places a
   promise can live and says so. Open pull requests are not fetched. Hard cap 3k tokens (chars/4),
   cut in a fixed priority order, lowest first, and the cut is stated in the brief; active queue items
   are never cut. Stored in `memory.db` as a summary row (`source=cimcime:handoff`), idempotent (the
   same state stores one row), never indexed and never used as the SessionStart "latest handoff".
2. **Startup**: the startup prompt (`service.STARTUP_PROMPT`, also the launchd template) and the
   agent's startup protocol run `cimcime handoff --latest` right after `unanswered-messages`.
   `cimcime doctor` fails when the two disagree.
3. **Decision** (`rotation.decide`, pure): rotate / wait / never with a reason. Never while a
   background agent or background command is running, a tool call is in flight, an owner message is
   unanswered, the owner wrote within 10 minutes, the service is down, the usage verdict is `defer` or
   `stop_dev`, the queue is paused, or this session was already rotated. Rotate only when context
   >= 150k AND the session has been idle for 3 minutes, at most once per 30 minutes. Above 400k,
   `status` shows a warning; the ceiling never forces a rotation through running work.
4. **Action**: on rotate, write the brief, verify it is stored, non-empty and names every active queue
   item, append a line to `rotation.log` (time, session, context tokens, brief id), and only then
   restart through `service.restart`, the path the watchdog and the continuity driver use. Any failure
   before the restart aborts it and is logged. The check runs in every continuity driver pass and its
   verdict is logged in the predicate line (`rotation=... reason=...`). A rotation counts as a nudge
   for the driver's startup grace and cooldown.

Every number is a named setting (`rotation.Settings`): defaults, then `[rotation]` in cimcime.toml,
then `CIMCIME_ROTATION_<FIELD>` env vars.

## Rollout and kill rule

Off by default. `CIMCIME_ROTATION=1` (or `enabled = true` under `[rotation]`) turns it on; until then
the driver only logs `rotation=would-rotate reason=...`, so the owner can read a few days of dry-run
decisions first. The continuity job runs under launchd, so the env var must be in its plist; the toml
switch needs no reinstall.

Acceptance (plan WP2): over 7 days, p50 context under 80k and p90 under 200k; after 5 rotations the
next session names the active item and open decisions with no owner ping. **Kill rule: a rotation
loses a promise once -> rotation off** (flag off; the brief and `handoff --latest` stay).

## Not done, on purpose

- No model-written summary: the brief must be reproducible and cannot invent or drop a commitment.
  The cost is that what lived only in the conversation (an unrecorded intention, a half-made plan)
  is lost; the queue note is still where that belongs (ADR-0018).
- No rotation through running work: a restart kills background agents and commands and the in-flight
  turn. A session that never becomes idle therefore never rotates; the ceiling warning makes that
  visible instead.
- No rotation "after each queue item" (the plan's second trigger) and no brief before a continuity
  nudge or watchdog restart yet; both are follow-ups once the dry-run log looks right.

## Consequences

- A rotated session starts with the system prompt, the brief and whatever the startup protocol reads:
  far less than 150k, at the price of one cold cache write per rotation.
- Context size is the latest main-thread API call's input + cache tokens. It misses the output and
  tool results added after that call (small when the session is idle, which rotation requires) and
  any tokens from a newer session that has not called the model yet.
