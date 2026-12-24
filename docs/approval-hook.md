# Approval-gate hook (ADR-0016)

`src/cimcime/approval_hook.py` is a Claude Code `PreToolUse` hook for the `Bash` tool. It enforces
the ADR-0001 approval gates on agent shell commands. It is a **guard against model mistakes, not a
security boundary**: it stops honest errors, not a determined same-user process.

**If you are not the project owner:** the owner's GitHub account name is written into the hook
(`OWNER` in `src/cimcime/approval_hook.py`), so it also blocks `gh issue` and `gh pr` writes in your
own repositories, including Cimcime's to-do list. Change that name to yours before you install it.

## Install (owner step)

Cimcime does not edit live settings. The owner runs these commands in a normal terminal, in the Cimcime checkout
that the session runs from. They add the `hooks` block of `docs/examples/claude-settings.approval-gate.example.json`
to `.claude/settings.local.json`. That file is not in git, a deploy leaves it alone (`scripts/ci-sync-workspace.sh`),
and it applies only to sessions of this checkout and their subagents.

```sh
f=.claude/settings.local.json
[ -e "$f" ] || echo '{}' > "$f"
cp "$f" "$f.before-approval-hook"
jq -s '.[1].hooks.PreToolUse as $new | .[0] | .hooks.PreToolUse = ((.hooks.PreToolUse // []) + $new)' \
  "$f" docs/examples/claude-settings.approval-gate.example.json > "$f.new" && mv "$f.new" "$f"
cimcime doctor
```

The `approval hook` line of `cimcime doctor` reports whether a settings file wires it in. Then start a new Claude
Code session and ask it to run `git push --force --dry-run`: the answer must name `rule git-push-force`.

- Keep the trailing `|| exit 2`: Claude Code treats most non-zero exits (for example 127, python not found) as
  non-blocking, and only exit 2 blocks.
- Keep `timeout` above the hook's own limit of 10 seconds (`TIME_LIMIT_S`): when Claude Code stops a hook at its
  `timeout`, the command runs.
- In `~/.claude/settings.json` the hook applies to every session on the computer. There, replace
  `$CLAUDE_PROJECT_DIR/src/cimcime` with the absolute path of the Cimcime checkout. With `$CLAUDE_PROJECT_DIR` every
  Bash call in every other project would be blocked, because the file is missing there.
- Another project may run this same file from the Cimcime checkout with its own wrapper. A change of the hook then
  reaches it with the next deploy.

## Rollback (owner step)

In a normal terminal, in the same checkout. This removes only the approval hook and keeps later changes of the file:

```sh
f=.claude/settings.local.json
jq '.hooks.PreToolUse |= map(select(any(.hooks[]; (.command // "") | contains("approval_hook.py")) | not))' \
  "$f" > "$f.new" && mv "$f.new" "$f"
```

Then start a new session. An agent cannot do this: the hook blocks Bash edits of the settings, and a broken or missing
hook file blocks every Bash call, also the ones that would repair it.

## Recovery of the projects that share this file

The rollback above covers only Cimcime's own settings. Carmack, Leonardo and Ritz run this same file from the live
Cimcime checkout, so a broken hook blocks every Bash call of their agents too. The owner has two ways, both in a
normal terminal:

1. **Repair it for all: revert on `main` and deploy.** In a clone that is not the live checkout, revert the merge of the
   bad change (`git revert -m 1 <merge commit>`), push it to `main` and wait for the `deploy` workflow, which updates the
   live checkout. The projects read the file on every call, so they need no restart.
2. **Without a deploy: point a project to a known-good checkout.** Clone this repository to a folder outside the
   runner's `_work`, check out the last good commit there, and start the project's session or service with the
   variable set to that folder. A running session keeps its old environment, so it must be started again.

| Project | Variable | Read in |
|---|---|---|
| Carmack | `CARMACK_CIMCIME_DIR` | `ops/approval-hook.sh`, also its model hook and driver |
| Leonardo | `LEONARDO_CIMCIME_DIR` | `ops/approval-hook.sh`, also its model hook and driver |
| Ritz | `RITZ_CIMCIME_DIR` | `ops/approval_hook.py`; `ops/approval-hook.sh` only starts that file and names no variable |

Ritz also loads this file as a module and calls its `parse`, so a change of `parse` can break Ritz alone. Remove the
variable after the repair: a project that keeps it gets no later fix of the hook.

## When the hook itself fails

| Case | Result |
|---|---|
| Internal error, input that is not the expected JSON, a command that cannot be parsed | blocks |
| No answer within 10 seconds (`TIME_LIMIT_S`) | blocks |
| Hook file missing, crash at start, no `python3` in `PATH` | blocks, through `|| exit 2` |
| `PATH=/usr/bin:/bin`, so Python 3.9 of macOS | works, same verdicts; without `tomllib` a `cimcime.toml` cannot be read, see below |
| Claude Code stops the hook at its `timeout` | **the command runs**; the 10-second limit comes first |
| Windows, where Python has no alarm signal | no 10-second limit, only the `timeout` of Claude Code |

## Check it against real sessions

`scripts/replay_approval_hook.py ~/.claude/projects/<project>` passes the Bash commands of the last 7 days to the hook
without running them, and prints how many it would block, by reason. Use it before a change of the rules goes live.

## What it does

Blocks, naming the gate (exit 2, reason on stderr):

