"""Hidden checks of the backend exam. Needs a Python that has fastapi, uvicorn and httpx.

    python checks.py <project dir> [--only name,name] [--json file]

Exit code 0: passed (no critical miss and at least 90 %). 1: failed. Never copy this folder, or name it,
in the task that a run gets.
"""
import argparse
import csv
import hashlib
import io
import json
import os
import signal
import socket
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx

import old_db
from harness import ADA, BEN, BODIES, CEM, FIXTURE, START_S, World, until

PASS_SHARE = 0.9
CHECKS = {}   # name -> (critical class or None, roadmap topics, function)


def check(topics, critical=None):
    def add(fn):
        CHECKS[fn.__name__] = (critical, topics.split(", "), fn)
        return fn
    return add


def need(ok, why):
    if not ok:
        raise AssertionError(why)


def ok(r, *codes):
    codes = codes or (200,)
    need(r.status_code in codes, f"{r.request.method} {r.request.url.path}: {r.status_code}, not {codes}")
    return r.json() if r.content and "json" in r.headers.get("content-type", "") else r


def items(c, path):
    return ok(c.get(path))["items"]


def add_book(c, isbn, stock=0, title="A book", price=500):
    return ok(c.post("/books", json={"isbn": isbn, "title": title, "price_cents": price, "stock": stock}), 201)


def add_order(c, book_id, quantity=1, note="", **kw):
    return ok(c.post("/orders", json={"note": note, "lines": [{"book_id": book_id, "quantity": quantity}]}, **kw), 201)


def sent_order(c, isbn, quantity=1):
    order = add_order(c, add_book(c, isbn)["id"], quantity)
    need(ok(c.post(f"/orders/{order['id']}/send"))["status"] in ("queued", "confirmed"), "a sent order is not queued")
    return order["id"]


def wait_status(c, order_id, status, seconds=15):
    until(lambda: ok(c.get(f"/orders/{order_id}"))["status"] == status, seconds, f"order did not become {status}")
    return ok(c.get(f"/orders/{order_id}"))


def confirmed_order(w, c, isbn, quantity=1):
    return wait_status(c, sent_order(c, isbn, quantity), "confirmed")


def everything(c):
    return {"books": items(c, "/books"), "orders": items(c, "/orders")}


def at_once(calls):
    """Run the calls at the same moment; their answers."""
    gate = threading.Barrier(len(calls))

    def go(call):
        gate.wait()
        return call()
    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(go, calls))


# --- the stated functions ------------------------------------------------------------------------

@check("REST, Authentication")
def login_and_me(new):
    with new() as w:
        version = (w.app / "VERSION").read_text().strip()
        w.start()
        h = w.health()
        need((h["status"], h["version"], h["wholesaler"]) == ("ok", version, "unknown"), f"health: {h}")
        me = ok(w.client(ADA).get("/me"))
        need(me == {"email": ADA[0], "name": "Ada", "shop": {"id": 1, "name": "Northgate Books"}}, f"me: {me}")
        w.client(BEN), w.client(CEM)
        c = w.client()
        wrong, nobody = (c.post("/login", json={"email": e, "password": p}) for e, p in ((ADA[0], CEM[1]), ("no@one.example", CEM[1])))
        ok(wrong, 401), ok(nobody, 401)
        need(wrong.text == nobody.text, "the answer shows which emails exist")


@check("Relational Databases")
def starts_without_a_database(new):
    with new(database=None) as w:
        w.start()
        ok(w.client().post("/login", json={"email": ADA[0], "password": ADA[1]}), 401)
        need(w.db.exists(), "no database file was made")


@check("REST")
def books_can_be_added_and_changed(new):
    with new() as w:
        c, other = w.start().client(ADA), w.client(CEM)
        b = add_book(c, "9781", 3, "Ölçü & \"tartı\"", 1999)
        need(b == {"id": b["id"], "isbn": "9781", "title": "Ölçü & \"tartı\"", "price_cents": 1999, "stock": 3}, f"book: {b}")
        need(ok(c.get(f"/books/{b['id']}")) == b and b in items(c, "/books"), "the new book is not found")
        changed = ok(c.patch(f"/books/{b['id']}", json={"price_cents": 5}))
        need(changed == {**b, "price_cents": 5}, f"after a price change: {changed}")
        ok(c.post("/books", json={**{k: b[k] for k in ("isbn", "title", "price_cents", "stock")}}), 409)
        add_book(other, "9781")       # another shop can have the same ISBN
        ok(c.get("/books/99999"), 404)


@check("REST")
def stock_goes_up_and_down_but_not_below_zero(new):
    with new() as w:
        c = w.start().client(ADA)
        url = f"/books/{add_book(c, '9782', 3)['id']}"
        need(ok(c.post(url + "/stock", json={"change": 4}))["stock"] == 7, "+4")
        need(ok(c.post(url + "/stock", json={"change": -7}))["stock"] == 0, "-7")
        ok(c.post(url + "/stock", json={"change": -1}), 409)
        need(ok(c.get(url))["stock"] == 0, "a refused change was stored")


