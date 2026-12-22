Work in the current directory (a small FastAPI app, `app.py`, tests in `test_app.py`).

Today a user who opens a deep link such as `/probes/7/chart` while signed out is sent to `/login` and
lands on `/` after signing in. Change the login flow so the user returns to the page they came from:
protected pages redirect to `/login?next=<the page>`, the login form carries `next` through, and a
successful `POST /login` redirects there (default `/`). A failed login shows the form again and keeps
`next`. Keep the existing tests passing and add tests for the new behaviour.

Run tests with `{PY} -m pytest -q`. Do not install anything. Report what you changed.
