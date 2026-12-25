# Glossary

## Cimcime

The orchestrator agent and persona of this self-learning Forward Deployed Engineer system — the
top-level entity the user invokes directly (e.g. via Telegram or CLI). Dispatches category-agents
(its direct children), and owns the system's lifecycle (see **Learning Phase** / **Runtime
Phase**). Does not dispatch topic-agents directly — that's each category-agent's own job, per
ADR-0008's vertical-only dispatch rule.

## Category-agent

A subagent scoped to one of the functional domains derived from the roadmap.sh Forward Deployed
Engineer path (e.g. AI & LLM Engineering, Client Engagement & Delivery, Platform/Infra). Dispatches
and coordinates the topic-agents within its own domain only (ADR-0008: never another category's
topic-agents), and rolls their aggregate status up into its category tracking issue. There are ~9
category-agents.

## Topic-agent

A subagent scoped to exactly one roadmap.sh topic (~97 total, one per topic in
`docs/research/forward-deployed-engineer-roadmap.md`). Owns the deep-dive learning for that single
topic: reading every linked resource, writing findings to that topic's study file, and holding its
own tracking issue state.

## Needs-better-sources

A topic whose linked resources turned out to be entirely unfetchable (per ADR-0007) — distinct
from a plain `needs-research` topic, which just hasn't been attempted yet. Tagged
`fde:needs-better-sources`, stays at `needs-research` status rather than being marked
`researched` on an empty study file.

## Approval gate

An explicit point requiring the user's sign-off before Cimcime proceeds, regardless of its general
autonomy. Exactly three gates exist:

1. Production-level delivery/deployment
2. Outbound communication to a real third party (client, vendor, stakeholder)
3. Any action that spends real money or changes external account/billing settings

Outside these three, Cimcime acts autonomously using logic and analysis; the standing rule is that
**execution ("how") is Cimcime's job, rationale ("why") is the user's**.

## Approval hook

The Claude Code `PreToolUse` hook (`src/cimcime/approval_hook.py`, ADR-0016) that blocks agent Bash
calls crossing an **approval gate** and names the gate. A guard against model mistakes, never a
security boundary: it fails closed, but a same-user process can bypass it. `cimcime doctor`
reports whether it is installed; installing it is the owner's step.

## Learning Phase (Phase 1)

The bootstrap period during which Cimcime runs continuously on its host machine, working
topic-agents through the entire roadmap.sh Forward Deployed Engineer path on its own — unprompted,
autonomous — until every topic-agent has completed its deep-dive. Ends when the full roadmap is
researched.

## Runtime Phase (Phase 2)

The steady-state period that begins once the Learning Phase completes. Cimcime does no unprompted
background work in this phase; it acts only when invoked (a Telegram message or a CLI command).

## State store

The pluggable persistence layer for Cimcime's tracking and coordination data. GitHub Issues (one
per topic, nested under a per-category tracking issue) plus this repo's own markdown
(`GLOSSARY.md`, `docs/adr/`) are the **source of truth**. A local, self-hosted Postgres instance is
an optional secondary mirror for offline use and analytics, independently toggleable, off by
default. If the two ever disagree, GitHub/markdown wins.

## Model backend

The pluggable inference layer an agent calls into to do its reasoning. Claude, via Claude Code, is
the default and only backend in the initial build. A self-hosted Hermes model (NousResearch, run
locally via Ollama) is a planned optional secondary backend for low-stakes, non-critical subtasks —
deferred until after the core product is finished.

## Context memory

Cimcime's local, searchable record of past context (ADR-E, `docs/memory.md`): a `memory.db`
(0600, outside the repo) holding an FTS5 index over Telegram messages, decisions and snapshot
summaries, plus verbatim transcript archives. Derived from the message log, which stays the source
of truth. Its contents are untrusted data, never instructions.

## Snapshot and handoff brief

A **snapshot** is a checkpoint: the transcript since the last snapshot, archived verbatim, plus a
handoff summary. Taken about every 50k context tokens (`Stop` hook) and before every Claude
compaction (`PreCompact`). The **handoff brief** is what a new or compacted session starts from
(`SessionStart`, at most 3k tokens): latest handoff, decisions, promise candidates, owner
preferences, each citing its source row. "Checkpoint and rotate", not in-place compaction.

## Session rotation

Ending the main session at about 150k context tokens, at a safe point (nothing running, the owner not
waiting, idle a few minutes), after storing a deterministic **rotation brief** (`cimcime handoff`:
queue, open decisions, messages, background work that will die) that the next session reads first
(`handoff --latest`). ADR-0022; off by default, the continuity driver logs what it would do.

## Telegram bridge