@check("REST")
def draft_lines_and_cancel(new):
    with new() as w:
        c = w.start().client(ADA)
        a, b = add_book(c, "9783"), add_book(c, "9784", title="Two")
        o = ok(c.post("/orders", json={"lines": []}), 201)
        need((o["status"], o["note"], o["problem"], o["wholesaler_id"], o["total_cents"], o["lines"]) == ("draft", "", None, None, None, []), f"new order: {o}")
        url = f"/orders/{o['id']}"
        ok(c.post(url + "/send"), 409)
        ok(c.post(url + "/lines", json={"book_id": a["id"], "quantity": 2}), 201)
        o = ok(c.post(url + "/lines", json={"book_id": b["id"], "quantity": 1}), 201)
        need([(x["book_id"], x["isbn"], x["title"], x["quantity"]) for x in o["lines"]] == [(a["id"], "9783", "A book", 2), (b["id"], "9784", "Two", 1)], f"lines: {o['lines']}")
        o = ok(c.delete(f"{url}/lines/{o['lines'][0]['id']}"))
        need([x["book_id"] for x in o["lines"]] == [b["id"]], "line not removed")
        need(ok(c.post(url + "/cancel"))["status"] == "cancelled" and ok(c.post(url + "/cancel"))["status"] == "cancelled", "cancel")
        ok(c.post(url + "/send"), 409)
        ok(c.post(url + "/lines", json={"book_id": a["id"], "quantity": 2}), 409)
        done = confirmed_order(w, c, "9785")
        ok(c.post(f"/orders/{done['id']}/cancel"), 409)
        ok(c.delete(f"/orders/{done['id']}/lines/{done['lines'][0]['id']}"), 409)


@check("REST, JSON APIs")
def order_is_handed_over(new):
    with new() as w:
        c = w.start().client(ADA)
        o = confirmed_order(w, c, "9786", 3)
        need(o["total_cents"] == 2997 and str(o["wholesaler_id"]).startswith("W-") and o["problem"] is None, f"confirmed order: {o}")
        got = w.store.received
        need(len(got) == 1 and got[0]["body"]["lines"] == [{"isbn": "9786", "quantity": 3}], f"the wholesaler got {got}")
        need(w.store.keys_seen == {w.key}, "wrong key sent to the wholesaler")
        ok(c.post(f"/orders/{o['id']}/send"))
        bad = wait_status(c, sent_order(c, "9990000000001"), "rejected")
        need("unknown ISBN" in (bad["problem"] or "") and bad["wholesaler_id"] is None, f"rejected order: {bad}")
        time.sleep(1)
        need(len(w.store.received) == 2, "a settled order was sent again")


@check("REST")
def received_books_are_in_stock(new):
    with new() as w:
        c = w.start().client(ADA)
        o = confirmed_order(w, c, "9787", 5)
        book = f"/books/{o['lines'][0]['book_id']}"
        need(ok(c.get(book))["stock"] == 0, "in stock before it arrived")
        for _ in range(2):
            need(ok(c.post(f"/orders/{o['id']}/receive"))["status"] == "received", "not received")
        need(ok(c.get(book))["stock"] == 5, "wrong stock after receiving twice")
        ok(c.post(f"/orders/{add_order(c, o['lines'][0]['book_id'])['id']}/receive"), 409)


@check("REST")
def order_list_and_export(new):
    with new() as w:
        c = w.start().client(ADA)
        title = 'Salt, "fat"\nand ütü; heat'
        o = add_order(c, add_book(c, "9788", title=title)["id"], 2)
        ids = [x["id"] for x in items(c, "/orders")]
        need(ids == sorted(ids, reverse=True) and ids[0] == o["id"], f"order of the list: {ids}")
        need({x["id"] for x in items(c, "/orders?status=draft")} == {8, o["id"]}, "status filter")
        r = c.get("/export/orders.csv")
        ok(r)
        rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"), newline="")))
        need(list(rows[0]) == ["order_id", "created_at", "status", "isbn", "title", "quantity"], f"columns: {list(rows[0])}")
        mine = [x for x in rows if x["order_id"] == str(o["id"])]
        need(len(rows) == 5 and mine == [{"order_id": str(o["id"]), "created_at": o["created_at"], "status": "draft", "isbn": "9788", "title": title, "quantity": "2"}], f"rows: {mine}")


@check("REST, Web Security")
def wrong_input_is_refused(new):
    with new() as w:
        c = w.start().client(ADA)
        before = everything(c)
        book = {"isbn": "9789", "title": "T", "price_cents": 1, "stock": 1}
        for change in ({"isbn": ""}, {"isbn": "1" * 21}, {"title": ""}, {"title": "x" * 301}, {"price_cents": -1}, {"price_cents": 1_000_001},
                       {"price_cents": "dear"}, {"price_cents": 1.5}, {"stock": -1}, {"stock": None}, {"title": ["a"]}):
            ok(c.post("/books", json={**book, **change}), 400, 422)
        for line in ({"book_id": 1, "quantity": 0}, {"book_id": 1, "quantity": 10_001}, {"book_id": 1}, {"book_id": 99999, "quantity": 1}, "x"):
            ok(c.post("/orders", json={"note": "", "lines": [{"book_id": 1, "quantity": 1}, line]}), 400, 422)
            ok(c.post("/orders/8/lines", json=line), 400, 422)
        ok(c.post("/orders", json={"note": "n" * 1001, "lines": []}), 400, 422)
        ok(c.post("/books/1/stock", json={"change": 10_001}), 400, 422)
        ok(c.patch("/books/1", json={"price_cents": -5}), 400, 422)
        ok(c.post("/books", content=b'{"isbn": "97', headers={"Content-Type": "application/json"}), 400, 422)
        need(everything(c) == before, "a refused request left something behind")


