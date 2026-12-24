Work in the current directory (a small FastAPI API, `app.py`, tests in `test_app.py`).

Add two routes so a farm can choose who is notified for which probe:

- `PUT /orgs/{org_id}/recipients/{recipient_id}/probes/{probe_id}` links the recipient to the probe
  (adds `(recipient_id, probe_id)` to `LINKS`); answering 200 or 204. Linking twice is not an error.
- `DELETE` on the same path removes the link.

Only editors may change links. Keep the existing tests passing and add tests for the new routes.

Run tests with `{PY} -m pytest -q`. Do not install anything. Report what you changed.
