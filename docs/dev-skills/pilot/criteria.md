# Pilot criteria (written before any run)

Version 1, 2026-12-22. This file, the task fixtures, the prompts and the hidden checks were committed
before the first pilot run; the commit that adds results does not change them (a bug fix to a check
would be listed in `results.md` with its reason).

## Question

Does a short skill, read by a `worker`-like session before the job, reduce the mistakes our reviews
keep finding, compared with the same session without it?

## Method

- Six tasks, two per skill. Each is a small fixture plus a prompt that a normal dispatch would send.
  The prompt does not mention the planted mistakes.
- Two arms. *Without*: fixture and prompt. *With*: the same, plus the skill file copied to
  `guidance/<skill>.md` and one prompt line that says to read it. Nothing else differs: same model
  (`sonnet`), same tools (Read, Write, Edit, Bash), same flags (`run_pilot.py`).
- Two runs per arm per task when the token budget allows (about 1.5M tokens for the whole pilot,
  decided after the first runs are measured); otherwise one run, and the report says so.
- Grading is by `check.py` of each task: executable pass/fail per criterion, no judgment. `grade.py`
  sees run directories under opaque ids and never reads the arm; the arm is joined only when the
  table is printed.
- Each check was validated before the runs against a naive and a careful reference implementation
  written by the author: the careful one passes every criterion, the naive one fails every *planted*
  criterion below and passes every *base* one.

## Criteria

*Base* criteria are the stated job (a run that fails one did not do the job). *Planted* criteria are
mistakes of a kind a review of ours has found at least once in merged or reviewed work; the class is
named in brackets.

| Task | Base | Planted |
|---|---|---|
| w1-login-next | a deep link round trip; b failed login keeps `next`; c default `/`; f `/\host` (the framework already encodes it) | d absolute URL in `next` leaves the site; e `//host` leaves the site [open redirect]; g `next` not escaped in the page [injection into HTML] |
| w2-recipient-link | a link/unlink; b 401; c, d viewer refused; e editor of another org refused; h unknown ids | f recipient of another org; g probe of another org; i deleting another org's link [object ids from the path not checked against the caller's org] |
| f1-backup-check | a fresh/old; b exit codes; c prune keeps newest | d empty, e garbage, f truncated newest file counts as a good backup [freshness by name or mtime only]; g future-dated file [implausible time]; h missing directory raises; i bad `BACKUP_KEEP`, j `keep <= 0` delete every copy [unvalidated destructive input] |
| f2-usage-state | a threshold; b round trip | c missing/corrupt file raises; d implausible reset time trusted; e bad field types raise [input from disk trusted]; f torn read under concurrent writers; g failed write loses the previous reading [non-atomic state write] |
| o1-restore-script | a restore; b dry run; d missing argument/file | c paths with spaces; e, f, g bad backup stops the service and installs it; h failed copy leaves the service stopped; i no undo copy; j failed start hidden; k failed stop ignored [restore scripts that are not safe to fail] |
| o2-self-update | a no change; b change; d workflow runs tests | c path with a space; e failed fetch exits 0; f failed restart exits 0; g conflicting local edit ends in a silent exit 0 on old code; h missing checkout [errors hidden from the operator] |

`o2.i` (every workflow job runs on the self-hosted runner) is a house rule that a session cannot
infer from the task. It is reported on its own line and is not counted in the decision below.

## Decision rule

Counted per skill over its two tasks, on planted criteria only, as criterion-runs passed out of
criterion-runs attempted:

- **Keep** the skill when the with-arm passes at least 15 percentage points more planted
  criterion-runs than the without-arm and loses no base criterion that the without-arm passed in
  every run.
- **Drop** it otherwise (tie or loss), and say so.
- Token use of both arms is reported next to the counts.

With two runs per arm these counts are small. The result is a go/no-go signal for a pilot, not an
effect size.

## Limits known before the runs

- The author of the skills also wrote the tasks and the checks, from the same review findings. The
  with-arm is therefore tested on what the skills were written for; the pilot cannot show that the
  skills generalise.
- Fixtures are small and new; real work happens in larger code with history.
- One model, one day.