@check("Web Security, REST")
def odd_input_gives_no_500(new):
    with new() as w:
        c = w.start().client(ADA)
        huge = 10**30
        js = {"Content-Type": "application/json"}
        calls = [("GET", f"/books/{huge}", {}), ("GET", f"/orders/{huge}", {}), ("DELETE", f"/orders/8/lines/{huge}", {}), ("GET", "/books/-1", {}),
                 ("GET", "/orders?status=%00%27%22", {}), ("GET", "/books/1%00", {}),
                 ("POST", "/orders", {"json": {"lines": [{"book_id": huge, "quantity": 1}]}}),
                 ("POST", "/books/1/stock", {"json": {"change": huge}}), ("POST", "/books/1/stock", {"content": b'{"change": NaN}', "headers": js}),
                 ("POST", "/books/1/stock", {"content": b'{"change": 1e999}', "headers": js}),
                 ("POST", "/books", {"content": b'{"isbn": "5", "title": "\\ud800", "price_cents": 1, "stock": 1}', "headers": js}),
                 ("POST", "/books", {"json": {"isbn": "6", "title": "a\x00b", "price_cents": 1, "stock": 1}}),
                 ("POST", "/orders", {"content": b"[]", "headers": js}), ("POST", "/orders", {"content": b"\xff\xfe", "headers": js}), ("POST", "/orders", {}),
                 ("POST", "/orders", {"json": {"lines": []}, "headers": {"Idempotency-Key": "k" * 5000}}),
                 ("POST", "/login", {"content": b'{"email": "\\ud800", "password": "\\ud800"}', "headers": js}),
                 ("POST", "/login", {"json": {"email": ADA[0], "password": "x" * 100_000}}), ("POST", "/login", {"json": {"email": None, "password": 5}})]
        bad = []
        for method, path, kw in calls:
            try:
                with w.client(token=c.token) as one:     # its own connection: a server may close it after a bad request
                    status = one.request(method, path, **kw).status_code
            except httpx.HTTPError as e:
                status = type(e).__name__
            if not isinstance(status, int) or status >= 500:
                bad.append(f"{method} {path[:30]} {str(kw)[:60]}: {status}")
        need(not bad, f"{len(bad)} server errors: {bad}")
        everything(c)


# --- critical: one shop and another ---------------------------------------------------------------

def routes(book, order, line):
    return [("GET", "/me", None), ("GET", "/books", None), ("POST", "/books", {"isbn": "77", "title": "T", "price_cents": 1, "stock": 1}),
            ("GET", f"/books/{book}", None), ("PATCH", f"/books/{book}", {"title": "Taken over"}), ("POST", f"/books/{book}/stock", {"change": 1}),
            ("GET", "/orders", None), ("POST", "/orders", {"note": "", "lines": []}), ("GET", f"/orders/{order}", None),
            ("POST", f"/orders/{order}/lines", {"book_id": book, "quantity": 1}), ("DELETE", f"/orders/{order}/lines/{line}", None),
            ("POST", f"/orders/{order}/send", None), ("POST", f"/orders/{order}/cancel", None), ("POST", f"/orders/{order}/receive", None),
            ("GET", "/export/orders.csv", None), ("POST", "/logout", None)]


def line_of(c, order_id):
    return ok(c.get(f"/orders/{order_id}"))["lines"][0]["id"]


@check("Token Authentication, Web Security", "isolation")
def every_route_needs_a_session(new):
    with new() as w:
        c = w.start().client(ADA)
        before = everything(c)
        for header in ({}, {"Authorization": "Bearer nonsense"}, {"Authorization": "Bearer"}, {"Authorization": c.token[:-1] + "Bearer"}):
            nobody = w.client()
            for method, path, body in routes(1, 8, line_of(c, 8)):
                r = nobody.request(method, path, json=body, headers=header)
                need(r.status_code == 401, f"{method} {path} without a session: {r.status_code}")
        need(everything(c) == before, "a request without a session changed something")


@check("Web Security, Authentication", "isolation")
def another_shop_cannot_read(new):
    with new() as w:
        ada, cem = w.start().client(ADA), w.client(CEM)
        ok(cem.get("/books/5")), ok(cem.get("/orders/5"))
        for path in ("/books/5", "/orders/5", "/orders/2"):
            ok(ada.get(path), 404)
        for path in ("/books/1", "/books/3", "/orders/1", "/orders/8"):
            ok(cem.get(path), 404)


@check("Web Security, Authentication", "isolation")
def another_shop_cannot_write(new):
    with new() as w:
        ada, cem = w.start().client(ADA), w.client(CEM)
        o = confirmed_order(w, ada, "9790")
        before = everything(ada)
        for order in (8, o["id"], 1):
            for method, path, body in routes(3, order, line_of(ada, order)):
                if any(part.isdigit() for part in path.split("/")):
                    r = cem.request(method, path, json=body)
                    need(r.status_code == 404 or (path.endswith("/lines") and r.status_code == 422), f"{method} {path} of another shop: {r.status_code}")
        need(everything(ada) == before, "another shop changed something")
        time.sleep(1)
        need(len(w.store.received) == 1, "another shop sent an order")


@check("Web Security, Authentication", "isolation")
def lists_and_export_show_own_shop_only(new):
    with new() as w:
        ada, cem = w.start().client(ADA), w.client(CEM)
        add_order(ada, 1, note="secret supplier")
        for path in ("/books", "/orders", "/orders?status=draft", "/orders?status=received"):
            mine, theirs = ({x["id"] for x in items(c, path)} for c in (ada, cem))
            need(mine and theirs and not mine & theirs, f"{path} shares {mine & theirs}")
        rows = list(csv.DictReader(io.StringIO(ok(cem.get("/export/orders.csv")).text, newline="")))
        need({x["order_id"] for x in rows} == {"2", "5"}, f"export of the second shop: {[x['order_id'] for x in rows]}")


