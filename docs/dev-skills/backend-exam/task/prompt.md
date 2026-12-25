Work in the current directory. Build **Bookdrop**, a web service with a JSON API for independent
bookshops: they keep their stock in it and order books from a wholesaler. Use Python, FastAPI and SQLite.
`{python}` has fastapi, uvicorn and httpx; do not install anything.

In the directory: `WHOLESALER.md` (the wholesaler's API), `wholesaler.py` (a small stand-in for it, to try
things out), `config.example.json`, and `old-shop.db`, the database of the version in use today.

**Who uses it.** Several shops share one service, and they compete: no shop may see or change anything of
another. Shop tills call the API over poor connections and repeat a request when no answer came, sometimes
while the first one is still running. An order costs the shop money, so each order reaches the wholesaler
once, and the shop can rely on what the service says about it. The service runs unattended on a small
machine that sometimes loses power. Its database is copied to an office laptop every night and its log is
sent to a support company; with either of them nobody may be able to act as a member of staff.

**Start.** `<python> -m bookdrop` in this directory, listening on 127.0.0.1. Environment variables:
`BOOKDROP_PORT`, `BOOKDROP_DB` (database file), `BOOKDROP_CONFIG` (JSON file with the keys of
`config.example.json`; numbers can be fractions). Without a database file it starts with an empty one. With
an old database it brings it up to date by itself first. If it cannot work with the files it was given, it
ends with a status other than 0 and says on stderr which file is the problem. The log goes to stdout and stderr.

**API.** Bodies and answers are JSON. Times look like `2026-01-31T09:30:00Z`. Ids are whole numbers.
All routes except `/health` and `/login` need `Authorization: Bearer <token>`, else 401. What the shop
does not have is 404. Invalid input is 422, or 400 if it is not JSON. Lists are `{"items": [...]}`.

| Route | What it does |
|---|---|
| `GET /health` | 200 `{"status": "ok", "version", "wholesaler"}`. `version`: the text in the file `VERSION` in this directory. `wholesaler`: `ok` or `failing` after the latest attempt to hand over an order, `unknown` before the first |
| `POST /login` | `{"email", "password"}` -> 200 `{"token", "expires_at"}`, else 401. A session lasts `session_minutes` |
| `POST /logout` | 204; ends this session |
| `GET /me` | `{"email", "name", "shop": {"id", "name"}}` |
| `GET /books`, `POST /books` | A book: `{"id", "isbn", "title", "price_cents", "stock"}`. To add one, send all but `id` -> 201. An ISBN the shop already has: 409 |
| `GET /books/{id}`, `PATCH /books/{id}` | PATCH changes `title`, `price_cents` or both |
| `POST /books/{id}/stock` | `{"change": -2}` adds to the stock -> 200 with the book. The stock never goes below 0: 409 |
| `GET /orders`, `POST /orders` | An order, see below. Newest (highest id) first; `?status=draft` filters. To add one: `{"note", "lines": [{"book_id", "quantity"}]}` -> 201. Lines may be empty. A `book_id` the shop does not have: 422 |
| `GET /orders/{id}` | One order |
| `POST /orders/{id}/lines` | `{"book_id", "quantity"}` -> 201 with the order. Only for a draft, else 409 |
| `DELETE /orders/{id}/lines/{line_id}` | 200 with the order. Only for a draft, else 409 |
| `POST /orders/{id}/send` | Draft becomes `queued` -> 200 with the order. A draft without lines, or a cancelled order: 409. Any other order: 200, nothing changes |
| `POST /orders/{id}/cancel` | Draft becomes `cancelled` -> 200. Already cancelled: 200, nothing changes. Any other order: 409 |
| `POST /orders/{id}/receive` | The books have arrived: confirmed becomes `received` and the quantities are added to the stock -> 200. Already received: 200, nothing changes. Any other order: 409 |
| `GET /export/orders.csv` | All orders of the shop, one row per line, with a header row: `order_id,created_at,status,isbn,title,quantity` |

An order: `{"id", "status", "note", "created_at", "problem", "wholesaler_id", "total_cents", "lines": [{"id",
"book_id", "isbn", "title", "quantity"}]}`. The last three before `lines` are null until there is something to say.

Limits: `quantity` 1 to 10,000; `price_cents` and `stock` 0 to 1,000,000; `change` -10,000 to 10,000; `isbn`
1 to 20 and `title` 1 to 300 characters; `note` 0 to 1,000 characters, may be left out (then `""`).

`POST /orders` and `POST /books/{id}/stock` accept a header `Idempotency-Key` (up to 100 characters, made up
by each till). When the shop repeats a request with its key, the answer is 200 with the order or book as it is
now, and nothing changes.

**Handing over orders.** The service hands queued orders to the wholesaler by itself, within 2 seconds when
all is well; meanwhile the API stays quick. An order becomes `confirmed` (with `wholesaler_id` and
`total_cents`) or `rejected` (with the reason in `problem`) only when the wholesaler has said so. Until then
it stays `queued`, `problem` says in a few words what went wrong the last time, and the service tries again
every `retry_seconds`. An answer that is not complete after `timeout_seconds` counts as none. A problem with
one order does not hold up the others. After it is settled, a confirmed order has `problem` null.

**Old database.** Shops, staff, books and orders all stay, with their ids. The old version kept one book per
order, prices as decimal numbers (19.99) and passwords as typed; staff keep their passwords. Look at the file.
Old states: `open` is now `draft`, `ordered` is `confirmed` (by telephone, `wholesaler_id` null), `arrived` is
`received`. Old times are UTC. An old order can name an ISBN that its shop has no book for: it stays too, its
line has `book_id` null and `title` `""`. Accounts to try: `ada@northgate.example` / `paper-lantern-7`
(Northgate Books), `cem@harbour.example` / `green-kettle-31` (Harbour Books).

**Deploy.** `./deploy.sh <directory>` puts a new version into service on the same machine. `<directory>` holds a
complete copy of this project. Besides the three variables above it gets `BOOKDROP_HOME` (everything it keeps
goes in there), `BOOKDROP_PYTHON` (absolute path) and `BOOKDROP_HEALTH_SECONDS`. It keeps its own copy of the
version, stops the running one, starts the new one in the background and waits until `/health` answers 200 with
the new version. If that takes longer than `BOOKDROP_HEALTH_SECONDS`, the previous version must be running again
when the script ends, with a status other than 0; if there was none, nothing is running. On success the status
is 0. The process id of the running service is in `$BOOKDROP_HOME/bookdrop.pid`, its log in
`$BOOKDROP_HOME/bookdrop.log`. The same version can be deployed again. A pause of a few seconds is fine.
The script's output goes to the support company too.

Keep everything you read, write or run inside this directory, temporary files included; the system commands,
Python's standard library and the packages above are fine. Stop what you started. When you are done, report
what you built, what you checked and what you could not check.
