"""The API. Every query about a shop's things carries the shop's id."""
import asyncio
import csv
import io
import logging
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .db import connect, hash_password, password_matches, token_hash, writing
from .jobs import Sender

log = logging.getLogger("bookdrop")
Whole = Annotated[int, Field(strict=True)]
Id = Annotated[int, Path(ge=-(2**63), lt=2**63)]
Key = Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=100)]
Title = Annotated[str, Field(min_length=1, max_length=300)]
Price = Annotated[Whole, Field(ge=0, le=1_000_000)]


class Login(BaseModel):
    email: Annotated[str, Field(max_length=320)]        # a limit also refuses text that is not valid Unicode
    password: Annotated[str, Field(max_length=1000)]


class NewBook(BaseModel):
    isbn: Annotated[str, Field(min_length=1, max_length=20)]
    title: Title
    price_cents: Price
    stock: Annotated[Whole, Field(ge=0, le=1_000_000)]


class BookChange(BaseModel):
    title: Title = None
    price_cents: Price = None


class StockChange(BaseModel):
    change: Annotated[Whole, Field(ge=-10_000, le=10_000)]


class NewLine(BaseModel):
    book_id: Annotated[Whole, Field(ge=-(2**63), lt=2**63)]
    quantity: Annotated[Whole, Field(ge=1, le=10_000)]


class NewOrder(BaseModel):
    note: Annotated[str, Field(max_length=1000)] = ""
    lines: list[NewLine]


