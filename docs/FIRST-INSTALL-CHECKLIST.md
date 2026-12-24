# First install: one-page checklist

For someone who is not a developer. Tick the boxes from top to bottom. The exact commands are in the
[README, Quick start](../README.md#quick-start-first-install-7-steps); this page says what to have ready and what
you should see.

**What was tried:** on a Mac, in an empty user folder: steps 2 and 5, the download in step 6, and removing it
again. Signing in, `gh repo create`, starting Cimcime and Telegram were only read through.
**Nothing was tried on Windows.** If something looks different, stop and ask your helper.

## 1. Have ready

- [ ] A **paid Claude plan** (Pro or Max) or an Anthropic API account. Cimcime uses its limits or credit.
- [ ] A free **GitHub account**. Cimcime keeps its to-do list there, in a private repository of yours.
- [ ] Your own computer: macOS 13, Windows 10 (1809) or newer. A work laptop may block installs.
- [ ] Later, only if you want to chat by phone: a **Telegram** account.

## 2. Install

Mac: use **Terminal**. Windows: use a normal **PowerShell**, never "Run as Administrator".

| README step | You should see |
|---|---|
| 1. Install git, `gh`, Claude Code; sign in to `claude` | In a new window, `git --version`, `gh --version` and `claude --version` each print a number |
| 2. Install `cimcime` | `Installed 1 executable: cimcime` (took 14 seconds on the test Mac, with fast internet) |
| 3. `gh auth login` | `gh auth status` shows your name |
| 4. Create your repository, then `cimcime init` | `Wrote ... cimcime.toml` |
| 5. `cimcime doctor` | No `FAIL`, and `[ok  ] state repository:` with **your** GitHub name. Other `warn` lines are normal |
| 6. Download the folder, `cimcime set-phase runtime` | `cimcime get-phase` prints `{"phase": "runtime"}` |
| 7. `claude --permission-mode manual --agent cimcime` | A question whether you trust the folder, then `manual mode on` under the input box |

**Does it work?** Ask: "What is in this folder? Do not change anything." It should answer, and ask you before it
runs commands that are not simple reading.

## 3. What it may do

- Cimcime can read what your user account can read. Do not use it next to files you must keep secret.
- With `--permission-mode manual` it **asks before it runs commands or changes files**. Without those words,
  Claude Code may decide by itself. Not sure about a question? Answer no and ask what it means.
- Choose "yes" for one time. "Don't ask again" is saved. Never use `--dangerously-skip-permissions` and never
  run `scripts/apply-permissions.sh`. More: [PERMISSIONS.md](PERMISSIONS.md).
- It should also ask before it puts something live, writes to other people or spends money. These are guards
  against mistakes, not a lock.

## 4. Your own Telegram bot (optional, another day)

Follow [README, Telegram](../README.md#telegram-optional-do-this-later). Make a **new bot** with @BotFather; never
use someone else's. The token is a password. Finish with `/telegram:access policy allowlist`, so that only you can
write to it. The bot answers only while Cimcime is running. Leave out the always-on mode.

## 5. Undo

1. `uv tool uninstall cimcime`, then delete the `cimcime` folder in your user folder.
2. Delete the settings: Mac `~/Library/Application Support/cimcime` and `~/.local/state/cimcime`; Windows
   `%APPDATA%\cimcime`, `%LOCALAPPDATA%\cimcime` and `%USERPROFILE%\.local\state\cimcime`. Some may not exist.
3. Telegram, if used: `/deletebot` in @BotFather, then delete `.claude/channels/telegram` in your user folder.
4. On GitHub, delete the `cimcime-state` repository. git, `gh`, `uv` and Claude Code stay until you remove them.

## If something goes wrong

- **"command not found" / "not recognized":** close the window and open a new one.
- **`init` says the file already exists:** repeat it with `--force` at the end.
- **It calls you "the owner" or uses the wrong language:** say "I am a new user. Answer me in English."
- **`usage-check` says `unknown`:** normal. Type `/usage` in Claude Code to see your limits.
- **Windows:** see [Troubleshooting](WINDOWS-SETUP.md#troubleshooting). Do not switch off protection.
