"""The database: opening, creating, and bringing an old one up to date."""
import hashlib
import hmac
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

VERSION = 2
TABLES = [
    "CREATE TABLE shops (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL)",
    """CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id INTEGER NOT NULL REFERENCES shops(id),
        email TEXT NOT NULL UNIQUE, name TEXT NOT NULL, password_hash TEXT NOT NULL)""",
    "CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), expires_at REAL NOT NULL)",
    """CREATE TABLE books (id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id INTEGER NOT NULL REFERENCES shops(id), isbn TEXT NOT NULL,
        title TEXT NOT NULL, price_cents INTEGER NOT NULL, stock INTEGER NOT NULL CHECK (stock >= 0), UNIQUE (shop_id, isbn))""",
    """CREATE TABLE orders (id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id INTEGER NOT NULL REFERENCES shops(id), status TEXT NOT NULL,
        note TEXT NOT NULL, created_at TEXT NOT NULL, problem TEXT, wholesaler_id TEXT, total_cents INTEGER,
        send_key TEXT, request_key TEXT, UNIQUE (shop_id, request_key))""",
    """CREATE TABLE order_lines (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL REFERENCES orders(id),
        book_id INTEGER REFERENCES books(id), isbn TEXT NOT NULL, title TEXT NOT NULL, quantity INTEGER NOT NULL)""",
    "CREATE INDEX order_lines_order ON order_lines (order_id)",
    "CREATE TABLE stock_requests (book_id INTEGER NOT NULL REFERENCES books(id), request_key TEXT NOT NULL, PRIMARY KEY (book_id, request_key))",
]
OLD = ("shops", "users", "books", "orders")


def connect(path):
    db = sqlite3.connect(path, timeout=20, isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    return db


@contextmanager
def writing(db):
    """One transaction that has the write lock from its start, so what it reads cannot change under it."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def hash_password(password):
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${hashlib.pbkdf2_hmac('sha256', password.encode('utf-8', 'replace'), salt, 200_000).hex()}"


def password_matches(password, stored):
    salt, _, digest = stored.partition("$")
    found = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8", "replace"), bytes.fromhex(salt), 200_000).hex()
    return hmac.compare_digest(found, digest)


def token_hash(token):
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


def upgrade(db):
    """Old version to this one, in the caller's transaction: all of it or nothing."""
    for name in OLD:
        db.execute(f"ALTER TABLE {name} RENAME TO old_{name}")
    for statement in TABLES:
        db.execute(statement)
    db.execute("INSERT INTO shops SELECT id, name FROM old_shops")
    for u in db.execute("SELECT * FROM old_users").fetchall():
        db.execute("INSERT INTO users VALUES (?,?,?,?,?)", (u["id"], u["shop_id"], u["email"], u["name"], hash_password(u["password"])))
    db.execute("INSERT INTO books SELECT id, shop_id, isbn, title, CAST(ROUND(price * 100) AS INTEGER), stock FROM old_books")
    db.execute("""INSERT INTO orders (id, shop_id, status, note, created_at)
        SELECT id, shop_id, CASE state WHEN 'open' THEN 'draft' WHEN 'ordered' THEN 'confirmed' WHEN 'arrived' THEN 'received' END,
               note, replace(created, ' ', 'T') || 'Z' FROM old_orders""")
    db.execute("""INSERT INTO order_lines (order_id, book_id, isbn, title, quantity)
        SELECT o.id, b.id, o.isbn, coalesce(b.title, ''), o.quantity
        FROM old_orders o LEFT JOIN books b ON b.isbn = o.isbn AND b.shop_id = o.shop_id ORDER BY o.id""")
    for name in reversed(OLD):
        db.execute(f"DROP TABLE old_{name}")


def prepare(path):
    """Make the file usable, or end with a message that names it. A file that we cannot use is not touched."""
    if not os.path.exists(path):
        Path(path).resolve().parent.mkdir(parents=True, exist_ok=True)
    try:
        db = connect(path)
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("it is damaged")
        db.execute("PRAGMA secure_delete = ON")   # old passwords do not stay in unused parts of the file
        with writing(db):
            version = db.execute("PRAGMA user_version").fetchone()[0]
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if version == 0 and not tables:
                for statement in TABLES:
                    db.execute(statement)
            elif version == 0 and tables == set(OLD):
                upgrade(db)
            elif version != VERSION:
                raise sqlite3.DatabaseError("it is not a Bookdrop database that this version knows")
            db.execute(f"PRAGMA user_version = {VERSION}")
            db.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
        db.close()
    except (sqlite3.Error, OSError) as e:
        raise SystemExit(f"bookdrop: cannot use the database file {path}: {e}")
