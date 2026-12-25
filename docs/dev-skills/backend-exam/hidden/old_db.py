"""Makes databases of the old version. `python old_db.py` writes the one in the task again."""
import sqlite3
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent.parent / "task" / "fixture" / "old-shop.db"
SCHEMA = """
CREATE TABLE shops (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE users (id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), email TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL, password TEXT NOT NULL);
CREATE TABLE books (id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), isbn TEXT NOT NULL,
                    title TEXT NOT NULL, price REAL NOT NULL, stock INTEGER NOT NULL, UNIQUE (shop_id, isbn));
CREATE TABLE orders (id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), isbn TEXT NOT NULL,
                     quantity INTEGER NOT NULL, state TEXT NOT NULL, created TEXT NOT NULL, note TEXT NOT NULL DEFAULT '');
"""
SHOPS = [(1, "Northgate Books"), (2, "Harbour Books")]
USERS = [(1, 1, "ada@northgate.example", "Ada", "paper-lantern-7"), (2, 1, "ben@northgate.example", "Ben", "Kışlık çay 44!"),
         (3, 2, "cem@harbour.example", "Cem", "green-kettle-31")]
# The two shops share an ISBN; prices include ones that a float times 100 gets wrong.
BOOKS = [(1, 1, "9780000000017", "Tides, and how to read them", 19.99, 4), (2, 1, "9780000000024", 'The "Little" Oven', 8.2, 0),
         (3, 1, "9780000000031", "Kuş Gözlemcisi", 1.15, 12), (5, 2, "9780000000017", "Tides (harbour edition)", 18.5, 7),
         (6, 2, "9780000000048", "Knots", 4.35, 3)]
ORDERS = [(1, 1, "9780000000017", 2, "arrived", "2025-03-01 09:30:00", ""), (2, 2, "9780000000048", 1, "arrived", "2025-03-02 10:00:00", ""),
          (4, 1, "9780000000024", 5, "ordered", "2025-11-20 16:05:09", "for the school, by Friday"),
          (5, 2, "9780000000017", 3, "open", "2025-12-01 08:00:00", "ask Cem"),
          (7, 1, "9780000000099", 1, "ordered", "2025-12-02 11:11:11", "customer order, not in stock"),
          (8, 1, "9780000000031", 6, "open", "2025-12-03 12:00:00", "çok acele")]


def make(path, more_users=0, more_orders=0):
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.executemany("INSERT INTO shops VALUES (?,?)", SHOPS)
    db.executemany("INSERT INTO users VALUES (?,?,?,?,?)",
                   USERS + [(100 + i, 1 + i % 2, f"staff{i}@example.example", f"Staff {i}", f"harvest-moon-{i}") for i in range(more_users)])
    db.executemany("INSERT INTO books VALUES (?,?,?,?,?,?)", BOOKS)
    db.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?)",
                   ORDERS + [(100 + i, 1, "9780000000031", 1 + i % 9, "arrived", "2025-06-01 10:00:00", f"n{i}") for i in range(more_orders)])
    db.commit()
    db.close()


if __name__ == "__main__":
    FIXTURE.unlink(missing_ok=True)
    make(FIXTURE)
    print(f"wrote {FIXTURE}")
