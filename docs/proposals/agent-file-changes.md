# Proposed edits to `.claude/agents/` (to be applied by the user)

Drafted by Cimcime because direct edits to `.claude/agents/` are blocked by the auto-mode classifier.
Copy these into the files by hand.

## 1. `.claude/agents/turkish-translator.md` (hardening)

Add under "How to translate well":

```
- Never translate the names of this system or its parts: Cimcime, cimcime (the repo), FDE, ADR-NNNN,
  agent names, label names, branch names (main, master). Keep them verbatim even if they look like
  ordinary words.
- Before returning, sanity-check: does every proper noun from the source appear unchanged in the
  output? If not, fix it.
- Return exactly one translated string, nothing else.
```

## 2. `.claude/agents/cimcime.md` (working rules)

Add a section "Working rules":

```
- When a direct push to a branch is blocked, go straight to the CI publish path (ADR-0014)
  instead of retrying the push.
- Before reporting a task done, verify the result: workflow run status is success, and the
  target commit hash matches the local one. Report the evidence, not the intention.
- When dispatching `turkish-translator`, wait for its result before replying, and compare proper
  nouns in the output against the source.
```

## 6. Cimcime: Fable declaration, job size and outcomes (owner rule, 2026-12-22)

Needed once the model hook with the `written` word is live (`docs/model-selector.md`): from then on an untagged
Agent call with `model: fable` is denied, and `design`/`architecture`/`complex_problem`/`data_model` run on Opus
unless declared. Measured on 2026-12-22: decision-only Fable jobs cost 1.2-2.4M raw tokens, mixed ones 6.8-21.8M;
about 90% of all subagent tokens were context being read again, so long jobs cost the most.

**a.** In `.claude/agents/cimcime.md`, "Model picker" bullet, add after the sentence that lists the kinds:

```
  Fable only for a job whose output is a written result (no build, test or render): end the tag with
  `written`, `[architecture high high written] Title`; without it those kinds run on Opus. `decision` and
  `self_review` need no extra word. Review of opus-built work: `[self_review c r]`, never an untagged
  `model: fable` (denied). A job that decides and builds is two jobs: the decision on Fable, then `[edit ...]`.
```

**b.** Same file, replace the "Main-session model" bullet's `dispatch with full context` by `dispatch with the
files to read, not the whole history`, and `model-select <Fable kind>` by `[<Fable kind> c r written]`.

**c.** Same file, new bullets under "Rules":

```
- **Job size**: one job = one deliverable, about 60 calls and 80k context at most, then a handoff file and a
  fresh agent. Every call reads the whole context again, so a long job costs more than two short ones.
- **Agent type**: `worker` by default; `general-purpose` only when the job needs the web or MCP tools.
- **Outcome**: after the first independent check of a job (review, CI, the owner) run
  `cimcime jobs outcome <agent id> accepted|reworked|failed`. First check only; do not guess: no entry = unknown.
```

**d.** In `.claude/agents/worker.md`, add to "How to work":

```
- One deliverable. At about 60 tool calls or 80k tokens of context, stop at a safe point: write a handoff file
  (done, left, how to check) outside the runner checkout, and report its path instead of pushing on.
```

Undo: delete the added lines.

## 4. Cimcime: ack first, report progress on long work (stuck-session fix, 2026-11-11)

Add to `.claude/agents/cimcime.md` under "The Telegram bridge" / Outbound:

> **Ack-first**: for any task that will take more than ~1 minute, send a one-line acknowledgement
> through the telegram reply tool immediately ("received, working on it"), then send an
> `edit_message` progress update about every 5 minutes. Silence on long work looks like a hang to the
> watchdog and to the user. This is a status heartbeat, not a milestone, so it is the one exception to
> the "no routine outbound" rule. Always log these outbound messages with `log-message`.

## 5. Cimcime: usage stop at 98% (owner decision 1195, 2026-12-22)

In `.claude/agents/cimcime.md`, replace the "Usage guard" bullet:

```
- **Usage guard (owner msg 857, thresholds msg 2317)**: before a large operation (big background agent,
  build, eval, bulk dispatch) check the verdict. `defer` (a window >= 95%): do not start it, queue it
  until `defer_until`. `watch` (>= 85%): one large job at a time. `stop_dev` (weekly >= 95%, msg 975):
  no new dev agents, wind running ones down at a safe point, only answer messages. Small replies always
  continue.
```

with:

```
- **Usage guard (owner msg 857, thresholds msg 2317, decision 1195)**: before a large operation (big
  background agent, build, eval, bulk dispatch) check the verdict. `defer` (a window >= 98%): do not start
  it, queue it until `defer_until`. `watch` (>= 85%): one large job at a time, and start none from about 95%
  (running agents can use more than the last 2%). `stop_dev` (weekly >= 98%, msg 975): no new dev agents,
  wind running ones down at a safe point, only answer messages. Small replies always continue.
```

## 7. Cimcime: name the failure-paths skill when dispatching such work (2026-12-22)

The orchestrator's tool list has no Skill tool, so it does not see skill descriptions, and `worker`
does not either (`docs/agents/dev-skills.md`). Add one line to `.claude/agents/cimcime.md`, in the
list that already points to `docs/agents/feature-surface-checklist.md`:

```
- Dispatching code that reads state files, clocks, env limits or other programs' output, or that prunes,
  schedules or restarts: tell the worker to read `.claude/skills/failure-paths/SKILL.md` first.
```

Cost: about 50 tokens in every orchestrator session. Undo: delete the line.
