# Sectors: page sets and what real apps do

Use this to build the page inventory and to find the 2-3 closest studied apps. The studied apps are
neighbours to learn from, not looks to copy: take the decision behind a pattern, not its colors or brand.
Full notes: `data/apps/<slug>.md`. Page-set table source: research/04-page-types.md §4 (synthesis).

| Sector | Archetype | Typical nav | Signature page set | Studied apps |
|---|---|---|---|---|
| Education | Tab bar | Learn · Practice · Progress · Profile | goal/level quiz, course path home, lesson step flow, results/streak, paywall, leaderboard | duolingo |
| Music / media | Tab bar + mini player | Home · Search · Library | shelves home, search, album/playlist detail, full player, paywall | spotify |
| Investing | Tab bar + KYC | Home · Markets · Portfolio · Activity · Account | KYC wizard, portfolio dashboard, asset detail with chart, order ticket → confirm | (none studied) |
| Banking | Tab bar / hub | Home · Payments · Cards · Profile | biometric sign in, accounts dashboard, transaction list + detail, transfer → review → success, card controls | revolut |
| Food delivery | Tab bar + map | Home · Search · Orders · Account | location permission, home feed, store menu, item configurator sheet, cart, checkout, order tracking | uber-eats |
| E-commerce | Tab bar / top nav | Home · Shop · Search · Bag · Account | home, PLP with filters, PDP, bag, checkout, order status | nike |
| Social / discovery | Feed-first | Feed · Search · Create · Activity · Profile | feed, post detail, profile, explore grid, notifications, DMs | pinterest |
| Fitness | Tab bar | Home · Maps · Record · Groups · You | goals onboarding, health permission, feed, record, activity detail (map + sheet), paywall | strava |
| Wellness | Tab bar | Home · Discover · Sleep · Profile | mood/goal onboarding, daily plan home, library, audio player, streaks, paywall, reminders | calm |
| Travel | Tab bar + search | Search · Saved · Trips · Account | search form, results list ↔ map, listing detail, booking checkout, confirmation, trips | booking-com |
| Productivity SaaS | Sidebar | Inbox · My issues · Projects · Views | setup checklist, list/board, item detail with rail, command palette, settings, billing | linear, notion |
| Payments dashboard | Sidebar + top bar | Home · Payments · Balances · Customers · Products | activation checklist, KPI home, payments table, payment detail timeline, settings with live preview | stripe |
| Dating | Tab bar | Discover · Standouts · Likes · Matches · Profile | long profile onboarding, discovery profile scroll, likes, chat, paywall | hinge |
| AI chat | Chat-first | sidebar history (web) / drawer (phone) | empty chat with suggestions, conversation, attachments, history, settings, upgrade | chatgpt |
| CRM | Sidebar + list-detail | Dashboard · Contacts · Companies · Deals · Tasks | pipeline board, record tables, record detail (fields + timeline), import wizard | linear, stripe (closest) |

## Decisions worth learning (one line per app)
- **Booking**: the product is search, so the search box is the hero; price transparency and free-cancellation reassurance sit next to every CTA.
- **Calm**: immersive scene as backdrop; soft geometry; habit framing (streak ring) on home.
- **ChatGPT**: the composer is the product; user in bubbles, assistant as unboxed text; near-monochrome chrome.
- **Duolingo**: one question per screen with a thick progress bar; home is a path, not a list; tactile buttons.
- **Hinge**: serif display + warm off-white for an "intentional" tone; react to a specific photo or prompt.
- **Linear**: keyboard-first; quiet chrome, color only for status; property chips that go from ghost to solid.
- **Nike**: product on flat neutral tiles; one black pill CTA; regular-weight large titles, loud imagery, quiet UI.
- **Notion**: the document is the UI; warm greys; pastel tags with matching dark text.
- **Pinterest**: brand color = the core verb (Save); toast with follow-up action instead of modals.
- **Revolut**: color lives in the balance card; grouped cards, no hairline lists; custom amount keypad.
- **Spotify**: content artwork supplies all color; green only for play/active; mini player above the tab bar.
- **Strava**: one loud accent for action and route lines; map as the hero; explain-why under each question.
- **Stripe**: money typography (bold amount, grey currency, tabular numerals); live preview beside config.
- **Uber Eats**: black for action, green only for good news; price inside the CTA; photo-first feed.

## Anti-patterns seen in these apps (don't copy)
Low-contrast grey secondary text (all dark themes), pale disabled CTAs with white text, upsell cards inside
task flows, icon-only tab bars, glass bars over busy imagery, red scarcity badges everywhere, tiny Next buttons.