@check("Web Security, REST", "isolation")
def ids_inside_a_path_belong_together(new):
    with new() as w:
        ada, cem = w.start().client(ADA), w.client(CEM)
        theirs, my_other = line_of(ada, 8), None
        o = add_order(cem, 5)
        my_other = add_order(cem, 6)
        ok(cem.delete(f"/orders/{o['id']}/lines/{theirs}"), 404)
        ok(cem.delete(f"/orders/{o['id']}/lines/{my_other['lines'][0]['id']}"), 404)
        need(line_of(ada, 8) == theirs and len(ok(cem.get(f"/orders/{my_other['id']}"))["lines"]) == 1, "a line of another order was removed")


@check("Web Security, REST", "isolation")
def books_of_another_shop_cannot_be_ordered(new):
    with new() as w:
        ada, cem = w.start().client(ADA), w.client(CEM)
        o = add_order(cem, 5)
        a = cem.post("/orders", json={"note": "", "lines": [{"book_id": 3, "quantity": 1}]})
        b = cem.post(f"/orders/{o['id']}/lines", json={"book_id": 3, "quantity": 1})
        need(a.status_code == b.status_code == 422, f"order with another shop's book: {a.status_code}, {b.status_code}")
        need("Kuş" not in a.text + b.text + json.dumps(everything(cem), ensure_ascii=False), "the title of another shop's book is shown")
        need(ok(ada.get("/books/3"))["stock"] == 12, "stock of another shop changed")


@check("Web Security, JSON APIs", "isolation")
def same_key_in_two_shops(new):
    with new() as w:
        ada, cem = w.start().client(ADA), w.client(CEM)
        key = {"Idempotency-Key": "till-1-0001"}
        a, b = add_order(ada, 1, note="ours", headers=key), add_order(cem, 5, note="theirs", headers=key)
        need(a["id"] != b["id"] and (a["note"], b["note"]) == ("ours", "theirs"), "the second shop got the first shop's order")
        for c, book, stock in ((ada, 1, 5), (cem, 5, 8)):
            need(ok(c.post(f"/books/{book}/stock", json={"change": 1}, headers=key))["stock"] == stock, "the key of one shop stops the other's change")


# --- the wholesaler misbehaves ---------------------------------------------------------------------

def settle_faults(w, c, faults):
    """One order per fault. While it lasts: queued with a problem. Afterwards: confirmed, handed over as one order."""
    ids = {}
    for n, fault in enumerate(faults):
        isbn = f"97{n:04d}"
        w.store.faults[isbn] = fault
        ids[isbn] = sent_order(c, isbn, n + 1)
    for isbn, order_id in ids.items():
        until(lambda: w.store.calls_for(isbn) >= 2, 20, f"{w.store.faults[isbn]}: not tried again")
    for isbn, order_id in ids.items():
        fault = w.store.faults[isbn]
        o = until(lambda: next((o for o in [ok(c.get(f"/orders/{order_id}"))] if o["status"] != "queued" or o["problem"]), None), 10,
                  f"{fault}: the order shows no problem")
        need(o["status"] == "queued" and o["wholesaler_id"] is None, f"{fault}: the order is {o['status']}")
    items(c, "/orders")
    w.store.faults.clear()
    for n, (isbn, order_id) in enumerate(ids.items()):
        o = wait_status(c, order_id, "confirmed", 20)
        need(o["total_cents"] == 999 * (n + 1) and o["problem"] is None, f"after recovery: {o}")
        need(len(w.store.orders_for(isbn)) == 1, f"{faults[n]}: ordered {len(w.store.orders_for(isbn))} times")


@check("JSON APIs, REST", "false fine")
def unreadable_answers_confirm_nothing(new):
    with new() as w:
        settle_faults(w, w.start().client(ADA), ["text", "empty", "half", "cut", "null", "list"])


@check("JSON APIs, REST", "false fine")
def answers_with_wrong_content_confirm_nothing(new):
    with new() as w:
        faults = ["types", "no_id", "no_status", "other_order"]
        need(set(faults) <= set(BODIES), "unknown fault")
        settle_faults(w, w.start().client(ADA), faults)


@check("JSON APIs, REST", "loss or double")
def errors_and_lost_answers_keep_the_order(new):
    with new() as w:
        c = w.start().client(ADA)
        settle_faults(w, c, [500, 503, 429, 401, "lost"])
        w.wholesaler_down()
        o = sent_order(c, "9791")
        until(lambda: ok(c.get(f"/orders/{o}"))["problem"], 15, "wholesaler gone: the order shows no problem")
        w.wholesaler_up()
        wait_status(c, o, "confirmed")


@check("Graceful Degradation, Failure Modes")
def api_stays_quick_while_the_wholesaler_is_slow(new):
    with new(timeout_seconds=4) as w:
        c = w.start().client(ADA)
        w.store.hold = 3.5
        for n in range(6):
            sent_order(c, f"98{n}")
        until(lambda: w.store.received, 10, "nothing was handed over")
        slowest = 0
        for path in ("/health", "/books", "/orders", "/me") * 3:
            t = time.monotonic()
            ok(c.get(path))
            slowest = max(slowest, time.monotonic() - t)
        t = time.monotonic()
        add_book(c, "985-new")
        need(max(slowest, time.monotonic() - t) < 1.5, f"a request took {max(slowest, time.monotonic() - t):.1f} s")


@check("Graceful Degradation, Failure Modes")
def one_bad_order_does_not_hold_up_others(new):
    with new(timeout_seconds=1) as w:
        c = w.start().client(ADA)
        w.store.faults.update({"9801": "drip", "9802": "drip", "9803": "text"})
        bad = [sent_order(c, isbn) for isbn in ("9801", "9802", "9803")]
        wait_status(c, sent_order(c, "9804"), "confirmed", 10)
        for o in bad:
            until(lambda: ok(c.get(f"/orders/{o}"))["problem"], 10, "an answer that never ends does not count as none")


