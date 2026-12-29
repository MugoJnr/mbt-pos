"""Indexes for the columns the till and the web dashboard join and filter on.

Without them SQLite builds a temporary index for every report, finance and
sales-list query (and scans whole tables). On a shop with tens of thousands of
sales that is seconds per screen. Everything here is CREATE INDEX IF NOT EXISTS,
so it is safe to run on every start, and a table or column an older shop does
not have yet is skipped. An index only changes how fast a query runs, never its
answer.
"""
import logging
import sqlite3

logger = logging.getLogger(__name__)

# (index name, table, columns)
PERF_INDEXES = (
    ('idx_sale_items_sale', 'sale_items', ('sale_id',)),
    ('idx_sale_items_product', 'sale_items', ('product_id',)),
    ('idx_sales_customer', 'sales', ('customer_id',)),
    ('idx_sales_original_sale_id', 'sales', ('original_sale_id',)),
    ('idx_journal_lines_journal', 'journal_lines', ('journal_id',)),
    ('idx_journal_lines_account', 'journal_lines', ('account_code', 'journal_id')),
    ('idx_journal_entries_date', 'journal_entries', ('entry_date',)),
    ('idx_stock_movements_product', 'stock_movements', ('product_id', 'created_at')),
    ('idx_debt_invoices_customer', 'debt_invoices', ('customer_id', 'status')),
    ('idx_debt_invoices_sale', 'debt_invoices', ('sale_id',)),
    ('idx_debt_payments_invoice', 'debt_payments', ('invoice_id',)),
    ('idx_debt_payments_customer', 'debt_payments', ('customer_id',)),
    ('idx_cost_layer_uses_layer', 'cost_layer_uses', ('layer_id',)),
    ('idx_stock_receipt_lines_receipt', 'stock_receipt_lines', ('receipt_id',)),
    ('idx_stock_receipt_lines_product', 'stock_receipt_lines', ('product_id',)),
    ('idx_stock_receipts_supplier', 'stock_receipts', ('supplier_id',)),
    ('idx_expense_entries_date', 'expense_entries', ('expense_date',)),
    ('idx_supplier_payments_supplier', 'supplier_payments', ('supplier_id',)),
    ('idx_cc_approvals_status', 'cc_approvals', ('status', 'created_at')),
)


def ensure_perf_indexes(conn: sqlite3.Connection) -> int:
    """Create the missing indexes. Returns how many were created. Never raises."""
    made = 0
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    except Exception:
        logger.warning('performance indexes skipped', exc_info=True)
        return 0
    for name, table, cols in PERF_INDEXES:
        if name in have or table not in tables:
            continue
        try:
            present = {r[1] for r in conn.execute('PRAGMA table_info(%s)' % table)}
            if not set(cols) <= present:
                continue
            conn.execute('CREATE INDEX IF NOT EXISTS %s ON %s(%s)' % (name, table, ', '.join(cols)))
            made += 1
        except Exception:
            logger.warning('index %s skipped', name, exc_info=True)
    if made:
        try:
            conn.commit()
        except Exception:
            pass
        logger.info('created %d performance indexes', made)
    return made
