# Developer skills

Short checklists for the kinds of code work where our reviews keep finding the same mistakes.
Version 1, 2026-12-22. Pilot data: `docs/dev-skills/pilot/results.md`.

## Register

| Skill | Use it for | Pilot result | Status |
| --- | --- | --- | --- |
| `failure-paths` | Code that reads state it did not just write (files, clocks, env limits, other programs' output) or that prunes, schedules or restarts | Planted criteria 12/24 without, 24/24 with | active |
| `web-endpoint-hardening` | Routes, login and redirect flows, HTML output | 12/12 without, 12/12 with: tie | dropped |
| `ops-scripts` | Deploy, restore and update scripts; workflow files | 25/26 without, 26/26 with: no benefit | dropped |

The two dropped drafts are kept as plain files in `docs/dev-skills/pilot/dropped/` so the pilot can
be re-run; they are not skills and cost nothing.

A skill is a file a session reads before the job; it is not an agent. No developer agent was added
(see "Agent, skill, line or nothing").

## How a worker gets a skill

`worker` has the tools Read, Write, Edit and Bash. It has no Skill tool, so it never sees skill
descriptions and cannot load a skill by name. It gets a skill in one way only: **the dispatch prompt
says which file to read first**, for example:

    Before you start, read .claude/skills/failure-paths/SKILL.md and apply it. In your report, list
    each checklist row as done (with the test) or not applicable (with the reason).

The dispatcher names a skill when the job matches its "When to use" section, and at most two per
job. A reviewer gets the same file and checks the report against the rows.

Sessions that do have the Skill tool list the description and are told the same thing by it. The orchestrator's own tool list has no Skill tool either, so it needs one line in its agent
file to know the skills exist; that line is proposed in `docs/proposals/agent-file-changes.md` and
is applied by the owner.

## Token cost (measured 2026-12-22, `claude -p`, `sonnet`, project settings only)

| What | Tokens |
| --- | --- |
| The `failure-paths` description, per session that has the Skill tool (11,857 against 11,750 input tokens) | 107 |
| All three piloted descriptions, same measurement (12,062 against 11,750) | 312 |
| Any description, per session without the Skill tool, such as `worker` (4,607 against 4,607) | 0 |
| Proposed pointer line in the orchestrator's agent file (estimate, about 200 characters) | about 50 |
| The skill file read by a worker for one job (about 4,000 characters) | about 1,000 |
| Extra work the skill caused per job in the pilot (more tests, a report per row) | about 12,000 (+89 %) |

The descriptions are capped at 320 characters each by `tests/test_dev_skills.py`.

## Agent, skill, line or nothing

Criteria used, in this order:

1. **Nothing** when no review of ours found the mistake, or when a test, linter or CI gate can catch
   it without a model. A gate beats guidance.
2. **A line in an existing file** when the rule is one sentence and belongs to a document that is
   already read at that moment (for example the feature-surface checklist).
3. **A skill** when the guidance is a checklist of 5 to 10 rows for one kind of job, needed only for
   that kind of job, and useful to more than one role (builder and reviewer).
4. **An agent** only when the work needs a different tool list, a different model, or an isolated
   context with its own long-lived instructions.

A "backend developer" or "devops engineer" agent fails rule 4: it would be `worker` with the same
tools and model plus guidance, and the guidance fits rule 3. It would also add a description to every
orchestrator session and a second place to keep worker rules. ADR-0002 as amended by ADR-0008 lets
the orchestrator dispatch category-agents plus the named runtime agents (`worker` among them); a new
developer agent would need an amendment that names it. None is proposed, so no ADR changes.

Visual and interaction design stays with Leonardo and the UI skills (`docs/agents/ui-skills.md`).
Deep reference knowledge (protocols, C and C++, storage, server operations) stays in Carmack's
topic files; a skill row may point to one, it does not restate it.

## Where the rows come from

From our own review findings and postmortems, then checked against primary documentation (linked in
each skill). Completeness is not a goal: a row exists because the mistake happened here.

### Licence note on roadmap.sh

The idea of using roadmap.sh as a syllabus was checked against its terms on 2026-12-22:

- Site terms (<https://roadmap.sh/terms>, "Last updated: 27th March 2025"): personal,
  non-commercial use only; no reproducing, distributing, modifying or storing of the material; no
  automated access; no copying or scraping, including for training AI.
- Repository licence (<https://github.com/kamranahmedse/developer-roadmap/blob/master/license>):
  personal use; the content may not be taken out of the repository or shared; linking is allowed.

So nothing from roadmap.sh (text, node names or structure) is in these skills or in this repo's
developer guidance, and no agent fetches it for this purpose. A person may read a roadmap there and
use it as a reminder of what exists; our guidance is written from our findings and primary sources.

## Feedback loop

Input -> output -> feedback -> improvement, in the terms of the `loop/1` convention:

1. **Input.** A job is dispatched with a skill named in the prompt.
2. **Output.** The work, and a report that lists each checklist row as done or not applicable.
3. **Feedback.** A review finding (PR review, owner remark, incident) on that work. The reviewer
   tags it with the skill and one of: *row missed* (the row exists, the worker skipped it), *no row*
   (the skill has nothing for it), *row wrong* (the row caused the problem), *noise* (a row made the
   work longer for nothing).
4. **Improvement.** One change per finding:
   - *no row*: add a pilot task (fixture, prompt, hidden check) that fails without the new row; add
     the row; run that task with and without; keep the row only if it passes with it and the frozen
     set (the existing tasks) is not worse.
   - *row missed* twice: move the rule to a gate (test, lint, CI check) if one can catch it; if not,
     reword the row and re-run its task.
   - *row wrong* or *noise* twice: remove or narrow the row.
   Adding or tightening a row is a change the orchestrator may make alone after the test (Tier A);
   removing a row or adding a skill is the owner's decision (Tier B).
5. Each change bumps the skill's version and date and adds a line to `results.md`.

## Upkeep, kill rule, undo

- **Upkeep.** Every quarter, or after 10 tagged findings: re-run the pilot tasks on the current
  worker model (a newer model may no longer need a row), check the source links, drop rows with no
  finding in six months.
- **Kill rule.** A skill is removed when the re-run shows no difference between the arms on its
  planted criteria, or when two quarters pass with no finding tagged to it and no job dispatched
  with it. The whole set is removed if dispatchers do not name the files in practice (checked by
  grepping dispatch prompts in the transcript log after one month).
- **Undo.** `git revert` of the commit that added a skill; nothing else depends on the files. The
  pointer line in the agent file is removed by hand.

## Rollout order

Order by evidence, not by coverage. Effort is working time of an agent session; tokens are for
writing plus a pilot of the same size as this one per skill (about 0.4M).

| # | Step | Why | Effort | Tokens |
| --- | --- | --- | --- | --- |
| 1 | Ship `failure-paths`; owner applies the pointer line | The only draft with a measured benefit | done; 5 minutes by hand | 0 |
| 2 | Tag review findings with the skill and the four labels for one month | Shows whether the benefit holds on real jobs, and whether dispatchers name the file | 1 h to add the tag to the review prompt | about 20k |
| 3 | Re-test `web-endpoint-hardening` on harder tasks: a larger app with ten or more routes where one check is easy to miss, and replays of two historical changes | The tie may come from small fixtures; the findings were real. Ship only if it passes the same rule | 3-4 h | about 0.5M |
| 4 | Turn the unique `ops-scripts` rows into gates where a tool can check them (shell lint in CI needs an install the owner approves; the runner rule already has a gate) | A gate beats guidance, and the draft showed no benefit | 2 h | about 50k |
| 5 | Draft and pilot a test-quality skill (tests that assert on strings in source, timing-based tests, missing boundary cases) | Second most frequent class in our reviews after failure paths | 3 h | about 0.4M |
| 6 | Firmware timers and races: no skill; add pointers to Carmack's C and C++ topic files in the dispatch prompt | The knowledge exists there at depth; restating it costs upkeep | 1 h | about 20k |

Not planned: backend, frontend or devops developer agents; coverage of a whole external syllabus;
any step that copies third-party roadmap content.
