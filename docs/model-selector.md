# Model selector v0

Picks a model alias (`haiku`, `sonnet`, `opus`, `fable`) plus a reason string for a task.
Code: `src/cimcime/model_selector.py` (pure, stdlib only, no Cimcime imports, so Medici's
router can lift it unchanged). CLI: `cimcime model-select KIND [--complexity C] [--risk R] [--verdict V] [--built-by M] [--written]`
(prints JSON; exit 1 when refused, exit 2 with `{"error": ...}` on invalid input; verdict defaults to the live
`usage-check` verdict, and to `unknown` when that is missing or unrecognised).

## Which model an alias means

Owner decision 2026-12-22: `opus` is `claude-opus-5-6` and `sonnet` is `claude-sonnet-5-6` everywhere (the
Agent tool, agent frontmatter, `claude -p --model <alias>`, the channel service's `--model opus`); `haiku` and
`fable` stay on Claude Code's default. The ids live in one place, `cimcime.models.MODEL_IDS`. Cimcime keeps
passing aliases; Claude Code resolves them through `ANTHROPIC_DEFAULT_OPUS_MODEL` / `ANTHROPIC_DEFAULT_SONNET_MODEL`
in the `env` block of `~/.claude/settings.json` (copy it from `.claude/settings.owner.example.json`).
`cimcime doctor` warns ("model aliases") when they are missing or point elsewhere, and the Agent model hook
turns an explicit older id (`claude-opus-5-5`) into its alias. Claude Code prints an `unrecognized_model`
warning for these ids; they work. Worker accounting keys on the id each API response reports, so 5.6 usage
shows up as `agent/claude-opus-5-6` with no change.

## Inputs
- kind: translation, lookup, formatting | edit, tests | planning, review, security (table kinds);
  decision, architecture, design, data_model, complex_problem, self_review (Fable kinds, owner m2278/m2338);
  `pinned:<haiku|sonnet|opus|fable>` for agents pinned in their own frontmatter (owner m2336).
  Anything else raises ValueError: a typo must not silently route a Fable-only job to a cheaper model.
- complexity: low, med, high, very_high. risk: low, high. Bulk or category dispatch passes `--complexity high`.
- verdict: normal, watch, defer, stop_dev, unknown. Invalid values raise ValueError.
- built_by (optional): the model that built the work under review. `self_review` defaults it to opus,
  because the Cimcime session runs on Opus (owner m2334).
- written (optional): the job's output is a written result. Needed for fable, see "Fable only for a written result".

## Output
`Selection(model, reason, refused)`. `model` is None when refused.

CLI extras (token audit 2026-12-07): `-q`/`--quiet` prints only `{"model": ...}` when the pick is not
refused (a refusal still prints the whole object). Every CLI call appends one line
`{t, kind, complexity, risk, verdict, model, refused[, built_by]}` to `<state dir>/model-picks.jsonl`
(`CIMCIME_PICK_LOG` overrides the path); `cimcime worker-meter --picks [--days 7] [--json]` and the
`model picks (7d)` line of `cimcime status` show the opus share by kind/complexity. Picks made inside
`council start` are not logged.

## Rules, applied in order
1. verdict unknown (usage data stale) and complexity high/very_high: refused until a fresh reading.
2. Pinned kinds: stop_dev refuses anything but complexity low (e.g. the translator); defer/stop_dev refuse
   high/very_high and cap the rest at haiku; normal uses the pinned model; watch/unknown step down one tier
   (fable -> opus -> sonnet -> haiku).
3. Fable kinds: normal -> fable if the job is a written result (next section), else opus; watch/unknown -> opus (never lower); defer/stop_dev -> refused.
4. stop_dev (owner msg 975, no new dev agents): every table kind except translation/lookup/formatting is refused.
5. defer/stop_dev: complexity high/very_high is refused; low/med is capped at haiku.
6. Base tier by kind: haiku for translation/lookup/formatting, sonnet for edit/tests, opus for planning/review/security.
7. Bump one tier (cap opus) if complexity is high/very_high or risk is high. Applied once.
8. watch or unknown: downgrade one tier (floor haiku); fable never. The reason says which verdict.
9. normal, complexity very_high, tier already opus: fable if the job is a written result, else opus.
10. Reviewer is not the builder: if the result equals built_by, move to the adjacent tier (up first when normal,
    down first otherwise), never to fable outside normal and never below opus for Fable kinds; if no tier
    is left, refused. So self_review at watch is refused (opus built it, below opus is not allowed): queue it.
11. Daily worker cap (ADR-0023, off unless `[workers] daily_token_cap` or `$CIMCIME_WORKER_DAILY_CAP` is set):
    when today's subagent tokens (UTC day, `cimcime worker-meter`) reach the cap, every kind that is neither
    pinned nor translation/lookup/formatting is refused with a reason starting `worker-daily-cap`; a refusal
    from rules 1-10 keeps its own reason. The CLI adds `worker_cap: {cap, used, reached, resets_at, resets_at_epoch}`
    when the cap is on, and a cap refusal repeats `resets_at` / `resets_at_epoch` (next UTC midnight) at the top
    level: queue the job with `--not-before <resets_at>`. The cap must be a positive integer; anything else is
    off with a warning on stderr. Malformed transcript lines are skipped (`worker_cap.skipped`); if metering fails
    outright the cap is unknown (`used`/`reached` null, `error` set, warning on stderr) and nothing is refused.

Examples: architecture/any/normal -> opus, declared written -> fable; both under watch -> opus; security/very_high/watch -> sonnet;
edit/low/low/normal -> sonnet; edit/high -> opus; review/normal/built_by opus -> fable; edit/stop_dev -> refused.

## Fable only for a written result (owner 2026-12-22)

Fable is for the short critical part of a job, a written decision; Opus or Sonnet build and test. The night of
2026-12-22 (8 Fable jobs, 55.9M raw tokens) showed why:

| Kind | Jobs | Raw tokens each | What the job did |
|---|---|---|---|
| architecture | 4 | 1.2M, 1.9M, 2.2M, 2.4M | read, then wrote one note |
| architecture | 1 | 6.8M | wrote developer agents and skills |
| complex_problem | 2 | 9.1M, 10.6M | design plus building, or checking claims and starting a pack |
| design | 1 | 21.8M | design plus rendering and critic rounds |

The hook sees only the title and the prompt, and guessing from prose is easy to get wrong, so the caller says it:
**`written` as the last word of the tag**, `[architecture high high written] Title` (CLI: `--written`).

- Without the word, a pick that would be fable is opus. Forgetting it may cost some quality on one job, never a large bill.
  So `design` and `complex_problem` (3 of 3 were mixed) default to opus, with Fable on request; the same rule
  covers `architecture`, `data_model`, `pinned:fable` and very_high planning/security.
- `decision`, `review` and `self_review` name a written result by themselves and need no word; a pick with
  `built_by` is a review too.
- An untagged Agent call with `model: fable` is denied with the choices: declare it, split it, or use opus. It is
  not silently turned into opus, because it can be the review of opus-built work. Use `[self_review c r]` for that.
- The hook adds a short paragraph to the prompt of every Fable job: written result only, no build, test run,
  render or wait; leave that work as a list for another job; and the token budget as a number of tool calls. A
  wrong declaration therefore ends in a handoff, not in a 20M job. This is an instruction to the agent, not a lock.

**Budget.** 2.5M raw tokens per Fable job (`[models] fable_job_budget`, env `CIMCIME_FABLE_JOB_BUDGET`, 0 = off).
Passing it gives a WARNING line in `cimcime status` and `cimcime jobs`, and `over_budget: true` when the outcome is
recorded. Nothing watches a running job: the warning appears the next time one of these commands runs, during
the job at the earliest, and it never stops the job.

## Job log (`cimcime jobs`)

One row per dispatched subagent, from the transcripts Claude Code already writes: kind, complexity, risk, model
actually used, raw tokens (cached re-reads and other), tool calls, peak context, duration, state, outcome.
Stored in `<state dir>/jobs.db` (`CIMCIME_JOB_LOG` overrides) with the job title and no prompt or message text.

    cimcime jobs [--days 7] [--json]               by kind and model, first-check success, warnings
    cimcime jobs list [--kind K] [--model M]       one line per job
    cimcime jobs outcome <agent id> accepted|reworked|failed

- `outcome` is the result of the **first** independent check: accepted as delivered, reworked (needed fixes) or
  failed (thrown away or redone). A later pass does not change it; `--force` corrects a typing mistake.
- No recorded outcome is `unknown`. It is shown in its own column and is never part of the success rate.
- A kind gets a warning when under 80% of its known outcomes are accepted, from 5 known outcomes on.
- The log is updated when `cimcime jobs` or `cimcime status` runs, reading only changed transcripts (the first run
  reads all of them). The Agent hook never opens it, so a broken log cannot stop a dispatch.
- Only subagents of this project directory are counted: not the main session, `claude -p` runs or siblings. Jobs
  dispatched without a tag are `untagged`. The duration of a job that was resumed includes the pause.

Comparing Fable and Opus on the same decisions: `docs/agents/fable-ab-test.md` (prepared, not run).

## Meter (`cimcime meter`)

Where the tokens of a period went, over **all** projects on this machine: main sessions, headless runs and agents;
agent jobs per kind with calls per job; models; each split into cache read, cache write, fresh input and output. Then
**outcome coverage**: how many finished jobs have a recorded outcome, overall and per kind, against the 50% gate.

    cimcime meter [--days 7] [--until 2026-12-25T01:12:00+03:00] [--json]

- It writes nothing, not even the job log. Labels and numbers only, no job titles.
- Each API message counts once. Tokens are unweighted; how the usage limit weighs them is not known.
- The gate is judged on the finished jobs of all projects. "known to job log" is the part `cimcime jobs` has logged;
  jobs of sibling systems are not in that log, so they never have an outcome.
- Coverage depends strongly on the period (on 25 Dec: 50.7% over 2 days, 33% over 7, 6.8% over 30), so its line names
  the period. Quote the two together.
- What cannot be read is listed as unknown. Without a readable job log the coverage is `unknown`, not 0%.

**Usage history.** Each time a usage verdict is asked for (`usage-check`, the continuity driver), the fresh reading
it saw is stored in `<state dir>/usage-history.db` (`CIMCIME_USAGE_HISTORY` overrides): first and last time seen, both
percentages, both reset times. No extra polling. Unchanged readings extend the last row; the newest 20,000 rows are
kept. A verdict never waits for this file: if another process holds it, the reading is skipped, and the next check
stores it if it is still the current one. If the file cannot be written at all, the verdict is the same.

## Plan budget (`cimcime plan-budget`)

Adds up raw tokens (cache reads included) per row of a plan and refuses a new job that does not fit. It reads; it
starts and stops nothing (it only brings the job log up to date, as `cimcime jobs` does). No hook calls it: run
`check` before each dispatch.

    cimcime plan-budget show
    cimcime plan-budget check --row Ritz --estimate 1.5M      exit 0 fits, exit 1 refused with the reason

The plan is `<state dir>/plan-budget.json` (`--plan` or `CIMCIME_PLAN_BUDGET` override; `--dir` names the transcript
directory, as for `cimcime jobs`). Example:

```json
{
  "ceiling": "70M",
  "start": "2026-12-24T17:28:00+03:00",
  "rows": [
    {"name": "Ritz", "cap": "4M", "words": ["ritz"]},
    {"name": "Exam", "cap": "9M", "jobs": ["a1b2c3d4"], "used": "1.2M"},
    {"name": "Carmack", "cap": "20M", "meter": "~/.local/state/carmack", "run_estimate": "1.5M"}
  ],
  "estimates": {"e5f6a7b8": "1.5M"}
}
```

- A job counts when it ended after `start` or is still running, with all its tokens. It belongs to the rows that list
  its id (6+ characters), else to the rows with a `words` text in its title. In two rows it counts in both and once in
  the total; both cases and jobs in no row are listed. Jobs in no row are not in the total.
- A running job counts the larger of its use so far and its entry in `estimates`; without an entry it is unknown.
- `used` is added by hand, for work no log shows. `meter` is a learner's state directory (`log/tokens.jsonl`). A
  learner run is logged only when it ends, so while one is in progress the meter is unknown, unless the row has a
  `run_estimate` (only with `meter`): that many tokens then count as running. A meter that cannot be read stays
  unknown.
- Unknown (unreadable or damaged data, a listed job not in the log) is shown as `unknown`, never 0, and refuses every
  `check`, because the total needs it.
- Two checks made before either job appears in the log do not see each other.

## Limits
- The picker is a static table: the job log informs people, it does not change picks by itself.
- Watch downgrade is deliberately blunt: a high-risk security task under watch gets sonnet.
- Fable is only reachable via opus-tier work declared as a written result; a very_high lookup gets sonnet, not fable.
- It recommends; callers enforce. Aliases are not mapped to concrete model IDs.
- Board reviews do not call the CLI per dispatch: `cimcime council start` calls `select_model` once per dispatch (kind `pinned:<model>`) and once for the review as a whole (kind `review`, complexity `high`), ADR-0024.

## Installing the Agent model hook, and what happens when it cannot run
Register one `PreToolUse` command with matcher `Agent` in `.claude/settings.local.json` or `~/.claude/settings.json`
(full block: `.claude/settings.owner.example.json`), then run `cimcime doctor`.

| Setup | Command |
|---|---|
| macOS, Linux, a checkout | `python3 -I "$CLAUDE_PROJECT_DIR/src/cimcime/model_hook.py"` |
| any system, installed with `uv tool install` (use this on Windows, where `python3` is a Store placeholder) | `"$HOME/.local/bin/cimcime" model-hook` |

`uv tool dir --bin` prints the folder if it is not `~/.local/bin`; on Windows without Git Bash write
`& "$env:USERPROFILE\.local\bin\cimcime.exe" model-hook`.

**Which Python.** Cimcime needs 3.11, but a headless run (launchd, cron, `claude -p`) often has only macOS's
`/usr/bin/python3`, which is 3.9. `model_hook.py` starts on any `python3` from 3.9 and runs itself again on the first
Python 3.11 or newer it finds: the checkout's `.venv`, the `uv tool` install, PATH, `~/.local/bin`, `/opt/homebrew/bin`,
`/usr/local/bin`, then the Pythons uv manages. The PATH of the run does not matter. This also covers the shims in
Carmack and Leonardo, which call this file with their own `python3`.

**When it cannot run, the Agent call goes ahead unchanged, and says so.** Blocking would stop every dispatch in every
project because of a broken cost guard, so the hook stays fail-open. The price is that such a call skips the picker
and the usage stop, so no failure is silent:

- no Python 3.11+, a failed import or an internal error: the user gets a `systemMessage`, the calling agent gets the
  same text as context, stderr gets a line, and `~/.local/state/cimcime/model-hook-errors.log` gets a row;
- `cimcime doctor` warns when that log has a failure from the last 24 hours;
- no usable `python3` at all, or a wrong path: the hook's own code never starts, so it cannot report. Claude Code
  records a hook error in the transcript only (a missing file is exit 2, which blocks the call). `cimcime doctor`
  therefore also runs the registered command with PATH `/usr/bin:/bin` and warns when it does not start. It runs only a
  command from `~/.claude/settings.json` or, inside Cimcime's own checkout, from that checkout's settings; one registered
  by another project is reported and not run. Run it after every change to the registration.

To block instead, add `"onFailure": "block"` to the hook entry: it covers a hook that never starts.

## Calls that keep their model: Carmack's topic-agent and spot-checker
Carmack has its own dispatch gate (its ADR-0026): it picks the model of a `topic-agent` and of a `spot-checker`, so
that no study is checked by the model that wrote it, and denies a call on another model. The Agent model hook
therefore never changes their model: no step down and no haiku cap, at any usage verdict. The usage stop does apply.
The picker is asked as for `[pinned:<model>]` with the complexity of the call's tag (default `med`), and when it refuses
the call is denied: at `stop_dev` unless the complexity is `low`, and a `high` or `very_high` one from `defer` on or
with an `unknown` verdict.

`model_hook.gated_by_carmack` requires all of this; otherwise the picker runs as for any other call:

- `subagent_type` is `topic-agent` or `spot-checker`;
- the call asks for `sonnet` or `opus`, or names no model, and a `[pinned:<model>]` tag does not contradict `model`.
  The tag may carry complexity, risk and `written` as usual (`[pinned:opus med low]`); a pinned tag that cannot be read
  is refused. A full id of one of the two models, current or older (`claude-opus-5-5`), counts as its alias, and an
  older one is still replaced by the alias;
- the session's project (`CLAUDE_PROJECT_DIR`, set by Claude Code) contains `ops/topic-cap-hook.sh`,
  `ops/topic_cap_hook.py` and `src/carmack/learner_model.py`, and its `.claude/settings.json` registers that hook for
  `Agent` calls.

Limit: this shows that the gate is installed, not that it ran. Hooks run in parallel, and Carmack's gate lets a call
pass when it finds no Python 3.11 or newer; such a call then runs on the model it asked for. If Carmack renames one of
these files or agents, the picker applies again: change both sides together.

## Decisions (owner m2278)

Kind `decision` (and the other Fable kinds, when declared `written`) bypasses the table: usage normal -> fable at any complexity; watch/unknown -> opus (never lower, fable disallowed); defer/stop_dev -> refused (decision deferred). Applies to Cimcime's significant decisions and board-style audits' synthesis step, not to routine work. The ADR-0001 gates are unaffected by which model decides.

## Fable on/off (owner m3198)
`[models] fable = false` in cimcime.toml (env `CIMCIME_FABLE=on|off` overrides; absent = on, unreadable = off
with a warning) makes `model-select` never return fable: what would be fable is opus, and with usage normal a
review of opus-built work (`self_review`) stays on opus instead of being refused. Cheaper tiers are unchanged.
The output JSON carries `"fable": true|false`.

## Profiles (owner, 2026-12-08)
Three built-in profiles: `economy`, `balanced` (default, exactly the rules above) and `max`. A profile only
changes the base tier, the bump and opus pins before the usage verdict and the worker cap run, so every
refusal is the same in every profile and `max` never lifts one.

| Knob | economy | balanced | max |
|---|---|---|---|
| Kind map | planning -> sonnet (risk high bumps it back to opus) | as above | lookup/formatting -> sonnet |
| Bump (rule 7) | risk high only | complexity high/very_high or risk high | same as balanced |
| `pinned:opus` | sonnet, except `board` and `board-cto` | as pinned | as pinned |
| Board mode (`council start`) | `single` unless `--owner-asked` | 3 councils/day | 5 councils/day |

Never changed by a profile: security, review and the Fable kinds stay at least opus as a base; a review
never gets the builder's model; Fable stays on `[models] fable` / `CIMCIME_FABLE` only (the owner's switch).
Pins change in one place, `model_selector.resolve_pin`, reached by the model hook (agent = the Agent call's
`subagent_type`) and by `council start` (agent = the persona); the agent frontmatter is not edited.

Active profile, highest first: env `CIMCIME_PROFILE`, `<data_dir>/profile.json`, `[profile] default` in
cimcime.toml, `balanced`. An unknown name or unreadable file is `balanced` with a warning, never `max`.
`cimcime profile show` prints the name, its source and the effective knobs; `cimcime profile set <name>
--reason "<why>" [--owner-approved "<msg ref>"]` writes profile.json and logs `profile -> <name>` in the
decision log (project cimcime). Switching to `max` without `--owner-approved` is refused (exit 1). When
`CIMCIME_PROFILE` is set, `set` warns that the env var still overrides the file. `cimcime status` shows a
`profile:` line, and `model-select` output carries `"profile"`.
