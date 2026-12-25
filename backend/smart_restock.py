"""Low-stock restock list with buying price and estimated cost."""
from __future__ import annotations

import csv
import html
import io


def _sees_cost(actor: dict | None) -> bool:
    role = str((actor or {}).get('role') or '').lower()
    return role in ('manager', 'admin', 'superadmin')


def build_list(db, actor: dict | None = None) -> dict:
    cols = {item[1] for item in db.execute('PRAGMA table_info(products)').fetchall()}
    if 'min_stock' not in cols or 'stock' not in cols:
        return {'success': True, 'items': [], 'estimated_cost': 0, 'count': 0}
    cost_sql = ', cost_price' if 'cost_price' in cols else ''
    rows = db.execute(
        'SELECT id, name, sku, barcode, unit, stock, min_stock' + cost_sql +
        ' FROM products WHERE COALESCE(is_active,1)=1 AND min_stock IS NOT NULL '
        'AND stock <= min_stock ORDER BY stock ASC, name ASC'
    ).fetchall()
    show_cost = _sees_cost(actor)
    items = []
    total = 0.0
    for row in rows:
        stock = float(row['stock'] or 0)
        minimum = float(row['min_stock'] or 0)
        gap = max(0.0, minimum - stock)
        suggested = gap if gap > 0 else 1.0
        cost = float(row['cost_price'] or 0) if show_cost and 'cost_price' in row.keys() else None
        line_cost = round(suggested * (cost or 0), 2) if cost is not None else None
        if line_cost:
            total += line_cost
        item = {
            'product_id': int(row['id']),
            'name': row['name'],
            'sku': row['sku'] or '',
            'barcode': row['barcode'] or '',
            'unit': row['unit'] or '',
            'stock': stock,
            'reorder_level': minimum,
            'min_stock': minimum,
            'suggested_qty': suggested,
            'out_of_stock': stock <= 0,
        }
        if show_cost:
            item['buying_price'] = cost or 0
            item['cost_price'] = cost or 0
            item['estimated_cost'] = line_cost or 0
        items.append(item)
    return {
        'success': True,
        'items': items,
        'count': len(items),
        'estimated_cost': round(total, 2) if show_cost else None,
        'sees_cost': show_cost,
    }


def export_csv(payload: dict) -> str:
    buf = io.StringIO()
    fields = ['name', 'sku', 'stock', 'reorder_level', 'suggested_qty', 'unit']
    if payload.get('sees_cost'):
        fields.extend(['buying_price', 'estimated_cost'])
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    for item in payload.get('items') or []:
        writer.writerow({key: item.get(key, '') for key in fields})
    return buf.getvalue()


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ''), quote=True)


def printable_html(payload: dict, shop_name: str = 'MBT POS') -> str:
    rows = []
    for item in payload.get('items') or []:
        cost = ''
        if payload.get('sees_cost'):
            cost = (
                f"<td>{_esc(item.get('buying_price') or 0)}</td>"
                f"<td>{_esc(item.get('estimated_cost') or 0)}</td>"
            )
        rows.append(
            '<tr>'
            f"<td>{_esc(item.get('name') or '')}</td>"
            f"<td>{_esc(item.get('sku') or '')}</td>"
            f"<td>{_esc(item.get('stock'))}</td>"
            f"<td>{_esc(item.get('reorder_level'))}</td>"
            f"<td>{_esc(item.get('suggested_qty'))}</td>"
            f"<td>{_esc(item.get('unit') or '')}</td>"
            f'{cost}'
            '</tr>'
        )
    cost_heads = '<th>Buying price</th><th>Est. cost</th>' if payload.get('sees_cost') else ''
    total = ''
    if payload.get('sees_cost'):
        total = f"<p>Estimated restock cost: {_esc(payload.get('estimated_cost') or 0)}</p>"
    return (
        '<!doctype html><html><head><meta charset="utf-8"><title>Supplier order list</title>'
        '<style>body{font-family:sans-serif;padding:24px}table{border-collapse:collapse;width:100%}'
        'th,td{border:1px solid #ccc;padding:6px;text-align:left}</style></head><body>'
        f'<h1>{_esc(shop_name)} supplier order list</h1>{total}'
        '<table><thead><tr><th>Product</th><th>SKU</th><th>Stock</th><th>Reorder</th>'
        f'<th>Suggested qty</th><th>Unit</th>{cost_heads}</tr></thead><tbody>'
        + ''.join(rows) +
        '</tbody></table></body></html>'
    )
