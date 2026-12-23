# Permissions: what Cimcime can touch, and how to keep it small

Cimcime is a set of Claude Code agents. Everything it does on your computer goes through Claude Code,
so Claude Code's permission system is what protects you. This page explains it in plain language.

## Start it so that Claude asks first

Start Cimcime with `claude --permission-mode manual --agent cimcime`. Without `--permission-mode manual`,
Claude Code 2.1.283 and newer starts in **auto mode**: a program, not you, decides about most commands. The
line under the input box shows the mode; `Shift+Tab` changes it. Everything below assumes `manual mode on`.

In this mode Claude Code **asks you before every command it runs and every file it changes**.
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

- **Allowed without asking:** `gh auth status` (exactly that, no flags) and the read-only `cimcime`
  subcommands `doctor`, `get-phase`, `phase-check`, `category-status`, `get-topic`, `recent-messages`,
  `recent-decisions`, `recent-delegations`, `unanswered-messages`, also in their
  `uv run python -m cimcime.cli ...` form. Those subcommands only read, but `uv run` may first sync
  the project environment (install or update packages in `.venv`) before running them.
  There are no `git` rules on purpose: Claude Code already runs plain read-only `git status`, `git log`
  and `git diff` without asking, and a `git log` prefix rule would also approve
  `git log --output=<file>`, which writes a file.
- **Blocked in their usual form (deny list), even if you said yes before:** spending money or
  deploying (`terraform apply/destroy`, `kubectl apply/delete`, `helm install/upgrade`, `aws`, `gcloud`,
  `az`, `stripe`, `fly deploy`, `vercel --prod`), publishing to package registries (`npm publish`,
  `twine upload`, `uv publish`, `docker push`, `gh release create`), wiping large folders
  (`rm -rf /...`, `rm -rf ~...`, `Remove-Item -Recurse -Force`), and getting admin rights or changing
  Windows settings (`Start-Process -Verb RunAs`, `runas`, `Set-ExecutionPolicy`, `reg add`, `reg delete`).
  Each rule exists for both of Claude Code's shells, Bash and (on Windows) PowerShell.
- Everything else Claude asks you about first.

**The deny list is a best-effort guardrail against mistakes, not a security boundary.** Its rules are
text patterns, so other spellings of the same command get through to the normal ask-first question
instead of being blocked, for example `rm -fr`, `rm -r -f`, `rm -rf "$HOME"`, `Remove-Item -r -fo`,
the aliases `ri`/`rm`/`del`/`rd /s /q`, `cmd /c ...`, `bash -c '...'`, a full path such as
`/usr/bin/aws`, `terraform -chdir=x apply`, a cloud CLI wrapped in `powershell -Command "..."`, and
possibly different upper/lower case in PowerShell. Read what Claude asks before you say yes.

Note that the wipe rules have no exceptions for "safe" folders: `Remove-Item -Recurse -Force` is
refused for every folder, including a project's own `.venv` or `node_modules`, and so is `rm -rf` with
a path starting at `/` or `~`. To delete such a folder, use Finder/Explorer yourself, or run the
command in your own terminal.

The other direction also happens: the Windows rules (`Remove-Item`, `Start-Process`,
`Set-ExecutionPolicy`, `reg`, `runas`) match those words anywhere in a command, so a harmless command
that only mentions them, such as `grep Set-ExecutionPolicy install.ps1` or a message that quotes
`reg add`, is also refused with a "denied" message. That is the deny list working as designed, not
Cimcime being broken; the program rules (`aws`, `az`, `stripe`, ...) only match at the start of a
command, so merely mentioning them is fine.

A test (`tests/test_project_settings.py`) fails if a broad rule such as bare `Bash`, `PowerShell`,
`Write`, `Edit` or an `mcp__*` wildcard is ever added to this file, if an allow rule would approve a
file-writing flag such as `git log --output=<file>`, or if a deny rule loses its PowerShell twin.

## Windows: there is no "Full Disk Access" switch

On a Mac, apps must be granted Full Disk Access before they can read some folders. **Windows has no
such switch.** Any program you start, Claude Code included, can read and change every file your
Windows user account can. So the protection on Windows comes from three things:

1. **Not pre-approving broad tools.** Keep the narrow settings above and Claude Code's ask-first
   mode. Don't add `Bash`, `Write` or `Edit` to an allow list.
2. **A standard (non-administrator) user account.** Run PowerShell and Claude normally, never with
   "Run as Administrator". Then Claude cannot change Windows itself or other users' files. For more
   separation you can:
   - create a **separate Windows user** just for Cimcime, so it cannot see your personal files, or
   - run it inside **WSL** (Linux inside Windows) or **Windows Sandbox** (a throwaway Windows that is
     wiped when closed; Windows Pro/Enterprise only).
3. **The deny list** above, which blocks the usual forms of spend, deploy and destructive commands.

These are guardrails against mistakes, not a security boundary against a determined attacker. Don't
keep secrets you can't afford to leak on the same account.

During the first-time setup ([WINDOWS-SETUP.md](WINDOWS-SETUP.md)) Claude is started outside this
folder, so neither this deny list nor the project's `CLAUDE.md` applies yet. The guide's own rules and
Claude Code's ask-first mode (`--permission-mode manual`) are the guard for those steps, and the guide is fetched from this
repository's `master` branch, so it is only as trustworthy as the people who can change that branch.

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
