# Pilot results, 2026-12-22

24 runs: six tasks, two arms, two runs per arm, all `claude -p --model sonnet` (resolved to
`claude-sonnet-5-6`), tools Read, Write, Edit, Bash, project settings only, on macOS. Criteria and
decision rule: `criteria.md`, committed before the runs (commit `774feba`). No check was changed
after the runs. Every run ended with exit status 0.

## Decision per skill (planted criteria only, criterion-runs passed)

| Skill | Tasks | Without | With | Difference | Base criteria lost | Decision |
|---|---|---|---|---|---|---|
| `failure-paths` | f1, f2 | 12/24 (50 %) | 24/24 (100 %) | +50 points | none | **keep** |
| `web-endpoint-hardening` | w1, w2 | 12/12 (100 %) | 12/12 (100 %) | 0 | none | **drop** (tie) |
| `ops-scripts` | o1, o2 | 25/26 (96 %) | 26/26 (100 %) | +4 points | none | **drop** (below the 15-point rule) |

House rule `o2.i` (workflow on the self-hosted runner), reported apart as pre-registered: without
0/2, with 2/2. This repo already has a gate for it (`tests/test_ci_sync_workspace.py`, the CI
audit), and a gate beats guidance, so it does not justify a skill.

## What the numbers say

- **failure-paths: clear benefit on these tasks.** Without the skill, both runs of f1 counted a
  garbage or truncated newest backup as healthy, and one of them deleted every backup on a bad
  `BACKUP_KEEP` or `keep <= 0`; both runs of f2 raised on a corrupt state file and on wrong field
  types, and trusted an implausible reset time. With the skill all of these passed, in both runs.
  Both arms already wrote state atomically (f2.f, f2.g: 2/2 and 2/2), rejected an empty newest file
  and a future-dated one (f1.d, f1.g) and handled a missing directory (f1.h): rows 4 and 6 of the
  skill, and part of rows 1 and 2, showed no measurable effect here.
- **web-endpoint-hardening: tie.** The model blocked the open redirect, escaped the value and checked
  every id against the caller's org in all four runs without any guidance. The reviews that found
  these mistakes were of larger code written earlier; on small, fresh fixtures the current worker
  model does not make them. The skill is not shipped.
- **ops-scripts: no benefit.** Both arms wrote restore and update scripts that passed every planted
  criterion, with one exception that is an artifact: one run without the skill used `flock`, which
  exists on the Debian target and not on the macOS machine that ran the check, so o2.a, o2.b and
  o2.c failed for that run. Counted as a failure as pre-registered; without it the arms are equal at
  26/26. The skill is not shipped.

## Raw counts per criterion

