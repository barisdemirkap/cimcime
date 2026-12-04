---
status: accepted
---

# A durable work queue and an idle-nudge driver keep the orchestrator working without owner pings

The owner reported (msg 1749) that the orchestrator repeatedly stops after saying "I'll resume at X", or after
deferring for a usage window, and sits idle until pinged. A turn that ends is final: nothing wakes a headless
`claude --channels` session except an inbound message or a restart. Promises in prose cannot survive that.

## Decision

1. **Work queue** (`cimcime queue add|list|next|done|defer|pause|resume`): a JSON file in the state dir
   (`~/.local/state/cimcime/queue.json`, override `CIMCIME_STATE_DIR`), file-locked, atomic writes. Items carry
   priority, `not_before`, project and a free-text note. `next` returns the highest-priority due item and marks it
   `active` with a claim timestamp; an `active` item whose claim is older than 60 minutes is stale and becomes due
   again (the session that held it died). `queue pause` is a global owner switch: the driver does nothing and
   `next` returns nothing.
2. **Driver** (`cimcime continuity`, one pass, every 5 minutes, label `com.cimcime.continuity`): nudges by
   `service.restart()` only when ALL hold: not paused; a due item exists; no unanswered owner Telegram message
   (the watchdog owns that case); the service is running; terminal output and the session transcript are both
   idle for at least 10 minutes (the watchdog's activity detection; any recent activity is busy and is never
   restarted, because background agents must not be killed); usage verdict from `usage_guard` is `normal` or
   `watch` and fresh (`unknown` and `stop_dev` never nudge; `defer` pushes `not_before` of due items to the
   window reset, fallback 30 minutes); at most one nudge per 30 minutes and 8 per 24 hours; and a nudged session
   gets 10 minutes to show activity. Every pass appends one line to `continuity.log`.
3. **Startup protocol** (`.claude/agents/cimcime.md`): after `unanswered-messages`, run `queue next` and execute
   the item without asking; when deferring for any reason, `queue add/defer` with a `not_before` first, then the
   turn may end. Ending a turn on a promise with no queue item is a defect.

## Why restart, not input injection

The session reads stdin from `tail -f /dev/null` through `script`/a pty (see `service.channel_shell_command`).
There is no supported channel to type into a running session, and writing to the pty from outside is fragile and
can corrupt a half-rendered prompt or a permission dialog. A restart reuses the exact path the watchdog already
trusts and gives a clean session that runs the startup protocol.

## Consequences and limits

- A restart discards the live conversation context. Mitigations: the decision log, message log, context memory
  (snapshots and handoff brief at session start), the owner-decision-rules file, and above all the queue item
  `note`, which the orchestrator must keep current for anything long-running.
- The 10-minute idle rule means a session that is mid-wait but quiet may still be restarted; work must therefore be
  restartable and noted, not held only in context.
- The driver cannot wake a session while it is busy; a busy session is trusted to reach its own end of turn, after
  which idleness triggers the next nudge.
- Not installed by tests or by this change; `cimcime service install` installs it and `cimcime doctor` warns when
  due items exist without it.

## Addendum 2026-12-05: a restarted session needs a first prompt

The decision assumed that a restarted session "runs the startup protocol". It does not: a headless session
takes no turn until something prompts it. On 2026-12-04 the driver restarted the session 25 times, no session
started work by itself (every transcript that day begins with an owner message), and the daily cap ran out.
The service now passes an initial prompt (`service.STARTUP_PROMPT`, also in the launchd template) on every
start, so boot, deploy, nudge and watchdog restart all lead into the startup protocol. The deploy workflow
also stopped restarting the session for pushes that change nothing a running session has loaded, and stopped
wiping `logs/` on checkout.
