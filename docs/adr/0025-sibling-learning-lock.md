---
status: proposed
---

# One learning batch at a time across sibling systems, behind a Cimcime-owned lock

## Context

Leonardo and the coming Carmack (later maybe Columbus) learn in the background on the same Claude
account. Together they can starve owner work. Priority is: Cimcime owner work, then runtime deliveries,
then learning. Design source: Carmack `docs/plan/01-system-plan.md`, section 4.

## Decision

`cimcime learning-lock acquire|heartbeat|release|status --system <name> [--pid N]` (`src/cimcime/learning_lock.py`).

- State: one JSON file `learning-lock.json` in the Cimcime state dir, guarded by an `flock` on
  `learning-lock.lock` (the `workqueue` pattern). Fields: `holder`, `pid`, `acquired_at`, `heartbeat_at`,
  `last_holder`, plus a `waiters` table (system -> last refused attempt).
- `acquire` is granted only if the lock is free or stale (no heartbeat for 30 minutes, or the holder pid
  is dead), round-robin allows it, and usage allows it.
- Round-robin: a refused attempt (busy or round-robin) records the system as a waiter; entries expire
  after 1 hour. The last holder does not win twice in a row while another live waiter exists.
- Usage: only on `usage_guard.check()` verdict `normal` (watch, defer, stop_dev, unknown all refuse) and
  7-day usage below `LEARNING_CEILING_PCT` (final value 85, see the 2026-12-15 final amendment; first written as 60).
- Holders heartbeat at least every 5 minutes and release at batch end.
- CLI prints JSON; exit 0 when granted, 3 when busy or refused (reason in the JSON). `--pid` is required for
  acquire, heartbeat and release (a parent-process default is a short-lived `uv run` process, so the lock
  went stale at once). Heartbeat and release replies include the current `tier`.

## Consequences

- Dead holders free the lock without waiting 30 minutes; hung holders free it after 30.
- A usage refusal does not enqueue a waiter, so a refused system cannot block the others.
- Not in this change: the Leonardo driver (and later Carmack) must call acquire before each batch,
  heartbeat while it runs, and release after. Until then the lock guards nothing.

## Amendment 2026-12-15: usage tiers (owner decision 987)

Two systems may learn at the same time while usage is low. State changes from one holder to a
`holders` map `{system: {pid, acquired_at, heartbeat_at}}`; `last_holder` and `waiters` stay. The old
single-holder JSON is migrated on read. Each holder has its own pid, heartbeat and stale handling
(30 min without heartbeat, or dead pid), reclaimed per holder.

| Verdict and 7-day usage | Rule |
|---|---|
| `normal`, seven_day < 40 | up to `MAX_CONCURRENT = 2` holders |
| `normal`, 40 <= seven_day < 60 | one holder, round-robin as before; a second system is refused with reason `tier-single` and recorded as waiter |
| seven_day >= 60, or verdict other than `normal` | refuse (as before) |

- An existing second holder is never killed when usage rises; it finishes its batch and only new
  acquires are refused.
- `heartbeat` and `release` act on the named system only. Round-robin still applies when a slot is free.
- Status JSON gains `holders` (with per-holder `state`), `tier` (`low`, `single`, `closed`) and keeps
  `waiters` and `last_holder`. The legacy `holder`, `pid`, `heartbeat_at` and `state` fields mirror the
  first holder, so the CLI (acquire/heartbeat/release/status, `--system`, `--pid`, exit codes 0/3) is
  backward compatible.

## Amendment 2026-12-15: final thresholds 60/85 (owner Telegram 3910 + 3912)

