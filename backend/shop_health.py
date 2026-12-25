"""Daily shop health and end-of-day owner summary."""
from __future__ import annotations

from datetime import date

from desktop.utils.financials import compute_financials


def _count(db, sql, params=()) -> int:
    try:
        row = db.execute(sql, params).fetchone()
        return int((row[0] if row else 0) or 0)
    except Exception:
        return 0


def _pending_approvals(db) -> int:
    total = 0
    for sql in (
        "SELECT COUNT(*) FROM backdate_requests WHERE status='submitted'",
        "SELECT COUNT(*) FROM cc_approvals WHERE status='pending'",
        "SELECT COUNT(*) FROM stock_adjustment_requests WHERE status='pending'",
        "SELECT COUNT(*) FROM void_requests WHERE status='pending'",
    ):
        total += _count(db, sql)
    return total


def _backup_health(db) -> dict:
    try:
        row = db.execute(
            "SELECT status, created_at, detail FROM cc_backup_history ORDER BY id DESC LIMIT 1"
        ).fetchone()
    except Exception:
        row = None
    if not row:
        return {'ok': False, 'status': 'missing', 'detail': 'No backup has been recorded yet.', 'created_at': ''}
    status = str(row['status'] if hasattr(row, 'keys') else row[0] or '').lower()
    created = str(row['created_at'] if hasattr(row, 'keys') else row[1] or '')
    detail = str(row['detail'] if hasattr(row, 'keys') else row[2] or '')
    ok = status in ('ok', 'success', 'completed', 'verified')
    return {'ok': ok, 'status': status or 'unknown', 'detail': detail, 'created_at': created}


def _books_drift(db) -> dict:
    try:
        from desktop.utils.books_repair import sale_journal_preview
        preview = sale_journal_preview(db)
        missing = len(preview.get('eligible') or preview.get('sales') or [])
        if not missing and isinstance(preview.get('count'), int):
            missing = preview['count']
        return {
            'ok': missing == 0,
            'missing_journals': missing,
            'detail': (
                'Register and books agree.'
                if missing == 0
                else f'{missing} sale(s) are not in the books yet.'
            ),
        }
    except Exception as exc:
        return {'ok': True, 'missing_journals': 0, 'detail': f'Books check skipped: {exc}'}


def build_summary(db, day: str | None = None) -> dict:
    day = (day or date.today().isoformat())[:10]
    finance = compute_financials(db, day, day)
    zero_price = _count(
        db, "SELECT COUNT(*) FROM products WHERE COALESCE(is_active,1)=1 AND COALESCE(price,0)<=0")
    zero_cost = _count(
        db, "SELECT COUNT(*) FROM products WHERE COALESCE(is_active,1)=1 AND COALESCE(cost_price,0)<=0")
    low_stock = _count(
        db,
        "SELECT COUNT(*) FROM products WHERE COALESCE(is_active,1)=1 "
        "AND COALESCE(min_stock,0)>0 AND COALESCE(stock,0)<=COALESCE(min_stock,0)",
    )
    out_of_stock = _count(
        db, "SELECT COUNT(*) FROM products WHERE COALESCE(is_active,1)=1 AND COALESCE(stock,0)<=0")
    pending = _pending_approvals(db)
    backup = _backup_health(db)
    books = _books_drift(db)
    alerts = []
    if zero_price:
        alerts.append({
            'key': 'zero_selling_price', 'count': zero_price,
            'label': f'{zero_price} product(s) have no selling price',
            'href': '/bulk-products?filter=missing_price',
        })
    if zero_cost:
        alerts.append({
            'key': 'zero_buying_price', 'count': zero_cost,
            'label': f'{zero_cost} product(s) have no buying price',
            'href': '/bulk-products?filter=missing_cost',
        })
    if low_stock or out_of_stock:
        alerts.append({
            'key': 'low_stock', 'count': low_stock or out_of_stock,
            'label': f'{low_stock} low stock, {out_of_stock} out of stock',
            'href': '/restock',
        })
    if pending:
        alerts.append({
            'key': 'pending_approvals', 'count': pending,
            'label': f'{pending} approval(s) waiting',
            'href': '/requests',
        })
    if not backup['ok']:
        alerts.append({
            'key': 'backup', 'count': 1,
            'label': 'Backup needs attention',
            'href': '/backup',
        })
    if not books['ok']:
        alerts.append({
            'key': 'books_drift', 'count': books['missing_journals'],
            'label': books['detail'],
            'href': '/finance',
        })
    tenders = {
        'Cash': finance.get('cash_collected') or 0,
        'M-Pesa': finance.get('mpesa_collected') or 0,
        'Card': finance.get('card_collected') or 0,
        'Bank': finance.get('bank_collected') or 0,
        'Credit': finance.get('new_credit') or 0,
        'Other': finance.get('other_collected') or 0,
    }
    body = {
        'success': True,
        'date': day,
        'sales_total': finance.get('total_sales') or 0,
        'receipt_count': finance.get('completed_sale_count') or 0,
        'tenders': tenders,
        'gross_profit': finance.get('gross_profit') or 0,
        'expenses': finance.get('expenses') or 0,
        'expected_cash_in_drawer': finance.get('cash_collected') or 0,
        'ledger_cash': finance.get('cash_on_hand'),
        'alerts': alerts,
        'backup': backup,
        'books': books,
        'zero_selling_price': zero_price,
        'zero_buying_price': zero_cost,
        'low_stock': low_stock,
        'out_of_stock': out_of_stock,
        'pending_approvals': pending,
    }
    body['whatsapp_summary'] = format_whatsapp(body)
    return body


def format_whatsapp(body: dict) -> str:
    tenders = body.get('tenders') or {}
    lines = [
        f"MBT POS daily summary — {body.get('date')}",
        f"Sales: KSh {float(body.get('sales_total') or 0):,.2f} ({int(body.get('receipt_count') or 0)} receipts)",
        f"Cash: KSh {float(tenders.get('Cash') or 0):,.2f}",
        f"M-Pesa: KSh {float(tenders.get('M-Pesa') or 0):,.2f}",
        f"Credit: KSh {float(tenders.get('Credit') or 0):,.2f}",
        f"Gross profit: KSh {float(body.get('gross_profit') or 0):,.2f}",
        f"Expenses: KSh {float(body.get('expenses') or 0):,.2f}",
        f"Expected cash in drawer: KSh {float(body.get('expected_cash_in_drawer') or 0):,.2f}",
    ]
    alerts = body.get('alerts') or []
    if alerts:
        lines.append('Attention:')
        for alert in alerts:
            lines.append(f"- {alert.get('label')}")
    else:
        lines.append('No health alerts.')
    return '\n'.join(lines)
