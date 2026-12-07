---
status: proposed
---

# The board reviews as a three-stage council (independent answers, anonymized peer ranking, chairman synthesis) under a 130k token stop, with today's single pass as the fallback

Amends ADR-0013. The board's job, trigger, user-gated rhythm and the three ADR-0001 gates do not change.
What changes is how one review is run. Design: `~/Projects/board-council-design-2026-12-05.md`. Evaluation:
`~/Projects/board-council-eval-2026-12-06/` (`summary.md`, `grading.md`). Build spec:
`~/Projects/board-council-build-spec-2026-12-07.md`.

## Context

The council pattern (Karpathy's llm-council) adds two steps to what the board already does: the personas
rank each other's answers without knowing who wrote them, then a chairman writes the result. On
2026-12-06 both arms reviewed two documents (quality strategy v1, FarmWatch design v1) and one Fable
grader, blind to the arm, checked every finding against the repos.

| | Council | Board (today) |
|---|---|---|
| Real weaknesses (quality + farmwatch) | 10 + 7 = 17 | 9 + 9 = 18 |
| Actionable changes | 17 | 17 |
| False alarms | 2 + 2 = 4 | 3 + 4 = 7 |
| Blockers only this arm found | 1 + 1 = 2 | 2 + 2 = 4 |
| Serious issues this arm missed | 4 | 2 |
| Repo citations | all checked out | one false ("`simulate_node.py` does not exist"); FarmWatch review spot-checked nothing |
| Dispatches | 11 | 6 |
| Tokens as reported per dispatch | 197,826 and 244,195 | 49,483 and 67,760 (board agent only) |

The adopt rule was "two more real weaknesses per review, or one blocker the board missed, with no more
false alarms, and the owner prefers it or is neutral". The second clause passed on both documents and the
owner was neutral on the blind pair (decision 798). So the rule says adopt.

Three things the evaluation showed that the rule does not capture:

1. **Cost.** Both council runs broke the design's 130k hard stop. Stage-2 rankers were each handed the
   whole document (84k and 101k for five rankers), and the chairman read every input in full (56k).
2. **Coverage.** The council missed four serious issues and the board two. All four were safety or
   recovery questions: the bench rig must never target a live node and joining the portal cuts the Mac's
   network; cloud and Pi have no rollback mechanism; the free dead-man tier will not wake anyone at
   night; no restore is proven before the Pi is moved. One of them was raised in stage 1 and then set
   aside by the chairman as "unverified". It was real.
3. **The token figures measure two different things.** The figure reported per dispatch is the size of
   that dispatch's last model call. The worker meter (ADR-0023) sums every call, and a dispatch that
   makes several calls re-reads its context each time. Read from the transcripts of that night, in the
   meter's measure the quality review cost about 443k for the council and 457k for the board, and the
   FarmWatch review about 588k and 784k. The board agent alone metered 204k to 693k per review across
   the reviews of 12-05 and 12-06, because it pastes the decision into five briefs and then re-reads
   that context for 8 to 13 calls. The board was never the cheap arm; its reported figure left out the
   five persona dispatches and the re-reading.

## Decision

1. **Three stages, AUDIT only.**
   - Stage 1: the five personas answer alone and in parallel, in a fixed findings template.
   - Stage 2: three of the five, drawn at random per review, each rank all five answers, labelled A to E
     in a shuffled order. A ranker's rank for its own answer is dropped when the ranks are averaged.
   - Stage 3: the `board` agent is the chairman. It orders findings by average peer rank, not by title,
     and returns `validated` or `needs revision`.
   IMPROVE mode from the design is not adopted. It was not evaluated, and it reverses an option
   ADR-0013 rejected.
2. **Our own models only.** No OpenRouter, no other vendor, no spend. All voices are Anthropic models
   and share blind spots, so the council reduces noise (an invented finding is ranked down); it does not
   remove shared error. The owner stays the only independent reviewer.
3. **A deterministic helper, `cimcime council`, does everything that should not cost model tokens or
   depend on a model's care**: the usage gate, one picker call per dispatch, the shuffle and the ranker
   draw, the role-word scrub, the ranker packet, the citation check, the rank arithmetic, the token
   count. The agents only write findings, rankings and the verdict.
4. **Every dispatch goes through the model picker** (`select_model`, kind `pinned:<model>`), so tiers
   step down one at watch (owner m2336). Pins: `board` opus; CTO and Investor opus (as evaluated; today
   sonnet); CEO, CFO, CPO sonnet; all rankers sonnet. Pinned kinds are exempt from the ADR-0023 daily
   cap by that ADR's own rule, so the review as a whole is first gated with the non-pinned kind `review`
   at complexity `high`. That one call is refused at `defer`, `stop_dev`, `unknown` and when the daily
   worker cap is reached.
5. **Cost cap: 130,000 tokens per review, planned at 124,000.** Measured as the evaluation measured it:
   the sum over the review's dispatches of each dispatch's last-call tokens. Per stage: stage 1 65,000
   (CEO, CFO, CPO 11,500 each; CTO 16,000; Investor 14,500), stage 2 31,500 (three rankers at 10,500),
   stage 3 27,500. How it is held:
   - The decision goes to the board as a file of at most 10,000 characters. Briefs carry its path, never
     its text.
   - Rankers get one packet file holding only the stage-1 findings, plus the path of the decision file.
     They open nothing but the packet.
   - The chairman's input is capped: the decision file, the five answers of at most 300 words each, three
     rankings of at most 60 words each, and two spot-check reads of at most 150 lines.
   - Read allowances are fixed: CTO three, Investor two, the other personas none.
   - A gate after stage 1: if stage 1 measured more than 70,000, stage 2 is skipped and the result is
     marked unranked. A running dispatch cannot be stopped, so this checkpoint is the hard stop.
   - At most three councils per UTC day and one re-run per decision, unless the owner asks for more.
   In the meter's measure one council is estimated at about 350k and one single pass at about 250k,
   against 289k to 602k measured for today's board. These are estimates until real runs have been
   measured; `council status` reports both measures (`dispatch` and `metered` per stage).
6. **Fallback: the single pass.** It is today's flow: stage 1 and the chairman, no ranking, the result
   marked `unranked`. Planned at 91,000 tokens.

   | Gate result | What runs |
   |---|---|
   | verdict `normal`, cap not reached, fewer than three councils today | council |
   | verdict `watch` | single pass now, every tier one down |
   | third council of the day already run | single pass now |
   | daily worker cap reached | the council is queued with `--not-before` the cap's reset (ADR-0023). If an owner message or an active queue item is waiting on this decision, the single pass also runs now |
   | verdict `defer`, `stop_dev` or `unknown` | nothing runs; the review is queued |

   A refusal never skips a review. It is queued, and the decision is not acted on until it has been
   reviewed and the user has approved the cycle (ADR-0013).
7. **Coverage rules**, all cheap:
   - *Safety and rollback sweep.* The CTO must answer five fixed questions on every review: what live
     system or data this can damage and what keeps it off the wrong target; how each change is undone,
     whether that mechanism exists today and whether it was ever exercised; what must be restorable and
     whether a restore is proven before the risky step; what tells a human when this fails silently or
     at night and whether that reaches them; what the procedure does to the machine that runs it. Each
     answer is a finding or one line saying what was checked. No verdict is `validated` without a sweep.
     If the CTO's answer is missing, the chairman does the sweep.
   - *Every repo claim is checked or labelled.* Evidence must be a quote from the decision file, a
     `path:line` or commit citation, a `NOT FOUND` claim, or the word `UNVERIFIED`. The helper checks
     every quote, citation and `NOT FOUND` claim against the repos, for no model tokens, and prints the
     result beside the finding. The board's false "does not exist" claim would have been caught this
     way. A quote is compared as text, not as markdown: inline-code backticks, emphasis markers, curly
     quotes, dash styles, case and whitespace do not count, and every word and punctuation mark must
     still match in order. (The A10 run reported a true quote as `quote not in file` because the file
     had backticks around a commit hash.)
   - *Unverified is not rejected.* The chairman may set a finding aside only with evidence that refutes
     it or a quote showing the decision already covers it. Anything unverified goes under "check before
     acting", and the chairman's two reads go first to unverified safety claims.
   - *Nothing is dropped silently.* The verdict gives a disposition for every stage-1 finding the
     helper kept. The helper keeps at most 5 findings and 300 words per answer and drops the rest whole,
     from the end (a single finding over 300 words is cut, not dropped). It records the count per
     persona in state (`dropped`), under each answer in the packet, and in the last line of `council
     finish`, and the chairman's note states it. A dropped finding was never ranked or checked, so the
     verdict may not cite it: `council finish` takes the verdict draft on stdin and refuses (exit 1,
     `verdict-cites-unknown-findings`, run left open) a draft that cites an id ingest did not keep. In
     the A10 run every answer ran over the cap, the packet held 13 of about 25 findings, and the verdict
     built three findings on ids the rankers never saw. Raising the cap was not chosen: the packet is
     read by three rankers, so every extra 100 words per answer costs about 2k dispatch tokens, and A10
     used 120,492 of the 130,000 hard stop.
8. **Anonymization.** The template removes voice at the source (no first person, no role words). The
   helper scrubs any role word left, shuffles with the system random source and builds the packet. No
   ranker sees the label map or is told which answer is its own. The chairman is not blind: it
   dispatched the personas by name and gets the map so it can cite findings by label. It is required to
   weigh them by rank, not by author. The evaluation's chairman was blind; the reference
   implementation's is not.

## Considered options

- **Keep today's board.** Rejected by the adopt rule. It is also not cheaper in the meter's measure.
- **Five rankers, as evaluated.** Rejected: 11 dispatches cost about 68k in fixed overhead alone
  (about 6k each before any content), and five rankers put the plan at about 145k. Three rankers still
  give every answer two or three rankings.
- **A separate, blind chairman dispatch.** Rejected: about 14k more for a property the reference does
  not have. Revisit if the label rule proves too weak.
- **Cimcime runs the stages itself.** Rejected: every extra call in the main session re-reads its whole
  context (ADR-0022), which costs more than the entire council.
- **Rankers open the document to verify claims.** Rejected: one read per ranker costs about 1.5k each
  and repeats what the helper's citation check does for nothing.
- **A persona added for safety.** Rejected: a sixth dispatch costs about 12k. The CTO checklist already
  asks for rollback; the sweep makes the answer mandatory and explicit.
- **Run the single pass whenever the cap refuses the council.** Rejected as the default: the cap exists
  to stop worker spend for the day. The single pass runs past the cap only when something is waiting on
  the decision.

## Consequences and limits

- `board` gains the Bash tool, to run `cimcime council`. It is the board's first tool that can change
  anything. Its Bash access is restricted by instruction only (`board.md`: "Use Bash for these commands
  only"); nothing enforces it:
  - Agent frontmatter cannot narrow Bash to one command. The `tools` field takes tool names; a
    specifier such as `Bash(uv run python -m cimcime.cli council:*)` is not documented there, and in
    `disallowedTools` a specifier removes the whole tool (Claude Code subagents docs,
    https://code.claude.com/docs/en/sub-agents, "Frontmatter reference" and "Restrict which tools a
    subagent can use"). Command-level rules live only in `permissions` in settings, which apply to the
    main session and every subagent alike, so they cannot single out the board. The documented way to
    allow some Bash commands and block others for one agent is a `PreToolUse` hook in the agent's own
    frontmatter ("Conditional rules with hooks"); that is not done here and is the option if the
    instruction proves too weak.
  - The approval hook (ADR-0016) is not installed on this machine: `cimcime doctor` warns
    `approval hook: not installed`. It would gate only the three ADR-0001 gates in any case, not local
    commands such as file deletion or queue changes.
- Documents longer than 10,000 characters must be cut to a decision brief first. The brief keeps, word
  for word, every step that touches a live system, deletes data, deploys or rolls back, and names the
  full document so the CTO's and Investor's reads can reach it. A summary can hide the detail a finding
  hangs on; this is the main coverage risk the design adds.
- The per-dispatch budgets are instructions plus one checkpoint. A persona that ignores its read
  allowance is seen only afterwards, in `council status`, whose `over_budget` flags a review over
  130,000. Cimcime
  reports a flagged review in its next message to the owner.
- Whether the coverage rules work is not shown. The sweep targets the class of issue the council missed
  on two documents. Review after five live councils: count, from the verdicts, sweep findings the owner
  accepted and false alarms.
- If the token count cannot be read from the transcripts, nothing is blocked: the review runs on the
  planned budgets and says the count is unknown (ADR-0023's rule that metering never blocks dispatch).
- The token estimator for the decision file is characters / 2.5, taken from the two evaluation
  documents (table-heavy markdown). Prose comes out cheaper.
- Rollback: revert the commit. It restores the six agent files and removes the helper. State under
  `~/.local/state/cimcime/council/` can be deleted. `start --mode single` runs the fallback without a
  revert. A queued council item left after a rollback is run through the restored board.