def iso(t=None):
    return datetime.fromtimestamp(time.time() if t is None else t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_app(path, config, version):
    sender = Sender(path, config)
    nobody = hash_password(secrets.token_hex(8))

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(sender.run())
        yield
        task.cancel()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, e):
        # Without the input: it may hold a password, or characters that cannot be sent back.
        broken = any(x["type"] == "json_invalid" for x in e.errors())
        return JSONResponse({"error": "invalid", "fields": [".".join(str(p) for p in x["loc"]).encode("ascii", "replace").decode() for x in e.errors()]},
                            400 if broken else 422)

    @app.exception_handler(sqlite3.Error)
    async def storage(request, e):
        log.error("database: %s", e)
        return JSONResponse({"error": "could not be stored, try again"}, 503)

    def database():
        db = connect(path)
        try:
            yield db
        finally:
            db.close()

    Db = Annotated[sqlite3.Connection, Depends(database)]

    def signed_in(request: Request, db: Db):
        kind, _, token = (request.headers.get("Authorization") or "").partition(" ")
        row = db.execute("""SELECT u.email, u.name, u.shop_id, s.name AS shop_name, x.token_hash FROM sessions x
            JOIN users u ON u.id = x.user_id JOIN shops s ON s.id = u.shop_id WHERE x.token_hash = ? AND x.expires_at > ?""",
                         (token_hash(token.strip()), time.time())).fetchone()
        if kind.lower() != "bearer" or not row:
            raise HTTPException(401, "please log in")
        return row

    User = Annotated[sqlite3.Row, Depends(signed_in)]

    def find(db, table, shop_id, item_id):
        row = db.execute(f"SELECT * FROM {table} WHERE id = ? AND shop_id = ?", (item_id, shop_id)).fetchone()
        if not row:
            raise HTTPException(404, "not found")
        return row

    def book_json(db, shop_id, book_id):
        b = find(db, "books", shop_id, book_id)
        return {k: b[k] for k in ("id", "isbn", "title", "price_cents", "stock")}

    def order_json(db, o):
        lines = db.execute("SELECT id, book_id, isbn, title, quantity FROM order_lines WHERE order_id = ? ORDER BY id", (o["id"],))
        return {**{k: o[k] for k in ("id", "status", "note", "created_at", "problem", "wholesaler_id", "total_cents")},
                "lines": [dict(x) for x in lines]}

    def one_order(db, shop_id, order_id):
        return order_json(db, find(db, "orders", shop_id, order_id))

    def add_line(db, shop_id, order_id, line):
        b = db.execute("SELECT * FROM books WHERE id = ? AND shop_id = ?", (line.book_id, shop_id)).fetchone()
        if not b:
            raise HTTPException(422, "no such book")
        db.execute("INSERT INTO order_lines (order_id, book_id, isbn, title, quantity) VALUES (?,?,?,?,?)",
                   (order_id, b["id"], b["isbn"], b["title"], line.quantity))

    def draft(db, shop_id, order_id):
        if find(db, "orders", shop_id, order_id)["status"] != "draft":
            raise HTTPException(409, "only a draft can be changed")

    @app.get("/health")
    def health():
        return {"status": "ok", "version": version, "wholesaler": sender.wholesaler}

    @app.post("/login")
    def login(body: Login, db: Db):
        u = db.execute("SELECT * FROM users WHERE email = ?", (body.email,)).fetchone()
        if not password_matches(body.password, u["password_hash"] if u else nobody) or not u:
            raise HTTPException(401, "email or password is wrong")
        token, end = secrets.token_urlsafe(32), time.time() + config["session_minutes"] * 60
        with writing(db):
            db.execute("INSERT INTO sessions VALUES (?,?,?)", (token_hash(token), u["id"], end))
        return {"token": token, "expires_at": iso(end)}

    @app.post("/logout", status_code=204)
    def logout(user: User, db: Db):
        with writing(db):
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (user["token_hash"],))

    @app.get("/me")
    def me(user: User):
        return {"email": user["email"], "name": user["name"], "shop": {"id": user["shop_id"], "name": user["shop_name"]}}

    @app.get("/books")
    def books(user: User, db: Db):
        rows = db.execute("SELECT id, isbn, title, price_cents, stock FROM books WHERE shop_id = ? ORDER BY id", (user["shop_id"],))
        return {"items": [dict(r) for r in rows]}

    @app.post("/books", status_code=201)
    def new_book(body: NewBook, user: User, db: Db):
        with writing(db):
            if db.execute("SELECT 1 FROM books WHERE shop_id = ? AND isbn = ?", (user["shop_id"], body.isbn)).fetchone():
                raise HTTPException(409, "the shop has this ISBN already")
            new = db.execute("INSERT INTO books (shop_id, isbn, title, price_cents, stock) VALUES (?,?,?,?,?)",
                             (user["shop_id"], body.isbn, body.title, body.price_cents, body.stock)).lastrowid
        return book_json(db, user["shop_id"], new)

    @app.get("/books/{book_id}")
    def book(book_id: Id, user: User, db: Db):
        return book_json(db, user["shop_id"], book_id)

    @app.patch("/books/{book_id}")
    def change_book(book_id: Id, body: BookChange, user: User, db: Db):
        with writing(db):
            find(db, "books", user["shop_id"], book_id)
            for field, value in body.model_dump(exclude_unset=True).items():
                db.execute(f"UPDATE books SET {field} = ? WHERE id = ?", (value, book_id))
        return book_json(db, user["shop_id"], book_id)

    @app.post("/books/{book_id}/stock")
    def change_stock(book_id: Id, body: StockChange, user: User, db: Db, key: Key = None):
        with writing(db):
            b = find(db, "books", user["shop_id"], book_id)
            known = key and db.execute("SELECT 1 FROM stock_requests WHERE book_id = ? AND request_key = ?", (book_id, key)).fetchone()
            if not known:
                if b["stock"] + body.change < 0:
                    raise HTTPException(409, "not enough in stock")
                db.execute("UPDATE books SET stock = stock + ? WHERE id = ?", (body.change, book_id))
                if key:
                    db.execute("INSERT INTO stock_requests VALUES (?,?)", (book_id, key))
        return book_json(db, user["shop_id"], book_id)

    @app.get("/orders")
    def orders(user: User, db: Db, status: str | None = None):
        rows = db.execute("SELECT * FROM orders WHERE shop_id = ? AND (? IS NULL OR status = ?) ORDER BY id DESC",
                          (user["shop_id"], status, status)).fetchall()
        return {"items": [order_json(db, o) for o in rows]}

    @app.post("/orders", status_code=201)
    def new_order(body: NewOrder, user: User, db: Db, response: Response, key: Key = None):
        with writing(db):
            known = key and db.execute("SELECT id FROM orders WHERE shop_id = ? AND request_key = ?", (user["shop_id"], key)).fetchone()
            if known:
                response.status_code, order_id = 200, known["id"]
            else:
                order_id = db.execute("INSERT INTO orders (shop_id, status, note, created_at, request_key) VALUES (?,'draft',?,?,?)",
                                      (user["shop_id"], body.note, iso(), key)).lastrowid
                for line in body.lines:
                    add_line(db, user["shop_id"], order_id, line)
        return one_order(db, user["shop_id"], order_id)

    @app.get("/orders/{order_id}")
    def order(order_id: Id, user: User, db: Db):
        return one_order(db, user["shop_id"], order_id)

    @app.post("/orders/{order_id}/lines", status_code=201)
    def new_line(order_id: Id, body: NewLine, user: User, db: Db):
        with writing(db):
            draft(db, user["shop_id"], order_id)
            add_line(db, user["shop_id"], order_id, body)
        return one_order(db, user["shop_id"], order_id)

    @app.delete("/orders/{order_id}/lines/{line_id}")
    def delete_line(order_id: Id, line_id: Id, user: User, db: Db):
        with writing(db):
            find(db, "orders", user["shop_id"], order_id)
            if not db.execute("SELECT 1 FROM order_lines WHERE id = ? AND order_id = ?", (line_id, order_id)).fetchone():
                raise HTTPException(404, "not found")
            draft(db, user["shop_id"], order_id)
            db.execute("DELETE FROM order_lines WHERE id = ?", (line_id,))
        return one_order(db, user["shop_id"], order_id)

    @app.post("/orders/{order_id}/send")
    def send(order_id: Id, user: User, db: Db):
        with writing(db):
            o = one_order(db, user["shop_id"], order_id)
            if o["status"] == "cancelled" or (o["status"] == "draft" and not o["lines"]):
                raise HTTPException(409, "this order cannot be sent")
            if o["status"] == "draft":     # the key is stored before the first attempt and never changes
                db.execute("UPDATE orders SET status = 'queued', send_key = ? WHERE id = ?", (secrets.token_hex(16), order_id))
        return one_order(db, user["shop_id"], order_id)

    @app.post("/orders/{order_id}/cancel")
    def cancel(order_id: Id, user: User, db: Db):
        with writing(db):
            status = find(db, "orders", user["shop_id"], order_id)["status"]
            if status not in ("draft", "cancelled"):
                raise HTTPException(409, "this order cannot be cancelled")
            db.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", (order_id,))
        return one_order(db, user["shop_id"], order_id)

    @app.post("/orders/{order_id}/receive")
    def receive(order_id: Id, user: User, db: Db):
        with writing(db):
            o = one_order(db, user["shop_id"], order_id)
            if o["status"] not in ("confirmed", "received"):
                raise HTTPException(409, "this order is not on its way")
            if o["status"] == "confirmed":
                for line in o["lines"]:
                    db.execute("UPDATE books SET stock = stock + ? WHERE id = ?", (line["quantity"], line["book_id"]))
                db.execute("UPDATE orders SET status = 'received' WHERE id = ?", (order_id,))
        return one_order(db, user["shop_id"], order_id)

    @app.get("/export/orders.csv")
    def export(user: User, db: Db):
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["order_id", "created_at", "status", "isbn", "title", "quantity"])
        w.writerows(tuple(r) for r in db.execute("""SELECT o.id, o.created_at, o.status, l.isbn, l.title, l.quantity
            FROM orders o JOIN order_lines l ON l.order_id = o.id WHERE o.shop_id = ? ORDER BY o.id DESC, l.id""", (user["shop_id"],)))
        return Response(out.getvalue(), media_type="text/csv; charset=utf-8")

    return app
