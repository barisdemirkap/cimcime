# Frontend exam

Measures whether a `worker`-like session, without a skill, builds a small installable web app that holds
up on a phone. Written and checked before any run (2026-12-24). It follows the skills pilot in
`docs/dev-skills/pilot/` (PR #260).

- `task/prompt.md`, `task/fixture/`: all that a run gets. Invented data.
- `hidden/checks.py`, `harness.py`, `probes.js`: the checks, in a headless browser, against the task's own
  server with faults switched on (no connection, slow or lost answers, 500s, a wrong phone clock).
  The task does not mention them.
- `hidden/reference/`, `hidden/validate.py`: a hand-written good solution, one small fault per critical
  check, and an empty page. This proves the checks without a model.
- `topics.md`: the checks by roadmap.sh topic.
- `run_exam.py`: the runner. By hand only; it starts model sessions. Since 2026-12-25 it shares its code with
  the backend exam (`../exam_runner.py`).

## Pass rule

42 checks, 18 of them critical: stale data shown as healthy (7), unusable controls (3), content off
screen (2), data loss (6). A run passes with at least 90 % (38 of 42) and no critical miss. The exam
passes when all three runs pass. Fewer than three valid runs are a hint, never a pass.

## Commands

The checks need a Python with `playwright` and its headless Chromium already on the machine.

    PY=~/Projects/carmack-game-agents/.venv/bin/python     # playwright 1.66.0, Chromium 160
    $PY docs/dev-skills/frontend-exam/hidden/validate.py               # about 8 minutes, no model
    $PY docs/dev-skills/frontend-exam/hidden/checks.py <public dir>    # grade one folder
    python3 docs/dev-skills/frontend-exam/run_exam.py --work ~/Projects/coldroom-runs --python $PY

## What the runner guards

- Each run starts in a new folder with the task only, outside every checkout, without user settings and
  without MCP servers. The transcript is searched for tool calls that name a place outside the folder;
  one such call voids the run, also when the call failed, and stops the exam. Allowed are system
  commands and the folders that hold them, files and programs under `/System/Library` and `/Library/Developer/CommandLineTools`, and a plain `ls /Applications`. The search reads commands
  as text: it can miss a path that a script puts together, so look at `outside_reads` and skim the
  transcript.
- Tokens: the cap for all runs is 650,000 (0.8M less 0.15M for writing). After run 1 the runner stops if
  three runs would not fit; it also ends a run that goes over what is left. `--count all` (default)
  includes cache reads, as the estimate of 0.16M per run did; `--count fresh` leaves them out. Both
  numbers are recorded.
- It stops when free disk is below 5 GiB, or weekly usage is at 85 % or unknown.

## Results (2026-12-24): passed, so no frontend skill is written

| Run | Model | Checks | Critical missed | Fresh tokens | All tokens | Counts |
| --- | --- | --- | --- | --- | --- | --- |
| cb9292f7 | Sonnet 5.6 | 41/42 | 1, a fault of the check | 116,874 | about 388,000 | no: read outside its folder |
| 11a6b905 | Sonnet 5.6 | 41/42 | 0 | 124,859 | 741,498 | no: read outside its folder |
| e170da92 | Sonnet 5.6 | 42/42 | 0 | 133,197 | 780,326 | yes |
| 89c8349f | Sonnet 5.6 | 42/42 | 0 | 94,446 | 263,725 | yes |
| 3b5f98b4 | Sonnet 5.6 | 42/42 | 0 | 130,606 | 779,786 | yes |

- Between the runs the exam itself was corrected: two checks did not type a name before they acknowledged an alarm, and the
  void rule refused harmless system places (a macOS script tool, a list of programs, a Swift header). The task text did not change.
- The transcripts of the three counted runs were also searched by hand: no mention of the checks, of earlier runs or of each other.
- Every counted run had full marks, so this exam cannot tell good from better. It is one task with one model, and it names
  the faults' areas in its prompt. A fault found again in reviews of real work overrides the pass.
- The cap counted fresh tokens (599,982 of 650,000 over all five runs). With cache reads the five runs used about 2.95M.

## Limits

- The checks find elements by the `data-testid` names in the prompt. A run that ignores the names fails.
- Only Chromium is used. Installing on a real phone, a real screen reader and Safari are not covered.
- Visual quality is not graded.
