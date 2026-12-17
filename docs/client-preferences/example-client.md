# Example client: design preferences (fictional)

Standing preferences for every design delivered to this client. The designer reads this file at step 1 of
`docs/design-delivery.md` and copies each line into `plan.md` as a rule; the critic checks each line as a
must-fix item through its ledger id. Each line cites its source (date and a short quote). `example-client.json`
holds the machine-readable subset read by `scripts/design_delivery/preference_lint.py` and `header_check.py`;
keep both in step.

## Colour and palette

- Navy and blue base, never a black background in any theme (client, 2026-01-10, "the dark mode must not be black").
- Status colours: ok is quiet, watch is amber with an edge, alarm is a solid fill (client, 2026-01-12, "alarms must be impossible to miss").

## Typeface

- A clear sans-serif with slightly sharp lines (client, 2026-01-10). Candidate: IBM Plex Sans; not final until confirmed.

## Components and layout

- Header utility buttons use the active accent colour as outline; no grey outline (id P-outline, checked by AU4).
- Lists of devices offer a card view and a flat list view (id P-views, checked by the critic).

## Language and copy

- German is the default locale; English stays available (id P-default-locale).
- Public pages never show internal vocabulary such as protocol or hardware names (id P-public-terms, checked by AU5).
