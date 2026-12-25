"""Stock shortfall details and Adjust Stock & Approve for backdated sales.

Direct stock quantity changes stay Super Admin only, matching the rest of the
shop. Admin may run the combined action with a Super Admin PIN. The top-up
uses the existing stock adjustment writer so FIFO, journal, and audit stay
consistent, then the existing approve path posts the sale.
"""
from __future__ import annotations

from backend.backdate_requests import (
    BackdateError,
    _sales_for,
    approve_request,
    get_request,
)


ADMIN_ROLES = frozenset({'admin', 'superadmin'})


def stock_shortfalls(db, request_id: int) -> list[dict]:
    sales = _sales_for(db, int(request_id))
    needed: dict[int, float] = {}
    names: dict[int, str] = {}
    for sale in sales:
        for line in sale.get('lines') or []:
            pid = line.get('product_id')
            if not pid:
                continue
            needed[int(pid)] = needed.get(int(pid), 0) + float(line.get('quantity') or 0)
            names[int(pid)] = line.get('product_name') or ''
    items = []
    for pid, qty in needed.items():
        product = db.execute(
            'SELECT id, name, stock, is_active FROM products WHERE id=?', (pid,)
        ).fetchone()
        current = float(product['stock'] or 0) if product else 0.0
        shortfall = max(0.0, float(qty) - current)
        if shortfall <= 1e-9:
            continue
        items.append({
            'product_id': pid,
            'name': (product['name'] if product else names.get(pid)) or names.get(pid) or '',
            'current_stock': current,
            'needed': float(qty),
            'shortfall': shortfall,
            'active': bool(product and int(product['is_active'] or 0) == 1),
        })
    return items


def attach_shortfalls(db, body: dict) -> dict:
    if not isinstance(body, dict) or not body.get('id'):
        return body
    items = stock_shortfalls(db, int(body['id']))
    body['stock_shortfalls'] = items
    body['blocked_by_stock'] = bool(items) and body.get('status') == 'submitted'
    return body


def _inventory_api(actor: dict):
    from desktop.utils.api_client import APIClient
    api = APIClient()
    api._role = 'superadmin'
    api._user_id = (actor or {}).get('id')
    api._username = (actor or {}).get('username') or (actor or {}).get('full_name') or 'admin'
    return api


def _authorize(actor: dict, data: dict) -> None:
    role = str((actor or {}).get('role') or '').lower()
    if role not in ADMIN_ROLES:
        raise BackdateError('Only an admin can adjust stock and approve.', 403)
    if role == 'superadmin':
        return
    pin = str((data or {}).get('pin') or '').strip()
    pin_user = str((data or {}).get('pin_username') or '').strip()
    if not pin:
        raise BackdateError('Enter a Super Admin PIN to adjust stock and approve.', 403)
    from desktop.utils.api_client import _db
    from desktop.utils.superadmin_pin import verify_superadmin_user_pin
    conn = _db()
    try:
        result = verify_superadmin_user_pin(conn, pin_user, pin)
    finally:
        conn.close()
    if not result.get('success'):
        raise BackdateError(result.get('error') or 'Super Admin PIN was not accepted.', 403)


def adjust_and_approve(db, actor: dict, request_id: int, data: dict | None = None) -> dict:
    data = data or {}
    _authorize(actor, data)
    body = get_request(db, actor, request_id)
    if body.get('status') != 'submitted':
        raise BackdateError('Only a submitted request can be approved.')
    shortfalls = stock_shortfalls(db, request_id)
    for item in shortfalls:
        product = db.execute(
            'SELECT id, name, is_active FROM products WHERE id=?',
            (int(item['product_id']),),
        ).fetchone()
        if not product:
            raise BackdateError(f"{item.get('name') or 'A product'} was not found.")
        if int(product['is_active'] or 0) != 1:
            raise BackdateError(f"{product['name'] or item.get('name') or 'A product'} is not an active product.")
        item['active'] = True
        item['name'] = product['name'] or item.get('name') or ''
    api = _inventory_api(actor)
    adjustments = []

    def _compensate():
        for done in reversed(adjustments):
            api._apply_stock_adjustment(
                int(done['product_id']),
                'set',
                done['from_stock'],
                None,
                'System Correction',
                pin=None,
                expected_stock=done['to_stock'],
            )

    try:
        for item in shortfalls:
            target = float(item['needed'])
            result = api._apply_stock_adjustment(
                int(item['product_id']),
                'set',
                target,
                None,
                'System Correction',
                pin=None,
                expected_stock=item['current_stock'],
            )
            if not result or result.get('error'):
                raise BackdateError(
                    (result or {}).get('error') or f"Could not top up {item.get('name')}.",
                    int((result or {}).get('status') or 400),
                )
            adjustments.append({
                'product_id': item['product_id'],
                'name': item['name'],
                'from_stock': item['current_stock'],
                'to_stock': target,
                'shortfall': item['shortfall'],
            })
        approved = approve_request(db, actor, request_id, data)
    except Exception:
        if adjustments:
            _compensate()
        raise
    approved['stock_adjustments'] = adjustments
    approved['adjusted_and_approved'] = True
    return approved
