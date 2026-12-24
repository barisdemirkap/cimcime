---
status: accepted
source: owner, 25 Dec, authority until Saturday; board run 20261224-220646-8e83
---

# Heavy jobs on the Mac mini share four units, held by kernel file locks

## Context

Test suites, mutation lists, renders and searches of several repos run at the same time on one machine with
four fast cores. At a load of 50 to 60 a suite got 17 minutes of processor in 41 minutes of clock, and tests
failed on their time limits. The learning lock (ADR-0025) covers learning batches only.

## Decision

`cimcime heavy [--cores N] [--timeout S] -- <command...>` (`src/cimcime/heavy.py`).

- **Units:** four files `heavy-unit-0..3` in the Cimcime state dir, each held by an `flock` of the wrapper. The
  kernel frees them when the wrapper dies. The command does not inherit the lock. The files are never deleted.
- **Elastic grant:** a job asks for up to N units (default 1, at most 4) and starts with as many as are free, at
  least one. The command reads the number from `CIMCIME_HEAVY_CORES`. No queue order and no priorities.
- **Killed wrapper:** the command runs in its own process group, and the unit files record that group, its start
  time and a job id. Whoever gets a unit with such a record ends the group first (TERM, KILL after 10 s). The
  group must be proven to be the recorded one: by the start time of its leader, or, when the leader is gone, by
  the job id in the environment of a member. In doubt nothing is killed and `heavy.log` says so.
- **End of a job:** processes that the command leaves in its group are ended too, because they would run on
  without a unit. A process with its own session (a database, a server) is never touched.
- **Time limit:** counted from the grant, default 3 h, exit code 124. Otherwise the exit code is the command's.
  TERM, INT or HUP to the wrapper ends the group.
- **Nested call:** when `CIMCIME_HEAVY_HOLDER` is a live process, the command runs directly, inside the units and
  the time limit of the outer job (its own `--cores` and `--timeout` have no effect), and is logged as nested.
- **Never in the way:** `CIMCIME_HEAVY_OFF=1`, an unusable state dir and Windows all run the command directly.
  Other repos copy `scripts/heavy-run.sh`, which reads the off switch itself and runs the command directly when
  cimcime cannot start. The gate removes a marker file just before the command starts, so the script knows
  whether it did, and never runs a command twice.
- **Evidence:** one JSON line per job in `heavy.log`; `cimcime heavy report` shows efficiency, cpu_s / (run_s x cores).

## Consequences

- A waiting job can wait longer than others that came later; there is no promise of order.
- A waiting job can outlast a foreground tool call of an agent: start heavy commands in the background.
- `cpu_s` counts only processes that were waited for by their parent; work of killed or detached processes is missing.
- The gate limits only what goes through it. Adoption in the other repos is separate work, and those scripts
  need a `cimcime` they can call (`CIMCIME_BIN`, PATH or `~/.local/bin/cimcime`).
- Four units is a first value. Below 0.7 efficiency for processor-bound jobs, try three.
