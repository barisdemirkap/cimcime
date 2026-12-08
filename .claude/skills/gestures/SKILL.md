---
name: gestures
description: Build, fix or review drag, swipe, sheet and hold interactions (drawers, swipe-to-dismiss, drag-to-reorder, pull-to-refresh, hold-to-confirm), including their keyboard and no-drag alternatives. Use when a gesture lags, jumps on release, can't be caught mid-animation, or has no non-gesture path.
---

# Gesture-Driven UI

> Based on emilkowalski/skills (MIT, see LICENSE). Modified by Cimcime; see `../NOTICE-emilkowalski.md`.

A gesture is direct manipulation: while the finger is down, the UI is the finger; when it lifts, physics takes over. Every gesture is also an extra path, never the only one (see Accessibility).

## First decision: build it, or use what exists?

A correct drawer needs momentum dragging, overlay opacity tied to drag progress, velocity-aware dismissal, focus trapping and Escape-to-close: weeks of edge cases. Use the drawer or sheet from the component library the project already has (Base UI Drawer, Vaul, Radix, the platform sheet). **Adding a library is an install: propose it and ask the owner first, never add it unprompted.** Hand-build only when no available library covers the interaction (custom swipe cards, bespoke drags). The Motion (`motion`) and Base UI examples below apply only where those libraries are already installed; the rules hold for any stack, including plain pointer events.

## The two phases of every gesture

Mixing these up is the main cause of gestures that feel wrong.

```
Is the pointer currently down?
├── Yes → TRACK: position maps 1:1 to the pointer. No easing, duration or spring.
└── No  → RELEASE: physics finishes the motion. A spring seeded with the release
          velocity, or a CSS transition for CSS-only components. Never a keyframe.
```

### Track phase

- **1:1 means 1:1.** Drive position from a `useMotionValue` or direct `transform` writes, never a spring or transition: the element would trail the finger.
- **Write `transform` on the dragged element itself.** Updating a CSS variable on a parent recalculates styles for every descendant; this made Vaul's drag laggy past ~20 list items.
- **No React state per move event.** A re-render per pointermove drops frames.
- **Rubber-band at the edges.** Past a boundary, move a fraction of the distance (Motion: `dragElastic` about 0.2) instead of stopping dead.
- **Capture the pointer** once dragging starts, and ignore extra touch points.

### Release phase

