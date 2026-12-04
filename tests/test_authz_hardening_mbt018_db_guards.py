"""MBT-018 regression: business rules hold at the database level.

Original attack: anything that could write mbt_pos.db (a DB browser, a
script, a path that skips the Python checks) could set negative stock,
negative prices, a negative sale line on a normal sale, rewrite a receipt
number or a recorded debt payment, or give a user an invented role.
"""
from __future__ import annotations

import sqlite3

import pytest

SCHEMA = """
CREATE TABLE system_settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL DEFAULT 'x', role TEXT NOT NULL DEFAULT 'cashier');
CREATE TABLE products (id INTEGER PRIMARY KEY, name TEXT NOT NULL, price REAL NOT NULL DEFAULT 0,
  cost_price REAL DEFAULT 0, stock INTEGER DEFAULT 0);
CREATE TABLE sales (id INTEGER PRIMARY KEY, receipt_number TEXT UNIQUE NOT NULL, total REAL NOT NULL,
  status TEXT DEFAULT 'completed');
CREATE TABLE sale_items (id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL, product_id INTEGER,
  product_name TEXT NOT NULL, quantity REAL NOT NULL, unit_price REAL NOT NULL, discount REAL DEFAULT 0,
  total REAL NOT NULL);
CREATE TABLE debt_invoices (id INTEGER PRIMARY KEY, total_amount REAL NOT NULL, amount_paid REAL DEFAULT 0,
  balance REAL NOT NULL);
CREATE TABLE debt_payments (id INTEGER PRIMARY KEY, payment_receipt TEXT UNIQUE NOT NULL,
  invoice_id INTEGER NOT NULL, customer_id INTEGER NOT NULL, amount REAL NOT NULL,
  balance_before REAL NOT NULL, balance_after REAL NOT NULL, reversed INTEGER DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, username TEXT,
  action TEXT NOT NULL, module TEXT, details TEXT, ip_address TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
"""


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv('MBT_AUDIT_CHAIN_KEY', 'k' * 48)
    conn = sqlite3.connect(tmp_path / 'mbt_pos.db')
    conn.executescript(SCHEMA)
    conn.executescript("""
        INSERT INTO users VALUES (1, 'owner', 'x', 'superadmin');
        INSERT INTO products VALUES (1, 'Milk', 60, 45, 10);
        INSERT INTO sales VALUES (1, 'RCPT-0001', 120, 'completed');
        INSERT INTO debt_invoices VALUES (1, 500, 100, 400);
        INSERT INTO debt_payments (id, payment_receipt, invoice_id, customer_id, amount, balance_before, balance_after)
          VALUES (1, 'PAY-1', 1, 1, 100, 500, 400);
    """)
    try:
        from desktop.utils.db_guards import install
    except ImportError:  # baseline run: no guards, the bad writes go through
        install = None
    if install:
        install(conn)
    yield conn
    conn.close()


@pytest.mark.parametrize('sql', [
    "UPDATE products SET stock=-5 WHERE id=1",
    "UPDATE products SET price=-1 WHERE id=1",
    "UPDATE products SET cost_price=-1 WHERE id=1",
    "INSERT INTO products (name, price, stock) VALUES ('X', 10, -3)",
    "INSERT INTO sale_items (sale_id, product_name, quantity, unit_price, total) VALUES (1,'Milk',2,60,-120)",
    "INSERT INTO sale_items (sale_id, product_name, quantity, unit_price, total) VALUES (1,'Milk',1,-60,-60)",
    "UPDATE sales SET receipt_number='RCPT-9999' WHERE id=1",
    "UPDATE debt_payments SET amount=1 WHERE id=1",
    "INSERT INTO debt_payments (payment_receipt, invoice_id, customer_id, amount, balance_before, balance_after) VALUES ('PAY-2',1,1,-50,400,450)",
    "UPDATE debt_invoices SET balance=-300 WHERE id=1",
    "UPDATE users SET role='god' WHERE id=1",
    "INSERT INTO users (username, role) VALUES ('evil', 'root')",
])
def test_direct_bad_write_is_refused(db, sql):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(sql)


def test_legitimate_writes_still_work(db):
    db.execute("UPDATE products SET stock=0, price=65 WHERE id=1")
    db.execute("INSERT INTO sale_items (sale_id, product_name, quantity, unit_price, discount, total) "
               "VALUES (1,'Milk',2,60,10,110)")
    # returns are negative lines with negative totals
    db.execute("INSERT INTO sale_items (sale_id, product_name, quantity, unit_price, total) "
               "VALUES (1,'Milk',-1,60,-60)")
    db.execute("UPDATE debt_payments SET reversed=1 WHERE id=1")
    db.execute("UPDATE debt_invoices SET balance=0, amount_paid=500 WHERE id=1")
    db.execute("UPDATE users SET role='manager' WHERE id=1")
    db.execute("UPDATE sales SET status='voided' WHERE id=1")


def test_old_bad_row_does_not_block_other_edits(tmp_path, monkeypatch):
    monkeypatch.setenv('MBT_AUDIT_CHAIN_KEY', 'k' * 48)
    conn = sqlite3.connect(tmp_path / 'old.db')
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO products VALUES (1, 'Oversold', 50, 40, -4)")
    from desktop.utils.db_guards import install
    install(conn)
    conn.execute("UPDATE products SET name='Renamed', price=55 WHERE id=1")
    conn.execute("UPDATE products SET stock=-2 WHERE id=1")  # moving back towards zero is fine
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE products SET stock=-6 WHERE id=1")


def test_dropped_guard_is_reported_and_put_back(db):
    from desktop.utils.db_guards import install
    db.execute('DROP TRIGGER guard_products_stock')
    db.commit()
    assert install(db) == ['guard_products_stock']
    row = db.execute("SELECT details FROM audit_log WHERE action='DB_GUARD_MISSING'").fetchone()
    assert row and 'guard_products_stock' in row[0]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE products SET stock=-5 WHERE id=1")
