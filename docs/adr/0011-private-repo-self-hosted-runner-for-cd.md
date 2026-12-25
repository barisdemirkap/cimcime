---
status: accepted
---

# Repo is private; a self-hosted runner on the Mac Mini handles continuous deployment, triggered only by push to main

This repo was switched from public to private specifically to run a GitHub Actions
self-hosted runner on the Mac Mini safely. Self-hosted runners on public repos are a known
risk: anyone could fork the repo and open a pull request whose workflow run executes
arbitrary code on the runner's host — in this case, the same physical machine holding the
Telegram bot token and running Cimcime itself. Going private removes that attack surface.

As a second, independent layer of defense (not a substitute for going private, in case
visibility ever changes back): the self-hosted deploy workflow (`.github/workflows/
deploy.yml`) is triggered only by `push` to `main`, never `pull_request`. Pushing to `main`
already requires repo write access, so only people who could already push directly can change
the live service. This layer covers the deploy only: `tests.yml` also runs on the self-hosted
runner and is triggered by `pull_request` (see the updates below), so keeping the repo private is
what keeps strangers' code off the Mac Mini.

The deploy job uses the runner's own checkout under `~/actions-runner/_work/`, separate from the user's
manually-managed working clone — the standard GitHub Actions pattern, chosen over having CI
operate on the user's own clone to avoid any risk of CI clobbering uncommitted local changes.
`scripts/install_telegram_launchd.sh` needed no changes to support this: it already derives
the repo path from wherever it's invoked from, so running it from the runner's checkout
naturally points the `launchd` service at that checkout instead.

The runner process is itself a launchd service (`svc.sh install`), otherwise it stays offline after a
reboot and deploys silently stop. Because the Telegram session then runs from the runner's checkout,
its Claude permissions must be in the committed `.claude/settings.json`, not `settings.local.json`.

## Considered options

- Keep the repo public, restrict the self-hosted job to `push`-only (same trigger
  restriction, without changing visibility) — rejected as the sole safeguard: it's a real
  mitigation, but going private removes the risk at its source rather than relying on a
  workflow-file convention nobody is forced to respect later.
- Run the deploy job against the user's existing working clone instead of a separate runner
  checkout — rejected: creates two copies of the repo to keep straight on one machine, for no
  real benefit over the standard pattern.

## Update (decision 913/914): self-hosted-only CI

Every GitHub Actions job in the owner's repos, including `tests.yml`, now runs on the self-hosted
runner (`runs-on: self-hosted`); never GitHub-hosted ubuntu/macos/windows, because the included
hosted minutes are exhausted. The earlier statement that `tests.yml` stays on hosted runners no longer
holds. `tests.yml` is a single macOS job; the Windows-only parse of `install.ps1` was dropped
(`pwsh` is not installed on the runner). A repo needs its own runner registered on the Mac before its
workflows can run.

## Update (2026-12-22, PR #262): only the deploy job touches the live checkout

The runner's workspace is the running service's checkout, and since the update above every other
workflow used it too. Now only `deploy.yml` moves it (`scripts/ci-sync-workspace.sh`, in place);
it also still runs the test suite there. `tests.yml` and `publish-cimcime.yml` check out under
`RUNNER_TEMP` and remove it afterwards. `update-claude-code.yml` checks out nothing: it upgrades the
packages and may reinstall the service from the live checkout as the last deploy left it, so besides a push
to `main` its daily run can also restart the service (when, see the next update). `tests/test_ci_isolation.py` enforces this. It
separates checkouts, not privileges: a pull request's tests still run as the owner's user on the
same machine.

## Update (2026-12-25): the daily update asks the restart guard too

A restart kills the session's turn and its background agents. `deploy.yml` therefore asks
`src/cimcime/deploy_guard.py` (`cimcime deploy-restart`) whether to restart; the daily update did not, and on
2026-12-25 it killed five agents with nothing upgraded. It now records the versions of claude and of the
installed plugins before the upgrades and asks the same guard afterwards (`cimcime update-restart`):

| State | Answer |
|---|---|
| service down | restart |
| no version changed | no restart |
| changed, no background work | restart |
| changed, background work running | no restart; one queue item asks the session to restart when idle, shared with deploys |
| versions unreadable | counts as changed, like a deploy whose diff cannot be read |
| the guard itself fails | no restart (unlike `deploy.yml`): the old version still works, and the next daily run decides again |

The record is deleted after the decision, so an upgrade in a run that was cut off is seen by the next run.
`service verify` always runs: without a restart it checks that the session already running is alive.
