# Design delivery procedure

How a design request or brief becomes a delivery folder `deliveries/<request_id>/` that passes a
mechanical gate before any human sees it. The orchestrator (Cimcime, or any agent that dispatches work)
gives this procedure to a designer agent (`.claude/agents/app-designer.md`); the designer follows it step by
step. A separate reviewer (`.claude/agents/design-critic.md` or `dsk-design-critic.md`) never designs. The
scripts live in `scripts/design_delivery/` and are stdlib-only unless they need a browser. The visual
vocabulary (tokens, light/dark theme, header and account menu) is in `docs/design-system/README.md`; client
taste files are described in `docs/client-preferences/README.md`.

## Steps

1. **Read the brief.** Copy every scope line, rule, threshold and out-of-scope item into `plan.md`.
   If the client has a file in `docs/client-preferences/` (for example `example-client.md`), read it too and
   copy every preference into `plan.md` as a rule; a brief line that contradicts one wins only if it says so.
   Then write the **request ledger** `self-check/requests.md`: one numbered row per client request in the
   brief (scope lines, client notes, palette and copy rules) and per client-preference line, with an empty
   "shown on" column. Item E1 below ticks it off.
2. **Plan.** Page inventory, flows, per-screen states, after-states of commit actions (`plan.md`,
   `spec.md`). Write the two self-check inputs now, before any screen exists:
   - `data/fixtures.json`: the one fixture (format below). Every figure, name, time and status on every
     screen comes from it. Moments (for example "after A-1041 is acknowledged") are overrides in the same
     file, never a second file.
   - `self-check/trace.json`: the rule-to-state trace and the scope trace (format below).
3. **Tokens.** `tokens.json` (DTCG) and `theme.css`.
4. **Build the screens from the fixture.** The build script reads `data/fixtures.json` and annotates
   every value it prints (`data-entity`, `data-field`, see below). No figure is typed into a template.
   For each rule in the trace, the screen that proves it fires carries `data-rule`.
5. **Render.** PNGs at the viewports in `scripts/design_delivery/trial/_common.py` (360 x 800, 768 x 1024, 1280 x 800),
   for every screen in every locale of the brief (for example `de` and `en`) and every theme.
6. **Self-check (mandatory).** After rendering, before any review (rule-compliance pass,
   self-critique, design-critic). Run, from the repo root:

   ```sh
   python3 scripts/design_delivery/trial/token_consistency.py deliveries/<name>   # -> rubric-raw/token_consistency.json
   python3 scripts/design_delivery/trial/a11y_check.py deliveries/<name>          # -> rubric-raw/a11y.json; AU3, AU7
   python3 scripts/design_delivery/self_check.py deliveries/<name>      # -> self-check/checklist.md, checklist.json
   python3 scripts/design_delivery/i18n_check.py deliveries/<name>      # AU1 -> self-check/auto/AU1.json
   python3 scripts/design_delivery/state_check.py deliveries/<name>   # AU2 (needs self-check/states.json)
   python3 scripts/design_delivery/header_check.py deliveries/<name>  # AU4
   python3 scripts/design_delivery/preference_lint.py deliveries/<name> --prefs docs/client-preferences/example-client.json --surfaces-dir deliveries/<name>/surfaces   # AU5
   ```

   The automation results (`self-check/auto/AU1..AU7.json`, from the scripts above) feed the gate: each must say
   pass and be measured on the current screens (G8). AU6, the screenshot diff against the previous round
   (`scripts/design_delivery/screenshot_diff.py round <new screens> <previous round screens> --delivery deliveries/<name>`, run
   with the Playwright path above), is required from round 2. Note: AU1-AU7 are the automation labels of the
   design review; the self-check items A1-A3 in the table above are a different list.

   The browser-based scripts (marked Playwright in their docstring) need a Python that can import
   Playwright with Chromium installed (`pip install playwright && playwright install chromium`). Use that
   interpreter in place of `python3` above, for example `"$DESIGN_PYTHON" scripts/design_delivery/header_check.py ...`
   with `DESIGN_PYTHON` pointing at your venv's python. No path is hard-coded in the scripts. axe-core is not
   vendored: run `npm install axe-core` and pass `--axe node_modules/axe-core/axe.min.js` (or set `AXE_JS`);
   without it D2 reports "axe not measured" and fails. See `THIRD_PARTY_NOTICES.md`.

   The checklist has one row per item of "Self-check items" below. **Any FAIL fails the delivery**: fix the fixture, the
   build or the trace and re-run steps 4-6 until every item passes. No review starts on a failing
   checklist, and a delivery is never handed over without
   `self-check/checklist.md` showing PASS for the screens being delivered. Excusing an item (a
   `data-static`, `data-scope-ok` or `brief_lines_not_rules` entry) needs a reason in the attribute or
   the trace; the reviewers see these.

   Then the **delivery checklist** (items E1-E18 below), written by the designer to
   `self-check/delivery-checklist.md`: one row per item, `PASS` or `FAIL`, and for PASS the screen or
   file that proves it. The script does not check these; the critic in step 8 re-checks them. Any FAIL
   fails the delivery the same way.
