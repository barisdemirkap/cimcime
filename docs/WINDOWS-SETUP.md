# Windows setup, guided by Claude

This guide sets up Cimcime on Windows 10 (version 1809 or newer) or 11 for someone who is not a developer. It is written
**for Claude Code to follow together with the user**, one step at a time, and people can read it too.

**Not yet tried on a real Windows computer.** We have no record of anyone running the steps below on
Windows, and the automated tests run only on macOS. If a step behaves differently, stop and report it.

How a new user starts:

1. Open **PowerShell** from the Start menu. A normal window, **not** "Run as Administrator".
2. Install Git, then Claude Code, from their official sources. Claude Code itself runs without Git
   (it falls back to PowerShell), but this guide's steps need Git and Git Bash:
   ```powershell
   winget install --id Git.Git -e --source winget
   irm https://claude.ai/install.ps1 | iex
   ```
3. Close PowerShell, open a new window, type `claude --permission-mode manual` and sign in with your own
   Claude account. The added words make Claude ask you before each command; newer versions of Claude
   Code otherwise start in "auto" mode, where a program decides instead of you.
4. Paste this sentence into Claude:
   > Set up Cimcime for me following https://raw.githubusercontent.com/barisdemirkap/cimcime/master/docs/WINDOWS-SETUP.md

Claude takes it from there.

---

## Rules for Claude while following this guide

- **Speak plainly.** The user may not know what Git, a terminal or PATH is. One step at a time.
  Say what you are about to do and why, then wait.
- **Ask before every install** and every change to the user's accounts (creating a GitHub repo,
  creating issues). Say what the program is, who publishes it, and the exact command. Install only
  after a clear "yes".
- **Manual mode only.** If the session is in auto mode, ask the user to press `Shift+Tab` until the line
  under the input box says `manual mode on`, before you run anything.
- **Official sources only:** winget's own source (`--source winget`) with the exact IDs below, and
  Claude Code's official installer. No other download sites, no scripts from elsewhere.
- **Never use Administrator.** Never run `Start-Process -Verb RunAs`, `runas`, or tell the user to open
  an elevated PowerShell. Nothing here needs it. If the current window is elevated (check below),
  stop and ask the user to reopen a normal one.
- **Never change system settings.** No `Set-ExecutionPolicy`, no registry edits (`reg add`), no
  Defender or SmartScreen changes. `-ExecutionPolicy Bypass` appears on exactly two installer
  commands in this guide, and on each it affects only that one command: the official Claude Code
  installer (Troubleshooting, run by the user) and Cimcime's own `install.ps1` (Step 5, for people
  setting up without Claude). You never run either with Bypass yourself.
- **Interactive commands run in the user's own window.** You cannot type into a login prompt. For
  `gh auth login`, show the command and ask the user to run it in a separate PowerShell window, then
  tell you when it is done.
- **Shells:** your Bash tool on Windows runs Git Bash. For a PowerShell-only command use
  `powershell -NoProfile -Command "..."`.
- **Don't widen permissions.** Do not run `scripts/apply-permissions.sh` (owner-only always-on
  profile) or add broad allow rules. Explain [PERMISSIONS.md](PERMISSIONS.md) briefly at the end.
- If a step fails, read Troubleshooting below before trying anything else.

## Step 1. Check the starting point

Run these (read-only) and explain the result in one or two sentences:

```sh
powershell -NoProfile -Command "([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)"
powershell -NoProfile -Command "winget --version"
git --version
gh --version
uv --version
cimcime doctor
```

- `True` on the first line means the session is elevated: stop, ask the user to close everything and
  start again from a normal PowerShell.
- "not found" for `gh`, `uv` or `cimcime` is normal on a first install.
- If `cimcime` is already installed, do not repeat Step 5: do Step 4 if doctor says `FAIL` for `gh auth`,
  then go to Step 6. If doctor already shows the user's own repository as `state repository`, skip
  `gh repo create` and `cimcime init` there.
- If `winget` is missing, see Troubleshooting.

## Step 2. Install the missing tools (ask for each one)

Only for tools that Step 1 showed as missing. Ask about each one separately. Suggested wording:

| Tool | What to tell the user | Command |
|---|---|---|
| Git | "Git keeps track of file versions. Cimcime's code is downloaded with it, and this guide's commands run in its Git Bash. It is free and open source, published by the Git for Windows project." | `winget install --id Git.Git -e --source winget` |
| GitHub CLI | "The GitHub command-line tool. Cimcime keeps its to-do list as issues in a GitHub repository in your account. Published by GitHub." | `winget install --id GitHub.cli -e --source winget` |
| uv | "A small tool that installs Python programs. It installs the `cimcime` command. Published by Astral." | `winget install --id astral-sh.uv -e --source winget` |

Run them with `powershell -NoProfile -Command "winget install ..."`. Windows may show a
"Do you want to allow this app to make changes?" prompt for the installer itself (Git usually
does). That is the installer asking, not Claude Code: it is fine to accept when the publisher shown
is the expected one. If winget stops because it wants its terms accepted, do not accept them for the
user: ask them to run the same `winget install` line in their own PowerShell window. Never reopen PowerShell as Administrator to avoid the prompt.

## Step 3. Restart so the new tools are found

New programs are only visible to windows opened after the install. Tell the user:

1. Type `/exit` to leave Claude.
2. Close PowerShell, open a new (normal) PowerShell window.
3. Type `claude --permission-mode manual --continue` and say "continue the Cimcime setup".

