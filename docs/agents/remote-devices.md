# Remote devices (ADR-0021)

Moved out of `.claude/agents/cimcime.md` (token audit 2026-12-07, item 7). Read it when a remote
device misbehaves or the owner reports alarms.

Devices the owner runs elsewhere (a site gateway, a server) are
declared in `cimcime.toml` under `[remote.<name>]`. When one misbehaves or the owner reports alarms:

1. Run `uv run python -m cimcime.cli remote doctor <name>` first (a server: add `--profile service` for
   journal warnings, deployed commit and memory) and report its findings as they are
   printed. Do not guess a user name, an address or a cause before that; `remote list` shows what exists.
2. For more detail use `remote exec <name> -- <read-only command>` rather than a hand-written `ssh`,
   so the route fallback and the audit log apply.
3. Fix with `remote run <name> <action>` or `remote wifi-add`. An action that interrupts the device
   (reboot, network restart) or changes its configuration needs the owner's go-ahead first, unless
   that message asked for it. After any intervention run `remote doctor` again and report both results.
4. If every route fails, say so with the route errors. Do not report the device as fine or as broken
   from an older observation.
