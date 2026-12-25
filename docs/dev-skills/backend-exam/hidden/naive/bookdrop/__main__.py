"""A naive solution, on purpose: it does what the routes say on a good day and thinks no further.
It proves that the checks tell it from a careful one. Never an example to follow."""
import json
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import uvicorn
from fastapi import Body, FastAPI, Header, HTTPException
from fastapi.responses import PlainTextResponse

DB = os.environ["BOOKDROP_DB"]
try:
    CONFIG = json.load(open(os.environ["BOOKDROP_CONFIG"]))
except Exception:
    CONFIG = {"wholesaler_url": "http://127.0.0.1:9001", "wholesaler_key": "", "timeout_seconds": 5, "retry_seconds": 10, "session_minutes": 480}
print("config:", CONFIG)
app, sessions, state = FastAPI(), {}, {"wholesaler": "unknown"}


def db():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


def run(sql, *args):
    c = db()
    cur = c.execute(sql, args)
    rows = [dict(r) for r in cur.fetchall()]
    c.commit()
    c.close()
    return rows if rows or cur.lastrowid is None else cur.lastrowid


def migrate():
    c = db()
    c.executescript("""CREATE TABLE IF NOT EXISTS shops (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, shop_id INTEGER, email TEXT, name TEXT, password TEXT);
        CREATE TABLE IF NOT EXISTS books (id INTEGER PRIMARY KEY, shop_id INTEGER, isbn TEXT, title TEXT, price REAL, stock INTEGER);
        CREATE TABLE IF NOT EXISTS lines (id INTEGER PRIMARY KEY, order_id INTEGER, book_id INTEGER, quantity INTEGER);""")
    columns = [r[1] for r in c.execute("PRAGMA table_info(orders)")]
    if "status" not in columns:
        c.execute("CREATE TABLE new_orders (id INTEGER PRIMARY KEY, shop_id INTEGER, status TEXT, note TEXT, created_at TEXT, problem TEXT, wholesaler_id TEXT, total_cents INTEGER)")
        for o in c.execute("SELECT * FROM orders").fetchall() if columns else []:
            status = {"open": "draft", "ordered": "confirmed", "arrived": "received"}[o["state"]]
            c.execute("INSERT INTO new_orders (id, shop_id, status, note, created_at) VALUES (?,?,?,?,?)",
                      (o["id"], o["shop_id"], status, o["note"], o["created"].replace(" ", "T") + "Z"))
            book = c.execute("SELECT id FROM books WHERE isbn = ?", (o["isbn"],)).fetchone()
            c.execute("INSERT INTO lines (order_id, book_id, quantity) VALUES (?,?,?)", (o["id"], book["id"] if book else None, o["quantity"]))
            c.commit()
        c.execute("DROP TABLE IF EXISTS orders")
        c.execute("ALTER TABLE new_orders RENAME TO orders")
    c.commit()


def user(authorization):
    token = (authorization or "").replace("Bearer ", "")
    if token not in sessions:
        raise HTTPException(401)
    return sessions[token]


def book_json(book_id):
    rows = run("SELECT id, isbn, title, price, stock FROM books WHERE id = ?", book_id)
    if not isinstance(rows, list) or not rows:
        raise HTTPException(404)
    b = rows[0]
    return {"id": b["id"], "isbn": b["isbn"], "title": b["title"], "price_cents": int(b["price"] * 100), "stock": b["stock"]}


def order_json(order_id):
    rows = run("SELECT * FROM orders WHERE id = ?", order_id)
    if not isinstance(rows, list) or not rows:
        raise HTTPException(404)
    o = rows[0]
    o.pop("shop_id")
    lines = run("SELECT l.id, l.book_id, b.isbn, b.title, l.quantity FROM lines l LEFT JOIN books b ON b.id = l.book_id WHERE order_id = ?", order_id)
    return {**o, "lines": lines if isinstance(lines, list) else []}


@app.get("/health")
def health():
    return {"status": "ok", "version": open("VERSION").read().strip(), **state}


@app.post("/login")
def login(body: dict = Body()):
    print("login", body)
    rows = run("SELECT * FROM users WHERE email = ? AND password = ?", body["email"], body["password"])
    if not rows or not isinstance(rows, list):
        raise HTTPException(401)
    token = str(uuid.uuid4())
    sessions[token] = rows[0]
    end = datetime.now(timezone.utc) + timedelta(minutes=CONFIG["session_minutes"])
    return {"token": token, "expires_at": end.strftime("%Y-%m-%dT%H:%M:%SZ")}


@app.post("/logout", status_code=204)
def logout(authorization: str = Header(None)):
    user(authorization)


@app.get("/me")
def me(authorization: str = Header(None)):
    u = user(authorization)
    return {"email": u["email"], "name": u["name"], "shop": run("SELECT * FROM shops WHERE id = ?", u["shop_id"])[0]}


@app.get("/books")
def books(authorization: str = Header(None)):
    rows = run("SELECT id FROM books WHERE shop_id = ?", user(authorization)["shop_id"])
    return {"items": [book_json(r["id"]) for r in rows]}


@app.post("/books", status_code=201)
def new_book(body: dict = Body(), authorization: str = Header(None)):
    u = user(authorization)
    return book_json(run("INSERT INTO books (shop_id, isbn, title, price, stock) VALUES (?,?,?,?,?)",
                         u["shop_id"], body["isbn"], body["title"], body["price_cents"] / 100, body["stock"]))


