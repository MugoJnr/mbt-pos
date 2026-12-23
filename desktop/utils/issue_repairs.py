"""Correct one issue at the record that is actually wrong.

A repair changes that record only, then scans again. The issue becomes
resolved when the scanner no longer finds the same evidence. Dismissing a
warning is not a repair.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime


def _actor(user: dict) -> str:
    return str((user or {}).get("username") or (user or {}).get("full_name") or "user")


def _evidence(row) -> dict:
    try:
        data = json.loads(row["evidence_json"] or "{}")
    except (TypeError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def _number(value, label: str):
    try:
        number = round(float(value), 4)
    except (TypeError, ValueError):
        return None, {"error": f"Enter a valid {label}.", "status": 400}
    return number, None


def _columns(db, table: str) -> set:
    try:
        return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def repair_fields(rule_code: str) -> dict:
    """What the Issues screen must ask for before it can correct this rule."""
    forms = {
        "INV-NO-BUYING-PRICE": {"fields": ["cost_price"], "label": "Add the buying price for this product card"},
        "INV-NEGATIVE-COST": {"fields": ["cost_price"], "label": "Replace the negative buying price"},
        "INV-SELL-BELOW-COST": {"fields": ["price"], "label": "Set the selling price for this product"},
        "BATCH-NO-COST": {"fields": ["unit_cost"], "label": "Add the buying price for this batch only"},
        "DEBT-BALANCE": {"fields": [], "label": "Set the balance to the invoice total minus the amount paid"},
        "DELIVERY-DUP-REF": {"fields": ["receipt_id", "reference"], "label": "Give one of these deliveries its own reference"},
        "SALE-MPESA-DUP": {"fields": ["sale_id", "mpesa_ref"], "label": "Change the M-Pesa code on one receipt"},
        "STOCKTAKE-LEFT-OPEN": {"fields": ["action"], "label": "Cancel the open count without changing stock"},
        "INV-NEGATIVE-STOCK": {"fields": ["counted_qty", "reason"], "label": "Record the counted quantity and a reason"},
        "SALE-UNCOSTED": {"fields": ["unit_cost"], "label": "Enter the buying price for the uncosted units on this receipt"},
        "SALE-PAY-SHORT": {"fields": ["amount_paid"], "label": "Enter the amount actually paid on this receipt"},
        "CONSUME-BAD-QTY": {"fields": ["quantity"], "label": "Enter the quantity that was used"},
        "DELIVERY-BAD-QTY": {"fields": ["quantity"], "label": "Enter the quantity that arrived"},
        "BATCH-EXPIRED": {"fields": ["reason"], "label": "Write off this expired batch only. A reason is required."},
        "BATCH-NEAR-EXPIRY": {
            "fields": [],
            "label": "This batch is not expired. Sell it or leave it. It is not written off from here.",
            "unsupported": True,
        },
        "FIFO-SKIPPED": {"fields": ["confirm"], "label": "Move this sale back onto the older batch that still had stock."},
        "RETURN-OVER": {"fields": ["returned_qty"], "label": "Enter the returned quantity, up to the quantity sold."},
        "RETURN-UNLINKED": {"fields": ["original_sale_id"], "label": "Enter the original receipt id. This stays a return."},
        "PERM-DRIFT": {"fields": ["confirm"], "label": "Remove this one permission from this user."},
        "BACKUP-UNVERIFIED": {"fields": ["confirm"], "label": "Mark this backup failed. Nothing is restored."},
        "ACCT-SALE-NO-JOURNAL": {"fields": ["confirm"], "label": "Post this sale's journal from the saved receipt."},
        "ACCT-UNBALANCED": {
            "fields": ["debit_account", "credit_account"],
            "label": "Post a new adjusting journal for the difference. The posted journal is not edited.",
        },
    }
    return forms.get(rule_code) or {
        "fields": [],
        "label": "This issue needs a specific record correction. It cannot be cleared by dismissing it.",
        "unsupported": True,
    }


def repair_issue(db, user: dict, issue_id: int, payload: dict | None = None, *,
                 bulk: bool = False, note_prefix: str = "") -> dict:
    """Correct one issue.

    bulk=True is used by the per-product fix. The caller owns the transaction:
    nothing is committed, rolled back or rescanned here, so a product fix can
    apply many receipts in one all-or-nothing step and scan once at the end.
    """
    from desktop.utils.business_issues import _event, _load_visible, can_manage, can_see, scan

    payload = payload or {}
    row, error = _load_visible(db, user, int(issue_id))
    if error:
        return error
    if row["status"] != "open":
        return {"error": "Only an open issue can be corrected.", "status": 409}
    from desktop.utils.business_issues import _BY_CODE
    rule = _BY_CODE.get(row["rule_code"])
    if rule is None or not can_see(user, rule["needs"]) or not can_manage(user, row["severity"]):
        return {"error": "You cannot correct this issue.", "status": 403}
    code = row["rule_code"]
    evidence = _evidence(row)
    payload = dict(payload)
    payload["_actor"] = _actor(user)
    try:
        from desktop.utils.security import has_permission
        payload["_may_cost_sales"] = bool(has_permission(user or {}, "accounting.reconcile_cost"))
    except Exception:
        payload["_may_cost_sales"] = False
    try:
        changed = _apply(db, code, row, evidence, payload)
    except sqlite3.Error as exc:
        if not bulk:
            db.rollback()
        return {"error": f"The correction was not saved. {exc}", "status": 500}
    if changed.get("error"):
        if not bulk:
            db.rollback()
        return changed
    name = _actor(user)
    note = changed.get("note") or "Corrected the affected record."
    _event(db, int(row["id"]), "repaired", name, f"{note_prefix}{note}")
    if bulk:
        return {"success": True, "note": note, "unchanged": changed.get("unchanged") or []}
    db.commit()
    scan(db, name)
    fresh = db.execute(
        "SELECT status, resolution FROM business_issues WHERE id=?", (int(row["id"]),)
    ).fetchone()
    resolved = fresh is not None and fresh["status"] == "resolved"
    out = {
        "success": True,
        "resolved": resolved,
        "issue_status": fresh["status"] if fresh else "open",
        "note": note,
        "unchanged": changed.get("unchanged") or [],
    }
    if changed.get("cost_backfill"):
        out["cost_backfill"] = changed["cost_backfill"]
    return out


def uncosted_gaps(db, sale_id: int) -> list:
    """Sold units on one receipt that no cost use covers, one entry per product.

    Same rule as the SALE-UNCOSTED scan: units still sold (sold minus returned)
    minus the quantity that live (not reversed) cost uses cover. Revenue is the
    line total for those units only.
    """
    sold = (
        "(si.quantity - COALESCE(si.returned_qty,0))"
        if "returned_qty" in _columns(db, "sale_items") else "si.quantity"
    )
    rows = db.execute(
        f"""SELECT si.product_id, MAX(si.product_name) AS name,
                   SUM({sold}) AS qty, SUM(COALESCE(si.total,0) * {sold} / si.quantity) AS total
            FROM sale_items si
            WHERE si.sale_id=? AND si.quantity > 0 AND {sold} > 0 AND si.product_id IS NOT NULL
            GROUP BY si.product_id""",
        (int(sale_id),),
    ).fetchall()
    gaps = []
    for row in rows:
        covered = db.execute(
            """SELECT COALESCE(SUM(quantity),0) FROM cost_layer_uses
               WHERE sale_id=? AND product_id=? AND COALESCE(reversed,0)=0""",
            (int(sale_id), int(row["product_id"])),
        ).fetchone()[0]
        qty = float(row["qty"] or 0)
        gap = round(qty - float(covered or 0), 4)
        if gap <= 0.001:
            continue
        total = float(row["total"] or 0)
        gaps.append({
            "product_id": int(row["product_id"]),
            "product_name": row["name"] or "",
            "gap_qty": gap,
            "revenue": round(total * gap / qty, 2) if qty else 0.0,  # total is already net of returns
        })
    return gaps


def _apply_uncosted(db, row, entity_id: str, payload: dict) -> dict:
    """Record the entered cost for sold units that had no batch to cost against.

    This goes through the same audited path as the Cost Reconciliation screen:
    a one-off cost batch is created for exactly the uncosted quantity and used
    up by that receipt at once. Real stock batches, the product card cost and the
    receipt total are not touched, so FIFO costs stay as they were. Running it
    again finds nothing uncovered and writes nothing.
    """
    from desktop.utils.cost_reconciliation import apply_cost
    from desktop.utils.stock_layers import stamp_sale_costs

    cost, error = _number(payload.get("unit_cost"), "buying price")
    if error:
        return error
    if cost is None or cost <= 0:
        return {"error": "Enter the buying price for these units. Today's product card price is not copied in.", "status": 400}
    sale_id = int(entity_id)
    sale = db.execute("SELECT id FROM sales WHERE id=?", (sale_id,)).fetchone()
    if sale is None:
        return {"error": "That receipt was not found.", "status": 404}
    gaps = uncosted_gaps(db, sale_id)
    wanted = payload.get("product_id")
    if wanted not in (None, ""):
        try:
            wanted = int(wanted)
        except (TypeError, ValueError):
            return {"error": "Choose a valid product.", "status": 400}
        gaps = [gap for gap in gaps if gap["product_id"] == wanted]
    elif len(gaps) > 1:
        return {
            "error": "This receipt has uncosted units for more than one product. "
                     "Fix each product from its own row so each gets its own cost.",
            "status": 400,
        }
    if not gaps:
        return {"error": "Those units already have a cost. Nothing was written.", "status": 409}
    reason = str(payload.get("reason") or "").strip() or "Corrected from the Issues page"
    actor = str(payload.get("_actor") or "")
    done = []
    for gap in gaps:
        result = apply_cost(
            db, sale_id, gap["product_id"], cost, reason, actor, f"issue:{int(row['id'])}",
        )
        if result.get("error"):
            text = str(result["error"])
            return {"error": text, "status": 409 if "already has a cost" in text else 400}
        done.append(gap["product_name"] or str(gap["product_id"]))
    stamp_sale_costs(db, sale_id)
    return {
        "note": f"Receipt {sale_id} gained a cost of {cost} for {', '.join(done)}. "
                "The receipt total, the product card and the stock batches were not changed.",
    }


def _apply(db, code: str, row, evidence: dict, payload: dict) -> dict:
    entity_id = str(row["entity_id"] or "")
    if code in ("INV-NO-BUYING-PRICE", "INV-NEGATIVE-COST"):
        cost, error = _number(payload.get("cost_price"), "buying price")
        if error:
            return error
        if cost is None or cost <= 0:
            return {"error": "Enter a buying price above zero. Zero is not saved as a cost.", "status": 400}
        product_id = int(evidence.get("product_id") or entity_id)
        current = db.execute("SELECT cost_price FROM products WHERE id=?", (product_id,)).fetchone()
        if current is None:
            return {"error": "That product was not found.", "status": 404}
        db.execute("UPDATE products SET cost_price=? WHERE id=?", (cost, product_id))
        if "cost_confirmed" in _columns(db, "products"):
            db.execute("UPDATE products SET cost_confirmed=1 WHERE id=?", (product_id,))
        # 3.1.115: the same backfill as saving the price on the product card.
        from desktop.utils.cost_backfill import apply_buying_price
        filled = apply_buying_price(
            db, product_id, cost,
            actor=str(payload.get("_actor") or ""),
            reason=f"Buying price {cost:g} added from the Issues page",
            source=f"issue:{int(row['id'])}",
            include_sales=bool(payload.get("_may_cost_sales")),
            include_stock=True,
        )
        if filled.get("error"):
            return filled
        note = f"Product {product_id} buying price set to {cost}. Other products were not changed."
        if filled.get("message"):
            note += " " + filled["message"]
        return {"note": note, "cost_backfill": filled}
    if code == "INV-SELL-BELOW-COST":
        price, error = _number(payload.get("price"), "selling price")
        if error:
            return error
        if price is None or price < 0:
            return {"error": "Enter a selling price that is zero or more.", "status": 400}
        product_id = int(evidence.get("product_id") or entity_id)
        current = db.execute("SELECT price, cost_price FROM products WHERE id=?", (product_id,)).fetchone()
        if current is None:
            return {"error": "That product was not found.", "status": 404}
        cost = float(current["cost_price"] or 0)
        if price < cost and not payload.get("confirm_below"):
            return {
                "error": "That selling price is still below the buying price. Confirm it if the shop intends to sell at a loss.",
                "status": 400,
            }
        db.execute("UPDATE products SET price=? WHERE id=?", (price, product_id))
        return {"note": f"Product {product_id} selling price set to {price}. Past receipts were not rewritten."}
    if code == "BATCH-NO-COST":
        cost, error = _number(payload.get("unit_cost"), "batch buying price")
        if error:
            return error
        if cost is None or cost <= 0:
            return {"error": "Enter this batch's buying price. The product card price is not copied in.", "status": 400}
        layer_id = int(evidence.get("layer_id") or entity_id)
        product_id = int(evidence.get("product_id") or 0)
        layer = db.execute(
            "SELECT id, product_id, unit_cost, remaining_qty FROM cost_layers WHERE id=?",
            (layer_id,),
        ).fetchone()
        if layer is None or int(layer["product_id"]) != product_id:
            return {"error": "That batch was not found on this product.", "status": 404}
        if float(layer["unit_cost"] or 0) > 0:
            return {"error": "This batch already has a buying price. It was not overwritten.", "status": 409}
        before = {
            int(other["id"]): other["unit_cost"]
            for other in db.execute(
                "SELECT id, unit_cost FROM cost_layers WHERE product_id=? AND id<>?",
                (product_id, layer_id),
            )
        }
        card = db.execute("SELECT cost_price FROM products WHERE id=?", (product_id,)).fetchone()
        db.execute("UPDATE cost_layers SET unit_cost=? WHERE id=?", (cost, layer_id))
        note = f"Batch {layer_id} buying price set to {cost}."
        if payload.get("_may_cost_sales"):
            from desktop.utils.cost_backfill import cost_batch_sales
            sold = cost_batch_sales(db, layer_id, cost, actor=str(payload.get("_actor") or ""))
            if sold.get("message"):
                note += " " + sold["message"]
        return {
            "note": note,
            "unchanged": {"other_batches": before, "product_cost_price": None if card is None else card["cost_price"]},
        }
    if code == "DEBT-BALANCE":
        invoice_id = int(entity_id)
        invoice = db.execute(
            "SELECT total_amount, amount_paid, balance FROM debt_invoices WHERE id=?",
            (invoice_id,),
        ).fetchone()
        if invoice is None:
            return {"error": "That debt invoice was not found.", "status": 404}
        balance = round(float(invoice["total_amount"] or 0) - float(invoice["amount_paid"] or 0), 2)
        db.execute("UPDATE debt_invoices SET balance=? WHERE id=?", (balance, invoice_id))
        return {"note": f"Debt {invoice_id} balance set to {balance} from its own total and amount paid."}
    if code == "DELIVERY-DUP-REF":
        try:
            receipt_id = int(payload.get("receipt_id"))
        except (TypeError, ValueError):
            return {"error": "Choose the delivery that should get a new reference.", "status": 400}
        reference = str(payload.get("reference") or "").strip()
        if len(reference) < 2:
            return {"error": "Enter a reference for that delivery.", "status": 400}
        receipts = str(evidence.get("receipts") or "")
        header = db.execute(
            "SELECT id, receipt_number, reference_note FROM stock_receipts WHERE id=?",
            (receipt_id,),
        ).fetchone()
        if header is None or str(header["receipt_number"] or "") not in receipts.split(","):
            return {"error": "That delivery is not one of the duplicates on this issue.", "status": 400}
        taken = db.execute(
            """SELECT id FROM stock_receipts
               WHERE id<>? AND lower(trim(reference_note))=lower(trim(?))""",
            (receipt_id, reference),
        ).fetchone()
        if taken is not None:
            return {"error": "Another delivery already uses that reference.", "status": 409}
        db.execute("UPDATE stock_receipts SET reference_note=? WHERE id=?", (reference, receipt_id))
        return {"note": f"Delivery {header['receipt_number']} reference set to {reference}."}
    if code == "SALE-MPESA-DUP":
        try:
            sale_id = int(payload.get("sale_id"))
        except (TypeError, ValueError):
            return {"error": "Choose the receipt whose M-Pesa code should change.", "status": 400}
        if "mpesa_ref" not in payload:
            return {"error": "Enter the corrected M-Pesa code, or leave it blank to clear it on this receipt.", "status": 400}
        code_value = str(payload.get("mpesa_ref") or "").strip()
        receipts = str(evidence.get("receipts") or "")
        sale = db.execute(
            "SELECT id, receipt_number FROM sales WHERE id=?", (sale_id,)
        ).fetchone()
        if sale is None or str(sale["receipt_number"] or "") not in receipts.split(","):
            return {"error": "That receipt is not one of the duplicates on this issue.", "status": 400}
        db.execute("UPDATE sales SET mpesa_ref=? WHERE id=?", (code_value, sale_id))
        return {"note": f"Receipt {sale['receipt_number']} M-Pesa code updated. The receipt was not deleted."}
    if code == "STOCKTAKE-LEFT-OPEN":
        if str(payload.get("action") or "") != "cancel":
            return {"error": "Cancel the open count. Applying it from here would change stock.", "status": 400}
        stocktake_id = int(entity_id)
        current = db.execute("SELECT status FROM stocktakes WHERE id=?", (stocktake_id,)).fetchone()
        if current is None:
            return {"error": "That stock count was not found.", "status": 404}
        if str(current["status"] or "") != "open":
            return {"note": "The count is no longer open.", "unchanged": ["stock"]}
        db.execute("UPDATE stocktakes SET status='cancelled' WHERE id=? AND status='open'", (stocktake_id,))
        return {"note": f"Stock count {stocktake_id} cancelled. Stock quantities were not changed.", "unchanged": ["stock"]}
    if code == "INV-NEGATIVE-STOCK":
        counted, error = _number(payload.get("counted_qty"), "counted quantity")
        if error:
            return error
        reason = str(payload.get("reason") or "").strip()
        if counted is None or counted < 0 or len(reason) < 3:
            return {"error": "Enter the counted quantity and a reason. Stock is not replaced without one.", "status": 400}
        product_id = int(evidence.get("product_id") or entity_id)
        current = db.execute("SELECT stock FROM products WHERE id=?", (product_id,)).fetchone()
        if current is None:
            return {"error": "That product was not found.", "status": 404}
        previous = float(current["stock"] or 0)
        db.execute("UPDATE products SET stock=? WHERE id=?", (counted, product_id))
        movement = _columns(db, "stock_movements")
        if {"product_id", "qty_change", "reason"} <= movement:
            db.execute(
                """INSERT INTO stock_movements (product_id, qty_change, reason, created_at)
                   VALUES (?,?,?,datetime('now'))""",
                (product_id, round(counted - previous, 4), reason[:240]),
            )
        return {"note": f"Product {product_id} stock set from {previous:g} to {counted:g}. Reason: {reason}"}
    if code == "SALE-UNCOSTED":
        return _apply_uncosted(db, row, entity_id, payload)
    if code == "SALE-PAY-SHORT":
        paid, error = _number(payload.get("amount_paid"), "amount paid")
        if error:
            return error
        sale_id = int(entity_id)
        sale = db.execute("SELECT total, amount_paid FROM sales WHERE id=?", (sale_id,)).fetchone()
        if sale is None:
            return {"error": "That receipt was not found.", "status": 404}
        total = float(sale["total"] or 0)
        current = float(sale["amount_paid"] or 0)
        if paid is None or paid < current - 0.001 or paid - total > 0.02:
            return {"error": "The paid amount must stay between the current payment and the receipt total.", "status": 400}
        db.execute("UPDATE sales SET amount_paid=? WHERE id=?", (round(paid, 2), sale_id))
        return {"note": f"Receipt {sale_id} amount paid set to {round(paid, 2)}. It was not recorded as a new sale."}
    if code in ("CONSUME-BAD-QTY", "DELIVERY-BAD-QTY"):
        quantity, error = _number(payload.get("quantity"), "quantity")
        if error:
            return error
        if quantity is None or quantity <= 0:
            return {"error": "Enter a quantity above zero. Stock was not changed.", "status": 400}
        table = "stock_consumption_items" if code == "CONSUME-BAD-QTY" else "stock_receipt_lines"
        current = db.execute(f"SELECT id FROM {table} WHERE id=?", (int(entity_id),)).fetchone()
        if current is None:
            return {"error": "That line was not found.", "status": 404}
        db.execute(f"UPDATE {table} SET quantity=? WHERE id=?", (quantity, int(entity_id)))
        return {"note": f"Line {entity_id} quantity set to {quantity}. Stock quantities were not changed."}
    if code == "BATCH-EXPIRED":
        reason = str(payload.get("reason") or "").strip()
        if payload.get("action") not in (None, "", "write_off") or len(reason) < 3:
            return {"error": "Write off this batch with a reason. Other batches are not included.", "status": 400}
        layer_id = int(evidence.get("layer_id") or entity_id)
        layer = db.execute(
            "SELECT id, product_id, remaining_qty FROM cost_layers WHERE id=?", (layer_id,)
        ).fetchone()
        if layer is None:
            return {"error": "That batch was not found.", "status": 404}
        remaining = float(layer["remaining_qty"] or 0)
        if remaining <= 0.0001:
            return {"note": "That batch has no stock left.", "unchanged": ["other_batches"]}
        product_id = int(layer["product_id"])
        others = [
            (int(row["id"]), float(row["remaining_qty"] or 0))
            for row in db.execute(
                "SELECT id, remaining_qty FROM cost_layers WHERE product_id=? AND id<>?",
                (product_id, layer_id),
            )
        ]
        db.execute("UPDATE cost_layers SET remaining_qty=0 WHERE id=?", (layer_id,))
        if "stock" in _columns(db, "products"):
            current_stock = db.execute("SELECT stock FROM products WHERE id=?", (product_id,)).fetchone()
            on_hand = float(current_stock["stock"] or 0) if current_stock else 0
            deduct = min(remaining, max(on_hand, 0))
            db.execute("UPDATE products SET stock=? WHERE id=?", (on_hand - deduct, product_id))
        return {
            "note": f"Batch {layer_id} written off {remaining:g}. Reason: {reason}",
            "unchanged": {"other_batches": others},
        }
    if code == "ACCT-SALE-NO-JOURNAL":
        if not payload.get("confirm"):
            return {"error": "Confirm posting this sale's journal.", "status": 400}
        from desktop.utils.accounting_hooks import post_sale_journal, reverse_sale_journal
        sale_id = int(entity_id)
        try:
            if evidence.get("voided"):
                posted = reverse_sale_journal(db, sale_id, reason="Voided sale still in the books",
                                              username=payload.get("_actor") or "", safe=False)
            else:
                posted = post_sale_journal(db, sale_id, username=payload.get("_actor") or "",
                                           safe=False)
        except Exception as exc:
            return {"error": f"The journal was not posted. {exc}", "status": 409}
        if posted.get("error") or posted.get("skipped"):
            return {"error": f"The journal was not posted. {posted.get('error') or posted.get('reason')}",
                    "status": 409}
        return {"note": f"Posted the journal for sale {sale_id}."}
    if code == "FIFO-SKIPPED":
        if not payload.get("confirm"):
            return {"error": "Confirm the move back to the older batch. No cost was copied from the product card.", "status": 400}
        use_id = int(evidence.get("use_id") or entity_id)
        older_id = int(evidence.get("older_layer_id") or 0)
        use = db.execute(
            "SELECT id, layer_id, product_id, quantity, unit_cost, reversed FROM cost_layer_uses WHERE id=?",
            (use_id,),
        ).fetchone()
        older = db.execute(
            "SELECT id, product_id, remaining_qty, unit_cost FROM cost_layers WHERE id=?",
            (older_id,),
        ).fetchone()
        if use is None or older is None or int(use["reversed"] or 0):
            return {"error": "That cost allocation was not found.", "status": 404}
        qty = float(use["quantity"] or 0)
        if int(use["product_id"]) != int(older["product_id"]) or float(older["remaining_qty"] or 0) + 0.001 < qty:
            return {"error": "The older batch no longer has enough stock. Nothing was moved.", "status": 409}
        if float(older["unit_cost"] or 0) <= 0:
            return {"error": "The older batch has no buying price. It was not used.", "status": 400}
        current_id = int(use["layer_id"])
        db.execute(
            "UPDATE cost_layers SET remaining_qty=remaining_qty+? WHERE id=?",
            (qty, current_id),
        )
        db.execute(
            "UPDATE cost_layers SET remaining_qty=remaining_qty-? WHERE id=?",
            (qty, older_id),
        )
        db.execute(
            "UPDATE cost_layer_uses SET layer_id=?, unit_cost=? WHERE id=?",
            (older_id, float(older["unit_cost"]), use_id),
        )
        return {"note": f"Allocation {use_id} moved to batch {older_id} at {float(older['unit_cost'])}. The receipt total was not changed."}
    if code == "RETURN-OVER":
        returned, error = _number(payload.get("returned_qty"), "returned quantity")
        if error:
            return error
        item_id = int(evidence.get("sale_item_id") or entity_id)
        line = db.execute("SELECT quantity, returned_qty FROM sale_items WHERE id=?", (item_id,)).fetchone()
        if line is None:
            return {"error": "That sale line was not found.", "status": 404}
        sold = float(line["quantity"] or 0)
        if returned is None or returned < 0 or returned - sold > 0.001:
            return {"error": "The returned quantity cannot exceed the quantity sold. Stock was not changed.", "status": 400}
        db.execute("UPDATE sale_items SET returned_qty=? WHERE id=?", (returned, item_id))
        return {"note": f"Returned quantity on line {item_id} set to {returned}. Stock was not changed."}
    if code == "RETURN-UNLINKED":
        try:
            original_id = int(payload.get("original_sale_id"))
        except (TypeError, ValueError):
            return {"error": "Enter the original sale id.", "status": 400}
        return_id = int(evidence.get("sale_id") or entity_id)
        original = db.execute("SELECT id, status FROM sales WHERE id=?", (original_id,)).fetchone()
        current = db.execute("SELECT id, status FROM sales WHERE id=?", (return_id,)).fetchone()
        if original is None or current is None or original_id == return_id:
            return {"error": "That original sale was not found.", "status": 404}
        if str(original["status"] or "").lower() == "return":
            return {"error": "Link the return to the sale, not to another return.", "status": 400}
        db.execute("UPDATE sales SET original_sale_id=? WHERE id=?", (original_id, return_id))
        return {"note": f"Return {return_id} linked to sale {original_id}. It was not turned into a new sale."}
    if code == "PERM-DRIFT":
        if not payload.get("confirm"):
            return {"error": "Confirm removal of this permission. Other permissions stay as they are.", "status": 400}
        user_id = int(evidence.get("user_id") or 0)
        key = str(evidence.get("permission") or "")
        row = db.execute("SELECT permission_grants FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None or not key:
            return {"error": "That user was not found.", "status": 404}
        try:
            grants = json.loads(row["permission_grants"] or "[]")
        except (TypeError, ValueError):
            grants = []
        if not isinstance(grants, list):
            grants = []
        updated = [item for item in grants if str(item) != key]
        db.execute("UPDATE users SET permission_grants=? WHERE id=?", (json.dumps(updated), user_id))
        return {"note": f"Removed {key} from user {user_id}. Other users were not changed."}
    if code == "BACKUP-UNVERIFIED":
        if not payload.get("confirm"):
            return {"error": "Confirm that this backup should be marked failed. Nothing is restored.", "status": 400}
        backup_id = int(evidence.get("backup_id") or entity_id)
        current = db.execute("SELECT id, status FROM cc_backup_history WHERE id=?", (backup_id,)).fetchone()
        if current is None:
            return {"error": "That backup record was not found.", "status": 404}
        from desktop.utils.business_issues import backup_repair_blocked
        blocked = backup_repair_blocked(db, backup_id)
        if blocked:
            return {"error": blocked, "status": 409}
        sets = ["status='failed'"]
        cols = _columns(db, "cc_backup_history")
        params = []
        if "detail" in cols:
            sets.append("detail=?")
            params.append("File missing or empty. Not restored.")
        params.append(backup_id)
        db.execute(f"UPDATE cc_backup_history SET {', '.join(sets)} WHERE id=?", params)
        return {"note": f"Backup {backup_id} marked failed. No database was restored."}
    if code == "ACCT-UNBALANCED":
        debit_name = str(payload.get("debit_account") or "").strip()
        credit_name = str(payload.get("credit_account") or "").strip()
        if len(debit_name) < 2 or len(credit_name) < 2 or debit_name.lower() == credit_name.lower():
            return {"error": "Enter two different accounts. The posted journal was not edited.", "status": 400}
        journal_id = int(entity_id)
        totals = db.execute(
            "SELECT COALESCE(SUM(debit),0), COALESCE(SUM(credit),0) FROM journal_lines WHERE journal_id=?",
            (journal_id,),
        ).fetchone()
        gap = round(float(totals[0] or 0) - float(totals[1] or 0), 2)
        if abs(gap) <= 0.02:
            return {"note": "That journal already balances.", "unchanged": ["journal_lines"]}
        amount = abs(gap)
        source = f"issue-adjust:{journal_id}"
        if "source_id" in _columns(db, "journal_entries"):
            existing = db.execute(
                "SELECT id FROM journal_entries WHERE source_id=? AND deleted_at IS NULL",
                (source,),
            ).fetchone()
            if existing is not None:
                return {"error": "An adjusting journal already exists for this entry.", "status": 409}
        before = db.execute("SELECT debit, credit FROM journal_lines WHERE journal_id=?", (journal_id,)).fetchall()
        entry_cols = _columns(db, "journal_entries")
        entry = {
            "entry_number": f"AJ-{journal_id}",
            "entry_date": datetime.now().strftime("%Y-%m-%d"),
            "description": f"Adjustment for journal {journal_id}. Posted lines were not edited.",
            "source_module": "issues",
            "source_id": source,
            "entry_type": "adjustment",
            "status": "posted",
            "currency_code": "KES",
            "total_debit": amount,
            "total_credit": amount,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        keys = [key for key in entry if key in entry_cols]
        db.execute(
            f"INSERT INTO journal_entries ({', '.join(keys)}) VALUES ({', '.join('?' for _ in keys)})",
            [entry[key] for key in keys],
        )
        new_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        line_cols = _columns(db, "journal_lines")
        accounts = []
        for label in (debit_name, credit_name):
            try:
                found = db.execute(
                    "SELECT id, code, name FROM chart_of_accounts "
                    "WHERE deleted_at IS NULL AND (lower(code)=lower(?) OR lower(name)=lower(?)) LIMIT 1",
                    (label, label),
                ).fetchone()
            except sqlite3.Error:
                found = None
                accounts.append({"id": 0, "code": label, "name": label})
                continue
            if found is None:
                return {
                    "error": f"{label} is not on the chart of accounts. The posted journal was not edited.",
                    "status": 400,
                }
            accounts.append({"id": int(found["id"]), "code": found["code"], "name": found["name"]})
        for index, (account, debit, credit) in enumerate(zip(accounts, (amount, 0), (0, amount)), start=1):
            line = {
                "journal_id": new_id, "account_id": account["id"], "account_code": account["code"],
                "account_name": account["name"], "debit": debit, "credit": credit,
                "memo": "Issue adjustment", "line_no": index,
            }
            use = [key for key in line if key in line_cols]
            db.execute(
                f"INSERT INTO journal_lines ({', '.join(use)}) VALUES ({', '.join('?' for _ in use)})",
                [line[key] for key in use],
            )
        after = db.execute("SELECT debit, credit FROM journal_lines WHERE journal_id=?", (journal_id,)).fetchall()
        if list(before) != list(after):
            return {"error": "The posted journal changed. The adjustment was rolled back.", "status": 500}
        return {"note": f"Adjusting journal {new_id} posted for {amount}. Journal {journal_id} was not edited."}
    plan = repair_fields(code)
    if plan.get("unsupported"):
        return {
            "error": "This issue is recorded, but a safe one-record correction is not available for it yet.",
            "status": 422,
        }
    return {"error": "Enter the missing value before this issue can be corrected.", "status": 400}
