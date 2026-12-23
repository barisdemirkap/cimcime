# Setup notes: known issues and hardening

Lessons from running Cimcime always-on. Each item is something that actually went wrong or was added because of it.

## Unattended restart gets stuck on a permission dialog
After a power cut the Mac booted, but the session stayed offline until someone clicked an OS permission dialog (a Homebrew-related one on macOS).
- Do a deliberate first run after install and grant every OS permission prompt once (Terminal/launchd, Homebrew-installed tools, Full Disk Access if you use it).
- The watchdog now alerts when a permission prompt is on screen, even when no unanswered message is logged. Keep `cimcime service` installed so it runs.
- Planned: a boot-stall alert so a machine that never came back is reported.

## Always-on session and message recovery
- Every Telegram message is logged; a restarted session runs `unanswered-messages` first and answers anything missed. Do not delete the message log between restarts.
- One Telegram bot token can be polled by one session only.

## Approval gates are enforced for agent shell commands
Install the `PreToolUse` hook from `docs/approval-hook.md` and confirm with `cimcime doctor`. It is a guard against model mistakes, not a security boundary.

## Machine hygiene checks
`cimcime doctor` also checks disk encryption (FileVault/LUKS) and that private files (logs, secrets) have private permissions. Fix any FAIL before relying on the install.

## Agent model hook
Optional: the hook that picks a model for every Agent call. Commands for macOS, Linux and Windows, and what happens
when it cannot run: [model-selector.md](model-selector.md). `cimcime doctor` tries the registered command.

## Your data
`cimcime export-data` and `cimcime delete-data` export or erase the private message/decision logs.

## Downloading files through Chrome
Chrome silently blocks a second automatic download from the same tab: the site says "Thanks for downloading", but no file
arrives (2026-12-22). Open a new tab for each file, press Download with a real mouse click (a click made by JavaScript did
nothing), then check on disk that the file exists, with its size and SHA-256, before saying it is there. A file moved out of
`~/Downloads` shows as "deleted" in Chrome's list, so copy it, or tell the user first. Every download still needs the
user's permission.

## Usage limits
Use `cimcime usage-check` rather than any cached number; stale data (older than 15 minutes) is reported as `unknown`, and large jobs should wait for a fresh reading.

## The project owner's own settings (other users can skip this section)

Only the optional Telegram reply hook below is useful to other users (README, "Telegram").

### Owner-only settings live in settings.local.json (action needed before merging the least-privilege change)
The shared `.claude/settings.json` is least-privilege for every user (see [PERMISSIONS.md](PERMISSIONS.md)).
Everything specific to the owner's always-on Mac moved to `.claude/settings.owner.example.json`:
`Bash(launchctl:*)`, the actions-runner `svc.sh` rules, `mcp__claude-in-chrome__*`, and the
`PostToolUse` hook that logs Telegram replies (it calls `python3`).

The owner must copy that file to `.claude/settings.local.json` in **every checkout the live session
runs from** (including the self-hosted runner's deploy checkout) **before** the change merges.
Without it the Telegram reply hook stops: outbound replies are no longer logged, and the watchdog
reports every answered message as unanswered. `.claude/settings.local.json` is gitignored, and the
deploy job syncs the workspace in place with `scripts/ci-sync-workspace.sh`, so the file survives
deploys; every other workflow checks out under `RUNNER_TEMP` and never touches this checkout. (`actions/checkout` with `clean: false` was not enough: when an agent worktree held a branch
it deleted and re-cloned the whole workspace, which removed this file twice on 2026-12-07.)

```sh
cp .claude/settings.owner.example.json .claude/settings.local.json   # merge by hand if one exists
cimcime doctor   # "telegram reply log hook" must say installed
```

`scripts/apply-permissions.sh` is the owner's **always-on profile, not for normal users**: it
pre-approves bare `Bash`, `Write`, `Edit` and more in `~/.claude/settings.json` for every session on
the machine. Run it only on a dedicated machine or account.
