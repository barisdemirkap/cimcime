> **Dropped draft, not a skill.** Tested in the 2026-12-22 pilot and not shipped (tie: 12/12 planted criterion-runs without it, 12/12 with it; see
> `../results.md`). Kept so the pilot can be re-run. It is not under `.claude/skills/` and costs no tokens.

# Web endpoint hardening

Version 1, 2026-12-22. Stack: Python 3.11, FastAPI/Starlette, server-rendered HTML, plain JS.
Each row is a mistake a review of ours found in merged or reviewed work. Sources at the end.

## When to use

You add or change a route, a login or redirect flow, a query that takes an id from the request, or
any code that puts a value into HTML, JS or a URL. Not for visual design (Leonardo covers that).

## Checklist

Work through every row. For each row that applies, write a test that fails without the fix. In your
report, list each row as done (name the test), or not applicable (say why).

1. **Every id is checked against the caller, not only the first one.** A route such as
   `/orgs/{org_id}/things/{thing_id}/parts/{part_id}` needs three checks: the caller belongs to
   `org_id`, the thing belongs to `org_id`, the part belongs to `org_id`. Do the same on DELETE and
   on idempotent "already gone" paths. Answer 404 for objects of another org, so ids do not leak.
   Test with a second org's user and a second org's objects, in every position.
2. **Role is checked on every writing method.** PUT, POST, PATCH and DELETE each get the role test;
   a viewer test per method.
3. **A redirect target from the request is local or replaced.** For `next`, `return_to` and the
   like: accept only a value that starts with a single `/`, has no scheme and no host when parsed
   with `urllib.parse.urlsplit`, does not start with `//` or `/\`, and has no control characters;
   otherwise redirect to the default. Check at the moment of redirect, not only when the form is
   shown. Tests: `https://other.example/`, `//other.example/`, `/\other.example/`.
4. **Every value put into HTML is escaped for its place.** Jinja autoescape on; in an f-string or
   concatenated HTML use `html.escape(value, quote=True)`, attributes always quoted. A value inside
   a `<script>` block goes through `json.dumps` and never into a bare string. A value in a URL path
   or query goes through `urllib.parse.quote(value, safe="")`. Test with `'"><script>` in the value.
5. **An empty or missing secret closes the door.** If the configured key, token or password is
   empty or unset, refuse every request (and fail at start-up when you can). Compare secrets with
   `hmac.compare_digest`. Test with the setting empty.
6. **A malformed body is a 4xx, not a 500.** Wrong type, missing field, huge number, text where an
   id is expected: let validation answer 422 or answer 400 yourself. A reply from another service
   is input too: check its shape before using it.
7. **The new surface is listed.** New route or page: update the route list, the docs and the
   feature-surface checklist (`docs/agents/feature-surface-checklist.md`) where the repo has one.

## Feedback

A review finding in this area that no row would have caught becomes a new row with a test task
(`docs/agents/dev-skills.md`, "Feedback loop"). A row with no finding for six months is a candidate
for removal.

## Sources

- OWASP Cheat Sheets: Authorization; Insecure Direct Object Reference Prevention; Unvalidated
  Redirects and Forwards; Cross Site Scripting Prevention - <https://cheatsheetseries.owasp.org/>
- Python docs: `html.escape`, `urllib.parse`, `hmac.compare_digest` - <https://docs.python.org/3/library/>
- FastAPI docs, Security and Handling Errors - <https://fastapi.tiangolo.com/tutorial/security/>
- Jinja docs, HTML escaping - <https://jinja.palletsprojects.com/en/stable/api/#autoescaping>
- Our reviews: security review and PR reviews of the field project, 2026-11 to 2026-12 (private).
