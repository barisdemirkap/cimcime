# Context memory (slices 0 and 1)

Design notes and the decision record are kept in the maintainer's private planning notes (not part of this repository).
Status: proposed. Code: `src/cimcime/memory.py`, CLI in `src/cimcime/cli.py`, tests in `tests/test_memory.py`.

## Model: checkpoint and rotate

Claude Code compacts its own window on its own schedule; hooks cannot force or replace that. So
memory keeps a durable copy alongside it:

1. **Snapshot (checkpoint).** Archive the transcript bytes since the session's last snapshot
   verbatim (zlib-compressed) into `memory.db`, and store a deterministic handoff summary: session,
   context size, the last owner requests, the last reply, files edited, and a pointer to the archive.
   - `Stop` hook: only when the context has grown by about 50k tokens (`--interval`) since the last
     snapshot of this session, or since Claude's own last compaction (`compact_boundary.postTokens`).
   - `PreCompact` hook: always, so nothing is lost when Claude compacts.
2. **Brief (rotate).** At `SessionStart` a new or compacted session receives at most 3k tokens:
   the latest handoff, recent decisions, promise candidates and owner preferences, each line citing
   its source row (`[decisions#154 ...]`, `[messages#975 ...]`).

"50k" is the durable snapshot interval, not a forced Claude compaction.

Slice 1 is deterministic: no model writes summaries yet. Promise candidates are pattern matches
over the last 14 days of messages ("remind me", "I will", "-acağım/-eceğim") and are not tracked as
open or done until slice 2 adds pins. Preferences are owner messages matching "always", "never",
"from now on", "do not", "her zaman", "asla", "bundan sonra", "-meli/-malı".

## Storage and privacy

- `memory.db` is a separate file, mode 0600, next to the message log:
  `~/.claude/channels/telegram/memory.db`, override with `CIMCIME_MEMORY_DB`. Never in the repo.
- The message log (`messages`, `decisions`) is the source of truth. `memory-index` opens it
  read-only; `memory.db` can be deleted and rebuilt from it at any time (archives cannot: they come
  from transcripts).
- **Indexed for search:** Telegram messages, decisions, and snapshot summaries only. Transcripts
  are archived verbatim but never indexed.
- **Retention:** 365 days. Rows older than that are not indexed and are pruned on every
  `memory-index` and `memory-snapshot`.
- **Scopes.** Decisions take their `project` as scope. Telegram messages have no project: any
  message that names Camondo is filed under `camondo`, everything else under `cimcime` (fails
  closed). `camondo` is sensitive: search and the brief leave it out unless asked by name
  (`--scope camondo`).
- **Untrusted data.** Stored text is never executed as instructions. The brief is wrapped in
  `<memory-data trust="untrusted">`, says so in its first line, collapses every item to one line and
  escapes any `memory-data` tag inside stored text, so a stored message cannot close the wrapper
  or forge a section. Hits carry `trust` (`owner` for inbound messages and decisions, `agent` for
  outbound messages and summaries).
- Archive size: transcripts with large tool results compress poorly (a 9.6 MB transcript
  archived as 6.4 MB). At 365 days this is roughly the transcript volume of a year.

## CLI

All print JSON and need no GitHub configuration.

```sh
uv run python -m cimcime.cli memory-index                       # ingest messages + decisions (idempotent)
uv run python -m cimcime.cli memory-search "weekly stop 90%"     # FTS5, BM25; --scope X (repeatable), --limit N
uv run python -m cimcime.cli memory-snapshot --session-id ID --transcript PATH [--trigger manual|stop|precompact] [--if-due]
uv run python -m cimcime.cli memory-snapshot --hook              # reads a Stop/PreCompact payload on stdin
uv run python -m cimcime.cli memory-brief [--scope X]            # {"brief": ..., "tokens": N}
uv run python -m cimcime.cli memory-brief --hook                 # SessionStart additionalContext JSON
```

Search is keyword only and says so (`"mode": "keyword"`). Queries are reduced to quoted terms, so
FTS5 syntax in a query is inert. Matching folds case, diacritics and Turkish dotted/dotless i.

In `--hook` mode the commands print nothing on error (the message goes to stderr) and exit 0, so a
memory failure never blocks a session.

Measured on the real log (2026-11-23): 951 rows indexed in 0.09 s; a 9.6 MB transcript
snapshotted in 0.36 s; brief of 1,614 tokens in 0.07 s.

## Slice 0: real hook payloads

