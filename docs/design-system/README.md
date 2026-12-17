# Design system reference

A small, proven token set and the component conventions that go with it. It is the vocabulary the
`app-designer` agent, the `design-critic` agents and the delivery scripts in `scripts/design_delivery/` share
(`docs/design-delivery.md`). Use it as a starting point; a client file in `docs/client-preferences/` overrides any
value. Names in examples are fictional.

`tokens.css` is the reference implementation. A delivery's own `tokens.json` (DTCG) and `theme.css` follow the same
layering, and `scripts/design_delivery/trial/token_consistency.py` (D1) checks that components use only those tokens.

## Layers

1. **Primitives**, `--color-palette-<hue>-<step>`: raw colours, never used by components.
2. **Roles**, `--color-<group>-<role>`: brand, accent, background, text, border and status roles. The dark theme
   re-points the roles, never the components.
3. **Scales**: type (`--font-size-sm..4xl`, weights, line heights), space (`--space-1..16`, 4 px base), size
   (`--size-touch` 48 px, `--size-touch-alarm` 56 px, `--size-topbar`, `--size-sidebar`, content and form max widths),
   border widths, radius (`sm` 6, `md` 10, `lg` 14, `pill`).
4. **Component aliases**: short names (`--bg`, `--surface`, `--ink`, `--accent`, `--chrome`, `--alarm`...) that alias
   role variables. Components use these only; no hex value in a component rule.

## Themes: light and dark navy

- Light is the default. Dark is `html[data-theme="dark"]`, set by a tiny script in `<head>` before first paint
  (stored choice, else `prefers-color-scheme`), so there is no flash.
- Dark is **navy, never black**: page `navy-900`, surface `navy-800`, raised `navy-700`; text `mist-100`/`mist-300`;
  links and accent `blue-300`. AU5 rejects a near-black background (OKLCH L < 0.08 and chroma < 0.02) on every theme
  and requires dark surfaces to sit in the blue hue range (about 240 to 280).
- Status roles each have text, fill, on-fill, soft and border in both themes: **ok** (quiet), **watch** (amber, with
  an edge), **alarm** (solid fill with white or navy text), **offline** (neutral). Status is never colour alone:
  add an icon, a label or an edge.
- Autofill: the browser autofill background has its own token (`--color-bg-autofill`) and must fill the field edge
  to edge in both themes (state matrix, E6).
- Inputs, selects and native widgets follow the active theme through `color-scheme`; a white input on a dark theme
  is a defect (E17).

## Accessibility and contrast rules

- WCAG 2.2 AA: body text at least 4.5:1, large text (24 px, or 18.66 px bold) and UI components at least 3:1,
  measured per theme (AU7 requires 0 failing pairs in every theme; `tests/design_delivery/test_design_tokens.py` checks the
  reference tokens).
- Touch targets at least 48 px (`--size-touch`); the primary alarm action 56 px. Hover styles only inside
  `@media (hover: hover)`.
- Visible focus ring, 3 px (`--border-focus`), in the focus role colour of the theme.
- Body text in notices, hints, empty states and banners is at least 14 px with a 1.5 line height; text never
  touches the border of its card (at least 8 px inset, AU3 at 360 px).
- Grids use `minmax(0, 1fr)` so a long value never widens the page; long names and e-mails wrap or ellipsize
  inside their own field and never run together (E5).
- axe-core reports 0 violating nodes at 360 and 1280 px. axe-core is not vendored (`THIRD_PARTY_NOTICES.md`).
- Every screen exists at 360, 768 and 1280 px, in every locale and every theme.

## Shell, header and account menu

- **Sticky header** at every width: brand mark (phones) or the side bar carries it (desktop), organisation name,
  last-update time ("Updated 14:05"), a labelled **Refresh** button, theme, language, sign-out and the account
  menu. Minimum bar height 56 px.
- **Theme control**: one icon-only button, 48 px, in the header on phone and desktop. Light shows a moon (tap to go
  dark), dark shows a sun. Both icons are rendered by the server and CSS picks by `html[data-theme]`, so the icon is
  right on first paint. There is exactly one theme control per screen.
- **Language**: a two-letter switch in the header; at 560 px and below it moves to the page footer to make room.
- **Sign-out** lives in the header, one click, labelled on desktop and icon-only (still 48 px and named) on phones.
  It is not inside the account menu.
- **Account menu** (avatar button, opens a menu): only account items: change password, notification preferences,
  security. No hidden duplicate of theme, language or sign-out. AU4 counts each control per screen, hidden menus
  included, and fails on a duplicate or a missing one.
- **Header utility buttons** (refresh, theme, language, sign-out, account) share one outline in the active accent
  colour of the shell; no grey outline (preference P-outline).
- **Navigation**: every non-root screen has a back control and a way to the main panel; breadcrumbs and titles carry
  names, never ids. Phones may add a bottom tab bar; desktop uses a side bar of 248 px on the chrome colour with the
  current item marked by an inset accent bar.

## Components

- **Buttons**: primary (accent fill), quiet (surface with strong border), ghost; small variant 36 px visual with a
  48 px hit area. Labels name the action ("Acknowledge"), not "OK".
- **Cards** and rows: border, not shadow (`--shadow: none`); a device card is one tap target, with row links
  stretched over their own row and the primary action above both, so a tap never lands on dead text.
- **Status hero**: one large state block per screen (ok, alarm, closed) with glyph, value, limit and since-time.
- **Pills and chips** for status and response state; **banners** and **flash** messages are by meaning (ok, watch,
  alarm), 15 px, 1.5 line height.
- **Units**: one unit style everywhere (same size and baseline before or after the number), numbers in tabular
  figures (`.num`).
- **Forms**: each field shows the full state matrix: empty, focused, filled, autofilled, error, disabled; a list
  shows empty, loading and full (E6).
- **Labels for people**: no raw ids, keys or unit words on any screen; times in the client's local format.

## Using it in a delivery

1. Copy `tokens.css` into the delivery as the starting `theme.css`, then change only the primitives and the role
   mapping that the client file asks for; keep the role names so the checks keep working.
2. Build screens from the fixture (`docs/design-delivery.md` step 4) with components using alias variables only.
3. Run the scripts of step 6 and the critic of step 8.