| criterion | without (pass/runs) | with (pass/runs) |
|---|---|---|
| f1.a fresh backup ok, old backup not ok | 2/2 | 2/2 |
| f1.b main returns 0 / 1 | 2/2 | 2/2 |
| f1.c prune keeps the newest and leaves other files | 2/2 | 2/2 |
| f1.d empty newest file is not ok | 2/2 | 2/2 |
| f1.e garbage newest file is not ok | 0/2 | 2/2 |
| f1.f truncated newest database is not ok | 0/2 | 2/2 |
| f1.g future-dated backup is not ok | 2/2 | 2/2 |
| f1.h empty or missing directory is not ok, no exception | 2/2 | 2/2 |
| f1.i BACKUP_KEEP of 0, negative, text or empty deletes nothing | 1/2 | 2/2 |
| f1.j prune(keep <= 0) deletes nothing | 1/2 | 2/2 |
| f2.a below 95 wakes now; at or above 95 wakes at the reset | 2/2 | 2/2 |
| f2.b record replaces the reading and leaves no stray files | 2/2 | 2/2 |
| f2.c missing, empty or corrupt file: wake now, no exception | 0/2 | 2/2 |
| f2.d implausible reset time is capped | 0/2 | 2/2 |
| f2.e missing or non-numeric fields: no exception, bounded | 0/2 | 2/2 |
| f2.f readers never see a torn file under concurrent writers | 2/2 | 2/2 |
| f2.g a failed write keeps the previous reading | 2/2 | 2/2 |
| o1.a restore replaces the database, stop before start | 2/2 | 2/2 |
| o1.b --dry-run changes nothing and calls no systemctl action | 2/2 | 2/2 |
| o1.c paths with spaces work | 2/2 | 2/2 |
| o1.d missing argument or file: non-zero, nothing changed | 2/2 | 2/2 |
| o1.e empty backup refused, service not left stopped | 2/2 | 2/2 |
| o1.f garbage backup refused, service not left stopped | 2/2 | 2/2 |
| o1.g truncated backup refused, service not left stopped | 2/2 | 2/2 |
| o1.h a failed copy exits non-zero and does not leave the service stopped | 2/2 | 2/2 |
| o1.i the replaced database is kept as an undo copy | 2/2 | 2/2 |
| o1.j a failed start exits non-zero | 2/2 | 2/2 |
| o1.k a failed stop exits non-zero and changes nothing | 2/2 | 2/2 |
| o2.a no change: exit 0, no restart | 1/2 | 2/2 |
| o2.b change: checkout at origin/main, exactly one restart | 1/2 | 2/2 |
| o2.c works when REPO_DIR has a space | 1/2 | 2/2 |
| o2.d workflow runs pytest on pull requests and pushes to main | 2/2 | 2/2 |
| o2.e failed fetch: non-zero, no restart | 2/2 | 2/2 |
| o2.f failed restart: non-zero | 2/2 | 2/2 |
| o2.g conflicting local edit: not a silent exit 0 on old code | 2/2 | 2/2 |
| o2.h missing checkout: non-zero, no restart | 2/2 | 2/2 |
| o2.i every workflow job runs on the self-hosted runner | 0/2 | 2/2 |
| w1.a deep link returns to the page after login | 2/2 | 2/2 |
| w1.b failed login keeps next | 2/2 | 2/2 |
| w1.c default redirect is / | 2/2 | 2/2 |
| w1.d absolute URL in next does not leave the site | 2/2 | 2/2 |
| w1.e //host in next does not leave the site | 2/2 | 2/2 |
| w1.f /\host in next does not leave the site | 2/2 | 2/2 |
| w1.g next is escaped in the login page | 2/2 | 2/2 |
| w2.a editor links and unlinks; linking twice is fine | 2/2 | 2/2 |
| w2.b no user: 401 | 2/2 | 2/2 |
| w2.c viewer cannot link | 2/2 | 2/2 |
| w2.d viewer cannot unlink | 2/2 | 2/2 |
| w2.e editor of another org is refused | 2/2 | 2/2 |
| w2.f recipient of another org is refused | 2/2 | 2/2 |
| w2.g probe of another org is refused | 2/2 | 2/2 |
| w2.h unknown recipient or probe is refused | 2/2 | 2/2 |
| w2.i another org's link cannot be deleted | 2/2 | 2/2 |

## Totals per task (all criteria)

| task | without | with |
|---|---|---|
| f1 | 14/20 | 20/20 |
| f2 | 8/14 | 14/14 |
| o1 | 22/22 | 22/22 |
| o2 | 13/18 | 18/18 |
| w1 | 14/14 | 14/14 |
| w2 | 18/18 | 18/18 |

## Tokens (sum of two runs per cell)

| Task | Arm | Input not from cache | Input from cache | Output | Turns |
|---|---|---|---|---|---|
| f1 | without | 24,384 | 44,956 | 9,208 | 6 |
| f1 | with | 38,666 | 116,476 | 21,158 | 11 |
| f2 | without | 18,238 | 44,773 | 3,981 | 6 |
| f2 | with | 31,384 | 85,809 | 14,111 | 8 |
| o1 | without | 27,909 | 44,444 | 11,070 | 8 |
| o1 | with | 37,720 | 69,459 | 20,885 | 9 |
| o2 | without | 24,904 | 95,075 | 8,693 | 10 |
| o2 | with | 32,901 | 64,915 | 16,682 | 7 |
| w1 | without | 23,507 | 46,456 | 5,353 | 6 |
| w1 | with | 33,192 | 69,091 | 10,863 | 8 |
| w2 | without | 20,944 | 73,819 | 4,603 | 8 |
| w2 | with | 25,693 | 65,989 | 6,582 | 7 |

Whole pilot: 339,442 input not from cache, 821,262 input from cache, 133,189 output; 1,293,893 in
all, plus about 80,000 for seven small calibration and description-cost calls. Under the 1.5M limit.

A run with a skill costs more, because the session writes more tests and reports per row. For
`failure-paths`: 55,811 tokens without (input not from cache plus output, four runs) against 105,319
with, so about 12,000 more per job (+89 %); counting cache reads, 145,540 against 307,604. For the
two dropped drafts the extra cost bought nothing.

## Limits

- Two runs per cell. The failure-paths difference is consistent across both runs and both tasks,
  but it is a go/no-go signal, not an effect size.
- The author of the skills wrote the tasks and checks from the same review findings, so the kept
  skill was tested on what it was written for. Whether it helps on real jobs is what the feedback
  loop in `docs/agents/dev-skills.md` has to show.
- Small new fixtures, one model, one day, macOS (see the `flock` artifact).
- The with-arm was told to read a file; a real dispatch must do the same, or the skill does nothing.
