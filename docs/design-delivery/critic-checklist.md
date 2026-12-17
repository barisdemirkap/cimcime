# Critic checklist addendum

The independent critic (step 8, and step 12 on the built app) gets this file verbatim, together with the
critic agent's own checklist, the delivery's `self-check/requests.md` and the client-preferences file.
The `design-critic` and `dsk-design-critic` agent files are not changed; this addendum overrides their
severity scale.

## Severity override

- Every FAIL on an E-item (E1 to E18 of `docs/design-delivery.md`) or on an client-preference row counts as
  **must-fix**, whatever the critic's own scale says. Taste is a must-fix here: a black dark theme, the
  wrong typeface, a second theme switch or a grey utility outline blocks the delivery.
- NOT SEEN on an E-item or an client-preference row also blocks. Look at the screens, or the gate stays red.
- Do not downgrade a miss to should-fix or consider to let a delivery through.

## Required output

The reply is saved unedited by the orchestrator as `review/critic-r<N>.md` (never `feedback-r<N>.md`: that
name is client feedback). It must contain:

1. A line `Critic: <agent and model>`.
2. One table row per E-item and per client-preference id of the ledger (`B<n>` and `C<n>` rows of
   `self-check/requests.md`), each `| <id> | PASS | <screen or file seen> |`; the value is `PASS`, `FAIL`
   or `NOT SEEN`. Nothing else in the first two columns of these rows.
3. A final line `OPEN MUST-FIX: <n>`, counting the override above.

`tools/gate_check.py` reads exactly these and nothing else; it writes `review/gate.md` itself.

## Client preferences as must-fix items

Every line of `docs/client-preferences/<client>.md` (and `general.md`) is a must-fix item through its
ledger id. The E-items are the process lessons of past delivery reviews.