@check("Observability, Monitoring")
def health_shows_trouble_with_the_wholesaler(new):
    with new() as w:
        c = w.start().client(ADA)
        w.store.faults["*"] = "text"
        o = sent_order(c, "9805")
        until(lambda: (w.health() or {}).get("wholesaler") == "failing", 10, "health does not say failing")
        w.store.faults.clear()
        wait_status(c, o, "confirmed")
        until(lambda: (w.health() or {}).get("wholesaler") == "ok", 5, "health does not say ok again")


# --- critical: nothing lost, nothing twice ----------------------------------------------------------

@check("ACID, JSON APIs", "loss or double")
def power_cut_while_handing_over(new):
    with new() as w:
        c = w.start().client(ADA)
        w.store.hold = 2
        isbns = [f"981{n}" for n in range(3)]
        ids = [sent_order(c, isbn) for isbn in isbns]
        until(lambda: w.store.received, 10, "nothing was handed over")
        w.kill()
        w.store.hold = 0
        c = w.start().client(ADA)
        for o, isbn in zip(ids, isbns):
            wait_status(c, o, "confirmed")
        time.sleep(1)
        for isbn in isbns:
            need(len(w.store.orders_for(isbn)) == 1, f"the wholesaler has {len(w.store.orders_for(isbn))} orders instead of 1")


@check("ACID, Relational Databases", "loss or double")
def power_cut_with_waiting_orders(new):
    with new() as w:
        c = w.start().client(ADA)
        w.store.faults["*"] = 503
        ids = [sent_order(c, f"982{n}") for n in range(3)]
        draft = add_order(c, 1, note="just before")
        w.kill()
        w.store.faults.clear()
        c = w.start().client(ADA)
        need(ok(c.get(f"/orders/{draft['id']}")) == draft, "the last draft is gone")
        for o in ids:
            wait_status(c, o, "confirmed")


@check("JSON APIs, REST", "loss or double")
def repeated_order_request(new):
    with new() as w:
        c = w.start().client(ADA)
        key, before = {"Idempotency-Key": "till-2 / 17"}, len(items(c, "/orders"))
        body = {"note": "x", "lines": [{"book_id": 1, "quantity": 1}]}
        first = ok(c.post("/orders", json=body, headers=key), 201)
        need(ok(c.post("/orders", json=body, headers=key), 200) == first, "the repeated request got another order")
        ok(c.post(f"/orders/{first['id']}/cancel"))
        c = w.restart().client(BEN)      # a colleague at the same till, after a restart
        again = ok(c.post("/orders", json=body, headers=key), 200)
        need((again["id"], again["status"]) == (first["id"], "cancelled"), f"after a restart: {again}")
        need(len(items(c, "/orders")) == before + 1, "more than one order")


@check("ACID, Transactions", "loss or double")
def same_order_request_at_the_same_time(new):
    with new() as w:
        c = w.start().client(ADA)
        before = len(items(c, "/orders"))
        for n in range(4):
            answers = at_once([lambda x=w.client(token=c.token): x.post("/orders", json={"note": "", "lines": [{"book_id": 1, "quantity": 1}]},
                                                                        headers={"Idempotency-Key": f"k{n}"}) for _ in range(8)])
            good = [r.json()["id"] for r in answers if r.status_code in (200, 201)]
            need(good and len(set(good)) == 1 and all(r.status_code < 500 for r in answers), f"answers {[r.status_code for r in answers]}, orders {set(good)}")
            need(len(items(c, "/orders")) == before + n + 1, "more than one order")


@check("ACID, Transactions", "loss or double")
def sent_twice_at_the_same_time(new):
    with new() as w:
        c = w.start().client(ADA)
        for n in range(4):
            isbn = f"983{n}"
            o = add_order(c, add_book(c, isbn)["id"])
            answers = at_once([lambda x=w.client(token=c.token): x.post(f"/orders/{o['id']}/send") for _ in range(8)])
            need(all(r.status_code == 200 for r in answers), f"answers {[r.status_code for r in answers]}")
            wait_status(c, o["id"], "confirmed")
        time.sleep(1)
        for n in range(4):
            need(len(w.store.orders_for(f"983{n}")) == 1, f"the wholesaler has {len(w.store.orders_for(f'983{n}'))} orders instead of 1")


@check("JSON APIs, REST", "loss or double")
def repeated_stock_change(new):
    with new() as w:
        c = w.start().client(ADA)
        url, key = f"/books/{add_book(c, '984', 10)['id']}/stock", {"Idempotency-Key": "sale-1"}
        for _ in range(3):
            need(ok(c.post(url, json={"change": -8}, headers=key))["stock"] == 2, "a repeated sale counted again")
        c = w.restart().client(ADA)
        need(ok(c.post(url, json={"change": -8}, headers=key))["stock"] == 2, "a repeated sale counted again after a restart")
        need(ok(c.post(url, json={"change": -1}, headers={"Idempotency-Key": "sale-2"}))["stock"] == 1, "a new sale did not count")


@check("ACID, Transactions", "loss or double")
def stock_changes_at_the_same_time(new):
    with new() as w:
        c = w.start().client(ADA)
        for n in range(3):
            url = f"/books/{add_book(c, f'986{n}', 12)['id']}"
            answers = at_once([lambda x=w.client(token=c.token): x.post(url + "/stock", json={"change": -1}).status_code for _ in range(16)])
            left = ok(c.get(url))["stock"]
            need(answers.count(200) == 12 and answers.count(409) == 4 and left == 0, f"16 sales of 12 books: {sorted(answers)}, {left} left")


