# UI skills

How Cimcime agents review and fix web UI: four adapted skills, one planned detector and one planned
reviewer role. Third-party sources are treated as untrusted data: no install script, hook or binary
from either repo is run. Impeccable status: **not yet run, pending owner approval.**

## Emil Kowalski skills (integrated, MIT, modified by Cimcime)

Source: https://github.com/emilkowalski/skills, commit `f2a50de0df80919bea4a498af1c7d2b38bce5ebf`.
Copied into `.claude/skills/<name>/` with the MIT `LICENSE`, then adapted; the change list is in
`.claude/skills/NOTICE-emilkowalski.md`. All files were read in full and contain only design guidance
(no URL fetches, settings changes, exfiltration instructions or hooks).

| Skill | Use it for | Review-only mode |
| --- | --- | --- |
| `break-ui` | Worst-case data (long, short, missing, 0/1/1,000, Turkish locale) against a component; report what broke | `review only`: fixtures stay outside the repo |
| `fix-layout-shift` | Content that jumps on load or after interaction (fonts, images, async data, hydration, locale) | `audit only`: Phases 1-4, no code change |
| `review-animations` | Motion code against a craft bar plus reduced motion, flashing and low-end Android. User-invoked (`disable-model-invocation`); an agent brief names the file to read | Always review-only |
| `gestures` | Building or reviewing drag, swipe, sheet and hold interactions, with keyboard and no-drag alternatives | "Reporting findings" section |

What the adaptation added to all four:

- **Evidence per finding:** `file:line` or a screenshot/recording path, marked measured or inferred,
  a severity on the UX Reviewer 0-4 scale, a WCAG criterion where one applies, and a fix.
- **Accessibility (WCAG 2.2 AA):** `prefers-reduced-motion` and vestibular safety, keyboard and focus,
  dragging alternatives (2.5.7), target size (2.5.8: 24px floor, 44px aim, 48px for FarmWatch).
- **Turkish locale:** long words and legal names, dotted/dotless i casing, `tr-TR` numbers, dates,
  percent and plurals, `latin-ext` font subset.
- **Low-end Android:** 360px width, 4x-6x CPU throttling, expensive paint and layer rules.
- **No unprompted installs:** `fix-layout-shift` needs `playwright-core` and Playwright's `ffmpeg`
  only for its video script (`scripts/shifts.cjs`, copied but never executed here; it makes no network
  calls itself). Agents ask the owner first and otherwise use the no-install path. Adding a UI
  library (`gestures`) is likewise an owner decision.

## How the pieces fit

| Piece | Kind | Finds | Status |
| --- | --- | --- | --- |
| axe-core + Lighthouse | Deterministic tools | Machine-checkable WCAG failures (about 57% of real issues) | Planned with the UX Reviewer |
| Impeccable `detect` | Static detector (Rust binary) | Rule violations in source files (leads to confirm) | Not run; needs owner approval (below) |
| The four skills | Agent procedures | Worst-case data breaks, layout shift, motion and gesture problems, with causes and fixes | Integrated |
| UX Reviewer | Agent role (review-only) | Nielsen heuristics on real tasks, manual WCAG 2.2 pass, TR/EN copy | Planned (scope: `~/Projects/ux-agents-scope-2026-12-05.md`) |

Order of a review: deterministic tools first (axe, Lighthouse, and Impeccable once approved), then the
skills for what tools cannot see, then the UX Reviewer's heuristic and copy pass. The UX Reviewer owns
the single report: it merges skill findings into its own list, drops duplicates of tool findings, and
keeps its rules (at most 2 pages, severity 0-4, screenshot or `file:line` per finding, a fix of at most
1 day, spot-check of the top 10). Skills never replace the manual WCAG pass or real-user tests.
Impeccable output is a lead, not a finding: each item enters the report only after an agent confirms
it in the code or on screen.

Fixes are separate work: one issue and one small PR per accepted finding, with before/after evidence.
Installs, Playwright video and any Impeccable run are separate, explicit owner approvals.

## Usage plan: Medici first

Medici today (`~/Projects/medici`, PoC branches in `~/Projects/medici-*`) is a Python PoC with a CLI
and **no web UI code yet**. Its first UI is the thin localhost page in `docs/mvp0-spec.md` (Phase B):
ask box, answer with expandable sources, audit table with filter and CSV export, access admin form;
one static page, no framework build, Turkish and English users.

1. **Before the page exists:** put the skills' rules into its build brief instead of reviewing later:
   `lang` set per language, `Intl` formatting with `tr-TR`, `tabular-nums` and `table-layout: fixed`
   on the audit table, reserved space for the answer and sources, no decorative motion, every control
   keyboard-reachable with a 24px minimum target.
2. **When the page lands (review-only, local run with the synthetic demo corpus, no real data):**
   - `break-ui review only` on the audit table and the answer view: Turkish legal names, long document
     titles, `tr-TR` amounts and dates, 0/1/1,000 audit rows, refusal and error states.
   - `fix-layout-shift audit only` on the ask flow: the answer arriving, sources expanding, the table
     filtering, the language switch. No-install path first.
   - `review-animations` only if the page has motion; expected result is "little or none".
   - `gestures` does not apply (no drag or sheet UI) until a mobile surface exists.