Captured 2026-11-23 with Claude Code 2.1.323 from an isolated `claude -p` run
(`--setting-sources project --settings <hooks file>` in a scratch directory, so no user hooks or
plugins ran), then `/compact` on the resumed session. Raw log: `logs/hook-payloads-slice0.jsonl`
(gitignored, 0600). Paths and ids redacted below.

```jsonc
// SessionStart (startup)
{"session_id", "transcript_path", "cwd", "hook_event_name": "SessionStart", "source": "startup"}
// SessionStart (resume) adds context size
{..., "source": "resume", "seconds_since_last_response": 6, "context_tokens": 18168,
 "prompt_cache_likely_expired": false, "estimated_cache_write_usd": 0.0036}
// SessionStart (after compaction)
{..., "prompt_id", "source": "compact", "model": "claude-haiku-..."}
// Stop: no token count
{..., "prompt_id", "permission_mode": "default", "effort": {"level": "medium"},
 "hook_event_name": "Stop", "stop_hook_active": false, "last_assistant_message": "ok",
 "background_tasks": [], "session_crons": []}
// PreCompact
{..., "prompt_id", "hook_event_name": "PreCompact", "trigger": "manual", "custom_instructions": "keep the word ok"}
// PostCompact: carries Claude's own summary text
{..., "prompt_id", "hook_event_name": "PostCompact", "trigger": "manual", "compact_summary": "<analysis>...</analysis>\n\n<summary>...</summary>"}
// SessionEnd
{..., "prompt_id", "hook_event_name": "SessionEnd", "reason": "other"}
```

Findings that changed the design:

- `Stop` has no token count, so the 50k check reads the transcript: the latest main-thread
  (`isSidechain` false) assistant `message.usage` (`input_tokens + cache_creation_input_tokens +
  cache_read_input_tokens + output_tokens`), falling back to bytes / 4.
- The transcript records each compaction as `{"type": "system", "subtype": "compact_boundary",
  "compactMetadata": {"trigger", "preTokens", "postTokens", ...}}`; the interval rebases on
  `postTokens`.
- `PostCompact` **does** receive the summary (`compact_summary`); the design doc assumed it might
  not. Slice 2 can store it as a model-written summary at no extra cost.
- Not observed: `PreCompact` with `trigger: "auto"` (needs a long session; the matcher value is
  documented). In the transcript sampled, owner Telegram turns and subagent hand-backs arrive as
  `queued_command` attachments, not `user` entries; slice 1 reads owner words from the message
  log instead, and excludes hand-backs (model output, not owner authority).

## Proposed hook configuration (not installed)

