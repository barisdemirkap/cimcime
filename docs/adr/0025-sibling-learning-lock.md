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
