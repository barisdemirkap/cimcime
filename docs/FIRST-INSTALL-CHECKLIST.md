# First install: checklist for the helper

The commands are in the [README](../README.md#quick-start-first-install-7-steps). This page is what
to check around them. On macOS the installer, `cimcime init`, `cimcime doctor` and the download were
tried in an empty user folder. Signing in, creating the repository, starting Claude, Telegram and
**everything on Windows were not tried**.

## Before the visit

- [ ] A paid Claude plan (or API account) and a free GitHub account, both with working logins.
- [ ] No administrator account is needed for Cimcime. Installing git or `gh` may ask for the computer
      password. A managed work laptop may block installs: ask IT first.
- [ ] About 150 MB free disk, plus git, `gh` and Claude Code.
- [ ] Versions tried: `gh` 2.108.0, Claude Code 2.1.352, uv 0.14.0, Python 3.13 and 3.15.
      Use current versions; Python must be 3.11 or newer.

## Steps and what you should see

| # | Step | Expected | Time measured |
|---|---|---|---|
| 1 | Install git, `gh`, Claude Code; sign in to `claude` | `git --version`, `gh --version`, `claude --version` print versions | not measured |
| 2 | Run `install.sh` / `install.ps1`, open a new terminal | `Installed 1 executable: cimcime`, then `Installed. Next steps:` | 15 s (macOS, with uv and Python downloads) |
| 3 | `gh auth login` | `gh auth status` shows the account | not measured |
| 4 | `gh repo create cimcime-state --private`, `cimcime init YOU/cimcime-state` | `Wrote .../cimcime.toml` | not measured |
| 5 | `cimcime doctor` | no `FAIL` line | not measured |
| 6 | `git clone ...`, `cimcime set-phase runtime` | `cimcime get-phase` prints `{"phase": "runtime"}` | clone 2 s |
| 7 | `claude --agent cimcime` in the folder | folder trust question, then Cimcime answers | not measured |

Times depend on the network.

## What Claude Code may do

- By default it **asks before every command and file change**. Never use
  `--dangerously-skip-permissions`, and do not run `scripts/apply-permissions.sh`.
- The project pre-approves only a few read-only commands and blocks the usual spend, deploy and
  delete commands. This is a guard against mistakes, not a security boundary.
- It can read what your user account can read. Details: [PERMISSIONS.md](PERMISSIONS.md).

## Undo or uninstall

1. Only if the always-on service was installed: `cimcime service uninstall`.
2. `uv tool uninstall cimcime`
3. Delete the `cimcime` code folder.
4. Delete Cimcime's local files, if present:
   - macOS: `~/Library/Application Support/cimcime`, `~/Library/Logs/cimcime`, `~/.local/state/cimcime`
   - Linux: `~/.config/cimcime`, `~/.local/state/cimcime`
   - Windows: `%APPDATA%\cimcime`, `%LOCALAPPDATA%\cimcime`, `%USERPROFILE%\.local\state\cimcime`
5. `~/.claude/channels/telegram` holds the message log and bot token. Delete it only if no other tool
   uses the Telegram plugin. Then delete the bot with @BotFather (`/deletebot`).
6. Delete the `cimcime-state` repository on GitHub if you no longer want the history.

The uv installer also adds a PATH line to your shell profile; leave it if you use uv for other things.

## Known problems

- **`cimcime doctor` warnings** (approval hook, model hook, model aliases, backup, disk encryption) are
  normal on a new install. Do not add the model aliases it suggests: they are the author's choice.
- **A long Python error from `get-phase` / `set-phase`:** first check `gh auth status`. If the message
  says `could not add label`, the copy is old: update it (`git pull`, run the installer again), or
  run `gh label create fde:phase:runtime -R YOU/cimcime-state` and repeat.
- **`seed` or `phase-check` fails with "file not found":** run it in the code folder as
  `uv run cimcime ...`. A new user does not need either.
- **`cimcime usage-check` says `unknown`,** and Cimcime may then hold back large jobs: the usage
  reading comes from the always-on setup. Check your limits with `/usage` in Claude Code and tell
  Cimcime to go ahead if there is room.
- **Cimcime speaks of "the owner" or answers in Turkish:** it was written for its author. Say you are
  a new user and want English.
- **Do not install the approval hook as it is:** it has the author's GitHub name in it. See
  [approval-hook.md](approval-hook.md).