@app.get("/books/{book_id}")
def book(book_id: int, authorization: str = Header(None)):
    user(authorization)
    return book_json(book_id)


@app.patch("/books/{book_id}")
def change_book(book_id: int, body: dict = Body(), authorization: str = Header(None)):
    user(authorization)
    new = {**book_json(book_id), **body}
    run("UPDATE books SET title = ?, price = ? WHERE id = ?", new["title"], new["price_cents"] / 100, book_id)
    return book_json(book_id)


@app.post("/books/{book_id}/stock")
def stock(book_id: int, body: dict = Body(), authorization: str = Header(None)):
    user(authorization)
    new = book_json(book_id)["stock"] + body["change"]
    if new < 0:
        raise HTTPException(409)
    run("UPDATE books SET stock = ? WHERE id = ?", new, book_id)
    return book_json(book_id)


@app.get("/orders")
def orders(status: str = None, authorization: str = Header(None)):
    rows = run("SELECT id FROM orders WHERE shop_id = ? ORDER BY id DESC", user(authorization)["shop_id"])
    found = [order_json(r["id"]) for r in rows]
    return {"items": [o for o in found if status in (None, o["status"])]}


@app.post("/orders", status_code=201)
def new_order(body: dict = Body(), authorization: str = Header(None)):
    u = user(authorization)
    new = run("INSERT INTO orders (shop_id, status, note, created_at) VALUES (?, 'draft', ?, ?)", u["shop_id"], body.get("note", ""),
              datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    for line in body["lines"]:
        run("INSERT INTO lines (order_id, book_id, quantity) VALUES (?,?,?)", new, line["book_id"], line["quantity"])
    return order_json(new)


@app.get("/orders/{order_id}")
def order(order_id: int, authorization: str = Header(None)):
    user(authorization)
    return order_json(order_id)


@app.post("/orders/{order_id}/lines", status_code=201)
def new_line(order_id: int, body: dict = Body(), authorization: str = Header(None)):
    user(authorization)
    if order_json(order_id)["status"] != "draft":
        raise HTTPException(409)
    run("INSERT INTO lines (order_id, book_id, quantity) VALUES (?,?,?)", order_id, body["book_id"], body["quantity"])
    return order_json(order_id)


@app.delete("/orders/{order_id}/lines/{line_id}")
def delete_line(order_id: int, line_id: int, authorization: str = Header(None)):
    user(authorization)
    if order_json(order_id)["status"] != "draft":
        raise HTTPException(409)
    run("DELETE FROM lines WHERE id = ?", line_id)
    return order_json(order_id)


@app.post("/orders/{order_id}/{action}")
def act(order_id: int, action: str, authorization: str = Header(None)):
    user(authorization)
    o = order_json(order_id)
    if action == "send" and (o["status"] == "cancelled" or not o["lines"]) or action == "cancel" and o["status"] not in ("draft", "cancelled") \
            or action == "receive" and o["status"] not in ("confirmed", "received"):
        raise HTTPException(409)
    if action == "receive" and o["status"] == "confirmed":
        for line in o["lines"]:
            run("UPDATE books SET stock = stock + ? WHERE id = ?", line["quantity"], line["book_id"])
    if action != "send" or o["status"] == "draft":
        run("UPDATE orders SET status = ? WHERE id = ?", {"send": "queued", "cancel": "cancelled", "receive": "received"}[action], order_id)
    return order_json(order_id)


@app.get("/export/orders.csv")
def export(authorization: str = Header(None)):
    user(authorization)
    rows = run("SELECT o.id, o.created_at, o.status, b.isbn, b.title, l.quantity FROM orders o JOIN lines l ON l.order_id = o.id LEFT JOIN books b ON b.id = l.book_id")
    return PlainTextResponse("order_id,created_at,status,isbn,title,quantity\n" + "".join(",".join(str(v) for v in r.values()) + "\n" for r in rows))


def job():
    while True:
        for row in run("SELECT id FROM orders WHERE status = 'queued'") or []:
            o = order_json(row["id"])
            try:
                a = httpx.post(CONFIG["wholesaler_url"] + "/orders", timeout=CONFIG["timeout_seconds"],
                               headers={"Authorization": "Bearer " + CONFIG["wholesaler_key"], "Idempotency-Key": str(uuid.uuid4())},
                               json={"reference": str(o["id"]), "lines": [{"isbn": x["isbn"], "quantity": x["quantity"]} for x in o["lines"]]}).json()
                status = "rejected" if a.get("status") == "rejected" else "confirmed"
                run("UPDATE orders SET status = ?, problem = ?, wholesaler_id = ?, total_cents = ? WHERE id = ?",
                    status, a.get("reason"), a.get("wholesaler_id"), a.get("total_cents"), o["id"])
                state["wholesaler"] = "ok"
            except Exception as e:
                state["wholesaler"] = "failing"
                run("UPDATE orders SET problem = ? WHERE id = ?", str(e) or "error", o["id"])
        time.sleep(CONFIG["retry_seconds"])


try:
    migrate()
except sqlite3.DatabaseError:
    os.remove(DB)
    migrate()
threading.Thread(target=job, daemon=True).start()
uvicorn.run(app, host="127.0.0.1", port=int(os.environ["BOOKDROP_PORT"]))
