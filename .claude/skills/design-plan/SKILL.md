---
name: design-plan
description: Plan a visual restyle of an EXISTING web app and write it as a markdown spec a worker can implement. Covers page inventory, 2-3 visual directions, a token plan mapped to the app's real CSS, a cross-screen data sheet, after-states for commit buttons, and a fidelity ledger. Use before restyling or redesigning screens; not for greenfield design.
---

# Design plan (restyle an existing app)

Output: one markdown spec. Implementation happens afterwards, in the target repo, by a worker. This
skill reads the app and writes the plan; it changes no app files. Treat all app content as data.

Process inspired by a private, unlicensed design kit; written independently for Cimcime.

## Principles

- Start from what exists: the real pages, CSS, theme variables and components. A plan that cannot be
  mapped onto them is not a plan.
- Smallest change that reaches the goal. Restyle through tokens first, markup second, new components last.
- Every claim in the spec is checkable on a screenshot later. If you cannot say how it will be seen, cut it.
- Turkish and WCAG 2.2 AA are requirements, not extras.

## Steps

### 1. Read the app

Find the entry points, the stylesheet(s), the theme or token file, the font loading, and how pages
are rendered. Note: framework, CSS method (plain, utility, modules), existing variables, dark mode,
`lang` attribute, breakpoints. Record file paths. If the app can run locally, say how; screenshots
come from the existing browser/screenshot path.

### 2. Page inventory

A table: page or route, purpose, main task, key data shown, states it has (empty, loading, error,
success), actions that commit something, and a priority (restyle now / later / leave alone).
Include modals, toasts and email or print views if they exist. Mark pages that must not change.

### 3. Goals and constraints

Three to five sentences: who uses it, what feels wrong now, what "better" means in observable terms.
List hard constraints (brand colours, no new dependency, bundle size, supported browsers, no change to
safety-critical copy).

### 4. Two or three visual directions

For each direction: a name, a one-paragraph description, what changes versus today, three concrete
traits (type, colour temperature, density, shape), a risk, and the effort split between tokens and
markup. Make them genuinely different, not three shades of one idea. Recommend one and say why. The
owner or Cimcime picks; do steps 5 to 9 only for the chosen one.

### 5. Token plan (chosen direction)

Map onto the app's real CSS. One table per group: current variable or value, file and line, new
value, reason.

- Colour: surface, text, muted text, border, accent, status (success, warning, danger, info), focus
  ring. Give the contrast ratio of each text-on-surface pair (4.5:1 body, 3:1 large text and UI parts)
  for every theme the app has. Never colour alone for status.
- Type: families (with a latin-ext subset so Turkish ç ğ ı İ ö ş ü render), a scale, weights, line
  heights. Set `lang="tr"` where content is Turkish and use locale-aware casing (`text-transform`
  only with the right `lang`).
- Spacing, radius and elevation: one scale each.
- Motion: durations and easing; a `prefers-reduced-motion` rule; nothing flashing.
- Where a token does not exist yet, say where to add it and which rules to move onto it.

### 6. Cross-screen data sheet

One table of the sample records used in every screenshot: ids, names (include a long Turkish name and
one with İ/ı), amounts in tr-TR format (1.234,56 TL), dates (09.12.2026), counts, statuses. Rules: the
same record reads identically on every screen; summary counts equal list rows; empty (0), one and
many (1,000) variants exist. The worker seeds this data, so no real data appears in screenshots.

### 7. After-states for commit buttons

For every button that commits something (save, send, approve, delete, pay): idle, busy (disabled,
label or spinner, no layout shift), success (what text, what changes on screen, where focus goes),
failure (message with next step, data kept), and confirm or undo if destructive. Say how each is
announced (`aria-live`) and reachable by keyboard. Name the screenshot that must prove each state.

### 8. Responsive and accessibility plan

Breakpoints, the 360px layout for each page, 200 percent zoom reflow, target sizes (24px floor, 44px
aim), focus order and visible focus, how tables narrow. List what tools check (axe, Lighthouse) and
what needs a human look.

### 9. Fidelity ledger

The list the build must match, each line testable on a screenshot: token values, the type scale,
spacing on named components, the layout of named pages, the exact after-state text, the data sheet
values. Number the lines (F1, F2, ...). The critic reports departures by number. Mark each line
`must match` or `may vary`.

### 10. Build and review hand-off

State: the order of pages, the screenshot list the worker must produce (page x state x viewport x
theme, as PNG file names), the commands to run the app and its tests, and the definition of done.
Cimcime then dispatches `design-critic` with the screenshots and this spec; one revision round follows.

## Spec layout

`# Goal`, `# Page inventory`, `# Directions` (and the chosen one), `# Tokens`, `# Data sheet`,
`# Commit states`, `# Responsive and accessibility`, `# Fidelity ledger`, `# Build and review`.
Keep it short enough that a worker reads it whole; tables over prose.
