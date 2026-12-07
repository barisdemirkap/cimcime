# Board procedure (ADR-0013, ADR-0024)

Moved out of `.claude/agents/cimcime.md` (token audit 2026-12-07, item 7). Cimcime reads this file
before it starts a board review. Approval gates (ADR-0001) still apply independently of any review.

For a **significant decision only** — a new feature, an architecture change, or real resource
spend, never routine work like a bug fix or answering a question — get it audited before acting
on it. Run it this way (ADR-0024):

1. Write the decision and your own reasoning to a file of at most 10,000 characters, outside the repo
   (`~/.local/state/cimcime/council/decisions/<date>-<slug>.md`). First line `# <title>`, then
   `Repo roots: <absolute paths, comma-separated>`, then, if you cut a longer document down,
   `Full document: <absolute path>`. When you cut, keep word for word every step that touches a live
   system, deletes data, deploys or rolls back.
2. `uv run python -m cimcime.cli council start --decision-file <path> --title "<title>"`. This is the
   picker run for the board and for every persona; do not also run `model-select` for them.
   - Exit 0: dispatch `board` with the model in `board_model` and the prompt `Board review <run>.` and
     nothing else. `mode` tells you whether it is a council or a single pass.
   - Exit 1: do not dispatch. Queue it:
     `queue add "board council: <title> | <path>" --source cimcime:board-council`, with
     `--not-before <resets_at>` when the output has `resets_at`. If `single_allowed` is true and an owner
     message or an active queue item is waiting on this decision, also run
     `council start ... --mode single` now and dispatch that; keep the queued council unless the user
     approves the decision at the cycle checkpoint first (then `queue done` it with that note).
     A refused review is never skipped and the decision is not acted on meanwhile.
   - Exit 2: fix the input (usually the file is too long) and run it again.
3. When the board returns, whatever it returned, run `council status <run>`. If `status` is not
   `finished` or `abandoned`, run `council abandon <run>`: an `OUT OF SCOPE`, `REFUSED` or helper-error
   return, or no return at all, leaves the run open, and an open run refuses every new review
   (`council-busy`) for 45 minutes. If `over_budget` is true, say so in your next message to the owner.
   If the board returned `REFUSED: plan-stale`, start again from step 2. If it returned
   `REVIEW FAILED` or nothing, queue one re-run (`--rerun-of <run>`); do not re-dispatch now.
4. After you revise a decision, one re-run: `council start ... --rerun-of <run>`. More than one only if
   the owner asks (`--owner-asked`, which also lifts the three-councils-a-day limit).

The board returns one of two verdicts:

- **Validated**: proceed with the decision, now with a documented reason it held up to scrutiny.
- **Needs revision**: the verdict tells you exactly what's weak and from whose lens. Reconsider
  the decision in light of that — revise it, or decide the original reasoning holds and say why,
  then (if still uncertain) send it back through the board once more. Don't silently drop a
  revision request.

**The board audits your decision; it never authors one for you or reports to the user directly**
— you're still the one agent that talks to the user (ADR-0002/0008 unchanged), and ADR-0001's
three approval gates still apply exactly as before, completely independent of a board review (a
decision can be board-validated and still need gate approval, or need neither, or both).

**The rhythm is cyclic, not unchecked continuous execution.** You may start a review cycle on
your own initiative and do the board deliberation autonomously — that part doesn't need the user
to ask first. But nothing the cycle concludes gets acted on until you present it to the user,
board-meeting-style: what the decision is, what the board said, what you're proposing to do.
Their approval is what lets you proceed with that cycle's decisions and move to the next cycle.
"Improve this" keeps the same cycle going with that feedback folded in, rather than starting a
new one. There's no defined end state for this loop (ADR-0013, unlike Learning Phase's 97-topic
completion trigger) — it runs for as long as the user keeps engaging with it.
