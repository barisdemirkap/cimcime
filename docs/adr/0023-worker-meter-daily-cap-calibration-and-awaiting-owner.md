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
   `$CIMCIME_WORKER_DAILY_CAP`; 0, empty or absent is off; an invalid value is off and reported (a typo
   must not block dispatch). When on and today's worker tokens reach it, `model-select` refuses every
   kind that is neither `pinned:<model>` nor translation/lookup/formatting, with a reason starting
   `worker-daily-cap`, at any complexity. The existing rule "refused -> queue it" then applies. A
   refusal from the usage rules keeps its own reason. `model_selector` stays free of Cimcime imports:
   it takes a boolean; the CLI computes it. Rollback: unset the value.
3. **Calibration** (`cimcime usage-calibrate`, read-only). Pairs the usage monitor's `usage.json`
   history plus the current `statusline.json` reading with metered tokens from all project transcripts
   (the windows are account-wide). Readings are cut into segments (no decrease, no gap over 40 min, no
   reading at 99% or more, no longer than the window), trimmed to change points; the estimate is total
   tokens / total pp with the range integer readings allow (+-1 pp per segment). It prints a number only
   with at least 3 rising segments, 10 pp, and pp >= 2 x segments; otherwise it says which condition
   failed. The figure is a lower bound (usage without a transcript here adds pp but no tokens) and holds
   for the period's model mix only. The plan's alternative, 20 sequential calibration runs, spends
   quota to learn what existing history already shows; it stays available if the history proves too
   noisy.
4. **`awaiting_owner` queue status**: `queue await <id> --note`, `queue release <id> [--note]`. An
   awaiting item is never due, so `queue next`, the nudge, `defer_due` and the stall alarm skip it.
   `queue list` returns it under `awaiting_owner`, apart from `items`; `status` and the handoff brief
   list it in their own section. Release is an explicit command; binding release to an owner message
   id on the decision (plan section 3, ADR-0019) is not done here.

## Compatibility

`queue.json` gains only a status value and an `awaiting_since` key on parked items (ADR-0019 additive
rule). Old files load unchanged. Old code reads an awaiting item as open and never due (its checks are
`pending`, `active`, `done`), so rolling back the code strands nothing silently: the item shows in the
old `queue list` and can be released with `queue defer`.

## Consequences and limits

- Workers started outside the session's project directory, and `claude -p` runs, are not metered
  (`[workers] transcript_dir` can point the meter elsewhere).
- The cap uses the same token measure as calibration, so a cap can be set as pp x tokens per pp. Cache
  reads dominate that measure; how the plan weighs them is not known, which is why calibration also
  prints the ratio without cache reads.
- `model-select` reads today's subagent transcripts on each call when the cap is on (files not written
  today are skipped by mtime).