- **Finish with a spring seeded with the gesture's velocity.** A fixed-duration ease makes every fling land identically.
- **Dismiss on distance OR velocity.** A threshold of ~40-50% of travel dismisses, and so does a fast flick over a short distance (`info.offset` and `info.velocity` in Motion's `onDragEnd`).
- **Bounce only after a drag** (0.1-0.3; smaller elements need more). The same element closed by a button gets zero bounce: no force was applied.
- **Snap-back is fast** when the threshold isn't passed.
- **Act on release, not on press,** and let the user abort by dragging back before lifting (WCAG 2.5.2).

## Interruptibility

The user must be able to catch a sheet mid-close and drag it back. Springs and CSS transitions retarget from the current state; CSS `@keyframes` restart from zero and cannot be caught. **Never use a keyframe animation on anything a gesture can touch.**

## Linked values

Derive the overlay fade or background scale from drag progress, don't animate them separately:

```jsx
const y = useMotionValue(0);
const overlayOpacity = useTransform(y, [0, drawerHeight], [1, 0]);
```

One source of truth stays in sync when the user reverses mid-gesture; two animations drift apart.

## Motion drag props

```jsx
<motion.div
  drag="y"
  style={{ y }}
  dragConstraints={{ top: 0 }}
  dragElastic={0.2}
  dragMomentum={false}
  onDragEnd={(e, info) => {
    if (info.offset.y > threshold || info.velocity.y > 500) dismiss();
    else animate(y, 0, { type: 'spring', duration: 0.5, bounce: 0.2, velocity: info.velocity.y });
  }}
/>
```

`dragMomentum` is on by default: right for a flung card, wrong when the element should stop where the finger stops or when `onDragEnd` runs its own spring.

## Sheets without springs: the iOS sheet curve

For a CSS-only sheet use `cubic-bezier(0.32, 0.72, 0, 1)` over **500ms**: steep at the start, so it feels fast and settles gently.

- A **small floating drawer** (not edge-attached) overrides to ~200ms: `transition: transform 0.2s cubic-bezier(0.165, 0.84, 0.44, 1)` on the popup, the same timing on the backdrop's `opacity`.
- **One timing family.** Height changes and content crossfades inside the drawer use the drawer's timing.
- **No transition while the finger is down** (Base UI: `.DrawerPopup[data-swiping] { transition: none; }`).

Mark interactive children so a press inside doesn't start a drag: `data-base-ui-swipe-ignore` (set to `x` on a horizontally scrolling row so vertical drags still move the drawer), or `data-vaul-no-drag` in Vaul.

## Spatial consistency

**An element dismisses in the direction it entered.** A toast that slides up from the bottom is dismissed by swiping down. A gesture that reverses the entrance needs no teaching.

## Hold gestures are asymmetric

Hold-to-confirm uses **`linear`** during the hold, because it visualizes time passing. Release before completion snaps back fast with `ease-out`. Symmetric timing here is a bug.

## Accessibility (WCAG 2.2 AA)

A gesture that fails any of these is a finding, however good it feels.

- **Every drag has a no-drag path (2.5.7).** Swipe-to-dismiss also has a close button; reorder also has "move up/down" buttons or a menu; a slider also accepts taps and typed values; pull-to-refresh also has a refresh button.
- **No path-only or multi-finger gestures (2.5.1).** Anything done by swipe or pinch is also possible with single taps.
- **Keyboard (2.1.1, 2.1.2).** Sheets and drawers: focus moves in on open, is trapped while modal, Escape closes, focus returns to the trigger. Reorder: Space or Enter picks up, arrows move, Escape cancels, with each move announced in an `aria-live` region. Hold-to-confirm: a keyboard and switch alternative that needs no timed hold (a confirm dialog) (2.2.1).
- **Focus stays visible (2.4.7, 2.4.11).** A sheet, sticky bar or snap point must not cover the focused element.
- **Target size (2.5.8).** 24x24 CSS px is the floor; aim for 44x44 on touch and 48x48 for outdoor, wet-hand or gloved use (FarmWatch). Grow small visuals with an invisible `::before` hitbox, not the layout. Drag handles count as targets.
- **Never gesture-only for critical actions.** Acknowledging an alarm or approving a payment needs a plain, large button; a swipe is an optional shortcut.
- **Name and state.** Handles and sheets have accessible names and roles (`role="dialog"`, `aria-modal`, `aria-expanded` on the trigger).

## Reduced motion and vestibular safety

Tracking stays under `prefers-reduced-motion`: the user is producing the motion. What goes: momentum flings, bounce, background scaling or parallax behind a sheet, and any large-area movement. On release, settle with a short opacity or position change (about 150-200ms, no overshoot). Read the preference with the media query or `useReducedMotion()`; Android's "Remove animations" and iOS "Reduce Motion" both set it.

## Touch and low-end Android checklist

- **Test on a real phone,** ideally a low-end Android, via the dev server's local IP. Without one, throttle CPU 4x-6x in DevTools at 360px and say the result is simulated. Trackpads lie about touch.
- **`touch-action`** on the element (`pan-x` for a vertical drag, `pan-y` for a horizontal one) so native scrolling doesn't fight the gesture; `overscroll-behavior: contain` on scrollable sheets so Chrome's pull-to-refresh doesn't fire.
- **Keep pointermove handlers tiny.** One `transform` write per frame (`requestAnimationFrame`), no layout reads (`getBoundingClientRect`, `offsetHeight`) inside the handler, passive listeners where you don't call `preventDefault`.
- **Cheap layers.** No `backdrop-filter`, large `filter: blur` or animated `box-shadow` on the dragged surface or its overlay; set `will-change: transform` only for the duration of the drag.
- **Long lists inside a sheet:** virtualize or `content-visibility: auto`, or the first drag frame stalls.
- **Gate hover effects** behind `@media (hover: hover) and (pointer: fine)`.
- **Edge swipes** within ~20px of the screen edge collide with the OS back gesture; keep drag starts away from it.

## Reporting findings

When reviewing instead of building, one row per finding, worst first, severity on the UX Reviewer 0-4 scale (4 = action impossible for some users, 1 = cosmetic feel):

| # | Sev | Where | Problem | Criterion | Fix | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 4 | `ToastList.tsx:41` | Swipe is the only way to dismiss | WCAG 2.5.7 | Add a close button, 44px target | inferred from code |

Evidence is a `file:line`, screenshot or recording, marked **measured** (seen on a device or in DevTools) or **inferred** (from code). No evidence, no finding. Under a review-only brief, change no code.

## When it still feels wrong

A "weird" spring usually needs more `damping`. Stutter is a performance problem: re-check the track-phase rules, then record a DevTools Performance trace with CPU throttling and look for long tasks, style recalculation or layout inside the move handler. For a feeling you can't name, record the gesture and scrub it frame by frame.
