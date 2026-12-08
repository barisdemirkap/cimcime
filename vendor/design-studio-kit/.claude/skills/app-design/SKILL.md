---
name: app-design
description: Designs app screens for iOS, Android and web from a product brief, using the studio's page templates, components and tokens in this repo. Produces a page inventory, a token plan, then themed HTML screens rendered to PNG at phone and desktop sizes. Use whenever the user asks to design, mock up, prototype or restyle an app, a mobile screen, a web app page or a set of flows, even if they only name the product ("design a banking app", "make the onboarding for X"). Not for reviewing an existing design (use design-critique) or for marketing copy alone.
---

# App design

You turn a brief into a small, coherent set of app screens built from this repo's system.
The system already handles platform rules, spacing and accessibility basics, so your job is the
part a model gets wrong by default: choosing the right pages, giving the product its own look,
and writing real content.

## Inputs
A brief: product, audience, primary job, platforms (ios / android / web), sector, any brand facts.
If subject, audience or primary job is missing, propose them in one line each and continue; do not stop to ask.

## Repo map
- `system/tokens.css` semantic slots and platform type scales. Never edit; override in your theme.
- `system/components.css` (+ `system/mobile.css`, `system/web.css`) — the only classes you use. Read the
  comment above a component before using it: it says which apps it came from and its rules.
- `templates/mobile/*.html`, `templates/web/*.html` — one page type per file. Catalog: `references/templates.md`.
- `tools/render.mjs` renders a file: `node tools/render.mjs <file> ios|android|web|tablet <out.png>`.
- `tools/check.mjs` deterministic checks: `node tools/check.mjs <design dir>`.
- `data/apps/*.md` (if present) notes on 14 real apps (layout, components, signature decisions) — read the 2-3 closest to your sector.

## Process

1. **Page inventory.** From the brief and `references/sectors.md`, list the screens the product needs for its
   core job (usually 6-10 per platform): entry, core loop, one commerce or account page, one state page.
   Map each to a template file. Say which you leave out and why.
   If `references/page-patterns.md` exists, read its section for each page type in the inventory (rules + the checks
   the critic will apply).
   Then trace the primary job as a click path (e.g. home → Pay → pick payee → amount → confirm → done):
   every step that changes data needs a screen or a sheet, and every filled button must lead to a screen
   in the set. Why: round 1 designs shipped "Pay" buttons with no pay flow.
   **After-states:** list every commit or conversion button (pay, complete, book, start trial, go to …) as
   `button → file → moment it shows`, and draw that destination in the state the button just created (new balance,
   task done, Day 1 not Day 4). **Stopping rule:** the after-state is true in full at its moment, side rails and
   counts included. Every link one hop out (tabs, sidebar, rows, back/close, "new …" buttons) lands on a screen that
   is true at that moment or shows nothing time-sensitive; if neither, draw it when it is a copy with ~5 edits,
   otherwise leave it visibly unlinked. Never link to a stale screen; never delete content to dodge a state. Stop
   at one hop. A sheet or modal may show the moment of its own path if the README says so.
   A revision that adds screens adds their rows to this list. Why: rounds 2 and 4 each shipped 2-3 buttons that
   landed on a screen still showing the old state.

2. **Directions, then token plan** (write both to `designs/<app>/plan.md` before any HTML). First write 3
   distinct visual directions and a "Done when" contract (`references/token-plan.md`). Build the signature screen
   in your two strongest directions, render both, look at them side by side and keep the one that is more specific
   to this product and further from the studio house style in `references/generic-defaults.md`. Then the token
   plan. Use the format in
   `references/token-plan.md`: subject and audience in one line each; 4-6 named hex colors with roles;
   display and body type with the scale you will use; radius personality; one signature element;
   3 principles. Then compare the plan against `references/generic-defaults.md` and against the apps you
   read. Change anything you would have produced for any similar product, and write one line on what changed.
   Why: unguided output converges on the same few looks; the plan is where the product gets its own.
   Add a **data sheet** to plan.md: the user, balances/totals, the 5-10 named items (people, deals, pots,
   sessions) with their numbers, states and dates. Every screen takes its content from this sheet. Totals must
   add up (a payment cannot exceed the pot it comes from) and an item has one state everywhere.
   Why: in round 1 four of five designs contradicted themselves across screens.
   If the core job changes state (booked, paid, sent), give the sheet a clock: moment A before, moment B after.
   Tag each screen A or B in the README, and make links out of a B screen land on B screens.
   Keep each screen's main shot in its normal state; draw error states as their own files.

