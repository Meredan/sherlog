import sqlite3

SEED_SQL = """
DROP TABLE IF EXISTS customers;
DROP TABLE IF EXISTS inventory;
DROP TABLE IF EXISTS scrape_results;
CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT
);
CREATE TABLE inventory (
    sku TEXT PRIMARY KEY,
    stock INTEGER NOT NULL
);
CREATE TABLE scrape_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    status INTEGER NOT NULL
);
INSERT INTO customers (id, name, city) VALUES
    (1, 'Ada', 'Vienna'),
    (2, 'Linus', 'Graz'),
    (3, 'Grace', NULL);
INSERT INTO inventory (sku, stock) VALUES
    ('A-100', 12),
    ('B-200', 0);
"""


def seed(conn: sqlite3.Connection) -> None:
    conn.executescript(SEED_SQL)


def fetch_customer(conn: sqlite3.Connection, customer_id: int) -> dict | None:
    row = conn.execute(
        "SELECT id, name, city FROM customers WHERE id = ?",
        (customer_id,),
    ).fetchone()
    if row is None:
        return None
    city = row[2]
    return {
        "id": row[0],
        "name": row[1],
        "address": None if city is None else {"city": city},
    }


def fetch_stock(conn: sqlite3.Connection, sku: str) -> int | None:
    row = conn.execute("SELECT stock FROM inventory WHERE sku = ?", (sku,)).fetchone()
    if row is None:
        return None
    return int(row[0])


def insert_page(conn: sqlite3.Connection, url: str, status: int) -> None:
    conn.execute(
        "INSERT INTO scrape_results (url, status) VALUES (?, ?)",
        (url, status),
    )
