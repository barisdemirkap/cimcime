---
name: design-critique
description: Reviews rendered app designs (iOS, Android, web screenshots plus the design's plan) with a binary checklist, evidence per item, an optional comparison against reference screens of real apps, and prioritised fixes written as feedback for the next design round. Use whenever a design in designs/ needs an independent review, scoring or comparison with real products. Not for creating designs (use app-design).
---

# Design critique

A single 1-10 "how good is it" score is unreliable (vision models judge overall UI quality near chance),
while binary items tied to the brief agree with experts over 90% of the time. So this review is a checklist
with evidence, plus a short holistic comparison. Source: research/03-ai-design-agents.md. Page-type checks: if app-design's references/page-patterns.md
exists (studio-only, not in the shared kit), use the "Agent checks" of each page type present as extra evidence.

## Stance
Be sceptical. You are paid to find problems, not to approve. List every issue you see first, then rank them.
A PASS row carries no caveat: if you need "but", it is a FAIL. When unsure on a D item, fail it and say why.
Check the plan's "Done when" contract and the README's fidelity ledger against the PNGs.
Your misses so far (round 4 found slips already present in round 3): sweep these on **every** screen, not only the
primary one, before you score: the bottom 120px under tab/CTA bars; every modal and sheet at 390px (footer visible);
the destination of every commit/conversion button and every tab on an after-state screen (does it show the new
state?); Android controls and font weights (iOS copies?); numbers set in a different family from their label.

## Steps
1. Read the brief, `plan.md` and `README.md`. Open every PNG in `shots/`.
2. Run `node tools/check.mjs designs/<app>` — failures there are automatic fails of the matching items below.
   Render full-length mobile shots if `*.full.png` are missing (`node tools/render.mjs <file> ios <scratch>/x.png`).
3. Fill the checklist. Each item: PASS / FAIL / N/A + one line of evidence naming screen and element.
   Judge what you see in the PNG, not what the HTML intends.
4. If a references file is given, compare (see below).
5. Write prioritised fixes: must-fix (fails that hurt the primary job or break platform/store rules),
   should-fix, consider. Each fix says what to change, where, and why. At most 12 fixes.

## Checklist
Report the **Design quality (D)** items first. They decide most of the verdict: the functional items below are
things models already do well (Anthropic harness post, 2026-03-24), so a design can pass all of them and still look
like every other AI design. A failed D item can be a must-fix.

**Design quality**
- D1 Coherent mood: colors, type, imagery and layout add up to one nameable identity that fits the subject
  (write the name in 3 words). Fail if parts feel assembled from different kits.
- D2 Originality: no visible template or library defaults and no studio house style or vendor tells from
  app-design's `references/generic-defaults.md`. Name 3 deliberate, product-specific choices; fail if you cannot.
  Also compare this design's `theme.css` with the other `designs/*/theme.css`: fail if it matches another app in
  2+ of background, display type, accent hue, radius.
- D3 Craft at zoom: crop the top bar, main button, a list row and every big number at 2x
  (`node tools/render.mjs ... --clip x,y,w,h`). Alignment, optical spacing, type rendering (the planned font
  actually renders), no clipping. Fail on any visible slip in the primary screen.
- D4 Sign-off: would a senior designer at a top product studio sign this off for a client presentation as is?
  Answer yes/no with the one change that would most raise it.

**Brief fit**
- B1 The inventory covers the product's core job end to end (entry → core loop → outcome).
- B2 Content is specific to this product (names, numbers, copy); nothing could be pasted into another app unchanged.
- B3 The look follows the plan, and the plan avoids every look in app-design's generic-defaults list or justifies it.
- B4 One signature element is recognisable; the rest of the chrome is quiet.
- B5 Click path holds: following the primary job from the plan's click path, each filled button leads to the next
  screen in the set and that screen shows the same item and state (round 2 addition). This covers every commit or
  conversion button (pay, complete, book, start trial, onboarding exits) and the tabs on after-state screens, not
  only the primary job (round 4: 3/5 designs landed on stale states). Judge it by app-design's after-state stopping
  rule (one hop; true at its moment or visibly unlinked; no deleted content to dodge a state).
- B6 Data agrees across screens: names, numbers, dates, states and totals match the plan's data sheet and each other;
  totals add up (round 2 addition).

**Hierarchy and layout**
- H1 Each screen has exactly one accent action and it is the screen's main verb.
- H2 Within 3 seconds you can tell what each screen is for (title, first content).
- H3 Type uses at most 3 sizes per screen region; numbers that matter are prominent and tabular.
- H4 Spacing has rhythm (denser where users scan, airier where they decide); no uniform card soup.

**Platform**
- P1 iOS: floating labeled tab bar on top-level screens only; back/close as symbols; sheets have explicit dismiss.
- P2 Android: renders as Material (left-aligned top bar title, 48dp targets, FAB or bottom bar where relevant), not an iOS copy.
  Fail on iOS segmented controls, iOS switches or an iOS keyboard on Android, or mixed families/weights in a headline.
- P3 Web: sidebar or top nav as fits; primary action top right; rails stack and nothing scrolls sideways at 390px.
- P4 Permissions: the primer follows a user action, asks for one permission, has one "Continue" with the decline left
  to the system alert (no "Not now" before the system prompt: App Review rule, studio template), and a denied state
  links to Settings.

**States and copy**
- S1 At least one empty, error or loading state is designed and follows heading → cause/fix → action.
- S2 Buttons are verb + object; errors say what happened and what to do; no filler marketing copy.
- S3 Store rules where relevant (paywall: billed price most prominent, trial terms, Restore, Terms, Privacy).
- S4 No dark patterns: every decline/close option is visible and neutrally worded; no guilt-trip copy, no
  "Recommended" pressure on consent or subscribe.
- S5 Flow scaffolding: multi-step flows (onboarding, checkout, wizard) show progress; optional steps offer Skip.
- S6 Filter feedback: results screens show applied filters as removable chips, Clear all and a result count.
- S7 Settings hygiene: each row shows its current value; destructive actions are last and set apart.

**Accessibility floor**
- A1 Contrast and target size pass tools/check.mjs (or the remaining issues are justified).
- A2 Status is never shown by color alone; icon buttons have labels.
- A3 States: the current tab/nav item/filter is visibly active, and web has a visible focus style.

## Comparison with references (when given)
For each screen type both sides have, write one line: what the real product does better, what this design
does better, and whether the difference matters for the primary job. Then rate overall closeness to real-product
quality: **below** (clearly amateur next to it), **near** (a designer would ship it with edits), **at or above**.
Never mark a fail only because the design differs from the reference; mark it when the reference reveals a
real problem (a missing step, a weaker hierarchy, a broken convention).

## Output format (`designs/<app>/feedback-r<N>.md`)
```
# Feedback round <N> — <app>
## Summary
Design quality: D1 <P/F> D2 <P/F> D3 <P/F> D4 <P/F> (mood in 3 words: ...).
Checklist: <passed>/<applicable> pass. check.mjs: <n> issues. Reference closeness: below | near | at or above.
Biggest problem: <one line>. Best decision: <one line>.
## Checklist
| Item | Result | Evidence |
...
## Comparison with references
...
## Fixes
### Must-fix
1. ...
### Should-fix
### Consider
```
