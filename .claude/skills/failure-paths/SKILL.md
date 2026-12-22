---
name: failure-paths
description: Checklist for code that reads state it did not just write - files, timestamps, env settings, sensor frames, API replies - or that deletes, schedules or restarts. Use for monitors, backup/prune jobs, state files, timers and watchdogs; when dispatching a worker for one, tell it to read this file first.
---

# Failure paths

Version 1, 2026-12-22. Stack: Python 3.11 services and CLIs, SQLite, JSON state files, launchd and
systemd jobs. Each row is a mistake a review of ours found in merged or reviewed work.

## When to use

The code decides something from a file, a clock, an environment variable or another program's
output; or it deletes, prunes, schedules, sleeps or restarts. Typical jobs: health checks, backup
checks, usage or state files, wake timers, watchdogs, readers of sensor or transcript data.

## Checklist

Work through every row. For each row that applies, write a test that fails without the fix. In your
report, list each row as done (name the test), or not applicable (say why).

1. **"Exists and is recent" is not "good".** Before a file counts as healthy, open it and check the
   content: size above zero, parses, and for SQLite `PRAGMA integrity_check` returns `ok` (open
   read-only). Test with an empty file, random bytes and a file cut in half.
2. **A time from outside is checked against now.** A timestamp in the future, or further away than
   the domain allows, is wrong data: treat it as not ok, or cap it at a stated maximum. Never sleep
   or wait until an unchecked time. Compare aware UTC datetimes only. Test: far future, far past,
   exactly at the limit.
3. **Stored state is input.** A state file can be missing, empty, half written, valid JSON of the
   wrong shape, or carry `null`, text or NaN where a number belongs. Each of these leads to the
   stated safe default, never to an exception in a loop that must keep running. Test each one.
4. **State is replaced, never rewritten in place.** Write to a temporary file in the same directory,
   flush and `os.fsync`, then `os.replace` onto the target; remove the temporary file on failure.
   A failed write leaves the old state readable. Test: a reader running during many writes never
   sees a partial file; a write that raises keeps the previous content.
5. **A number that controls deletion is validated before anything is deleted.** Keep counts,
   retention days and limits from env or arguments: reject zero, negative, empty and non-numeric
   values with a clear error, and delete nothing. Test that the files are still there.
6. **Nothing and missing are cases.** Empty directory, missing directory, no rows, first run: a
   stated result, no traceback.
7. **An all-default reading is suspect.** All zeros, all 0xFF, an empty list where data is expected:
   decide whether it is valid data or a failed read, and say so in code.
8. **Failure is visible and the loop survives.** One bad item is logged with its cause and skipped;
   the exit code or status shows it. After a crash and restart the job neither repeats a finished
   action nor leaves one half done: make the step idempotent or record progress with row 4.
9. **Tests use an injected clock and exact boundaries.** Pass `now` in; no `sleep`-based timing
   tests. Test the value just below, at and just above each limit.

## Feedback

A review finding in this area that no row would have caught becomes a new row with a test task
(`docs/agents/dev-skills.md`, "Feedback loop"). A row with no finding for six months is a candidate
for removal.

## Sources

- Python docs: `os.replace`, `os.fsync`, `tempfile`, `datetime` (aware and naive objects) -
  <https://docs.python.org/3/library/os.html#os.replace>
- SQLite docs: `PRAGMA integrity_check` - <https://www.sqlite.org/pragma.html#pragma_integrity_check>;
  How To Corrupt An SQLite Database File - <https://www.sqlite.org/howtocorrupt.html>
- Our reviews: PR reviews of this repo and of the field project, 2026-11 to 2026-12 (private).