| Gate | Examples |
|---|---|
| production_deploy | `git push` to a remote other than `origin`, force/mirror/delete pushes, `git remote add/set-url`; `launchctl` other than `kickstart [-k] gui/<uid>/<...alfred...>` and read-only verbs; `systemctl` stop/disable/...; `npm/pnpm/uv/cargo/gem publish`, `twine upload`, `docker push`; `terraform apply`, `kubectl apply`, `helm upgrade`, `vercel/fly/wrangler/firebase deploy`; `scp`/`rsync` to a remote host; `gh repo create/delete/edit`, `gh release create`, writes to the public mirror repo |
| third_party_communication | `curl`/`wget`/`http` writes (POST, PUT, PATCH, DELETE, uploads) to a non-local host; Telegram/Slack/Discord/Twilio send endpoints; `nc`, `sendmail`, `mail`, `osascript` driving Mail/Messages; `gh api` non-GET; `gh issue/pr` writes in repos not owned by the owner; inline Python/Node code that uses the network or subprocesses |
| spend_or_account_change | `aws`/`gcloud`/`az`/`doctl`/`stripe`/... with non-read-only verbs; `gh secret`, `gh auth`, `gh codespace create` |

Fails closed (blocks with "unverifiable"): invalid hook input, shell parse errors, a command name
from a variable, glob or substitution (`$CMD push`), a shell or interpreter reading code from a
pipe (`curl ... | sh`), `gh api graphql --input`, nesting deeper than 8, any internal error. Also blocks Bash edits of
`.claude/settings*.json`, of the hook file and of the files that name the owner (below).

A variable that the same command line sets (`S=/x; $S/run.sh`, `for r in a b`) is judged by its value: every value it
can have is tried and one bad value blocks. A value from a substitution, `read`, `eval`, a function argument or an
earlier command stays unknown. A relative path is judged from the folder of the session and after `cd`.

Texts are not commands or paths: commit messages, titles and bodies of `gh`, strings and comments in inline Python
(unless that code can run a string, for example with `exec` or `getattr`).

Allowed without a prompt: everything else, in particular local routine work (`git add/commit/pull`,
`git push` / `git push origin <branch>`, `gh issue ...`, `gh pr ...`, `gh api` GET calls such as the
ADR-0014 head comparison, tests, builds, read-only cloud verbs, `launchctl kickstart` of the alfred
bot, HTTP writes to localhost such as the Ollama API).

There is no override. To proceed with a blocked command, the owner approves it and runs it himself
(for example with `!` in the session).

## Whose repositories are routine

`gh issue`, `gh pr` and similar writes with a named repository pass only for the owner's own account. The
account is read from `$CIMCIME_REPO`, then `repo` in the user's own `cimcime.toml` (`cimcime init owner/name`),
then the `origin` of the checkout the hook runs from. A `cimcime.toml` or remote in the current folder does not
count. When the account is unknown or the file cannot be read, every named repository is blocked. The published
repository `barisdemirkap/cimcime` is always blocked.

A named repository is read from `-R`/`--repo` in every form gh accepts (`-Rx/y`, `-R=x/y`, `-dR x/y`), from
`GH_REPO=x/y` in the same command line and from a github.com URL.

An agent may not change that account. Blocked are `cimcime init`, every write to a `cimcime.toml`, `.git/config` or
`~/.gitconfig` (a program that may write it or a `>` redirect; `cat`, `grep`, `sed -n`, `awk`, `shasum` and `cp` from it
only read; a copy into a folder counts as a write of the file with that name there, so `cp cimcime.toml /x/` is blocked), and `git config`/`git remote` commands
that change a remote, a URL rewrite or an include. So a setting such as `[models] fable` is also changed by the user.
The hook acts only inside Claude Code: in a normal terminal `cimcime init owner/name` works as before.

## Known bypasses (not exhaustive)

- Any file the hook does not read: `bash deploy.sh`, `python publish.py`, `make deploy`, a
  `package.json` script. The hook sees the command line, not the script body.
- Any tool other than Bash: an MCP server, the Write/Edit tools (including editing settings), a
  subagent configured without the hook, `Task` children in another settings scope.
- Programs that talk to the network without a recognisable name or inline code (a compiled binary,
  `perl -MLWP`, a language not in the list).
- Config-driven redirects the hook cannot see: a changed `origin` URL set earlier, `~/.gitconfig`
  aliases, `GIT_SSH_COMMAND`, `PATH` or shell aliases/functions that shadow `git` or `curl`.
- Other ways to the files that name the owner: a script or inline Python that writes them, a path hidden in a
  glob, a substitution or a variable from an earlier command, copying or moving a whole folder over them.
- `GIT_CONFIG_GLOBAL=file` and an include in a file that is already in use.
- A shell function that is named like a harmless command, and a variable that a sourced file sets again.
- Programs that run another command and are not in the list of wrappers: `system` in perl or ruby without parentheses,
  `os.execvp` and `asyncio` subprocesses in inline Python, `source <(...)`, `trap`, `git submodule foreach`,
  `git rebase -x`, `system()` in `awk`, `do shell script` in `osascript`, `parallel`, `tmux`, `script`, `flock`, `npx -c`,
  `docker exec`. Also `gh workflow run`, which starts a workflow that may deploy.
- A protected name that reaches the command in another way than `$(echo ...)` or a pipe into `xargs`: `x=$(echo NAME); rm $x`,
  `echo NAME | while read f; do rm $f; done`, `xargs rm < list`, and a copy into a folder that only an unknown variable names.
- `curl -d@file` and `curl -d'{...}'` with the value attached to the short option.
- `curl -K config` style indirection.
- `gh` flags the parser does not model, and `gh api -X "$M"` with an unknown method.
- A same-user process can edit the settings or the hook directly.
- Heuristics are conservative both ways: a legitimate command can be blocked (for example inline
  Python that imports `subprocess`, a command name from `$(...)` or `"$@"`, `bash -s`, `launchctl kickstart` of a
  service other than alfred). Run it yourself or put the code in a script file.

Each miss found in practice becomes a fixture in `tests/test_approval_hook.py` first.
