---
status: proposed
---

# Workers are metered from transcripts, capped per day behind an off-by-default flag, calibrated against the usage windows, and owner-blocked queue items are parked as awaiting_owner

Plan work package 4 (cimcime-next plan, sections 3 and 4). `general-purpose` workers used about as many
cached tokens as the main session (finding D), but nothing measured them per day, nothing could stop
them before the coarse `usage_guard` thresholds, and nobody knew how many tokens one percentage point of
the 5-hour or 7-day window is. Separately, a queue item waiting for the owner had no status of its own:
it stayed `pending`, so the driver nudged for it and the stall alarm fired on it.

## Decision

1. **Worker meter** (`cimcime worker-meter [--dir] [--since] [--json]`, module `worker_meter`). A worker
   is any subagent transcript (`<session>/subagents/agent-*.jsonl`) in the session's project transcript
   directory; its agent type is `agentType` from the sibling `.meta.json` (else `unknown`), its model the
   API response's `model`. Tokens = input + cache write + cache read + output per API call, records merged
   by `message.id`. Day = UTC date. Aggregates only, no transcript text. Nothing is stored: the
   transcripts are the record; a SQLite meter (plan section 3) can come later if transcripts prove
   insufficient.
2. **Daily cap**, off by default: `[workers] daily_token_cap` in `cimcime.toml`, overridden by
   `$CIMCIME_WORKER_DAILY_CAP`; 0, empty or absent is off; only a positive integer is a cap, and anything
   else (true/false, a float, a negative, text) is off with a warning on stderr (a typo must not block
   dispatch). Metering never blocks dispatch either: malformed transcript lines are skipped and counted,
   and if metering fails outright the cap is *unknown* and nothing is refused. Because a cap that is
   configured but not enforced must leave a trace, an unreadable transcript file adds a stderr warning
   (tokens may be undercounted), and `cimcime status` prints a `worker daily cap:` line (off, used / cap,
   or used unknown with the error). When on and today's worker tokens reach it, `model-select` refuses every
   kind that is neither `pinned:<model>` nor translation/lookup/formatting, with a reason starting
   `worker-daily-cap`, at any complexity. The existing rule "refused -> queue it" then applies; the
   refusal carries `resets_at` (next UTC midnight, ISO and epoch) and the agent file queues the job
   with `--not-before` set to it (an already claimed item: `queue defer <id> --until` it), so the queue does not churn on a refused job until midnight. A
   refusal from the usage rules keeps its own reason. `model_selector` stays free of Cimcime imports:
   it takes a boolean; the CLI computes it. Rollback: unset the value.
3. **Calibration** (`cimcime usage-calibrate`, read-only). Pairs the usage monitor's `usage.json`
   history plus the current `statusline.json` reading with metered tokens from all project transcripts
   (the windows are account-wide). Readings are cut into segments (no decrease, no gap over 40 min, no
   reading at 99% or more, no longer than the window), trimmed to change points; the estimate is total
   tokens / total pp. Next to it, it prints each rising segment's own tokens per pp as min / median /
   max; the printed range spans both those and the integer-rounding range (+-1 pp per segment), so it is
   never narrower than the data, and a per-segment spread above 2x is flagged as unreliable for setting
   a cap. It prints a number only with at least 3 rising segments, 10 pp, and pp >= 2 x segments;
   otherwise it says which condition failed. The figure is not a bound either way: usage without a
   transcript here adds pp but no tokens (understates it); a reset followed by a rise past the previous
   value inside one check gap reads as a small rise (overstates it, undetectable from history). It holds
   for the period's model mix only. `usage.json` keeps about 4 days of checks, so the output says when
   the 7-day figure has not seen a full window. The first live run (2026-12-05) gave spreads of 6x
   (5-hour) and 4x (7-day): not yet fit for setting a cap. The plan's alternative, 20 sequential calibration runs, spends
   quota to learn what existing history already shows; it stays available if the history proves too
   noisy.
4. **`awaiting_owner` queue status**: `queue await <id> --note`, `queue release <id> [--note]`. An
   awaiting item is never due, so `queue next`, the nudge, `defer_due` and the stall alarm skip it.
   `queue defer` refuses it: only `queue release` un-parks it. Release stamps `released_at`, and the
   item counts as due from then, not from creation, so the lost-time ledger, `queue wait` and the stall
   alarm do not count the awaiting period. Re-running `queue await` keeps the first `awaiting_since`;
   `queue done` clears it. `queue list` lists the item once, under `awaiting_owner` with its age (amended
   2026-12-07, token audit: it was also repeated in `items`; no reader used that copy); `status` shows the age (`awaiting 26h`) and flags an
   ask older than 24 h as stale; the handoff brief lists it in its own section. Asking the owner adds
   no outbound message category: a gate goes through the approval flow, any other ask rides on the next
   message already sent. Release is an explicit command; binding release to an owner message id on the
   decision (plan section 3, ADR-0019) is not done here.

## Compatibility

`queue.json` gains only a status value, an `awaiting_since` key on awaiting items and a `released_at`
key on released ones (ADR-0019 additive rule). Old files load unchanged. Old code reads an awaiting item as open and never due (its checks are
`pending`, `active`, `done`), so rolling back the code strands nothing silently: the item shows in the
old `queue list` and can be released with old code's `queue defer` (new code refuses `defer` on it on
purpose). On rollback, old code's handoff brief shows an awaiting item only among items created in the
last 24 h, so after a rollback check `queue list` for `awaiting_owner` items.

## Consequences and limits

- Workers started outside the session's project directory, and `claude -p` runs, are not metered
  (`[workers] transcript_dir` can point the meter elsewhere).
- The cap uses the same token measure as calibration, so a cap can be set as pp x tokens per pp. Cache
  reads dominate that measure; how the plan weighs them is not known, which is why calibration also
  prints the ratio without cache reads.
- `model-select` reads today's subagent transcripts on each call when the cap is on (files not written
  today are skipped by mtime).
- An awaiting item has no automatic nudge or alarm, by design. The only ageing signal is its age in
  `queue list` and `status`, flagged stale after 24 h; an open decision bound to it stays consistent
  for as long as the owner does not answer.