7. **Rule-compliance pass and self-critique** (`rule-compliance.md`, `critique.md`), : the designer re-reads the plan and the client file against the screens and writes down each doubt.
8. **Independent pre-delivery gate (mandatory).** The orchestrator, never the designer, dispatches a
   reviewer that did not design: `design-critic` for web UI, `dsk-design-critic` for app designs
   (agent files in `.claude/agents/`; if they cannot be dispatched by name, a fresh read-only
   Opus agent gets that file's checklist verbatim). The critic also gets `docs/design-delivery/critic-checklist.md`
   verbatim: E1-E18 and every client-preference line are must-fix items, FAIL or NOT SEEN on any of them
   blocks, and the reply has one row per item. The orchestrator saves each round's reply unedited as
   `review/critic-r<N>.md` (for `dsk-design-critic`, point its output there, not at `feedback-r<N>.md`,
   which is client feedback). `review/gate.md` is generated, not written: run
   `python3 scripts/design_delivery/gate_check.py deliveries/<name>`. It exits 1 unless `self-check/checklist.json`
   passes, `delivery-checklist.md` shows PASS, and the last critic file has 0 open must-fix and PASS on
   every E-item and preference row, and the automation results AU1-AU5 and AU7 (AU6 from round 2) pass on the
   current screens (G8). The designer writes nothing under `review/`. A revision re-runs
   steps 5-8, within the round limit; a delivery that still fails after the last round goes back to the orchestrator
   marked failed, with the open must-fix list, never as done.
9. **Handoff files** (`rationale.md`, `handoff.md`) and the validator. `handoff.md` ends with the
   acceptance list (E12), and `acceptance.json` holds the same matrix for the build gate (step 12).
10. **Client first.** A delivery that passed the gate goes to the client (or product owner) before anything
    is implemented. Run `python3 scripts/design_delivery/gate_check.py deliveries/<name>` as the last step of
    whatever hands the delivery over (an outbox command, a pull-request check) and refuse to hand over on exit 1.
    Implementation starts only after the client's OK; comments come back as `feedback-r<N>.md`.
11. **Feedback intake (same day).** Every client comment on UI, UX, colour or visuals, whether in
    `feedback-r<N>.md` or relayed from chat, is written into `docs/client-preferences/<client>.md` the
    day it arrives (date and a short quote as source). If the comment shows
    something a delivery got wrong and no checklist item would have caught it, also add a binary item to
    the delivery checklist below (next free E-number) and note the miss and its class in a postmortem note.

12. **Build acceptance (after the client's OK and the implementation).** The builder
    screenshots the real app for every row of `acceptance.json` (screen x theme x locale x width, files
    named `<screen>[-dark].<lang>.<width>.png`); the same critic with `docs/design-delivery/critic-checklist.md` reviews
    those screenshots and its reply is saved as `critic-build.md` next to them. The builder also runs the
    automation checks on the built app and writes `<dir>/auto/AU1.json` to `AU7.json` (AU6 with
    `scripts/design_delivery/screenshot_diff.py build <dir> <design dir> --acceptance deliveries/<name>/acceptance.json`). The
    product pull request cannot merge until `python3 scripts/design_delivery/build_acceptance.py deliveries/<name> --shots <dir>`
    exits 0 (all screenshots present with the right width, 0 open must-fix, every E-item and preference PASS,
    B4 every automation result pass). The client previews the built UI only after that.

## Self-check items

| Item | Check | How |
| --- | --- | --- |
| A1 | One fixture file | `data/fixtures.json` exists and parses; it is the only JSON file under `data/` |
| A2 | Same value on every screen | every `data-entity`/`data-field` element shows the fixture value for the screen's moment (`data-value` for words such as a status; the visible text must contain numbers and times) |
| A3 | No hard-coded figures | every clock time, percentage and degree figure in visible text sits inside a bound element or a `data-static` element (axis ticks, example text) |
| B1 | Brief thresholds traced | every brief line with a threshold (a number with %, °C, px, hours, minutes, seconds, or "below/above/over/under/at least/at most" + number) is in some rule's `brief_lines` or in `brief_lines_not_rules` with a reason |
| B2 | Rules fire | every rule matches at least one fixture entity; every matching entity, at every moment, satisfies the rule's `then`; at least one screen marks a firing entity with `data-rule` |
| C1 | Scope items traced | every item of the brief's "Out of scope" section has an `out_of_scope` entry with terms in every screen locale |
| C2 | No out-of-scope promise | no visible text, `placeholder`, `aria-label`, `title` or `alt` contains an out-of-scope term, unless inside `data-scope-ok="<reason>"` (for example a line that states the limit) |
| D1 | Tokens | static share 1.0, no `tokens.json`/`theme.css` drift, computed share >= 0.99 at every width |
| D2 | Accessibility | 0 axe violating nodes, 0 failing contrast pairs |
| D3 | Truncation | 0 screens with overflow, clipping, truncation or spill, every locale and width |
| AU1-AU7 | Automation (design review) | the scripts listed in step 6; results in `self-check/auto/`; AU3 containers (E7 manual row retired), AU7 per-theme contrast (every theme 0 failing pairs) |

Rule rows also cover rules the designer adds in `plan.md` (for example "battery below 20% raises a
warning"); a rule without `brief_lines` is a plan rule and is checked the same way.

## Delivery checklist (designer, step 6; re-checked at the gate)

E7 and E10 are retired and their ids are not reused: E7 is automated as AU3 (self-check, 360 px), and E10 is
merged into E9. The gate reads only the rows above.

Each item comes from a miss a client found in a past delivery. Each is
binary; "proof" is a screen, PNG or file path.

| Item | Check | Proof |
| --- | --- | --- |
| E1 | Request ledger complete: every row of `self-check/requests.md` is ticked with the screen that shows it, or marked out of scope with the brief line that says so; no row is empty | the ledger |
| E2 | Every screen exists in every brief locale (for example `de` and `en`) at 360, 768 and 1280 and in every theme; no string of one locale on a screen of another, except names | AU1 result (`scripts/design_delivery/i18n_check.py`) |
| E3 | Client taste: palette, typeface, mood and component choices are checked line by line against the client-preferences file (example: navy/blue, no black background in any theme, a clear sharp-lined typeface); `rationale.md` names the preference each choice meets | `rationale.md` |
| E4 | Surface inventory: a palette, type or brand change lists every surface it touches (public site, login, each signed-in UI, mobile app, favicon/tab icon, app icons, manifest `theme-color`, e-mails) and shows each one; none is left on the old style | inventory in `spec.md`; AU5 (c) checks each listed icon and manifest |
| E5 | Realistic data stress: the fixture holds the longest realistic values (long name with diacritics, long e-mail, long device name) and the screens that list them show each field separately, never run together | screens with those entities |
| E6 | State matrix: every form shows empty, focused, filled, browser-autofilled, error and disabled; the autofill background fills the field edge to edge in light and dark; every list shows empty, loading and full | state screens |
| E8 | Affordance: every element styled as a link, card or button has a destination or action, and the destination screen is in the delivery or named out of scope | link map in `spec.md` |
| E9 | Header and account controls: sign-out, theme (sun/moon icon or "dark/light"), language and the account menu are each one obvious action from every signed-in screen and each appears exactly once per screen, hidden menus included (AU4 counts them). Sign-out lives in the header; the avatar menu holds Change password, My notification preferences and Security only. Header utility-button outlines are the active sidebar accent colour | header and menu PNGs; AU4 result (`scripts/design_delivery/header_check.py`) |
| E11 | No promised feature, channel, person or number: nothing on a screen promises a feature, channel, person or number the brief or the client file does not give. Every figure comes from the fixture; the forbidden-terms scan (AU5 d) passes on public screens | `data/fixtures.json`, AU5 result, copy review |
| E12 | Acceptance list: `handoff.md` and `acceptance.json` list, per surface, the screens, locales, themes and states the builder must screenshot after implementation, so the build can be checked against the design with the same critic | `handoff.md` |
| E13 | Human labels: no screen, report, notification or breadcrumb shows an internal id or key (`node-0a1b...`, `air.humidity`, `flow.count`) or a unit word such as `celsius`; names, locale-specific names and symbols come from the fixture; every time uses the client's local time and date format, never raw UTC ISO | PNG list; the fixture strings |
| E14 | Navigation: every non-root screen has a back control and a way to the main panel; titles and breadcrumbs carry names, not ids; every list item that opens something shows where | navigation map in `spec.md` |
| E15 | Client tasks: every setting the client manages (names, limits, on/off, per-user report choices, users and roles) has an edit screen in the delivery, role-gated, with its saved and error states and a visible "disabled" or "changed" cue | task list in `spec.md` |
| E16 | Alarm actions per channel: for each alarm state change (acknowledge, close, report a problem) a matrix lists the panel, app and message-bot control; no state is reachable in only one surface by accident | matrix in `spec.md` |
| E17 | Themed controls: inputs, selects, buttons and native widgets follow the active theme (no white input on a dark theme) and sit on the grid; checked on every edit screen | edit-screen PNGs |
| E18 | No unrequested variants: no theme, mode, control or layout that neither the brief nor the client file asks for | `rationale.md` list of choices |

## Formats

`data/fixtures.json`:

```json
{
  "entities": {
    "gh-3": {"type": "field", "name": "Greenhouse 3", "battery": 8, "status": "offline", "silent_h": 2},
    "A-1041": {"type": "alert", "field": "gh-2", "kind": "soil", "since": "13:45", "status": "active"}
  },
  "moments": {"B": {"A-1041": {"status": "acknowledged"}}}
}
```

Screens: `<html lang="de">`, `<body data-moment="B">` (omit for the base state), values as
`<span data-entity="A-1041" data-field="since">13:45</span>`, words as
`<span data-entity="gh-3" data-field="status" data-value="offline">Offline</span>`, rule proof as
`<section data-rule="S-01" data-entity="gh-3">`.

`self-check/trace.json`:

```json
{
  "brief": "../../docs/trial/brief.md",
  "rules": [
    {"id": "R-offline", "brief_lines": [35, 36],
     "when": {"type": "field", "all": [{"field": "silent_h", "op": ">", "value": 1}]},
     "then": {"field": "status", "in": ["offline"]}},
    {"id": "S-01", "source": "plan.md: battery below 20% raises a warning",
     "when": {"type": "field", "all": [{"field": "battery", "op": "<", "value": 20}]},
     "then": {"exists": {"type": "alert", "match": {"field": "$id", "kind": "battery"}}}}
  ],
  "brief_lines_not_rules": {"19": "44 x 44 px targets: checked by D2 and the critic, not a data rule"},
  "out_of_scope": [
    {"item": "notifications outside the app",
     "terms": {"de": ["Benachrichtigung", "Telefon", "SMS", "E-Mail"], "en": ["notification", "phone", "sms", "email"]}}
  ]
}
```

`op` is one of `<`, `<=`, `>`, `>=`, `==`, `!=`, `in`. `then` is `field` + `in` (the entity's own
value) and/or `exists` (another entity, `$id` stands for the matching entity's id). The `item` text
must equal the brief's wording (case-insensitive); `brief` is relative to the delivery folder.

Limits: the self-check proves the fixture and the screens agree and that each rule has a firing state; it
does not judge whether the fixture is plausible (a chart series against a reported value still needs the
fixture to hold the series), and the term list for C2 is only as good as the designer's terms. The
rule-compliance pass and the critic cover the rest.