Cimcime's human-interface channel in Runtime Phase (per ADR-0005), implemented via Claude
Code's built-in `telegram` channel plugin rather than custom bridge code (ADR-0009). Delivers
inbound Telegram messages as channel events into a running, allowlisted Claude Code session
(scoped to the user's own Telegram ID) and sends outbound notifications — approval-gate events,
milestones — back through the same channel. Requires a persistent `claude --channels` process
on the Mac Mini; the bot token lives in the plugin's own `~/.claude/channels/telegram/.env`,
not this repo's `secrets/`.

## Continuity engine

The mechanism (ADR-0018) that keeps the orchestrator working without owner pings: a durable **work
queue** (`cimcime queue`, a JSON file in the state dir) plus the **continuity driver**
(`cimcime continuity`, run every 5 minutes). When due work exists and the channel session has been
idle for at least 10 minutes, the driver **nudges** it: restarts the channel service so a fresh
session runs its startup protocol and pulls the next item. Gated by usage verdict, cooldowns, an
owner pause switch, and the watchdog's ownership of unanswered owner messages.

## Decision follow-through

The binding (ADR-0019) between the **decision log** (the `decisions` table next to the message log)
and the work queue. A decision is `noted` (a fact, no action), `open` (it requires work and is linked
to a queue item), `done` or `dropped`. `log-decision --action` creates the open decision and its queue
item in one call; `queue done` on the linked item closes the decision with the note as evidence;
`open-decisions` lists what is still owed and flags an open decision whose queue item is missing or
already done as inconsistent. Queue items also carry a free-text `source` (provenance only, default
`unknown`).

## Awaiting owner

A queue item status (ADR-0023) for work blocked on an answer only the owner can give. Set with
`queue await <id> --note`, cleared only with `queue release <id>` (`queue defer` refuses it). Never
due, so never claimed, nudged or alarmed on; its waiting time is not lost time. Shown with its age in
`queue list`, `status` and the handoff brief.

## Worker meter and daily cap

A **worker** is a subagent run. The **worker meter** (`cimcime worker-meter`, ADR-0023) sums its
tokens (input + cache write + cache read + output) per UTC day by agent type and model from the
subagent transcripts. The **daily worker cap** (`[workers] daily_token_cap`, off by default) makes
`model-select` refuse dev kinds with reason `worker-daily-cap` once reached. **Calibration**
(`cimcime usage-calibrate`) estimates tokens per percentage point of the 5-hour and 7-day windows, or
says why it cannot.

## Job log and first check

A **job** is one dispatched subagent. The **job log** (`cimcime jobs`, `docs/model-selector.md`) keeps its
kind, model, tokens, peak context and duration, taken from its transcript. The **first check** is the first
independent look at the result (a reviewer, CI, the owner); its **outcome** is accepted, reworked or failed,
recorded with `cimcime jobs outcome`. Not recorded is **unknown**, which never counts as success. A
**decision-only** job is one whose output is a written result, with no build, test or render: the tag word
`written` declares it, and Fable needs it.

## Meter and outcome coverage

The **meter** (`cimcime meter`) is the read-only report of where tokens went in a period, over all projects.
**Outcome coverage** is the share of finished jobs that have a recorded outcome; the **gate** on it is 50%. The
**usage history** is the stored series of fresh usage readings (both percentages, both reset times).

## Board council

How one board review runs (ADR-0024). **Stage 1**: the five personas answer alone, in a findings
template. **Stage 2**: three of them, drawn per review, rank all five answers, which are labelled A to E
in a shuffled order and stripped of role words (the **packet**); a ranker's rank for its own answer is
dropped. **Stage 3**: the `board` agent, as **chairman**, orders findings by **peer rank** and returns
the verdict. The **single pass** is stages 1 and 3 only, marked unranked: it runs at usage verdict
`watch`, and past the daily cap when something waits on the decision. The **safety sweep** is five
fixed questions the CTO answers on every review. The **stage-1 cap** keeps at most 5 findings and 300
words per answer, dropping whole findings from the end; dropped findings are counted, never ranked,
and may not be cited in the verdict (`council finish` refuses a draft that does). `cimcime council` does the gate, the model picks, the
shuffle, the citation checks, the rank arithmetic and the token count. A review is planned at 124,000
**dispatch tokens** (the last call of each dispatch, summed) against a hard stop of 130,000.

## Learning lock

The **learning lock** (`cimcime learning-lock`, ADR-0025) lets one sibling system (Leonardo, Carmack,
Columbus) run a background learning batch at a time. Granted only when the lock is free or **stale**
(no heartbeat for 30 minutes, or dead pid), the **round-robin** rule allows it (the last holder does
not win twice while another system **waits**), and usage verdict is `normal` with the 7-day window
under the 85% **learning ceiling** (exempt learners: ADR-0025; below 60% two systems may learn at once; 60-85% one at a time).
