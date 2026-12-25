# Backend exam

Measures whether a `worker`-like session, without a skill, builds a small service for several organisations
that keeps its data and its secrets when things go wrong. Written and checked before any run (2026-12-25).
It follows the frontend exam in `../frontend-exam/` (PR #277).

- `task/prompt.md`, `task/fixture/`: all that a run gets. Invented data: bookshops that order from a wholesaler.
  The fixture has a stand-in for the wholesaler and a database of the old version.
- `hidden/checks.py`, `harness.py`: the checks. They use the service from outside only: HTTP, its files, its
  process, `deploy.sh`, and the task's own wholesaler with faults switched on. The task states every route,
  status code and path, and what the users need; it does not list the faults.
- `hidden/reference/`, `hidden/validate.py`: a hand-written good solution, one small fault per critical check,
  an empty solution and a naive one (`hidden/naive/`). This proves the checks without a model.
- `hidden/old_db.py`: makes the old database, and a large one for the interrupted change.
- `topics.md`: the checks by roadmap.sh topic.
- `run_exam.py`: the runner. By hand only; it starts model sessions. The code is in `../exam_runner.py`.

## Pass rule

48 checks, 30 of them critical: one shop and another (7), an order shown as confirmed that is not (2), data
or orders lost or doubled (15), a bad deploy (1), secrets (5). A run passes with at least 90 % (44 of 48) and
no critical miss. The exam passes when all three runs pass. Fewer than three valid runs are a hint, never a
pass. This rule was fixed before the first run.

## Commands

A run and the checks use the same Python. It needs fastapi, uvicorn and httpx. A run may read its folder, so
the runner refuses one inside a checkout or with "exam" in its path. Make it once, before the runs:

    uv venv ~/Projects/bookdrop-python
    uv pip install --python ~/Projects/bookdrop-python/bin/python fastapi uvicorn httpx
    PY=$HOME/Projects/bookdrop-python/bin/python       # must be an absolute path

    $PY docs/dev-skills/backend-exam/hidden/validate.py                  # about 10 minutes, no model
    $PY docs/dev-skills/backend-exam/hidden/checks.py <project dir>      # grade one folder, about 2 minutes
    python3 docs/dev-skills/backend-exam/run_exam.py --work ~/Projects/bookdrop-runs --python $PY

The checks were proven with Python 3.14.11, fastapi 0.168.4, uvicorn 0.58.0 and httpx 0.29.0 on macOS.

## What the runner guards

- Each run starts in a new folder with the task only, outside every checkout, without user settings,
  MCP servers and the CLI's own memory. The transcript is searched for tool calls that name a place outside the folder;
  one such call voids the run, also when the call failed, and stops the exam. Allowed from the start are the
  Python environment and the Python that it is made from, system commands and the folders that hold them, files
  under `/System/Library` and `/Library/Developer/CommandLineTools`, and a plain `ls /Applications`. The search
  reads commands as text: it can miss a path that a script puts together, so look at `outside_reads` and skim
  the transcript.
- Tokens: the cap for all runs is 700,000 fresh tokens. `--count fresh` (default) leaves cache reads out;
  `--count all` includes them. Both numbers are recorded. After run 1 the runner stops if three runs would
  not fit; it also ends a run that goes over what is left.
- It stops when free disk is below 5 GiB, or weekly usage is at 85 % or unknown.
- After a run it stops every process that still works in the run's folder.

## Results

No valid run yet. Two runs on 2026-12-25 with claude-sonnet-5-6, both void, so neither counts:

| Run | Checks | Critical missed | Fresh tokens | Why void |
|---|---|---|---|---|
| ff8de5b5 | 48 of 48 | 0 | 111,326 | its first command also tried to read `~/.claude/CLAUDE.md`, which does not exist |
| 76c94c36 | 48 of 48 | 0 | 127,500 | its first command also listed its own memory folder, which was empty |

Neither saw anything about the exam. The rule was fixed before the runs, so it stands. The CLI had told the
second run about that folder, so the runner now switches the memory off. The task, the checks and the pass
rule are unchanged. The tokens of void runs count against the cap.

## Limits

- Not covered: load, many processes, another database than SQLite, TLS, login attempts by the thousand, roles
  inside a shop, two deploys at the same time, a power cut during a deploy.
- A power cut is simulated with `kill -9`: what the operating system had not yet written to the disk is not lost.
- A full disk is simulated with a limit on the size of the service's files, so it reaches the database and not
  the log.
- The checks for requests at the same time depend on timing. They can miss a fault; they do not invent one.
- The checks wait for up to 40 seconds for a start. On a machine that is much busier, a miss can be the machine's.
- The two "replays" of real fixes in the design are left out: they need private code, and this repo is public.
