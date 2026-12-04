"""Database-level guards for business rules (MBT-018).

Totals, stock and payment rules were enforced only in Python, so any other
writer (a DB browser, a script, a bug in one code path) could break them.
SQLite cannot add CHECK constraints to existing tables, so these are
BEFORE INSERT/UPDATE triggers. They only refuse a *new* bad value, so an
old database that already holds a bad row keeps working; editing other
columns of that row is still allowed.

Someone with write access to the file can drop a trigger. install() runs at
every start: a guard that went missing after it was installed is written to
the audit log (which is hash-chained, MBT-017) and put back.
"""
from __future__ import annotations

import logging
import sqlite3

logger = logging.getLogger(__name__)

ROLES = ('superadmin', 'admin', 'manager', 'cashier', 'viewer')
_ROLE_SQL = ','.join(f"'{r}'" for r in ROLES)
SETTING_KEY = 'db_guards_v1'

# name -> (table, trigger SQL)
GUARDS: dict[str, tuple[str, str]] = {
    'guard_products_ins': ('products', f"""
        CREATE TRIGGER IF NOT EXISTS guard_products_ins BEFORE INSERT ON products
        WHEN COALESCE(NEW.stock, 0) < -0.0001 OR COALESCE(NEW.price, 0) < 0
             OR COALESCE(NEW.cost_price, 0) < 0
        BEGIN SELECT RAISE(ABORT, 'product stock and prices cannot be negative'); END"""),
    'guard_products_stock': ('products', """
        CREATE TRIGGER IF NOT EXISTS guard_products_stock BEFORE UPDATE OF stock ON products
        WHEN COALESCE(NEW.stock, 0) < -0.0001 AND COALESCE(NEW.stock, 0) < COALESCE(OLD.stock, 0)
        BEGIN SELECT RAISE(ABORT, 'stock cannot go below zero'); END"""),
    'guard_products_price': ('products', """
        CREATE TRIGGER IF NOT EXISTS guard_products_price BEFORE UPDATE OF price, cost_price ON products
        WHEN (COALESCE(NEW.price, 0) < 0 AND NEW.price IS NOT OLD.price)
          OR (COALESCE(NEW.cost_price, 0) < 0 AND NEW.cost_price IS NOT OLD.cost_price)
        BEGIN SELECT RAISE(ABORT, 'prices cannot be negative'); END"""),
    'guard_sale_items_ins': ('sale_items', """
        CREATE TRIGGER IF NOT EXISTS guard_sale_items_ins BEFORE INSERT ON sale_items
        WHEN COALESCE(NEW.unit_price, 0) < 0
          OR (NEW.quantity > 0 AND NEW.total < -0.005)
          OR (NEW.quantity < 0 AND NEW.total > 0.005)
        BEGIN SELECT RAISE(ABORT, 'sale line price or total is not valid'); END"""),
    'guard_sale_items_upd': ('sale_items', """
        CREATE TRIGGER IF NOT EXISTS guard_sale_items_upd
        BEFORE UPDATE OF unit_price, quantity, total ON sale_items
        WHEN COALESCE(NEW.unit_price, 0) < 0
          OR (NEW.quantity > 0 AND NEW.total < -0.005)
          OR (NEW.quantity < 0 AND NEW.total > 0.005)
        BEGIN SELECT RAISE(ABORT, 'sale line price or total is not valid'); END"""),
    'guard_sales_receipt': ('sales', """
        CREATE TRIGGER IF NOT EXISTS guard_sales_receipt BEFORE UPDATE OF receipt_number ON sales
        WHEN NEW.receipt_number IS NOT OLD.receipt_number
        BEGIN SELECT RAISE(ABORT, 'receipt numbers cannot be changed'); END"""),
    'guard_debt_payments_ins': ('debt_payments', """
        CREATE TRIGGER IF NOT EXISTS guard_debt_payments_ins BEFORE INSERT ON debt_payments
        WHEN NOT (NEW.amount > 0)
        BEGIN SELECT RAISE(ABORT, 'a debt payment must be more than zero'); END"""),
    'guard_debt_payments_upd': ('debt_payments', """
        CREATE TRIGGER IF NOT EXISTS guard_debt_payments_upd
        BEFORE UPDATE OF amount, invoice_id, payment_receipt, created_at ON debt_payments
        WHEN NEW.amount IS NOT OLD.amount OR NEW.invoice_id IS NOT OLD.invoice_id
          OR NEW.payment_receipt IS NOT OLD.payment_receipt
          OR NEW.created_at IS NOT OLD.created_at
        BEGIN SELECT RAISE(ABORT, 'recorded debt payments cannot be changed; reverse them'); END"""),
    'guard_debt_invoices': ('debt_invoices', """
        CREATE TRIGGER IF NOT EXISTS guard_debt_invoices
        BEFORE UPDATE OF amount_paid, balance ON debt_invoices
        WHEN (COALESCE(NEW.amount_paid, 0) < -0.01 AND NEW.amount_paid IS NOT OLD.amount_paid)
          OR (COALESCE(NEW.balance, 0) < -0.01 AND NEW.balance IS NOT OLD.balance)
        BEGIN SELECT RAISE(ABORT, 'debt balance and amount paid cannot be negative'); END"""),
    'guard_users_role_ins': ('users', f"""
        CREATE TRIGGER IF NOT EXISTS guard_users_role_ins BEFORE INSERT ON users
        WHEN NEW.role NOT IN ({_ROLE_SQL})
        BEGIN SELECT RAISE(ABORT, 'unknown user role'); END"""),
    'guard_users_role_upd': ('users', f"""
        CREATE TRIGGER IF NOT EXISTS guard_users_role_upd BEFORE UPDATE OF role ON users
        WHEN NEW.role NOT IN ({_ROLE_SQL}) AND NEW.role IS NOT OLD.role
        BEGIN SELECT RAISE(ABORT, 'unknown user role'); END"""),
}


def _tables(conn) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


def _triggers(conn) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()}


def _columns(conn, table) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


_NEEDED_COLS = {
    'products': {'stock', 'price', 'cost_price'},
    'sale_items': {'unit_price', 'quantity', 'total'},
    'sales': {'receipt_number'},
    'debt_payments': {'amount', 'invoice_id', 'payment_receipt', 'created_at'},
    'debt_invoices': {'amount_paid', 'balance'},
    'users': {'role'},
}


def install(conn: sqlite3.Connection) -> list[str]:
    """Create missing guards; report ones removed since last start. Returns missing names."""
    tables = _tables(conn)
    present = _triggers(conn)
    installed_before = set()
    try:
        row = conn.execute(
            "SELECT value FROM system_settings WHERE key=?", (SETTING_KEY,)).fetchone()
        if row and row[0]:
            installed_before = set(str(row[0]).split(','))
    except sqlite3.Error:
        pass
    missing = []
    made = []
    for name, (table, sql) in GUARDS.items():
        if table not in tables or not _NEEDED_COLS[table] <= _columns(conn, table):
            continue
        if name not in present and name in installed_before:
            missing.append(name)
        conn.execute(sql)
        made.append(name)
    if missing:
        logger.critical('Database guards were removed outside MBT POS: %s', missing)
        try:
            from desktop.utils.api_client import _audit
            _audit(None, 'system', 'DB_GUARD_MISSING', 'security',
                   'Removed outside MBT POS and put back: ' + ', '.join(missing), conn=conn)
        except Exception:
            logger.warning('could not audit missing DB guards', exc_info=True)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?)",
            (SETTING_KEY, ','.join(sorted(set(made) | installed_before))))
    except sqlite3.Error:
        pass
    conn.commit()
    return missing