The owner's final rule replaces the 40/60 tiers above (PR #235): `LOW_USAGE_PCT = 60`,
`LEARNING_CEILING_PCT = 85` (equal to the usage guard's `watch` threshold).

| Verdict and 7-day usage | Rule |
|---|---|
| `normal`, seven_day < 60 | concurrent: up to `MAX_CONCURRENT = 2` holders |
| `normal`, 60 <= seven_day < 85 | one at a time (`tier-single`): a second system is refused and recorded as waiter; an existing extra holder is kept |
| seven_day >= 85, or verdict `watch`, `defer`, `stop_dev`, `unknown` | closed: refuse, no waiter recorded |

The usage verdict is checked first, so `watch` (peak >= 85) is closed regardless of the 7-day figure.

## Amendment 2026-12-15: parallel arms within one learner (decision log 989)

A learner may run parallel category "arms" (for example Leonardo's practice-strategy category next to its
main category). This replaces the ad hoc holder name `leonardo-ps` that Leonardo used on 2026-12-15.

- A holder is named `<learner>:<arm>`; the plain `<learner>` holder is the learner's first arm. CLI:
  `cimcime learning-lock acquire --system leonardo --arm practice-strategy --pid N` (same for `heartbeat` and
  `release`). `--system` must not contain `:`; the learner name is the part before the first `:`.
- Each arm needs its own lock slot under the tier rules above (concurrent below 60% 7-day usage, one holder in
  the 60-85% band, closed at 85% or above). An arm is just a holder, so it has its own pid, heartbeat and
  stale handling.
- At most `MAX_ARMS_PER_LEARNER = 2` arms per learner; a third is refused with reason `arm-limit`. Other
  learners are not affected by that limit.
- Round-robin treats a learner's arms as one learner: an arm's own sibling never counts as a waiting rival.
- Within one arm (or a learner without arms) a learner may run up to 8 concurrent topic agents. This is a
  working limit for the driver, not enforced by the lock, which only counts arms.
- Note: the learning concurrency ADR is 0025. ADR-0007 is about unfetchable topics and is unrelated.

## Amendment 2026-12-16: one threshold model (Carmack retro P7)

`usage_guard` owns `LEARNING_CEILING_PCT` (= `WATCH_PCT`, 85) and `LOW_USAGE_PCT` (60). `cimcime usage-check`
now also prints `learning_allowed`, `learning_ceiling_pct`, `concurrency_tier` (`low` | `single` | `closed`)
and `learning_reason`; the learning lock's tier and every sibling driver read these fields instead of
keeping their own percent constants.

## Amendment 2026-12-16: Leonardo has no learning ceiling (decision 1131)

Owner decision 1131: only Leonardo and Cimcime use usage resources, so Leonardo has no learning ceiling and stops
only when the `usage-check` verdict is `defer`, `stop_dev` or `unknown`. `usage_guard.CEILING_EXEMPT_LEARNERS`
(`{"leonardo"}`) names the exempt learners; the lock resolves the learner of a holder key (`leonardo` and
`leonardo:<arm>` alike) and, for an exempt learner, skips the 85% ceiling (verdict `normal` or `watch` is granted at any
7-day value; above 60% the tier stays `single`). Every other learner keeps the ceiling described above, so
"the ceiling applies to all learners" no longer holds for Leonardo. `cimcime usage-check` output is unchanged.

## Amendment 2026-12-22: temporary exemption for Carmack, Columbus and Medici (queue 613)

The owner asked to use the full weekly limit within three days. Until 2026-12-25 04:00 Europe/Istanbul (01:00 UTC)
`carmack`, `columbus` and `medici` may learn above 85% in either window, on verdict `normal` or `watch`. The
usage stop (`defer`/`stop_dev`, 98% since decision 1195) and the refusal on `unknown` are unchanged, and above 60%
there is still one holder.
`usage_guard.TEMP_EXEMPT_UNTIL` holds the expiry; at that moment the 85% ceiling applies again with no change
needed. A missing, malformed or offset-less expiry means no exemption. A batch already running at the expiry is
not stopped; only new starts are refused.

`cimcime usage-check --learner <name>` gives the decision for that learner and prints `learning_ceiling_pct` and
`learning_ceiling_reason`. Without `--learner` the normal ceiling applies, so a learner that calls plain
`usage-check` does not get the exemption. The lock takes the learner from `--system`.