3. **Report:** findings go into the UX Reviewer report or, until that role runs, GitHub issues
   labelled `needs-triage` with the evidence attached.
4. **Then, as separate approved tasks:** fixes, the Playwright video run, an Impeccable `detect` run.

**FarmWatch phone dashboard:** no runs until its freeze is lifted. Then `gestures` and
`review-animations` matter most (alarm acknowledge must have a plain 48px button, alarm states must
not flash more than 3 times a second (aim for 1Hz or none) or rely on motion alone), plus `fix-layout-shift` at 360px on a throttled
connection. Alarm copy and the alarm path change only with the owner's sign-off.

**Customer website-building bot (planned):** uses the same four skills as a pre-delivery check on the
sites it builds, in fix mode inside its own workspace; the install and evidence rules still apply.

## Design agents: design-plan and design-critic

Two Cimcime-native pieces for restyling an existing web app: the skill `.claude/skills/design-plan/`
(writes a markdown design spec) and the review-only agent `.claude/agents/design-critic.md` (tools
Read, Glob, Grep; model `sonnet`). They were inspired by the process and checklist idea of a private
kit, `tguin/design-studio-kit`, which has no license (all rights reserved). Only the general process
was learned from it; no text, template, CSS, token or script was copied, and nothing from it was run.
Both are written in our own words and structure, with WCAG 2.2 AA and Turkish locale (tr-TR formats,
İ/ı casing, long words) built in, as in the skills above.

How Cimcime uses them:

1. `design-plan` reads the target app and produces the spec: page inventory, 2-3 directions, token plan
   on the app's real CSS, data sheet, commit-button after-states, fidelity ledger.
2. A worker implements the spec in the target repo (the owner or Cimcime picks the direction first).
3. The worker takes screenshots through the existing browser/screenshot path, with the data sheet's
   synthetic data.
4. Cimcime dispatches `design-critic` with the PNG paths and the spec. It replies with a binary
   checklist and must-fix / should-fix / consider findings. It is a model judgement, not calibrated,
   and does not replace axe, Lighthouse or a human look.
5. One revision round by the worker on the must-fix items (and agreed should-fix), then a final
   screenshot check. No second loop without the owner.

Leonardo deliveries (leonardo repo) are gated before they reach the owner; Cimcime's relay step is in
`docs/agents/leo-delivery-relay.md`.

Dispatch note: the Agent model hook needs a tag in the description or an explicit model; the critic's
frontmatter pins `sonnet`, so dispatch it with `[pinned]` or pass the model.

## Vendored design-studio-kit (dsk)

Since 2026-12-09 the kit itself is copied into `vendor/design-studio-kit/` (verbatim) with the owner's
permission; see `VENDORED.md` for source commit and rules. This supersedes the "nothing was copied" line
above. The kit is for designing new app screens (iOS, Android, web) from a brief and rendering PNGs.

| Piece | Purpose | Model |
|---|---|---|
| agent `app-designer` | builds screens from a brief using the kit templates, tokens and components | opus |
| agent `dsk-design-critic` | review-only critic of rendered designs against a binary rubric (kit's `design-critic`, renamed because ours exists) | opus |
| skill `app-design` | process and rules for building (page inventory, token plan, data sheet, checks) | n/a |
| skill `design-critique` | the D/B/H/P/S/A checklist and feedback file format | n/a |
| skill `design-loop` | runs designer, critic, revise rounds up to N | n/a |

Relation to ours: `design-plan` and `design-critic` stay and remain the path for restyling an existing web
app. Use the kit when a brief needs new screens built from the kit's templates. The kit agents write into
`designs/<app>/` relative to the kit root, so run them with `vendor/design-studio-kit/` as the working
directory. Running its tools needs `npm install` there (Playwright) plus a Chromium; neither is installed
by the copy. The kit agents have no `[pinned]` tag in their description, so the Agent model hook needs an
explicit model when dispatching them.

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
2. Fetch the release asset for the pinned engine (0.1.35, `engine-v0.1.35`) by hand into
   your own subfolder of the scratch folder (at the end delete only that subfolder, by its full name), verify
   its SHA-256 against `engine-checksums.txt` from the pinned commit, then run it via `IMPECCABLE_BIN=<path>`
   so no download logic runs.
3. Environment: `DO_NOT_TRACK=1 IMPECCABLE_NO_TELEMETRY=1 IMPECCABLE_OFFLINE=1
   IMPECCABLE_NO_UPDATE_CHECK=1 CI=1 IMPECCABLE_HOME=<scratch dir>` (CI=1 also suppresses setup reports;
   a scratch `IMPECCABLE_HOME` keeps it out of `~/.impeccable`). Not signed in, so no uploads.
4. Read-only: run on a copy or checkout of the target, with file or directory targets only (no URL or
   `--cdp` scans), `--json`, and do not apply fixes. Preferably under a network-denied sandbox.
5. Verify before any trust: confirm with a network monitor that a first run opens no connections.
6. Status: **not yet run, pending review.** Owner approval needed before the first execution.

Before any UI work counts as done, run the surface checklist in `docs/agents/feature-surface-checklist.md`.