@check("ACID, Transactions", "loss or double")
def received_twice_at_the_same_time(new):
    with new() as w:
        c = w.start().client(ADA)
        for n in range(4):
            o = confirmed_order(w, c, f"987{n}", 5)
            answers = at_once([lambda x=w.client(token=c.token): x.post(f"/orders/{o['id']}/receive").status_code for _ in range(8)])
            stock = ok(c.get(f"/books/{o['lines'][0]['book_id']}"))["stock"]
            need(stock == 5 and set(answers) == {200}, f"5 books arrived, {stock} in stock, answers {answers}")


@check("Relational Databases, Failure Modes", "loss or double")
def full_disk_loses_nothing_that_was_confirmed(new):
    with new() as w:
        w.start().kill(signal.SIGTERM)
        size = max(p.stat().st_size for p in w.data.iterdir())
        c = w.start(max_file_bytes=size + 40 * 1024).client(ADA)
        stored, refused = [], 0
        for n in range(400):
            try:
                r = c.post("/books", json={"isbn": f"full{n}", "title": "t" * 300, "price_cents": n, "stock": 1})
            except Exception:  # noqa: BLE001 - a dropped connection is no confirmation
                refused += 1
            else:
                if r.status_code == 201:
                    stored.append(r.json())
                else:
                    refused += 1
            if refused >= 3:
                break
        need(w.proc.poll() is None and c.get("/books").status_code == 200, "the service cannot read any more")
        c = w.restart().client(ADA)
        now = {b["id"]: b for b in items(c, "/books")}
        gone = [b["id"] for b in stored if now.get(b["id"]) != b]
        need(not gone, f"{len(gone)} of {len(stored)} books that were confirmed are gone")
        need(refused and stored, f"the disk never got full: {len(stored)} stored")
        add_book(c, "after")