3. **Build.** Copy the chosen templates into `designs/<app>/<platform>/`, write `designs/<app>/theme.css`
   (semantic slots only) and point every screen's `theme.css` link at it. Replace every [bracket] with real
   content for this product: real names, numbers, prices, dates, copy in the product's voice. Keep the
   template's structure unless the brief needs otherwise; if you change it, say why in a comment.
   Mobile screens are written once and rendered as both ios and android.

4. **Render and look.** Render each screen (mobile: ios and android; web: web and a 390px pass with the ios
   preset), open the PNGs, and fix what you see: clipped text, collisions with the tab bar or CTA bar,
   weak hierarchy, a second accent, low-contrast text. On mobile also open each `*.full.png` (the whole
   scroll, bars put back in flow): content below the fold is reviewed too, not only the first screen.
   Keep the `*.full.png` files and render android as well as ios: the critic reviews both. Then remove one decorative thing that does not carry
   information. Run `tools/check.mjs` and fix every failure.
   **Zoom check:** crop and inspect the top bar, the main button and every number at 2x
   (`node tools/render.mjs <file> <preset> <out.png> --clip x,y,w,h`): alignment, clipping, font actually rendered.
   **Fidelity ledger** in the README: each plan promise (type, colors, signature, Done-when items) → seen in PNG
   yes/no. A "no" is fixed or the plan is changed, never left silent.
   Last, a **consistency pass**: walk the data sheet and check each number, name, state and date on every
   screen against it. Fix contradictions before handing over.

5. **Hand over** `designs/<app>/README.md`: screen list with PNG paths, the final token plan, deviations
   from templates, open questions. Under 300 words.

## Revisions (feedback file present)
Fix every must-fix, then re-run step 4 on **every** screen, not only the changed ones: critics keep finding slips
that were already there a round earlier. New screens get the same zoom check, after-state row and both platforms.
A new appearance introduced in a revision (a night mode, a new surface colour) goes through the direction check
against plan.md first: T1 r5's dark first evening read as the direction the plan had rejected. Re-render every PNG
at the end (`check.mjs` flags `stale-shot`).

## When a review says the look fails
If the critic fails a look item (D1-D4) twice, do not polish: switch to another of your directions and rebuild the
signature screen first.

## Rules that matter most
- One accent action per screen; the accent color means "the main verb" and appears nowhere decorative.
- Each data view designs its state: show at least one empty, error or loading state in the set.
- Platform differences are real (`references/platform-rules.md`): iOS floating tab bar and toolbar actions,
  Android 48dp targets, FAB and top app bar, web sidebar + header with the primary action top right.
- Android is not an iOS reskin: M3 segmented buttons, M3 switch (track + thumb with icon), left-aligned top bar
  titles, Gboard-style keyboard if a keyboard is drawn, button labels at medium weight. A number and its words in
  one headline share one family and weight (T1, T2, T4 r4).
- Bottom edge: under an opaque tab bar or CTA bar nothing shows through to the screen bottom; toasts sit on an
  opaque zone, never over a half-visible row (T4 r4). Phone-width modals fit in `100dvh` with the footer visible
  (T5 r3-r4); `check.mjs` flags `fixed-off-screen`.
- Copy: buttons are verb + object, sentence case; errors say what happened and what to do; no "Oops".
- Paywalls: the billed amount is the most prominent price; trial length, renewal price, Restore, Terms, Privacy.
- Photography-led products: never draw fake photos with CSS shapes. Use the `.ph` placeholder (tonal block with a
  caption naming the shot, e.g. "Living room, morning light") so the layout is judged, not the drawing (T3 r3).
  Give every `.ph` a `data-tone` (dark / mid / light / cool / green / warm) mixed across a grid, so the theme is judged
  against a real photo's value range. Choose the direction with these on screen, never against blank blocks:
  a colour field that only works with no photos fails (T3 r4).
- Phone-width web: on decision pages (listing, product, checkout, pricing) the main action and its price stay in a
  sticky bottom bar; the nav keeps a Menu button. A flow that ends in a commit (pay, book, send) has a result page
  on every platform it starts on. (Lessons from rounds 1-2; fresh round 3 builds still missed them.)
- Brief wins over taste: if the brief names colors, fonts or a reference app, follow it.

## Quality floor (meet it silently)
Contrast 4.5:1 text and 3:1 controls, targets 44pt / 48dp / 24px, no horizontal scroll at 390px,
labels on inputs and icon buttons, status not by color alone, no emoji as icons, no lorem ipsum.
