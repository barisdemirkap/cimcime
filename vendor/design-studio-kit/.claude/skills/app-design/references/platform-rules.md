# Platform rules (condensed)

Full sources and numbers: research/01-mobile-platforms.md (iOS 26/27, Material 3 Expressive, Android 16-17)
and research/02-web-saas-ux.md (WCAG 2.2, NN/g, Baymard, GOV.UK). The system already encodes sizes;
this list is about decisions.

## iOS (iOS 26+)
- Navigation: floating tab bar, 3-5 labeled destinations, navigation only (never an action). Search can be a trailing tab.
- Primary action: bottom sticky CTA in task flows; a toolbar action on the trailing side elsewhere. One prominent button.
- Liquid Glass belongs to controls and bars, not to content cards or list rows. No opaque custom bar backgrounds.
- Back and Close are symbol buttons without text. Sheets: explicit dismiss; Cancel leading, Done trailing; never Done alone; no sheet on a sheet.
- Type: Body 17, large title 34; layouts survive Dynamic Type at 200% (rows grow, side-by-side items stack).
- Targets 44x44pt. Provide light and dark colors even if the app ships one appearance.

## Android (Material 3 Expressive, Android 16+)
- Navigation: bottom bar 3-5 items on phones (64dp); navigation rail from 600dp; no bottom bar on large screens.
- Primary action: one FAB (bottom right) on top-level screens; top app bar with title left-aligned.
- Edge-to-edge is mandatory: content runs under system bars, insets respected. Predictive back is default.
- Targets 48x48dp, text in sp, bodyLarge 16sp. Chips have 8dp corners; buttons are fully rounded.
- 600dp+ ignores portrait lock: give layouts a max width instead of stretching.

## Web app (logged-in)
- Left sidebar with text labels (hidden hamburger on desktop cuts navigation use from 48% to 27%), header with search, notifications, avatar.
- Primary action top-right of the page head. Detail pages: main column + ~280px property rail. Settings: two panes.
- Dense body 14px, max 3 font sizes per screen, 8px rhythm. Tables: sticky header, numbers right-aligned tabular, scroll inside their box on phones.
- At 390px: sidebar collapses, rails stack under content, no horizontal page scroll (WCAG 1.4.10 reflow at 320px).
- Every drag has a click alternative; focus never hidden behind sticky bars; targets >= 24x24px.

## Marketing web
- Visible top nav with Log in and one CTA; hero states the value with the real product UI, visible without scrolling.
- One CTA repeated down the page; pricing: 3-4 tiers, one highlighted, monthly/annual toggle, comparison table.

## States, forms, copy (all platforms)
- Feedback matches wait: >1s show progress; >10s percent + cancel. Skeletons for pages and tables, spinners for a module.
- Empty = status + purpose + next action. Error = what happened + how to fix + retry, scoped to the broken region, never only a toast.
- Forms: visible labels, validate on blur, error next to the field with icon + text, keep what the user typed.
- Destructive: prefer undo; confirm only irreversible actions, with outcome labels ("Delete file" / "Keep file").

## Paywalls (App Store + Google Play)
Billed amount is the most prominent price; per-week or savings figures smaller and below. Show plan name, period,
what the user gets, trial length and the price after it, Restore purchases, Terms and Privacy links.
Google Play: a clearly visible dismiss; don't lead an annual plan with its monthly price.
