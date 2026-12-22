"""Buying price added later: put that cost on the sales and stock that had none (3.1.115).

Report (Eugene, 14 Dec 2026): "if an issue is solved, e.g. adding a buying
price, it will update the past sales, the warnings will disappear and the
calculations will be correct."

Before 3.1.115 saving a buying price on a product that had none changed the
product card only. Three things stayed wrong:

1. Receipts already sold without a cost stayed "uncosted": profit left them
   out and every receipt kept its "has uncosted units" issue.
2. The stock still on the shelf had no cost batch, so every LATER sale was
   uncosted as well, and the card kept "Stock without a cost basis".
3. Nothing told the owner what had (not) changed.

Rules kept from the costing design (MBT_POS_CONVERSATION_DECISIONS.md):

* A card price is not silently copied onto history. This runs only when a
  person who may record a missing cost (accounting.reconcile_cost) saves a
  buying price for a product that had NONE (blank, or an unconfirmed zero),
  or presses the explicit "Use this buying price" repair. A price change on a
  product that already had a cost never rewrites past sales.
* Only sold units that no cost record covers are touched. Lines that already
  have a real batch cost are left alone. Voided sales are skipped, returned
  units are not costed.
* Each receipt goes through cost_reconciliation.apply_cost, the same audited
  path as the Cost Reconciliation screen: one cost_reconciliations row, one
  one-off batch used by that receipt. Sale totals, receipts and stock
  quantities do not change.
* Running it twice finds nothing left uncovered and writes nothing.

3.1.119: a shop with hundreds of products that already have a buying price
can preview and apply the same repair in one pass. Each product still goes
through apply_buying_price. The Issues scan runs once at the end, not once
per product. Products whose saved cost_price is not above zero are left
alone. Stock quantities and FIFO layer order are not changed.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime


def _columns(db, table: str) -> set:
    try:
        return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _sold_expr(db) -> str:
    return (
        "(COALESCE(si.quantity,0) - COALESCE(si.returned_qty,0))"
        if "returned_qty" in _columns(db, "sale_items") else "COALESCE(si.quantity,0)"
    )


def uncosted_sales(db, product_id: int) -> list:
    """Completed receipts of this product with sold units no cost record covers."""
    from desktop.utils.stock_layers import ensure_cost_layers
    ensure_cost_layers(db)
    sold = _sold_expr(db)
    rows = db.execute(
        f"""SELECT s.id AS sale_id, s.receipt_number,
                   SUM({sold}) AS qty,
                   SUM(CASE WHEN COALESCE(si.quantity,0)=0 THEN 0
                            ELSE COALESCE(si.total,0) * {sold} / si.quantity END) AS revenue,
                   COALESCE((SELECT SUM(u.quantity) FROM cost_layer_uses u
                             WHERE u.sale_id=s.id AND u.product_id=si.product_id
                               AND COALESCE(u.reversed,0)=0), 0) AS covered
            FROM sale_items si
            JOIN sales s ON s.id = si.sale_id
            WHERE si.product_id=? AND COALESCE(s.status,'completed')='completed'
              AND COALESCE(si.quantity,0) > 0
            GROUP BY s.id
            ORDER BY s.id""",
        (int(product_id),),
    ).fetchall()
    out = []
    for row in rows:
        qty = float(row["qty"] or 0)
        gap = round(qty - float(row["covered"] or 0), 4)
        if qty <= 0.0001 or gap <= 0.001:
            continue
        revenue = float(row["revenue"] or 0)
        out.append({
            "sale_id": int(row["sale_id"]),
            "receipt_number": row["receipt_number"] or "",
            "gap_qty": gap,
            "revenue": round(revenue * gap / qty, 2) if qty else 0.0,
        })
    return out


def stock_without_cost(db, product_id: int) -> float:
    """Units on hand that no remaining cost batch covers."""
    from desktop.utils.stock_layers import ensure_cost_layers
    ensure_cost_layers(db)
    row = db.execute("SELECT stock FROM products WHERE id=?", (int(product_id),)).fetchone()
    if row is None:
        return 0.0
    on_hand = float(row[0] or 0)
    layered = float(db.execute(
        "SELECT COALESCE(SUM(remaining_qty),0) FROM cost_layers WHERE product_id=? AND remaining_qty>0",
        (int(product_id),),
    ).fetchone()[0] or 0)
    gap = round(on_hand - layered, 4)
    return gap if gap > 0.05 else 0.0


def preview(db, product_id: int) -> dict:
    """What "Use this buying price" would change. Writes nothing."""
    product = db.execute(
        "SELECT id, name, cost_price FROM products WHERE id=?", (int(product_id),),
    ).fetchone()
    if product is None:
        return {"error": "Product not found.", "status": 404}
    sales = uncosted_sales(db, int(product_id))
    card = product["cost_price"]
    try:
        card_cost = None if card is None else round(float(card), 4)
    except (TypeError, ValueError):
        card_cost = None
    return {
        "product_id": int(product_id),
        "name": product["name"] or "",
        "card_cost": card_cost if card_cost and card_cost > 0 else None,
        "uncosted_sales": len(sales),
        "uncosted_units": round(sum(item["gap_qty"] for item in sales), 4),
        "uncosted_revenue": round(sum(item["revenue"] for item in sales), 2),
        "stock_without_cost": stock_without_cost(db, int(product_id)),
        "receipts": [item["receipt_number"] for item in sales[:20]],
    }


def _post_stock_journal(db, layer_id: int, product_id: int, name: str, qty: float, cost: float,
                        user_id=None, username: str = "") -> None:
    """Dr Inventory, Cr Opening Balance Equity for shelf stock that gained a cost."""
    db.execute("SAVEPOINT cost_fill_journal")
    try:
        from desktop.utils.accounting_engine import D, post_journal, seed_chart_of_accounts
        seed_chart_of_accounts(db)
        amount = D(abs(D(qty)) * D(cost))
        if amount <= 0:
            db.execute("RELEASE cost_fill_journal")
            return
        post_journal(
            db,
            [
                {"account_code": "1200", "debit": amount, "memo": f"Stock gained a buying price {name}"},
                {"account_code": "3200", "credit": amount, "memo": f"Opening balance {name}"},
            ],
            description=f"Buying price added for stock on hand: {name}",
            source_module="inventory",
            source_id=f"cost_fill:{int(layer_id)}",
            entry_type="opening_stock",
            user_id=user_id,
            username=username or "",
        )
        db.execute("RELEASE cost_fill_journal")
    except Exception:  # books never block a cost correction; the layer is the record
        db.execute("ROLLBACK TO cost_fill_journal")
        db.execute("RELEASE cost_fill_journal")
        import logging
        logging.getLogger(__name__).warning("cost fill journal skipped", exc_info=True)


def apply_buying_price(db, product_id: int, unit_cost, *, actor: str, reason: str = "",
                       source: str = "product", include_sales: bool = True,
                       include_stock: bool = True, user_id=None) -> dict:
    """Give the product's uncosted sold units and uncosted shelf stock this cost.

    The caller owns the transaction (nothing is committed here) and has
    already decided the person may do this.
    """
    from desktop.utils.cost_reconciliation import apply_cost
    from desktop.utils.stock_layers import add_layer, stamp_sale_costs

    try:
        cost = round(float(unit_cost), 4)
    except (TypeError, ValueError):
        return {"error": "Enter a valid buying price.", "status": 400}
    if cost <= 0:
        return {"error": "Enter a buying price above zero. A missing cost is not zero.", "status": 400}
    product = db.execute(
        "SELECT id, name FROM products WHERE id=?", (int(product_id),),
    ).fetchone()
    if product is None:
        return {"error": "Product not found.", "status": 404}
    name = product["name"] or ""
    why = (reason or "").strip() or f"Buying price {cost:g} saved on the product"
    sales_done, units_done, cost_added = [], 0.0, 0.0
    if include_sales:
        for item in uncosted_sales(db, int(product_id)):
            result = apply_cost(
                db, item["sale_id"], int(product_id), cost, why, actor or "", f"{source}:{int(product_id)}",
            )
            if result.get("error"):
                text = str(result["error"])
                if "already has a cost" in text:
                    continue
                return {"error": f"Receipt {item['receipt_number'] or item['sale_id']}: {text}", "status": 400}
            stamp_sale_costs(db, item["sale_id"])
            sales_done.append(item["receipt_number"] or str(item["sale_id"]))
            units_done = round(units_done + float(result.get("quantity") or 0), 4)
            cost_added = round(cost_added + float(result.get("quantity") or 0) * cost, 2)
    stock_qty = 0.0
    layer_id = None
    if include_stock:
        stock_qty = stock_without_cost(db, int(product_id))
        if stock_qty > 0:
            stamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
            added = add_layer(
                db, int(product_id), stock_qty, cost, "cost_fill", f"{int(product_id)}:{stamp}",
                product_name=name,
                purchase_unit_cost=cost,
                extra_unit_cost=0,
                supplier_name="Buying price added",
                reference_note=why,
                username=actor or "",
            )
            if added.get("error"):
                return {"error": added["error"], "status": 400}
            layer_id = added.get("id")
            _post_stock_journal(db, int(layer_id), int(product_id), name, stock_qty, cost,
                                user_id=user_id, username=actor or "")
    parts = []
    if sales_done:
        parts.append(
            f"Updated profit on {len(sales_done)} past sale{'s' if len(sales_done) != 1 else ''} "
            f"({units_done:g} units at {cost:,.2f})."
        )
    if stock_qty > 0:
        parts.append(f"{stock_qty:g} units on the shelf now have a buying price of {cost:,.2f}.")
    return {
        "success": True,
        "product_id": int(product_id),
        "unit_cost": cost,
        "sales_updated": len(sales_done),
        "receipts": sales_done,
        "units_costed": units_done,
        "cost_added": cost_added,
        "stock_costed": stock_qty,
        "layer_id": layer_id,
        "message": " ".join(parts),
    }


def cost_batch_sales(db, layer_id: int, unit_cost, *, actor: str, reason: str = "") -> dict:
    """A batch that had no buying price gets one: its sales already taken get it too.

    Units sold from a zero-cost batch were recorded at cost 0, so profit showed
    them at a full margin while the batch warning only covered what was left.
    Only live uses of THIS batch whose cost is still zero (or blank) are
    changed, each with a cost_reconciliations audit row. Running it again
    finds no zero use and writes nothing.
    """
    from desktop.utils.cost_reconciliation import _post_cost_journal, ensure_reconciliation
    from desktop.utils.stock_layers import stamp_sale_costs
    cost = round(float(unit_cost), 4)
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if (not {"cost_layer_uses", "sales", "sale_items"} <= tables
            or not {"layer_id", "unit_cost", "sale_id", "quantity"} <= _columns(db, "cost_layer_uses")):
        return {"sales_updated": 0, "units_costed": 0.0, "message": ""}
    zero = db.execute(
        "SELECT 1 FROM cost_layer_uses WHERE layer_id=? AND COALESCE(reversed,0)=0 "
        "AND (unit_cost IS NULL OR unit_cost <= 0) LIMIT 1",
        (int(layer_id),),
    ).fetchone()
    if zero is None:
        return {"sales_updated": 0, "units_costed": 0.0, "message": ""}
    ensure_reconciliation(db)
    rows = db.execute(
        """SELECT u.id, u.sale_id, u.product_id, u.quantity, s.receipt_number,
                  COALESCE(s.status,'completed') AS status
           FROM cost_layer_uses u
           LEFT JOIN sales s ON s.id = u.sale_id
           WHERE u.layer_id=? AND COALESCE(u.reversed,0)=0
             AND (u.unit_cost IS NULL OR u.unit_cost <= 0)""",
        (int(layer_id),),
    ).fetchall()
    sales, units = set(), 0.0
    now = datetime.now().isoformat(timespec="seconds")
    why = (reason or "").strip() or f"Batch {int(layer_id)} buying price {cost:g} added later"
    for row in rows:
        db.execute("UPDATE cost_layer_uses SET unit_cost=? WHERE id=?", (cost, int(row["id"])))
        units = round(units + float(row["quantity"] or 0), 4)
        if row["sale_id"] is None:
            continue
        name = (db.execute("SELECT name FROM products WHERE id=?", (int(row["product_id"]),)).fetchone() or [""])[0]
        db.execute(
            """INSERT INTO cost_reconciliations
               (sale_id, product_id, product_name, quantity, previous_unit_cost, new_unit_cost,
                revenue, reason, evidence, username, created_at, affects_historical_profit)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,1)""",
            (int(row["sale_id"]), int(row["product_id"]), name, float(row["quantity"] or 0), 0.0, cost,
             None, why, f"batch:{int(layer_id)}", actor or "", now),
        )
        recon_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        if row["status"] == "completed":
            _post_cost_journal(db, recon_id, int(row["sale_id"]), row["receipt_number"] or "",
                               name, float(row["quantity"] or 0), cost, actor or "")
        sales.add(int(row["sale_id"]))
    for sale_id in sorted(sales):
        stamp_sale_costs(db, sale_id)
    message = ""
    if sales:
        message = f"Updated profit on {len(sales)} past sale{'s' if len(sales) != 1 else ''} from this batch ({units:g} units)."
    return {"sales_updated": len(sales), "units_costed": units, "message": message}


def refresh_issues(db, actor: str) -> None:
    """Rescan so a fixed warning leaves the Issues list and the badge at once."""
    try:
        from desktop.utils.business_issues import scan
        scan(db, actor or "system")
    except Exception:
        import logging
        logging.getLogger(__name__).warning("issue rescan after cost change skipped", exc_info=True)


def _saved_cost(value) -> float | None:
    try:
        cost = None if value is None else round(float(value), 4)
    except (TypeError, ValueError):
        return None
    return cost if cost is not None and cost > 0 else None


def _product_rows(db) -> list:
    cols = _columns(db, "products")
    active = "COALESCE(is_active,1)" if "is_active" in cols else "1"
    return db.execute(
        f"SELECT id, name, cost_price, {active} AS is_active FROM products ORDER BY id"
    ).fetchall()


def bulk_preview(db) -> dict:
    """Shop-wide: products that already have a buying price but still have gaps.

    Writes nothing. Products with cost_price <= 0 are counted as skipped so
    the screen can say they still need a buying price first.
    """
    from desktop.utils.stock_layers import ensure_cost_layers
    ensure_cost_layers(db)
    eligible = []
    skipped_products = 0
    skipped_uncosted_sales = 0
    skipped_no_buying_price = 0
    uncosted_sales_n = 0
    uncosted_units = 0.0
    uncosted_revenue = 0.0
    stock_units = 0.0
    for row in _product_rows(db):
        pid = int(row["id"])
        card = _saved_cost(row["cost_price"])
        sales = uncosted_sales(db, pid)
        shelf = stock_without_cost(db, pid)
        sale_n = len(sales)
        units = round(sum(item["gap_qty"] for item in sales), 4)
        revenue = round(sum(item["revenue"] for item in sales), 2)
        if card is None:
            active = int(row["is_active"] or 0) == 1
            if sale_n > 0 or shelf > 0.05 or active:
                skipped_products += 1
                skipped_uncosted_sales += sale_n
                if active:
                    skipped_no_buying_price += 1
            continue
        if sale_n <= 0 and shelf <= 0.05:
            continue
        eligible.append({
            "product_id": pid,
            "name": row["name"] or "",
            "card_cost": card,
            "uncosted_sales": sale_n,
            "uncosted_units": units,
            "uncosted_revenue": revenue,
            "stock_without_cost": shelf,
        })
        uncosted_sales_n += sale_n
        uncosted_units = round(uncosted_units + units, 4)
        uncosted_revenue = round(uncosted_revenue + revenue, 2)
        stock_units = round(stock_units + shelf, 4)
    return {
        "eligible_products": len(eligible),
        "uncosted_sales": uncosted_sales_n,
        "uncosted_lines": uncosted_sales_n,
        "uncosted_units": uncosted_units,
        "uncosted_revenue": uncosted_revenue,
        "stock_without_cost": stock_units,
        "skipped_products": skipped_products,
        "skipped_uncosted_sales": skipped_uncosted_sales,
        "skipped_no_buying_price": skipped_no_buying_price,
        "products": eligible,
    }


def bulk_apply(db, *, actor: str, reason: str = "", user_id=None) -> dict:
    """Cost every eligible product from its saved buying price.

    The caller owns the transaction. Each product runs in its own savepoint
    so one failure does not undo the others. This does not scan Issues.
    """
    preview = bulk_preview(db)
    why = (reason or "").strip() or "Saved buying price applied to uncosted sales and stock"
    products_updated = 0
    sales_updated = 0
    units_costed = 0.0
    stock_costed = 0.0
    cost_added = 0.0
    receipts = []
    errors = []
    for item in preview["products"]:
        pid = int(item["product_id"])
        mark = f"bulk_cost_{pid}"
        db.execute(f"SAVEPOINT {mark}")
        try:
            result = apply_buying_price(
                db, pid, item["card_cost"],
                actor=actor or "",
                reason=why,
                source="product-bulk-repair",
                user_id=user_id,
            )
            if result.get("error"):
                db.execute(f"ROLLBACK TO {mark}")
                db.execute(f"RELEASE {mark}")
                errors.append({
                    "product_id": pid,
                    "name": item.get("name") or "",
                    "error": str(result["error"]),
                })
                continue
            db.execute(f"RELEASE {mark}")
        except Exception as exc:
            db.execute(f"ROLLBACK TO {mark}")
            db.execute(f"RELEASE {mark}")
            errors.append({
                "product_id": pid,
                "name": item.get("name") or "",
                "error": str(exc),
            })
            continue
        sales_n = int(result.get("sales_updated") or 0)
        stock_n = float(result.get("stock_costed") or 0)
        if sales_n or stock_n:
            products_updated += 1
            sales_updated += sales_n
            units_costed = round(units_costed + float(result.get("units_costed") or 0), 4)
            stock_costed = round(stock_costed + stock_n, 4)
            cost_added = round(cost_added + float(result.get("cost_added") or 0), 2)
            receipts.extend(result.get("receipts") or [])
    parts = []
    if products_updated:
        parts.append(
            f"Updated {products_updated} product{'s' if products_updated != 1 else ''} "
            f"from the buying price already saved on the card."
        )
    if sales_updated:
        parts.append(
            f"Profit on {sales_updated} past sale{'s' if sales_updated != 1 else ''} "
            f"({units_costed:g} units) now has a cost."
        )
    if stock_costed:
        parts.append(f"{stock_costed:g} units on the shelf now have a buying price.")
    if preview["skipped_products"]:
        skipped = preview["skipped_products"]
        parts.append(
            f"{skipped} product{'s' if skipped != 1 else ''} still "
            f"{'need' if skipped != 1 else 'needs'} a buying price first."
        )
    if errors:
        parts.append(
            f"{len(errors)} product{'s' if len(errors) != 1 else ''} could not be updated."
        )
    if not parts:
        parts.append("Nothing to update. Every sale and every unit on the shelf already has a cost.")
    return {
        "success": True,
        "products_updated": products_updated,
        "sales_updated": sales_updated,
        "units_costed": units_costed,
        "cost_added": cost_added,
        "stock_costed": stock_costed,
        "receipts": receipts,
        "errors": errors,
        "skipped_products": preview["skipped_products"],
        "skipped_no_buying_price": preview["skipped_no_buying_price"],
        "message": " ".join(parts),
    }
