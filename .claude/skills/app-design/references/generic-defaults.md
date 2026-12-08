# Generic defaults to check the plan against

These are the looks a model produces when it has no direction. Seeing one in your plan is not banned by
itself — it is a prompt to ask "would I have picked this for any product?" If yes, change it.
Sources: Anthropic frontend-design skill (rev. 2026-09-03), research/02-web-saas-ux.md §9, research/03-ai-design-agents.md.

## Studio house style (what THIS studio converged on in rounds 1-2 — avoid unless the brief asks)
Banning one default moves the model to the next one (Anthropic prompting docs, Opus 4.8/5.5). Ours moved from
cream/serif/terracotta to:
- Warm or cool off-white background (#F1F4F0, #F3F4F1, #F4F3EE, #F6F7F9, #FBF9F6) with white cards.
- Rounded system display type (ui-rounded / SF Pro Rounded) — it also does not render in our renderer.
- Amber, saffron or burnt-orange accent (#F4A938, #B4530A, #A14A07).
- Card radius 16-24 on everything.
Before choosing, open `designs/*/theme.css` of the other apps and make yours visibly different from all of them
in at least two of: background, display type, accent hue, radius.

### Round 3 drift (also avoid)
When rounds 1-2 were banned, three parallel designs moved together to: pure white paper + transitional serif
(Charter / Iowan Old Style) + cobalt blue accent (#1E3FAE, #1F3F99) + radius 3-6. Treat that as house style too.
The house style moves each round: always compare with the current `designs/*/theme.css`, not only this list.

## Tells vendors now name (Anthropic, OpenAI frontend guidance 2026)
- One italic or accent-colored word inside a headline.
- "01 / 02 / 03" numbered section labels.
- Pill-shaped buttons and chips everywhere regardless of brand.
- Cards nested inside cards; a card around every list.
- A "stat strip" of three big numbers with tiny labels as decoration.
- Gradient text, glassmorphism panels, glowing accent shadows.

## Palettes
- Purple or indigo gradient on white; violet accent on a SaaS dashboard.
- Cream background + serif + terracotta accent (#D97757-ish).
- Near-black background with one acid-green, lime or vermilion accent.
- Teal + coral "friendly fintech".
- Every surface tinted with the accent at 5-10%.

## Type
- Inter / system sans for everything with no display choice.
- ALL-CAPS tracked eyebrow labels above every heading.
- Monospace used as decoration ("A · B · C" meta strings, fake terminal labels).

## Layout
- "SaaS card kit": every section a white rounded card with the same padding and a soft shadow.
- Three equal feature cards with an icon in a tinted circle.
- Hero with gradient blob, centered headline, two buttons, a floating screenshot.
- Uniform padding everywhere; no rhythm between dense and airy areas.
- Fade-up animation on every section.

## Content
- Lorem ipsum, "John Doe", "Acme", $1,234.56, 99.9% uptime.
- Emoji as icons or bullets; "→" appended to every link.
- Missing empty, loading and error states.
- Copy that could belong to any product ("Unlock your potential", "Seamless experience").

## What to do instead
- Take color from the subject's own materials (a bank's card, a cafe's packaging, a trail map).
- Let one element carry personality; keep the rest of the chrome neutral (Nike, Booking, Strava pattern).
- Use real, specific content: the product's actual nouns, believable numbers, real place names.
- Vary density deliberately: dense where users scan (tables, lists), airy where they decide (paywall, onboarding).
