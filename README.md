# Cimcime

Cimcime is an assistant built on [Claude Code](https://claude.com/claude-code) that does
forward-deployed-engineer work (understanding a problem, then building and checking a solution) when
you ask it. It keeps its to-do list as issues in a private GitHub repository of yours, and it asks you
before it deploys to production, contacts other people or spends money. You talk to it in a terminal,
and later, if you like, from Telegram on your phone.

It is made for **macOS and Windows**, and also has Linux support. Windows has had much less real use
than macOS.

**New here? Follow [Quick start](#quick-start-first-install-7-steps) from top to bottom.** If someone is
helping you, they can use [docs/FIRST-INSTALL-CHECKLIST.md](docs/FIRST-INSTALL-CHECKLIST.md).

## What you need

| You need | Notes |
|---|---|
| A paid Claude plan (Pro or Max), or an Anthropic API account | Cimcime runs on Claude Code and uses your usage limits or your API credit. Check current prices on anthropic.com. |
| A free GitHub account | https://github.com/signup |
| git | See step 1. |
| GitHub CLI `gh` | https://cli.github.com, see step 1. |
| Claude Code `claude` | https://claude.com/claude-code, see step 1. macOS 13 or Windows 10 (1809) or newer. |
| [uv](https://docs.astral.sh/uv) and Python 3.11+ | The Cimcime installer gets both if they are missing. |
| About 150 MB of free disk | For Cimcime, uv, Python and the code folder. git, `gh` and Claude Code are extra. |

You do **not** need Telegram, a server or an administrator account for Cimcime itself. The installers
of git or `gh` may ask for your computer password.

## Quick start (first install, 7 steps)

1. **Install git, `gh` and Claude Code**, open a **new** terminal window, start `claude` once, sign in
   with your own account, then type `/exit`.

   macOS: open Terminal and run the two lines below. The first opens a window: click Install and wait
   until it has finished (if it says the tools are already installed, go on).

   ```sh
   xcode-select --install
   curl -fsSL https://claude.ai/install.sh | bash
   ```

   For `gh`, open https://github.com/cli/cli/releases/latest, download the file ending in
   `macOS_universal.pkg` and open it. If you already use Homebrew, `brew install gh` does the same.

   If `claude` is not found in the new window, follow
   [Anthropic's page](https://code.claude.com/docs/en/troubleshoot-install.md#command-not-found-claude-after-installation).

   Windows: open a normal PowerShell window (not "Run as Administrator") and run:

   ```powershell
   winget install --id Git.Git -e --source winget
   winget install --id GitHub.cli -e --source winget
   irm https://claude.ai/install.ps1 | iex
   ```

   If you would rather have Claude walk you through the whole Windows setup, use
   [docs/WINDOWS-SETUP.md](docs/WINDOWS-SETUP.md) instead of the steps below.

2. **Install the `cimcime` command.**

   macOS / Linux:

   ```sh
   curl -fsSL https://raw.githubusercontent.com/barisdemirkap/cimcime/master/install.sh | sh
   ```

   Windows:

   ```powershell
   irm https://raw.githubusercontent.com/barisdemirkap/cimcime/master/install.ps1 | iex
   ```

   Then open a **new** terminal window. If `cimcime` is not found, run `uv tool update-shell` and
   open a new window again.

3. **Sign in to GitHub** (choose GitHub.com, HTTPS, "Login with a web browser", and answer yes if it
   asks to use this login for Git):

   ```sh
   gh auth login
   ```

4. **Create your own repository** for Cimcime's to-do list and tell Cimcime about it (replace
   `YOU` with your GitHub user name; `gh auth status` shows it):

   ```sh
   gh repo create cimcime-state --private
   cimcime init YOU/cimcime-state
   ```

   Do not skip `cimcime init`. Without it, Cimcime uses the repository its code was downloaded from,
   which is not yours.

5. **Check the install.**

   ```sh
   cimcime doctor
   ```

   "Green" means **no `FAIL` line, and `[ok  ] state repository:` followed by your own repository**.
   Other `warn` lines are optional extras and are normal on a new install.

6. **Download the code folder and choose the working mode.** The agents and skills live in this
   folder, so you need it even though the command is already installed.

   ```sh
   cd ~
   git clone https://github.com/barisdemirkap/cimcime
   cd cimcime
   cimcime set-phase runtime
   ```

   `runtime` means Cimcime only works when you ask. The other mode, `learning`, is how the project
   first studied the subject; the notes are already in `docs/topics/`, so you do not need it. This
   choice cannot be undone for this repository.

7. **Start it** (from inside the `cimcime` folder):

   ```sh
   claude --permission-mode manual --agent cimcime
   ```

   Keep `--permission-mode manual`: it makes Claude Code ask you before it runs commands or changes
   files. Newer versions start in "auto" mode otherwise, where a program decides instead of you.

   Claude Code asks whether you trust the folder; answer yes. Then tell it, for example:

   > I am a new user, not the original author of this project. Answer me in English. I have not set up
   > Telegram. My project is in the folder ... and I want help with ...

   Read each question before you answer. The line under the input box should say `manual mode on`.
   Press `Esc` to interrupt, type `/exit` to stop.

## Installed command or code folder?

- **The installed `cimcime` command is enough for:** `doctor`, `init`, `get-phase`, `set-phase`,
  `usage-check`, `queue`, `service`.
- **You need the code folder for:** starting Cimcime with `claude --agent cimcime` (agents and skills),
  `cimcime seed` and `cimcime phase-check` (they read files from `docs/`; run them as
  `uv run cimcime seed` inside the folder), the approval hook and the Telegram setup.

To update later: run `git pull` in the folder, and run step 2 again.

## Telegram (optional, do this later)

Do this only after the steps above work. Use **your own** bot; never share a bot or its token.
These steps follow the Telegram plugin's own commands. Only step 3 was tried for this page, on macOS.

1. Install [bun](https://bun.sh), open a new terminal and check that `bun --version` prints a number. Do
   this **before** step 3: a plugin installed without bun lacks packages and may not work.
2. In Telegram, open **@BotFather**, send `/newbot` and copy the token. The token is a password: do
   not paste it into a chat, an issue or a file in the code folder.
3. In a terminal: `claude plugin install telegram@claude-plugins-official`. If it says the marketplace is
   not found, run `claude plugin marketplace add anthropics/claude-plugins-official` and repeat.
4. Start `claude`, run `/telegram:configure <your token>`, then `/exit`.
5. In the `cimcime` folder, start:
   `claude --permission-mode manual --agent cimcime --channels plugin:telegram@claude-plugins-official`
6. Send any message to your bot. It answers with a pairing code. In the Claude window run
   `/telegram:access pair <code>`, then `/telegram:access policy allowlist` so nobody else can use it.
7. macOS / Linux: to let Cimcime record its own replies, create `.claude/settings.local.json` in the
   folder with the `hooks` > `PostToolUse` block (only that block) from
   `.claude/settings.owner.example.json`.

Only one running Claude session can receive a bot's messages. If the bot stops answering, close your
other Claude Code windows and start the command from step 5 again.

### Always-on mode (not for your first week)

`cimcime service install` (then `status`, `restart`, `uninstall`) keeps a session and a watchdog
running in the background. It needs Telegram set up first. Nobody sits at that session to answer
permission questions, so read [docs/PERMISSIONS.md](docs/PERMISSIONS.md) and
[docs/SETUP-NOTES.md](docs/SETUP-NOTES.md) before you use it. On Windows it is experimental.

## How it works

- **Three-level agent hierarchy** (ADR-0002/0008): the `cimcime` orchestrator dispatches
  category-agents; each category-agent dispatches its own topic-agents. Never sideways.
- **Two phases** (ADR-0003): *Learning* (research all 97
  [roadmap.sh](https://roadmap.sh/forward-deployed-engineer) topics) and then *Runtime* (act only when
  asked). A new user starts in Runtime (install step 6).
- **Three approval gates** (ADR-0001): Cimcime works autonomously except for production deploys,
  real third-party communication, and real spend/account changes. Those always ask you first.
- **State lives in GitHub** (ADR-0004): issues track every topic and category; study notes are plain
  markdown in `docs/topics/`.
- **A board of five personas** (ADR-0013) audits significant decisions before they are proposed to you.
- **Optional Telegram bridge** (ADR-0009): talk to Cimcime from your phone via Claude Code's
  `telegram` channel plugin.

## Configuration

Settings come from environment variables, then `cimcime.toml`, then defaults. The file is looked up
in `$CIMCIME_CONFIG`, `./cimcime.toml`, then your user config dir
(`~/Library/Application Support/cimcime`, `~/.config/cimcime`, or `%APPDATA%\cimcime`).
See `cimcime.toml.example`. `cimcime.toml`, `logs/` and `secrets/` are gitignored, so your
personal configuration is never committed.

## CLI cheatsheet

`cimcime phase-check`, `get-phase`, `set-phase`, `usage-check`, `category-status <cat>`, `category-rollup <cat>`,
`get-topic`, `update-status`, `add-finding`, `doctor`, `init`, `service`, `watchdog`,
`memory-index`, `memory-search`, `memory-snapshot`, `memory-brief` (context memory, see
[docs/memory.md](docs/memory.md)).

`remote list`, `remote doctor <device>`, `remote run <device> <action>`, `remote exec <device> -- <command>`,
`remote wifi-add <device> --ssid <name>`: reach a device you run elsewhere over SSH, diagnose it read-only
and intervene with an audit trail (see `cimcime.toml.example` and ADR-0021).

`heavy [--cores N] [--timeout S] -- <command>`, `heavy report [--hours 12]`: run a test suite or other heavy job when one of four units is free (ADR-0026).

`meter` (`--days N`, `--until TIME`, `--json`): where the tokens went (main session, headless runs, agents; job kind;
model) and how many finished jobs have a recorded outcome. It only reports; see [docs/model-selector.md](docs/model-selector.md).

`cleanup` (`--path DIR`, `--json`, `--limit N`): lists the project copies directly under your projects folder
(default `~/Projects`) that are finished and could be deleted without losing anything, the dependency folders
(`.venv`, `node_modules`) of idle copies, and why every other copy is kept. It only reports; it has no delete
option. A copy is listed only when all of its commits and tags are on GitHub now, it has no uncommitted, stashed
or unknown ignored file, nothing running or queued names it, and nothing in it changed for 24 hours. Any check
that gets no answer (no network, git fails) keeps the copy. The protect list is at the top of
`src/cimcime/cleanup.py`.

## Known issues

See [docs/SETUP-NOTES.md](docs/SETUP-NOTES.md) for known issues and hardening steps (restart/permission prompts, approval hook, doctor checks).

## Safety notes

- Cimcime acts autonomously; read [docs/PERMISSIONS.md](docs/PERMISSIONS.md) before running it on
  a machine with sensitive data. The shipped `.claude/settings.json` pre-approves only read-only
  commands and denies spend, deploy and destructive ones; grant more only if you are comfortable with it.
- Approval gates are enforced by the agents' instructions and `cimcime.approval_gate`; they are a
  guardrail, not a sandbox. Run it in a dedicated account or machine for real work.
- Never commit tokens. Report vulnerabilities per [SECURITY.md](SECURITY.md).

## Repository map

- `src/cimcime/` Python package (CLI, state store, approval gate, service, watchdog)
- `.claude/agents/`, `.claude/skills/` agents and skills
- `docs/adr/` every architecture decision; `GLOSSARY.md` the vocabulary
- `docs/topics/`, `docs/research/` study notes (derived from roadmap.sh, with source links)
- `docs/design-delivery.md`, `docs/design-system/`, `docs/client-preferences/`, `scripts/design_delivery/` design-delivery process: gate, automated design checks (AU1-AU7), build acceptance, token set, client-preference template
- `tests/` run with `uv run pytest -q`

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md). MIT licensed; third-party skills are credited in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