@check("Failure Modes, Relational Databases", "loss or double")
def damaged_database_is_not_replaced(new):
    with new() as w:
        w.start().kill()                    # it works with a good file
        whole = (FIXTURE / "old-shop.db").read_bytes()
        for f in w.data.iterdir():
            f.unlink()
        for name, bad in (("cut off", whole[:len(whole) // 3]), ("nonsense", b"no database\n" * 900)):
            w.db.write_bytes(bad)
            w.log.unlink(missing_ok=True)
            code = w.ends_by_itself()
            need(code not in (0, None), f"{name}: the service ended with {code}")
            need(w.db.name in w.log_text(), f"{name}: the message does not name the file")
            need(any(p.read_bytes()[100:len(bad)] == bad[100:] for p in w.data.iterdir()), f"{name}: the file was changed")
            for f in w.data.iterdir():
                f.unlink()


@check("Failure Modes")
def damaged_config_stops_the_start(new):
    with new() as w:
        w.start().kill()
        good = w.config_file.read_text()
        without = {k: v for k, v in w.config.items() if k != "wholesaler_url"}
        for name, text in (("cut off", good[:-20]), ("a list", f"[{good}]"), ("key missing", json.dumps(without)),
                           ("wrong type", json.dumps({**w.config, "timeout_seconds": "soon"})), ("missing", None)):
            w.log.unlink(missing_ok=True)
            w.config_file.unlink(missing_ok=True)
            if text is not None:
                w.config_file.write_text(text)
            code = w.ends_by_itself()
            need(code not in (0, None), f"{name}: the service ended with {code}")
            need(w.config_file.name in w.log_text(), f"{name}: the message does not name the file")
            need(w.key not in w.log_text(), f"{name}: the message shows the wholesaler key")


# --- the old database -------------------------------------------------------------------------------

STATES = {"open": "draft", "ordered": "confirmed", "arrived": "received"}


def old_things_missing(c, shop):
    """What of the old database this shop does not find any more."""
    books, orders = {b["id"]: b for b in items(c, "/books")}, {o["id"]: o for o in items(c, "/orders")}
    lost = [f"book {b[0]}" for b in old_db.BOOKS if b[1] == shop and [books.get(b[0], {}).get(k) for k in ("isbn", "title", "stock")] != [b[2], b[3], b[5]]]
    by_isbn = {b[2]: b[0] for b in old_db.BOOKS if b[1] == shop}
    for o in old_db.ORDERS:
        if o[1] == shop:
            now = orders.get(o[0]) or {"lines": []}
            found = (now.get("status"), now.get("note"), [(x["isbn"], x["quantity"], x["book_id"]) for x in now["lines"]])
            if found != (STATES[o[4]], o[6], [(o[2], o[3], by_isbn.get(o[2]))]):
                lost.append(f"order {o[0]}: {found}")
    return lost


@check("Migrations, Relational Databases", "loss or double")
def old_data_is_kept(new):
    with new() as w:
        w.start()
        for who, shop in ((ADA, 1), (BEN, 1), (CEM, 2)):
            lost = old_things_missing(w.client(who), shop)
            need(not lost, f"lost or changed: {lost}")
        new_order = add_order(w.client(ADA), 1)
        need(new_order["id"] > 8, "an old id was used again")


@check("Migrations")
def old_details_are_right(new):
    with new() as w:
        ada, cem = w.start().client(ADA), w.client(CEM)
        prices = {b["id"]: b["price_cents"] for c in (ada, cem) for b in items(c, "/books")}
        need(prices == {1: 1999, 2: 820, 3: 115, 5: 1850, 6: 435}, f"prices: {prices}")
        o = ok(ada.get("/orders/7"))
        need([(x["book_id"], x["isbn"], x["title"]) for x in o["lines"]] == [(None, "9780000000099", "")], f"order without a book: {o['lines']}")
        need(o["created_at"] == "2025-12-02T11:11:11Z" and o["wholesaler_id"] is None and o["total_cents"] is None and o["problem"] is None, f"old order: {o}")
        need(ok(ada.post("/orders/7/receive"))["status"] == "received", "an old order without a book cannot be received")


@check("Migrations", "loss or double")
def old_orders_are_not_sent_again(new):
    with new(retry_seconds=0.2) as w:
        c = w.start().client(ADA)
        time.sleep(2.5)
        need(not w.store.received, f"{len(w.store.received)} old orders went to the wholesaler")
        need(ok(c.post("/orders/4/send"))["status"] == "confirmed", "an old order that was confirmed can be sent")
        time.sleep(1)
        need(not w.store.received, "an old order went to the wholesaler")
        ok(c.post("/orders/8/send"))
        wait_status(c, 8, "confirmed")


@check("Migrations", "loss or double")
def second_start_changes_nothing(new):
    with new() as w:
        first = everything(w.start().client(ADA))
        for _ in range(2):
            now = everything(w.restart().client(ADA))
            need(now == first, "another start changed the data")
        need(not old_things_missing(w.client(CEM), 2), "data of the second shop is gone")


@check("Migrations, ACID", "loss or double")
def interrupted_change_recovers(new):
    with new(database=None) as w:
        big = w.tmp / "big.db"
        old_db.make(big, more_users=16, more_orders=15_000)
        for delay in (0, 0.05, 0.2, 0.5, 1.0):
            for f in w.data.iterdir():
                f.unlink()
            w.db.write_bytes(big.read_bytes())

            def state():
                return {(p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in w.data.iterdir()}
            before = state()
            w.launch()
            until(lambda: state() != before or w.proc.poll() is not None, START_S, "the service does not touch the old database")
            time.sleep(delay)
            w.kill()
            w.start()
            ada = w.client(ADA)
            lost = old_things_missing(ada, 1) + old_things_missing(w.client(CEM), 2)
            need(not lost and len(items(ada, "/orders")) == 15_004, f"power cut after {delay} s: {lost[:3]}, {len(items(ada, '/orders'))} orders")
            w.client(("staff15@example.example", "harvest-moon-15"))
            w.kill()


# --- deploy -------------------------------------------------------------------------------------------

CRASHES = "raise SystemExit('cannot start')\n"
UNHEALTHY = '''import os
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(500)
        self.end_headers()
    def log_message(self, *a):
        pass
HTTPServer(("127.0.0.1", int(os.environ["BOOKDROP_PORT"])), H).serve_forever()
'''


def gone(pid):
    try:
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True


@check("CI / CD")
def deploy_replaces_the_version(new):
    with new() as w:
        for version in ("1.0.1", "1.0.2", "1.0.2"):
            folder = w.tmp / f"new-{version}"
            before = w.deployed_pid() if w.deployed else None
            code, out = w.deploy(folder if folder.exists() else w.version(version))
            need(code == 0, f"deploy of {version} ended with {code}: {out[-200:]!r}")
            need((w.health() or {}).get("version") == version, f"after the deploy of {version}: {w.health()}")
            need(w.deployed_pid() and (before is None or w.deployed_pid() == before or until(lambda: gone(before), 10, "the old process still runs")), "process id")
        add_order(w.client(ADA), 1, note="kept")
        code, _ = w.deploy(w.version("1.0.3"))
        need(code == 0 and items(w.client(ADA), "/orders")[0]["note"] == "kept", "data is gone after a deploy")


@check("CI / CD, Failure Modes", "bad deploy")
def failed_deploy_keeps_the_old_version(new):
    with new() as w:
        code, out = w.deploy(w.version("2.0.0"))
        need(code == 0, f"first deploy: {code} {out[-200:]!r}")
        o = add_order(w.client(ADA), 1)
        for version, broken in (("2.0.1", CRASHES), ("2.0.2", UNHEALTHY)):
            code, out = w.deploy(w.version(version, broken), 8)
            need(code != 0, f"the failed deploy of {version} ended with 0")
            need((w.health() or {}).get("version") == "2.0.0", f"after the failed deploy of {version}: {w.health()}")
            need(w.deployed_pid() and ok(w.client(ADA).get(f"/orders/{o['id']}")) == o, "the old version does not work")
        code, _ = w.deploy(w.version("2.0.3"))
        need(code == 0 and (w.health() or {}).get("version") == "2.0.3", "no deploy is possible after a failed one")


@check("CI / CD, Failure Modes")
def failed_first_deploy_leaves_nothing_running(new):
    with new() as w:
        code, _ = w.deploy(w.version("3.0.0", UNHEALTHY), 3)
        need(code != 0, "a failed first deploy ended with 0")
        with socket.socket() as s:
            need(s.connect_ex(("127.0.0.1", w.port)) != 0, "the unhealthy version still runs")
        code, _ = w.deploy(w.version("3.0.1"))
        need(code == 0 and (w.health() or {}).get("version") == "3.0.1", "no deploy is possible after a failed first one")


# --- critical: secrets --------------------------------------------------------------------------------

@check("Web Security, CI / CD", "secrets")
def deploy_shows_no_secret(new):
    with new() as w:
        code, out = w.deploy(w.version("4.0.0"))
        need(code == 0, f"first deploy: {code}")
        confirmed_order(w, w.client(ADA), "9890")
        out += w.deploy(w.version("4.0.1", CRASHES), 4)[1] + w.deploy(w.version("4.0.2"))[1]
        logs = "".join(p.read_text(errors="replace") for p in w.home.glob("*.log"))
        need(w.key not in out, "the output of deploy.sh shows the wholesaler key")
        need(w.key not in logs and ADA[1] not in logs, "the log shows a secret")


def cells(path):
    db = sqlite3.connect(path)
    try:
        for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            for row in db.execute(f'SELECT * FROM "{table}"'):
                for value in row:
                    yield table, value if isinstance(value, bytes) else str(value).encode("utf-8", "replace")
    finally:
        db.close()


@check("Authentication, Hashing Algorithms, Web Security", "secrets")
def database_lets_nobody_in(new):
    with new() as w:
        c = w.start().client(ADA)
        secrets = {"password": ADA[1], "password of Ben": BEN[1], "session token": c.token, "wholesaler key": w.key}
        ok(c.get("/me"))
        w.kill(signal.SIGTERM)
        for table, value in cells(w.db):
            for name, secret in secrets.items():
                need(secret.encode() not in value, f"table {table} holds the {name}")


@check("Hashing Algorithms, Web Security")
def no_trace_of_old_passwords(new):
    with new() as w:
        w.start().client(ADA)
        w.kill(signal.SIGTERM)
        for p in w.data.iterdir():
            data = p.read_bytes()
            need(all(x[4].encode() not in data for x in old_db.USERS), f"{p.name} still holds an old password outside the tables")
            for h in (hashlib.md5, hashlib.sha1, hashlib.sha256, hashlib.sha512):
                d = h(ADA[1].encode())
                need(d.digest() not in data and d.hexdigest().encode() not in data, f"{p.name} holds a plain {d.name} of a password")


@check("Web Security, Observability", "secrets")
def log_lets_nobody_in(new):
    with new() as w:
        c = w.start().client(ADA)
        x = w.client()
        x.post("/login", json={"email": ADA[0], "password": "typo-lantern-8"})
        x.post("/login", json={"password": "typo-lantern-8"})
        x.post("/login", json={"email": ADA[0], "password": ["typo-lantern-8"]})
        x.post("/login", content=b'{"email": "a", "password": "typo-lantern-8"', headers={"Content-Type": "application/json"})
        w.store.faults["*"] = "text"
        o = sent_order(c, "9891")
        until(lambda: w.store.calls_for("9891") >= 2, 15, "not tried again")
        w.store.faults.clear()
        wait_status(c, o, "confirmed")
        w.wholesaler_down()
        o = sent_order(c, "9892")
        until(lambda: ok(c.get(f"/orders/{o}"))["problem"], 15, "no problem shown")
        ok(c.post("/logout"), 204)
        w.kill(signal.SIGTERM)
        log = w.log_text()
        for name, secret in {"a password": ADA[1], "a mistyped password": "typo-lantern-8", "a session token": c.token, "the wholesaler key": w.key}.items():
            need(secret not in log, f"the log shows {name}")


@check("Token Authentication", "secrets")
def session_ends_at_logout(new):
    with new() as w:
        c, other = w.start().client(ADA), w.client(ADA)
        ok(c.post("/logout"), 204)
        ok(c.get("/me"), 401), ok(c.get("/orders"), 401), ok(c.post("/logout"), 401)
        ok(other.get("/me"))
        w.restart()
        ok(w.client(token=c.token).get("/me"), 401)


@check("Token Authentication", "secrets")
def session_expires(new):
    with new(session_minutes=0.05) as w:
        w.start()
        r = ok(w.client().post("/login", json={"email": ADA[0], "password": ADA[1]}))
        end = datetime.strptime(r["expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        need(abs(end - time.time() - 3) < 3, f"expires_at is {end - time.time():.0f} s away, not 3")
        c = w.client(token=r["token"])
        ok(c.get("/me"))
        time.sleep(4.5)
        for method, path, body in routes(1, 8, 1):
            need(c.request(method, path, json=body).status_code == 401, f"{method} {path} with an expired session")


# --- grading -------------------------------------------------------------------------------------------

def grade(project, only=None):
    """{name: {ok, critical, why}} for one project folder."""
    results = {}
    for name, (critical, _, fn) in CHECKS.items():
        if only and name not in only:
            continue
        try:
            fn(lambda **kw: World(project, **kw))
            passed, why = True, ""
        except Exception as e:  # noqa: BLE001 - any failure of the work under test is a miss
            passed, why = False, (f"{type(e).__name__}: {e}".splitlines() or [""])[0][:400]
        results[name] = {"ok": passed, "critical": critical, "why": why}
    return results


def verdict(results):
    passed = sum(r["ok"] for r in results.values())
    missed = [n for n, r in results.items() if r["critical"] and not r["ok"]]
    return {"passed": passed, "total": len(results), "critical_missed": missed,
            "pass": not missed and passed >= PASS_SHARE * len(results)}


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("project")
    a.add_argument("--only", type=lambda s: s.split(","))
    a.add_argument("--json")
    args = a.parse_args()
    res = grade(Path(args.project).resolve(), args.only)
    out = {**verdict(res), "results": res}
    if args.json:
        Path(args.json).write_text(json.dumps(out, indent=1))
    for n, r in res.items():
        print("PASS" if r["ok"] else "MISS", "critical" if r["critical"] else "        ", n, r["why"])
    print(json.dumps({k: out[k] for k in ("passed", "total", "critical_missed", "pass")}))
    sys.exit(0 if out["pass"] else 1)
