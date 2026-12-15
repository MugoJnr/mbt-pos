"""Shared sale-line fields for the till and the dashboard.

A missing line total is calculated from quantity, price, and discount.
An explicit total, including zero, is kept. When a product id is present the
product row gives the name and SKU (a batch label after the real name is kept).
"""


def fill_sale_line(db, item: dict) -> dict:
    from desktop.utils.quantities import QuantityError, money_amount, parse_quantity
    pid = item.get('product_id')
    unit = item.get('unit')
    product_name = (item.get('product_name') or '').strip()
    sku = (item.get('sku') or '').strip()
    decimal_qty = item.get('allow_decimal_qty', None)
    if pid:
        named = None
        try:
            named = db.execute(
                "SELECT name, sku, unit, allow_decimal_qty FROM products WHERE id=?", (pid,)
            ).fetchone()
        except Exception:
            try:
                named = db.execute(
                    "SELECT name, sku, unit FROM products WHERE id=?", (pid,)
                ).fetchone()
            except Exception:
                named = None
        if named is not None:
            if hasattr(named, 'keys'):
                stored_name = named['name'] or ''
                stored_sku = named['sku'] or ''
                stored_unit = named['unit'] if 'unit' in named.keys() else ''
                if 'allow_decimal_qty' in named.keys():
                    decimal_qty = named['allow_decimal_qty']
            else:
                stored_name = named[0] or ''
                stored_sku = named[1] or ''
                stored_unit = named[2] if len(named) > 2 else ''
            # 3.1.116: the product row decides the name and SKU. A client could
            # store "HP Laptop 15" on a sugar sale. The till and web only add a
            # batch label after the real name ("Sugar 1kg · B12"), which is kept.
            if stored_name and not (
                product_name == stored_name
                or product_name.startswith(stored_name + ' · ')
            ):
                product_name = stored_name
            else:
                product_name = product_name or stored_name
            sku = stored_sku or sku
            unit = stored_unit or unit
    raw_qty = item.get('quantity', None)
    try:
        if raw_qty is None or raw_qty == '':
            qty = 1.0
        else:
            qty = parse_quantity(raw_qty, unit, decimal_qty=decimal_qty)
    except QuantityError as exc:
        message = str(exc)
        if 'whole units' in message and product_name:
            raise ValueError(f"'{product_name}' is sold in whole units.") from exc
        raise ValueError(message) from exc
    from decimal import Decimal
    try:
        unit_price = float(money_amount(item.get('unit_price') or 0))
        discount = float(money_amount(item.get('discount') or 0))
    except QuantityError as exc:
        raise ValueError(str(exc)) from exc
    if unit_price < 0 or discount < 0:
        raise ValueError('Price and discount cannot be negative')
    raw_total = item.get('total')
    expected = float(money_amount(
        Decimal(str(qty)) * Decimal(str(unit_price)) - Decimal(str(discount))
    ))
    if raw_total is None or raw_total == '':
        line_total = expected
    else:
        line_total = float(raw_total)
        if abs(line_total - expected) > 0.05:
            raise ValueError(
                f"Line total {line_total:.2f} does not match "
                f"{qty:g} at {unit_price:.2f}."
            )
    return {
        'product_id': pid,
        'product_name': product_name,
        'sku': sku,
        'quantity': qty,
        'unit_price': unit_price,
        'discount': discount,
        'total': line_total,
    }


def _rounding_allowance(db) -> float:
    """Largest cash-rounding step the shop allows (0 when rounding is off)."""
    try:
        rows = dict(db.execute(
            "SELECT key, value FROM system_settings "
            "WHERE key IN ('cash_rounding_enabled', 'cash_rounding_value')"
        ).fetchall())
    except Exception:
        return 0.0
    if str(rows.get('cash_rounding_enabled', '0')).strip().lower() in ('0', 'false', 'no', ''):
        return 0.0
    try:
        step = float(rows.get('cash_rounding_value') or 5)
    except (TypeError, ValueError):
        step = 5.0
    return max(0.0, min(step, 10.0))


def sale_total_error(db, data: dict) -> str:
    """Why the sale total sent by a client is refused, or '' (3.1.116).

    POST /api/sales stored the client's "total" as sent, so a cart worth 1,800
    could be saved, paid and put on credit as 1. The total must equal the cart
    (quantity x price, less the sale discount, plus tax), allowing only the
    shop's cash-rounding step. The discount itself is still checked by
    sale_pricing_denial, so a total can no longer carry a hidden discount.
    """
    from desktop.utils.security import sale_discount_total
    raw = (data or {}).get('total')
    if raw is None or raw == '' or isinstance(raw, bool):
        return 'The sale total is missing.'
    try:
        total = float(raw)
        tax = float((data or {}).get('tax') or 0)
    except (TypeError, ValueError):
        return 'The sale total must be a number.'
    if total < 0:
        return 'The sale total cannot be negative.'
    if tax < 0:
        return 'Tax cannot be negative.'
    gross, discount = sale_discount_total(data)
    expected = round(max(0.0, gross - min(discount, gross) + tax), 2)
    allowance = 0.05 + _rounding_allowance(db)
    if abs(total - expected) > allowance:
        return (
            f'The sale total {total:,.2f} does not match the cart ({expected:,.2f}). '
            'Refresh the page and try again.'
        )
    return ''


SALE_MAX_TOTAL = 10_000_000


def sale_ceiling_error(data: dict) -> str:
    """Why one sale is too large, or '' (3.1.117).

    Expenses and approvals were already capped at 10,000,000. A sale had no
    ceiling, so a typo such as 20,000,000 for one item was saved. The same
    limit applies on the till and the web.
    """
    data = data or {}
    try:
        total = float(data.get('total') or 0)
    except (TypeError, ValueError):
        total = 0.0
    gross = 0.0
    for item in data.get('items') or []:
        if not isinstance(item, dict):
            continue
        try:
            qty = float(item.get('quantity') if item.get('quantity') not in (None, '') else item.get('qty') or 0)
            price = float(item.get('unit_price') if item.get('unit_price') not in (None, '') else item.get('price') or 0)
        except (TypeError, ValueError):
            continue
        gross += max(0.0, qty * price)
    if max(total, gross) > SALE_MAX_TOTAL:
        return (
            f'One sale cannot be more than KES {SALE_MAX_TOTAL:,.0f}. '
            'Check the quantities and prices. The sale was not recorded.'
        )
    return ''
