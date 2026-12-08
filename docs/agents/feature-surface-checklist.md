# Feature surface checklist

A feature is not done when its main path works. Before a PR is called finished, list every place the
changed thing is shown, sent or stored, and check each with a grep and a test. Origin: the node rename of
2026-12-08 shipped with the breadcrumb, Telegram alarm and report texts and call texts still showing the
raw id (`docs/postmortems/2026-12-08-owner-feedback.md`, incident 4).

How: `grep -rn "<old identifier or field>"` across the repo, then tick each row below (or write "n/a: why"
in the PR body). One test per surface that shows the new value, not the old one.

| Surface | Look for |
| --- | --- |
| UI pages | titles, headings, tables, cards, forms, selects, empty/error states, every page that shows the entity |
| Navigation | breadcrumb, menu, tabs, page `<title>`, links |
| API | list and detail responses, search/filter, exports, webhooks |
| Telegram | alarm, reminder, daily summary and report texts, buttons, replies |
| Calls and voice | spoken call scripts, TTS text, SMS |
| Reports and summaries | scheduled reports, CSV/PDF, daily and weekly digests |
| Logs and audit | user-visible audit trail and history entries |
| Edge cases | no name set (fall back to the id), long names, Turkish characters, a rename during an open alarm (read the name at send time) |
| Other repos | every repo that renders the same data (cloud server, dashboard, mobile app, device firmware) |

Rules of thumb:

- Read a display value at the moment it is used, never copy it into stored text.
- Raw ids and internal keys (`node-e465b849b75c`, `flow.pulses`) never reach the owner or a client.
- A UI change goes through the design critic and a screenshot of every page it touches before the owner
  sees it; the owner sees only what passed.
- Merged is not done: done is live and checked on the live site (`deploy-verify`).
