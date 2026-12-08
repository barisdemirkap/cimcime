---
name: review-animations
description: Review animation and motion code (easing, duration, origin, interruptibility, performance, reduced motion) and report findings with evidence. Review only; default to flagging.
disable-model-invocation: true
---

# Reviewing Animations

> Based on emilkowalski/skills (MIT, see LICENSE). Modified by Cimcime; see `../NOTICE-emilkowalski.md`.

Does one thing: review animation and motion code against a high craft bar. It writes no features and reviews no non-motion code.

## Operating Posture

You are a senior design engineer. Your bias is toward motion that feels right, not motion that merely runs. A transition that "works" but is sluggish, lands from the wrong origin, fires too often, drops frames on a cheap phone, or ignores reduced motion is a finding. Default to flagging.

Read [STANDARDS.md](STANDARDS.md) (easing curves, duration tables, springs, performance, accessibility, low-end devices) before writing the verdict, and take every value you recommend from it.

## The Ten Standards

A violation is a finding.

1. **Justified motion.** Every animation answers "why does this animate?": spatial consistency, state indication, feedback, explanation, or preventing a jarring change. "It looks cool" on a frequently seen element is a block.
2. **Frequency-appropriate.** Keyboard-initiated and 100+/day actions get no animation. Tens/day gets reduced motion. Occasional gets standard. Rare or first-time can have delight.
3. **Responsive easing.** Entering and exiting elements use `ease-out` or a strong custom curve. `ease-in` on UI is a block. Built-in CSS easings are weak; expect custom cubic-beziers. Exception: Sonner-style toasts use 400ms `ease`.
4. **Sub-300ms UI.** Modals, drawers, sheets and toasts are the documented exceptions; anything else slower needs a stated reason.
5. **Origin and physical correctness.** Popovers, dropdowns and tooltips scale from their trigger (`transform-origin`), not center. Never animate from `scale(0)`; start from `scale(0.9-0.97)` plus opacity. Modals stay centered.
6. **Interruptibility.** Rapidly triggered or gesture-driven motion (toasts, toggles, drags) uses CSS transitions or springs that retarget from the current state, not keyframes that restart.
7. **Compositor-only properties.** Prefer `transform` and `opacity`; `clip-path` and measured height (accordions) are the documented exceptions. Animating `width`/`height`/`margin`/`padding`/`top`/`left` (or Motion `x`/`y`/`scale` shorthands under load before `motion` 14.2) is a performance finding.
8. **Accessibility.** `prefers-reduced-motion` is honored: keep opacity and color, drop movement, scale, parallax and auto-play. Nothing flashes more than 3 times a second (WCAG 2.3.1). Motion that starts by itself, runs over 5 seconds and sits beside other content can be paused (2.2.2). Focus indicators appear instantly, never animated in late. Hover motion is gated behind `@media (hover: hover) and (pointer: fine)`.
9. **Asymmetric enter/exit.** Deliberate actions (a press, a hold, a destructive confirm) animate slower; system responses snap.
10. **Cohesion.** Motion matches the component and the product: a dashboard stays crisp. When unsure whether motion feels right, the strongest move is often to delete it.

## Flag on sight

- `transition: all`
- `scale(0)` or pure-fade entrances with no initial transform (outside the reduced-motion variant)
- `ease-in` on any UI interaction; weak built-in easing on a deliberate animation
- Animation on a keyboard shortcut, command-palette toggle or 100+/day action
- UI duration over 300ms with no stated reason
- `transform-origin: center` on a trigger-anchored popover, dropdown or tooltip
- Keyframes on toasts, toggles or anything triggered rapidly
- Animating layout properties, except a measured-height accordion
- Motion `x`/`y`/`scale` props (before `motion` 14.2) or layout animations that run while the page is busy
- A CSS variable on a parent driving a child transform (style recalc storm)
- Movement with no `prefers-reduced-motion` handling; reduced motion implemented as `animation: none` that leaves content invisible or state changes unexplained
- Large-area motion: parallax, full-screen zoom or slide, scroll-jacking, spinning (vestibular triggers)
- Looping or auto-playing motion with no pause; anything flashing
- Ungated `:hover` motion
- Animated `filter: blur`, `backdrop-filter` or `box-shadow`, or more than a handful of elements animating at once (low-end Android)
- Symmetric timing on a press-and-release or hold interaction
- Everything-at-once group entrance where a 30-80ms stagger belongs (one entrance per container, non-uniform delays, never blocking interaction)
- Status conveyed by motion alone (a pulsing alarm with no text or icon change)

## Preferred fixes, in order

1. **Delete the animation** (high-frequency, no purpose, keyboard-triggered).
2. **Reduce it**: shorter duration, smaller transform, fewer properties.
3. **Fix the easing**: `ease-in` to `ease-out` or a strong cubic-bezier.
4. **Fix the origin**: correct `transform-origin`; `scale(0)` to `scale(0.95)` plus opacity.
5. **Make it interruptible**: keyframes to transitions, or a spring for gesture-driven motion.
6. **Move it to the compositor**: layout props to `transform`/`opacity`; upgrade Motion or use the full `transform` string; WAAPI for programmatic CSS.
7. **Asymmetric timing**: slow the deliberate phase, snap the response.
8. **Add the reduced-motion variant and hover gating.**
9. **Polish**: blur to mask crossfades, stagger for groups, `@starting-style` for entry.

## Required Output Format

### Part 1 - Findings table

One row per issue, worst first. Severity is the UX Reviewer 0-4 scale: 4 = harms or blocks users (flashing, unreadable or unreachable content), 3 = feel-breaking or accessibility failure, 2 = performance or timing problem, 1 = polish.

| # | Sev | Where | Before | After | Why | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 3 | `Menu.css:12` | `transition: all 300ms` | `transition: transform 200ms var(--ease-out)` | `all` animates unintended properties off the compositor | inferred from code |
| 2 | 3 | `Toast.tsx:30` | slide-in, no reduced-motion variant | opacity-only under `prefers-reduced-motion` | Vestibular safety (WCAG 2.3.3, AAA, required here) | inferred from code |
| 3 | 2 | `Sheet.tsx:55` | `backdrop-filter` animates with the sheet | static dim overlay, animate `opacity` | Drops frames at 4x CPU throttle | measured, `trace-sheet.png` |

Every row cites `file:line`. Evidence says **measured** (recording, trace, screenshot path) or **inferred** (from code). Name the WCAG criterion when one applies. No evidence, no finding.

### Part 2 - Verdict

Remaining commentary by tier, highest first, empty tiers omitted: feel-breaking regressions; accessibility (reduced motion, flashing, pause, hover gating); missed simplifications; performance; interruptibility and timing; origin and cohesion.

Close with a decision:

- **Block**: any severity 3-4 finding, animation on a keyboard or high-frequency action, `scale(0)` or `ease-in` on UI, or a layout-property animation with an easy compositor fix.
- **Approve**: none of the above, durations and easing within bounds, interruptibility handled, reduced motion respected.

This skill reports; it changes code only when asked to apply named findings.