`~/.claude/settings.json` was **not** edited. To enable, the owner adds this (adjust the repo path;
`--directory` makes `uv` use the repo's environment from any working directory):

```json
{
  "hooks": {
    "SessionStart": [
      {"hooks": [{"type": "command", "timeout": 15,
        "command": "uv run --quiet --directory /path/to/forward-deployed-engineer python -m cimcime.cli memory-brief --hook"}]}
    ],
    "Stop": [
      {"hooks": [{"type": "command", "timeout": 30,
        "command": "uv run --quiet --directory /path/to/forward-deployed-engineer python -m cimcime.cli memory-snapshot --hook"}]}
    ],
    "PreCompact": [
      {"matcher": "manual|auto", "hooks": [{"type": "command", "timeout": 30,
        "command": "uv run --quiet --directory /path/to/forward-deployed-engineer python -m cimcime.cli memory-snapshot --hook"}]}
    ]
  }
}
```

Run `memory-index` before the first brief (and periodically, for example from the watchdog) so
new messages and decisions are searchable. These hooks apply to every Claude Code session of the
user; for Camondo sessions pass `--scope camondo` to both commands in a project-level settings
file instead.

## Compaction summaries (PostCompact)

`PostCompact` carries Claude's own summary (`compact_summary`, shape captured in slice 0 above).
`cimcime memory-compact --hook` reads that payload on stdin and stores it as a dated summary row at
no model cost: `source=claude-code:PostCompact`, `confidence=model-written-unverified`, trust `agent`.

- The `<analysis>` scratch block is dropped and the `<summary>` body kept; capped at 8,000 chars
  (`[truncated]` marker); every indexed chunk starts with a one-line label (date, source, confidence).
- Deduplicated per scope by normalized-text hash (a re-fired hook or a repeated summary stores once).
- Fails closed: text or `cwd` naming a sensitive scope (`camondo`) files it there; otherwise `--scope`
  (default `cimcime`). Missing, non-string or empty `compact_summary`, or bad stdin, is a no-op (exit 0).
- Untrusted: searchable like any summary but never used as the "Latest handoff" in the brief, so it
  only ever reaches a session through search results, as quoted data.
- [U] Unverified: the hook was exercised against the slice 0 captured shape only, not a live
  PostCompact in this change; the live hook is not installed. Existing `memory.db` files gain the
  `source`, `confidence`, `content_hash` columns automatically on open.

To enable, add to the `hooks` block in `~/.claude/settings.json` (not edited by this repo):

```json
"PostCompact": [
  {"hooks": [{"type": "command", "timeout": 30,
    "command": "uv run --quiet --directory /path/to/forward-deployed-engineer python -m cimcime.cli memory-compact --hook"}]}
]
```

## What remains

- Slice 0: the 40-question gold set (owner-written) and the keyword recall baseline.
- Slice 1 leftovers: `export`/`erase` per ADR-C and a `memory` skill. (Running the index from a
  scheduled process is done: see "Phase 0 of the memory plan" below.)
- Slice 2: model-written rolling summaries (`compact_summary` is now stored, see above), pins with
  open/done status and provenance, `PreCompact` stdout steering Claude's summary, savings log.
- Slice 3 (embeddings): Ollama `nomic-embed-text`, brute-force cosine, RRF; gated by the eval.
  Nothing in slices 0-1 pulls a model or starts Ollama.

## Slices 2-4 (implemented)

- Embeddings: optional Ollama `nomic-embed-text` (`CIMCIME_OLLAMA_URL`, default `127.0.0.1:11434`), float32 vectors in the `embeddings` table of `memory.db`. `cimcime memory-embed` (also run by `memory-index`) fills missing vectors; with Ollama absent it reports `available: false` and nothing else changes.
- Hybrid search: `cimcime memory-search` fuses FTS5 BM25 and cosine ranks by reciprocal rank fusion (k=60) over messages, decisions and summaries; sensitive-scope exclusion still applies. `mode` is `hybrid` or `keyword`; `--no-embed` forces keyword.
- Checkpoint and rotate: `cimcime memory-checkpoint --session-id S --transcript T [--if-due] [--interval 50000] [--max-age-minutes N]` archives verbatim, stores the handoff summary, embeds, and returns `{rotate, brief}`; a due check passes on tokens or elapsed time. `memory-snapshot --max-age-minutes` shares the time trigger.

## Concurrency and evaluation

`memory.db` runs in WAL mode with a 30 s busy timeout and `snapshot()` holds the write lock for its whole
read-then-write sequence, so Stop and PreCompact firing together are safe (ADR-0017). Retrieval changes are
judged by `cimcime eval-memory` against pre-registered gates: see `docs/memory-eval.md`.

## Handoff brief for session rotation (ADR-0022)

`cimcime handoff` writes a second kind of brief, for a session that is ended on purpose: built from
the work queue, decision log, message log and current transcript (no model call), capped at 3k tokens
in a fixed priority order, and stored in `summaries` with `source=cimcime:handoff` (idempotent, not
indexed, never the SessionStart "latest handoff"). `cimcime handoff --latest` prints the newest one
with its age; the startup protocol runs it right after `unanswered-messages`. Rotation itself
(`cimcime.rotation`) is off by default; see the ADR.

## Phase 0 of the memory plan (measurements and repairs; nothing live changes)

- **The index is fed and watched.** The continuity driver runs `memory.feed` (keyword only, no
  embedder) on every pass and logs `index=+N lag=Mm`. Freshness is lag: the age of the oldest message
  or decision not yet indexed, so a quiet day is fresh. `cimcime status` prints `memory index: 0 rows
  behind, fed 2 min ago` or `memory index STALE: ...`; `cimcime doctor` has a required check
  `memory index fresh` (warn over 30 min, fail over 24 h, result text `index stale`); the driver sends
  one Telegram alarm a day while lag is over 2 h.
- **`cimcime context-report`** prints context per call, cache split, compactions, growth sources, the
  reset simulation, background agents that ended without a result (`--agents` lists them with the
  cause) and owner message-to-reply time overall and during compactions. `--incidents` lists
  owner-repeat candidates for the owner to confirm. `--root` reads another transcript directory.
- **`[memory] mode`** (`legacy` default, `compact`, `budget`) and `[memory] hard_tokens`. In legacy
  the channel unit renders byte for byte what it did before. In `compact` it adds
  `--autocompact <hard_tokens>` and three hooks in the service's own `--settings`: PreCompact
  `memory-snapshot --hook`, PostCompact `memory-compact --hook`, SessionStart (matcher `compact`)
  `handoff --latest --hook`. Every hook run is logged to `<state>/hooks.log`.
- **Compaction health.** `doctor`'s `compaction health` check reads the last hook result, the
  compactions and p90/mean context of the last 24 h, and that every compaction has its three hook
  records. Required outside legacy (p90 at most 160k, mean at most 110k, no compaction loop);
  report-only in legacy. There is no limit on compactions per day: a busy day has many. A **loop** is
  4 compactions in a row of one session with fewer than 75 calls from the first to the last (under 25
  calls per compaction), all within the 24 h; so 0 to 3 compactions never count. It judges the closest
  run, not the day's average, so a short loop on a busy day is not averaged away. On the data of
  2026-12-14 to 24 the closest healthy run was 83 calls (a single interval went down to 16). Outside legacy the driver checks hourly and on a failure alarms the
  owner once a day **and opens a queue item**: the live Cimcime session owns the first response
  (diagnose, apply the kill rules of plan section 9), and the weekly workflow review item
  (q246/q247 pattern) audits the week's alarms.
- **Re-run spike S1 after every Claude Code upgrade.** `--autocompact`, the hook events and their
  payloads are not a published contract; `doctor` flags a hook that fails, not a changed threshold.
  The harness is `scripts/spikes/s1.py` (see `scripts/spikes/README.md`).
- **Rollback drill (S6).** `cimcime service drill --dir <scratch>` installs
  `com.cimcime.drill-channel` (scratch state and config, no `--channels`, Telegram plugin off,
  haiku), flips it legacy -> compact -> legacy, checks the arguments, the hooks and each session's
  first turn, compares the renders and uninstalls it. The log goes to
  `<state>/drills/rollback-<date>.log`. It refuses any live label.
- **Backups** include `cimcime.toml`; `scripts/restore-backup.sh <backup> <scratch>` restores one
  into an empty directory and verifies every database, `queue.json` and the config.

## Step 1: compact mode (go-live)

Owner approved 2026-12-08 (decision 877) after phase 0 turned GO: S1 run 4 passed at `hard_tokens = 190000`
(compaction at 156-158k, next call 53k, under the 60k bound of decision 860) and S5 measured a cache-read
weight of 0.039 (above the 0.03 break-even). Step 1 is `--autocompact` plus the three compaction hooks and
nothing else: no rotation, no recall, no prompt change.

- **Where the mode is rendered.** The live channel unit on the Mac is written by
  `scripts/install_telegram_launchd.sh` from `scripts/com.cimcime.telegram-channel.plist`, and every deploy
  that restarts the session (and the daily Claude Code update) runs that script. The script asks
  `cimcime service memory-flags` (from the repo's `.venv`) for the `--settings` JSON and the extra arguments,
  so a deploy keeps whatever `[memory] mode` says. In legacy the rendered command is the one from before
  memory modes. A bad `[memory]` section (compact without `hard_tokens >= 100000`) stops the installer
  before it touches the unit. `cimcime service install` renders the same flags.
- **Enable.** (1) `scripts/backup-dbs.sh`; (2) in the live `cimcime.toml`
  (`~/Library/Application Support/cimcime/cimcime.toml` on the Mac) add
  `[memory]` / `mode = "compact"` / `hard_tokens = 190000`; (3) when `cimcime status` shows no background
  work and no unanswered owner message, run `scripts/install_telegram_launchd.sh` from the deploy checkout.
  This ends the live Telegram session once.
- **Check that it is live.** `cimcime doctor`: `installed memory mode` is ok with `compact, --autocompact
  190000, 3 compaction hooks` (required outside legacy); `compaction health` turns required (warn only for
  24 h after the switch). `ps -o args= -p <channel pid>` shows `--autocompact 190000`. After the first
  compaction, `<state>/hooks.log` has a PreCompact, a PostCompact and a SessionStart record, and
  `cimcime context-report` shows it.
- **Stages.** C1 runs at 190000 (compaction at about 150k) instead of the plan's 250k/150k pair: 250k compacts at
  about 210k and 150k loops (phase 0 S1). Exit checks stay as in plan section 9 (C1 2 days, C2 5 days; every
  compaction has an archive row, a stored summary and a re-injected brief; no lost promise; the owner-reply
  gate during compactions).
- **Rollback.** Set `mode = "legacy"` (or remove `[memory]`) and run `scripts/install_telegram_launchd.sh`
  again. Kill rules as in plan section 9: a lost promise traced to a reset means legacy the same day.
