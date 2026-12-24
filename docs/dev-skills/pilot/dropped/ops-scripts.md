> **Dropped draft, not a skill.** Tested in the 2026-12-22 pilot and not shipped (no benefit: 25/26 planted criterion-runs without it (the one failure was a macOS artifact), 26/26 with it; see
> `../results.md`). Kept so the pilot can be re-run. It is not under `.claude/skills/` and costs no tokens.

# Ops scripts

Version 1, 2026-12-22. Stack: bash on Raspberry Pi OS, Debian VMs and macOS; systemd and launchd;
git checkouts updated in place; GitHub Actions on our own runner. Each row is a mistake a review of
ours found in merged or reviewed work.

## When to use

You write or change a shell script that stops, starts, copies over, deletes or updates something on
a machine that is in use, or a workflow file under `.github/workflows/`.

## Checklist

Work through every row. Test the script against fakes (a fake `systemctl` on `PATH`, a temporary
data directory, a throwaway git repository), including the failing cases. In your report, list each
row as done (name the test or the command you ran), or not applicable (say why).

1. **Start with `set -euo pipefail`, and never hide a failure.** No `|| true`, `2>/dev/null` or
   `; exit 0` on a step whose failure matters. If a step may fail, handle that case by name and say
   what happened. A cron or timer script exits non-zero when it did not do its job.
2. **Check everything before changing anything.** Arguments present, files exist and are sound,
   directory is a checkout, tools are installed: all of it before the first stop, delete or copy.
   For a database file: size above zero and `sqlite3 "$f" 'PRAGMA integrity_check;'` prints `ok`.
3. **A stopped service is started again on every exit path.** Right after a successful stop, set
   `trap '<start the service>' EXIT` (or an explicit cleanup function), so a failed copy does not
   leave the system down. If the stop itself fails, change nothing and exit non-zero. The exit
   status of the final start is the exit status of the script.
4. **Keep an undo copy before overwriting.** Copy the file you are about to replace to a dated name
   next to it, print that path, and replace by copy-to-temporary then `mv` in the same directory.
5. **Quote every expansion.** `"$VAR"`, `"$@"`, `"$(cmd)"`; test with a path that contains a space.
6. **Safe to run twice.** A second run after success changes nothing and restarts nothing; a run
   after a half-finished one completes it or refuses with a clear message.
7. **`--dry-run` prints the plan and touches nothing**, when the script changes data.
8. **Updating a checkout: fetch, compare, fast-forward only.** `git fetch`, compare `HEAD` with the
   remote ref, `git merge --ff-only`; local edits or a diverged branch are an error with a non-zero
   exit, never a silent "no change". Restart only when the commit changed, and only after the
   update succeeded.
9. **Workflows run on our runner.** Every job has `runs-on: self-hosted` (owner rule; hosted runners
   are not used). On a persistent runner, do not assume a clean workspace, and do not print secrets.

## Feedback

A review finding in this area that no row would have caught becomes a new row with a test task
(`docs/agents/dev-skills.md`, "Feedback loop"). A row with no finding for six months is a candidate
for removal.

## Sources

- Bash Reference Manual: The Set Builtin; Bourne Shell Builtins (`trap`) -
  <https://www.gnu.org/software/bash/manual/bash.html#The-Set-Builtin>
- Git docs: `git-merge` (`--ff-only`), `git-fetch` - <https://git-scm.com/docs/git-merge>
- systemd docs: `systemctl` - <https://www.freedesktop.org/software/systemd/man/latest/systemctl.html>
- GitHub Docs: Self-hosted runners; Workflow syntax (`runs-on`) -
  <https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax>
- SQLite docs: `PRAGMA integrity_check` - <https://www.sqlite.org/pragma.html#pragma_integrity_check>
- Our reviews: backup/restore and deploy script reviews of the field project, and this repo's
  2026-12-08 postmortem (private).
