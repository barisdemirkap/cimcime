# Client preferences

One pair of files per client: `<client>.md` (readable, source of truth, each line cites date and a short quote)
and `<client>.json` (the machine-readable subset). `general.md` style cross-client files may sit beside them.
The designer copies every line into the plan; the critic treats every line as a must-fix item
(`docs/design-delivery/critic-checklist.md`). Record every UI, UX, colour or visual comment from the client
here the day it arrives (`docs/design-delivery.md` step 11). `example-client.*` is a fictional sample.

## JSON schema

| Key | Meaning | Read by |
| --- | --- | --- |
| `client`, `version`, `text_source` | identity and the pointer to the readable file | humans |
| `default_locale`, `locales`, `themes` | the locales and themes every screen must exist in | `i18n_check.py` (AU1) |
| `palette.forbid_bg` | `max_L` and `max_chroma` (OKLCH): a background below both counts as near-black and fails | `preference_lint.py` (AU5 a) |
| `palette.dark_bg_hue` | `[min, max]` OKLCH hue that dark surfaces with L < 0.5 must fall inside | AU5 a |
| `fonts` | allowed first font family for body and headings | AU5 b |
| `surfaces` | `{kind: file}` inventory (favicon, app icon, manifest) that must exist and match the colour tokens | AU5 c |
| `public_screens` | glob patterns of screen names that are public | AU5 d |
| `forbidden_terms.public` | internal words that must not appear on public screens (more via `--extra-terms <file>` kept outside the repo) | AU5 d |
| `pricing` | wording and currency rules, checked by the critic | critic |
| `items` | stable ids (`P-...`) of preference lines with the check that proves them (`AU1`..`AU7` or `critic`) | gate ledger |

Keep private terms (client or staff names, internal hostnames) out of this repository; pass them with
`--extra-terms`.
