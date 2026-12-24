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

## Addendum 2026-12-05: current driver rules (supersedes the numbers in Decision item 2)

The constants live in `continuity.py`; this is what they say today.

- **Cooldown and cap:** at most one nudge per 20 minutes (`COOLDOWN_S`) and 30 per 24 hours (`DAILY_MAX`;
  8 ran out by 23:30 on 12-03). A nudged session still gets 10 minutes to show activity (`STARTUP_GRACE_S`).
- **`stop_dev`** (fresh weekly reading at or above 98 %): skip, queue untouched, re-evaluated every pass.
- **`defer`** (fresh five-hour reading at or above 98 %): due items get `not_before` = that window's reset.
  A reset that is missing, past, or further ahead than the window's length plus slack (5 h 30 min; 7 days 6 h)
  is ignored and the fallback of 30 minutes is used.
- **`unknown`** (stale reading) no longer blocks: only a running session refreshes usage, so blocking
  deadlocked (12-03 4 h stall). The driver nudges after 30 idle minutes instead of 10
  (`STALE_USAGE_IDLE_MIN`), and the woken session refuses large jobs while usage is unknown.
- **Stale inference** (`infer_stale_verdict`, driver only): when the stale reading is at most 5 hours old and
  every reset time is plausible (finite, positive, within window length plus slack of now):
  - each window last seen at 85 % or more has reset since: treat as `normal` (10 idle minutes);
  - a window last seen at 98 % or more has not reset: skip this pass like `stop_dev`. The queue is never
    written, and the stall alarm treats it like `defer`/`stop_dev`;
  - otherwise (window from 85 % to below 98 % not reset, or anything implausible or too old): the 30-minute rule above.
  A window last seen below 85 % counts as fine even if not reset; the woken session re-checks usage, and
  cooldown, grace and the daily cap still bound wakes. Stale reset times are kept under the internal
  `_resets_at` key, which `cimcime usage-check` strips, so they are never shown or quoted.
  A reset time more than 5 minutes before the reading was taken is impossible and counts as implausible.
  An inferred skip therefore lasts at most 5 hours from the last reading; after that the 30-minute rule
  wakes the session, which re-checks usage.

## Amendment 2026-12-22: usage stop at 98 % (decision 1195)

Owner decision 1195: only the last 2 % of a window is reserved for answering the owner. `usage_guard.DEFER_PCT`
moves from 95 to 98 for both windows (`defer` on five-hour, `stop_dev` on weekly); the numbers in the addendum
above are updated. The 85 % watch threshold and learning ceiling are unchanged.

The stop only refuses new work. Agents already running can use more than the remaining 2 %, so start no large job
from about 95 %. This is a working rule for the session, not enforced by code.

## Addendum 2026-12-22: terminal output alone is busy for 15 minutes only

A tool call that never returns keeps its spinner writing to the terminal, so a hung turn looked busy forever.
Without a transcript write (subagents' transcripts count), terminal output now keeps the session busy for
`TERMINAL_BUSY_MIN` = 15 minutes: one foreground Bash call can be silent for 10, the rest is margin. After that the
driver nudges. Only transcript writes hold back the stall alarm's clock. `CIMCIME_TERMINAL_BUSY_MIN` or
`[continuity] terminal_busy_min` changes the limit; an MCP call or a script that is legitimately silent for longer needs it.

## Addendum 2026-12-22: no nudge through live background work

A nudge restarts claude and kills its background commands and agents; 26 of the 180 nudges since 11-29 did, among
them Medici test gates. The driver now looks for that work first (`background.py`). Most of it was started by
subagents, which the main transcript does not show, so the evidence is the processes under claude, this session's
unfinished subagent transcripts, and progress between two passes (1 s of CPU, or a task output file that grew).

| Evidence | Log reason | Nudge |
|---|---|---|
| progress | `background-working` | 2.5 h after the main session's own last turn |
| command or unfinished agent, no progress | `background-quiet` | 45 min after the last progress |
| the same, 45 min silent, no earlier sample | `background-measuring` | next pass, unless there is progress |
| processes unreadable | `background-unknown` | like `background-quiet` |
| none: finished with an unhandled result, or left over from an earlier session | `due-work` | as before |

- **The 2.5 h clock reads the main session only**: its last `user` or `assistant` record. Subagent writes, and events
  queued in the file of a hung turn, no longer renew the hold. A main session that rightly waits for agents looks the
  same as a hung one; 11-05..12-22 it did so for 88 min at most (112 with a silent command), and the longest completed
  agent run was 135 min. A forgotten server costs the same 2.5 h, because nothing tells it from a long gate.
- **Owner message:** 30 min, when message and main session are both that old. If the session wrote after the message
  came: 45 min after the message, once the session has been silent for 15. The watchdog's restart for an unanswered
  message (15 min) follows the same rule; without background work it is unchanged. The owner is still told at 10 min.
- **A gap in the message ids** is not a waiting message: the watchdog reports it and restarts nothing.
- After a limit the nudge line shows `background=given-up:...` with what was still there.
- 45 minutes: the longest useful wait without visible progress was 39. The gaps of 75-344 minutes were nearly all hung
  `find ~` commands and forgotten wait loops. A planned longer `sleep` or remote wait is still cut off.
- CPU includes children that already finished (macOS), so a gate of many short processes is progress. After a longer
  gap between passes the 1 s grows with the gap.
- The stall alarm's clock starts after 90 silent minutes, so the owner hears at about 2 h that due work waits. It also
  fires when the same item has waited 4 h behind background work while the main session was alive.
- The clocks are wall-clock time, so they also run while the Mac sleeps.
- Rotation only reports while the driver holds for background work.
- On Linux only the transcripts are read, not the processes.
