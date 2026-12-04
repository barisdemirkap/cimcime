---
status: accepted
---

# Remote devices are reached over ordered SSH routes, diagnosed read-only, and every intervention is audited

On 2026-12-04 a site gateway (a Raspberry Pi) lost power several times, came back without its Wi-Fi
profile and stayed offline for two hours while its alarms repeated. Cimcime could not help: it guessed
the wrong SSH user, had no route to the device once the LAN path was gone, and had no standard set of
checks, so each question to the owner was a new guess. The diagnosis took a person an hour by hand.

## Decision

1. **Devices are configuration, not code.** A device is a `[remote.<name>]` table in `cimcime.toml`:
   ordered `routes`, the `services` it must run, and named `actions`. The private config holds the
   owner's devices; the repo holds none.
2. **Routes are plain `ssh` destinations, tried in order.** Users, keys and jump hosts stay in
   `~/.ssh/config`. The usual pair is the LAN address first and a VPN address through a jump host
   second, so the same command works when the device is in another building. Cimcime does not carry
   an SSH library or store credentials.
3. **`remote doctor` is read-only and reports evidence.** One probe script per call covers boots in the
   last 24 h, unclean shutdown, default route, internet, DNS, clock sync, saved Wi-Fi profiles,
   root filesystem state, disk, failed units and the configured services. A check that could not
   run is `unknown`, never `ok`. Reaching the device over a fallback route is itself a warning.
4. **Interventions are named and audited.** `remote run` executes only actions listed in the config.
   `remote exec` runs an ad-hoc command for cases no action covers. `remote wifi-add` saves a Wi-Fi
   profile with the password sent on stdin only. Each of these, including an attempt on an
   unreachable device, appends a line to `remote-audit.jsonl` in the state dir (mode 0600).
5. **Approval follows ADR-0001.** Diagnosis needs no approval. An action that interrupts the device
   (reboot, network restart) or changes its configuration needs the owner's go-ahead in the
   conversation first, unless the owner asked for it in that message.

## Consequences

- The audit log and the allowlist are a record and a guard against mistakes. They are not a security
  boundary: an agent with a shell can call `ssh` directly. The agent definition tells Cimcime to use
  `remote` so that interventions are recorded.
- A device with no working route cannot be helped from here. That case (no uplink at all) needs the
  device to recover by itself, which is the device's own job (a provisioning hotspot, a watchdog).
- The probe assumes a Linux host with systemd. Other hosts report most checks as `unknown`.
