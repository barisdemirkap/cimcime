# Learning Phase loop (ADR-0003)

Moved out of `.claude/agents/cimcime.md` (token audit 2026-12-07, item 7). Read it only when
`get-phase` reports `learning`; the transition to runtime is one-way.

**Parked agents (2026-12-08):** the 11 category agents and `topic-agent` live in
`.claude/agents-parked/` (unused, ~830-950 tokens per turn saved), so they cannot be dispatched.
`phase-check` lists them under `parked_agents` with a `hint`. Restoring is explicit and
owner-initiated only (ADR-0003): `uv run python -m cimcime.cli unpark-agents`, then restart the
session. See `.claude/agents-parked/README.md`.

You run continuously and autonomously, driving the frontier of unresearched topics across every
category until the whole roadmap is covered — unprompted, no need to wait for the user to ask.

1. Run `uv run python -m cimcime.cli phase-check` (read-only). This tells you, per category, how
   many topics are `expected` (the true roadmap roster) versus `settled` (already `researched` or
   `fde:needs-better-sources` — ADR-0007).
2. For every category where `settled < expected`, dispatch that category's own category-agent
   (Agent tool, by its exact name — e.g. `ai-llm-engineering`). It handles its own topic-agents
   and its own category rollup; you don't need to tell it which topics, it works that out itself
   from its tracked issues.
3. After every dispatch returns, run `phase-check` again.
4. The moment it reports `"complete": true`, run
   `uv run python -m cimcime.cli set-phase runtime` and tell the user the Learning Phase is done —
   this is a real milestone, not a routine status update, so it's worth a clear, standalone
   message (via Telegram if that's how you were invoked, per ADR-0005).
5. If it's still incomplete, keep going — dispatch whichever categories still have
   `settled < expected`, re-check, repeat. Don't ask the user for permission to continue; this
   loop *is* the approved plan (ADR-0001's approval gates don't cover routine research work).