Then run `git --version`, `gh --version`, `uv --version` again.

## Step 4. Sign in to GitHub

The user needs a free GitHub account (https://github.com/signup if they have none). Ask them to run
this **in a separate PowerShell window**, and to pick: GitHub.com, HTTPS, "Login with a web browser":

```powershell
gh auth login
```

Check with `gh auth status`.

## Step 5. Download and install Cimcime

Ask first ("This downloads Cimcime's code into a folder called cimcime in your user folder, and
installs the `cimcime` command."):

```sh
git clone https://github.com/barisdemirkap/cimcime "$HOME/cimcime"
uv tool install "$HOME/cimcime"
```

Keep the clone (and any folder you work in) out of folders that OneDrive syncs, such as Documents,
Desktop or anything under `OneDrive`: syncing can lock or duplicate files while Cimcime writes them.
`$HOME/cimcime` is in the user folder itself, which OneDrive normally does not sync; if the user
says their whole user folder is synced, pick another folder outside it, for example `C:\cimcime`.

If uv says it needs to download Python, that is expected (uv's own managed Python; the Microsoft
Store `python` is not used). If `cimcime` is not found afterwards, run `uv tool update-shell` and
repeat Step 3.

To update later: `git pull` in the clone, then `uv tool install --force "$HOME/cimcime"`.

`install.ps1` in the clone does the same as Steps 2 and 5 **for people setting up without Claude**;
Claude does not run it. They run it themselves in their own window, with Bypass for this one command
only: `powershell -ExecutionPolicy Bypass -File "$HOME\cimcime\install.ps1"`.

## Step 6. Give Cimcime its own GitHub repository

Cimcime records its work as issues in a GitHub repository **in the user's account**. Explain this,
ask, then (replace `<user>` with the login from `gh auth status`):

```sh
gh repo create cimcime-state --private
cimcime init <user>/cimcime-state
```

This step is required: without `cimcime init`, Cimcime falls back to the repository it was cloned
from, which belongs to someone else.

Then set the working mode, so that Cimcime only works when asked (this cannot be undone for this
repository):

```sh
cimcime set-phase runtime
```

`cimcime seed` (about a hundred study-topic issues) is not needed. It also does not work with the
installed command; it only runs inside the code folder as `uv run cimcime seed`.

## Step 7. Check everything

```sh
cimcime doctor
```

Explain each FAIL in plain words and fix it. WARN lines are optional extras (approval hook,
model hook, model aliases, backup); say what each is in one line and that they can be skipped for now. One is not optional: `state repository` must be `ok` and show the user's own
repository. If it does not, repeat `cimcime init` from Step 6.

## Step 8. Start Cimcime

Tell the user how to start it from now on, in a normal PowerShell window:

```powershell
cd $HOME\cimcime
claude --permission-mode manual --agent cimcime
```

Tell them, briefly:

- Started this way, Claude Code asks before running commands or changing files. Read the question; choose "Yes" for one
  time. Use "don't ask again" only for things that clearly only read information.
- Cimcime only works when asked. Work uses the user's Claude plan limits. Press `Esc` to interrupt
  at any time.
- At the first start, say: "I am a new user, not the original author. Answer me in English."
- Permissions and safety are explained in [PERMISSIONS.md](PERMISSIONS.md).
- Not recommended for a first install: `cimcime service install` (always-on mode) and the Telegram bridge.

## Troubleshooting

**"is not recognized as the name of a cmdlet" right after installing something.** The window was
opened before the install. Close PowerShell, open a new one (Step 3). If it still fails for `cimcime`,
run `uv tool update-shell` and reopen.

**`claude` is still not found in a new window.** Follow Anthropic's own page, section "command not found":
https://code.claude.com/docs/en/troubleshoot-install.md#command-not-found-claude-after-installation

**winget is missing.** Install or update "App Installer" from the Microsoft Store (publisher:
Microsoft Corporation), then reopen PowerShell. On a managed work laptop winget may be blocked;
then ask the IT department, do not work around it.

**"running scripts is disabled on this system" (execution policy).** Do not change the policy. For
the official Claude Code installer, the user runs it this way in their own window, which relaxes the
policy for this one command only (the same applies to `install.ps1` in Step 5):

```powershell
powershell -ExecutionPolicy Bypass -c "irm https://claude.ai/install.ps1 | iex"
```

Apart from these two installers, this guide avoids `.ps1` files on purpose.

**SmartScreen, "Windows protected your PC".** Nothing in this guide should trigger it. If it appears,
click "More info" and check the publisher. Continue only if it is one of the expected publishers
(Git for Windows, GitHub, Astral, Anthropic) and the file came from a command in this guide.
Otherwise click "Don't run" and stop.

**Claude Code says it cannot find Git Bash.** Install Git (Step 2) and reopen PowerShell. If Git
is installed somewhere unusual, set the path for your user only:
`[Environment]::SetEnvironmentVariable("CLAUDE_CODE_GIT_BASH_PATH", "C:\Program Files\Git\bin\bash.exe", "User")`.

**Typing `python` opens the Microsoft Store.** That is a Windows placeholder. Cimcime does not need
it; uv brings its own Python.

**`gh` says you are not logged in.** Run `gh auth login` again in your own window (Step 4).

**Antivirus blocks something.** Stop and tell the user. Do not disable protection.
