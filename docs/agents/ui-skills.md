# UI skills

Third-party UI skills integrated for Cimcime agents. Both sources are treated as untrusted data:
no install script, hook or binary from either repo is run. Status of the Impeccable part:
**not yet run, pending review.**

## Emil Kowalski skills (integrated, MIT)

Source: https://github.com/emilkowalski/skills, commit `f2a50de0df80919bea4a498af1c7d2b38bce5ebf`.
Copied unmodified into `.claude/skills/<name>/` with the MIT `LICENSE`; see
`.claude/skills/NOTICE-emilkowalski.md`. All files were read in full and contain only design
guidance (no URL fetches, settings changes or exfiltration instructions, no hooks).

| Skill | Use it for |
| --- | --- |
| `fix-layout-shift` | Find and fix content that jumps on load or after interaction (fonts, images, async data, hydration). Ships `scripts/shifts.cjs`, a Playwright script. |
| `review-animations` | Review motion code against a craft bar (easing, duration, origin, reduced motion). Marked `disable-model-invocation`: user-invoked only. |
| `gestures` | Drag, swipe and sheet interactions (track phase vs release phase, interruptibility). |
| `break-ui` | Stress-test a component with worst-case data behind a dev-only toggle; report what broke. |

Notes:
- `fix-layout-shift` asks the agent to `npm i -D playwright-core` and `npx playwright-core install ffmpeg`,
  run Chrome against a dev server, and have the user sign in themselves. Do not do this
  unprompted. `shifts.cjs` makes no network calls itself (it loads the configured `baseURL` in Chrome
  and runs `ffmpeg` with fixed arguments for `compare`). It was copied but never executed here.
- Sibling skills they cross-reference (`emil-design-eng`, `choreograph`, `animation-performance`,
  `pick-ui-library`) are not included; the references simply dangle.
- Each skill starts with a fixed "I'm ready..." greeting when invoked without a question.

### When Cimcime and agents use them

- First target: **Medici web UI review, read-only.** Use `break-ui` and `review-animations` in
  audit mode (`audit only` for layout shift): report findings, change no code.
- **FarmWatch**: only after its freeze is lifted. Until then, no runs against it.
- Fixes, installing Playwright and recording video are separate, explicit tasks, never part of a review.

## Impeccable (not integrated; investigation only)

Source: https://github.com/pbakaus/impeccable, commit `953ce393b6b6b7357ca076eb7fa04931b90ec655`
(package 4.13.1, Apache-2.0). Nothing was installed or executed.

### How `detect` works

- It is **not pure JS**. It is a Rust binary: `crates/detect/` (the rules) wired into
  `crates/cli/src/router.rs:165` (`"detect" => detect(...)`). `detect` on files or directories is
  local static analysis; on URLs it renders with a browser (`crates/detect/src/cli.rs:148`,
  `--cdp` attaches to a running Chromium, `cli.rs:76`).
- `cli/bin/cli.js` (the `npx impeccable` shim) locates the binary in this order (`cli.js:3-6`,
  `cli.js:96-`): `$IMPECCABLE_BIN`, the `@impeccable/cli-<os>-<arch>` optional npm dependency, the
  cache `~/.impeccable/bin/<version>/`, then **downloads** from
  `https://github.com/pbakaus/impeccable/releases/download/engine-v<ver>/impeccable-<target>`
  (`cli.js:29`, `fetch` at `cli.js:67`). The download is checked against SHA-256 digests in
  `skill/scripts/engine-checksums.txt` and refused if no digest is recorded (`cli.js:63-66`,
  mismatch throws at `cli.js:82`). Pinned engine: `ENGINE_VERSION` = 0.1.35; the darwin-arm64
  digest is `04bf9aec5d6718aac12c67576d693fee6c7e1b72c6fa98248ab27a69c18d1f34`.
- The skill launcher `skill/scripts/impeccable` (shell) does the same download into
  `$IMPECCABLE_HOME` or `~/.impeccable` (`impeccable:164`, `:259`).
- The `detect` crate itself has no HTTP dependency (`crates/detect/Cargo.toml`: only common, core,
  serde, regex). HTTP (`ureq`) lives in `account`, `context`, `live`, `skills`, `cli`.

### Network and telemetry

- `detect` on local files does not itself call the network, but the CLI router
  (`router.rs:111-125`) schedules **detached background workers** for `detect` (and context, install,
  update, check): `setup_report::schedule` and `schedule_taste` (`crates/cli/src/setup_report.rs:8-18`).
  - Setup report: at most once a day, only when signed in and consented
    (`crates/account/src/setup.rs:69-89`); suppressed by `CI` set, a telemetry opt-out, or `setup off`.
  - Daily update/version poll to `https://impeccable.style` (docs/CLI-CONTRACT.md:875, "Network: only
    the version poll"); skipped with `IMPECCABLE_NO_UPDATE_CHECK` or `IMPECCABLE_OFFLINE`.
  - Design-health/foundations upload after a full git-repo `detect`, only when signed in with the scope
    (docs/CLI-CONTRACT.md:3043-3049).
- Roll/choice telemetry goes to `https://impeccable.style/api` (`crates/context/src/telemetry.rs:44`).
  Opt-out: `DO_NOT_TRACK=1` (`telemetry.rs:57-62`) or `IMPECCABLE_NO_TELEMETRY`
  (`telemetry.rs:83`), `"telemetry": false` in `.impeccable/config.json`, or `impeccable telemetry off`.
  `IMPECCABLE_OFFLINE` also skips the roll request (`telemetry.rs:126`). README.md:236 describes it.
- Hooks: installing Impeccable adds Claude Code hooks that run even when the model's commands are denied
  and can download the engine (README.md:232). We do not install it or add its hook.

### Proposed safe way to run `detect` (not yet run, pending review)

1. Do not use `npx impeccable install` and add no hook. Do not run `npx impeccable` (auto-download).
2. Fetch the release asset for the pinned engine (0.1.35, `engine-v0.1.35`) by hand into a scratch
   dir, verify its SHA-256 against `engine-checksums.txt` from the pinned commit, then run it via
   `IMPECCABLE_BIN=<path>` so no download logic runs.
3. Environment: `DO_NOT_TRACK=1 IMPECCABLE_NO_TELEMETRY=1 IMPECCABLE_OFFLINE=1
   IMPECCABLE_NO_UPDATE_CHECK=1 CI=1 IMPECCABLE_HOME=<scratch dir>` (CI=1 also suppresses setup reports;
   a scratch `IMPECCABLE_HOME` keeps it out of `~/.impeccable`). Not signed in, so no uploads.
4. Read-only: run on a copy or checkout of the target, with file or directory targets only (no URL or
   `--cdp` scans), `--json`, and do not apply fixes. Preferably under a network-denied sandbox.
5. Verify before any trust: confirm with a network monitor that a first run opens no connections.
6. Status: **not yet run, pending review.** Owner approval needed before the first execution.
