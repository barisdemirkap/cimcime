# Permissions: what Cimcime can touch, and how to keep it small

Cimcime is a set of Claude Code agents. Everything it does on your computer goes through Claude Code,
so Claude Code's permission system is what protects you. This page explains it in plain language.

## The default: Claude asks first

In its default mode Claude Code **asks you before every command it runs and every file it changes**.
Reading files in the project folder and a short list of harmless commands are the exceptions. When it
asks, you can answer yes once, yes and don't ask again for this kind of command, or no.

- Answer "yes" once when in doubt.
- Use "don't ask again" only for commands that clearly just read information (for example
  `git status`). Each "don't ask again" is saved and widens what Claude may do without you.
- Don't start Claude with `--dangerously-skip-permissions` or switch to a mode that skips the questions
  unless the computer has nothing on it you would mind losing.

## What this repository pre-approves

The shipped [`.claude/settings.json`](../.claude/settings.json) applies to everyone who opens Claude
Code in this folder. It is deliberately narrow:

- **Allowed without asking:** read-only commands only: `git status`, `git log`, `git diff`,
  `gh auth status`, `cimcime doctor`, and the read-only `cimcime` subcommands `get-phase`,
  `phase-check`, `category-status`, `get-topic`, `recent-messages`, `recent-decisions`,
  `recent-delegations`, `unanswered-messages`.
- **Always blocked (deny list), even if you said yes before:** spending money or deploying
  (`terraform apply/destroy`, `kubectl apply/delete`, `helm install/upgrade`, `aws`, `gcloud`, `az`,
  `stripe`, `fly deploy`, `vercel --prod`), publishing to package registries (`npm publish`,
  `twine upload`, `uv publish`, `docker push`, `gh release create`), wiping large folders
  (`rm -rf /...`, `rm -rf ~...`, `Remove-Item -Recurse -Force`), and getting admin rights or changing
  Windows settings (`Start-Process -Verb RunAs`, `runas`, `Set-ExecutionPolicy`, `reg add`, `reg delete`).
- Everything else Claude asks you about first.

A test (`tests/test_project_settings.py`) fails if a broad rule such as bare `Bash`, `Write`, `Edit` or an
`mcp__*` wildcard is ever added to this file.

## Windows: there is no "Full Disk Access" switch

On a Mac, apps must be granted Full Disk Access before they can read some folders. **Windows has no
such switch.** Any program you start, Claude Code included, can read and change every file your
Windows user account can. So the protection on Windows comes from three things:

1. **Not pre-approving broad tools.** Keep the narrow settings above and Claude Code's ask-first
   default. Don't add `Bash`, `Write` or `Edit` to an allow list.
2. **A standard (non-administrator) user account.** Run PowerShell and Claude normally, never with
   "Run as Administrator". Then Claude cannot change Windows itself or other users' files. For more
   separation you can:
   - create a **separate Windows user** just for Cimcime, so it cannot see your personal files, or
   - run it inside **WSL** (Linux inside Windows) or **Windows Sandbox** (a throwaway Windows that is
     wiped when closed; Windows Pro/Enterprise only).
3. **The deny list** above, which blocks spend, deploy and destructive commands outright.

These are guardrails against mistakes, not a security boundary against a determined attacker. Don't
keep secrets you can't afford to leak on the same account.

## Approval gates on top

Separately from Claude Code's permissions, Cimcime's agents follow three approval gates (ADR-0001):
production deploys, real messages to third parties, and real spend or account changes always ask you
first. You can enforce them on shell commands with the hook in [approval-hook.md](approval-hook.md).

## The owner's always-on profile (not for normal users)

The project owner runs Cimcime unattended on a dedicated Mac. That setup uses:

- `scripts/apply-permissions.sh`, the **owner always-on profile**: it pre-approves bare `Bash`, `Write`,
  `Edit`, web access and more for every Claude session on the machine. **Do not run it** on a computer
  you use for anything else.
- `.claude/settings.owner.example.json`, copied to the gitignored `.claude/settings.local.json`:
  macOS service control (`launchctl`), the CI runner, the Chrome extension and the Telegram reply
  logging hook. See [SETUP-NOTES.md](SETUP-NOTES.md).

Your own per-machine additions also belong in `.claude/settings.local.json`, which is never committed.
