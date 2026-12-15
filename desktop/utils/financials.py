"""One set of shop figures for the till and the web dashboard.

Sales are dated by sale_date, otherwise the created date.
Collections are dated by when the money was received.
Outstanding debt and inventory value are the current balances.
A repayment is not a new sale. A reversed repayment is not money collected.
Profit uses the FIFO cost recorded on the sale. Lines with no cost record
are reported as uncosted and are not given an invented profit.
"""
from __future__ import annotations

from datetime import datetime


def money(value) -> float:
    return round(float(value or 0), 2)


def repayment_method_totals(db, start: str, end: str) -> dict:
    """Later debt payments in the period, by method. The opening tender is excluded."""
    start = str(start or "")[:10]
    end = str(end or start)[:10]
    totals = {"cash": 0.0, "mpesa": 0.0, "card": 0.0, "bank": 0.0, "other": 0.0}
    try:
        rows = db.execute(
            """SELECT dp.amount, dp.payment_method
               FROM debt_payments dp
               WHERE COALESCE(dp.reversed,0)=0
                 AND COALESCE(dp.notes,'') NOT LIKE 'Initial payment%'
                 AND date(dp.created_at) BETWEEN ? AND ?""",
            (start, end),
        ).fetchall()
    except Exception:
        return totals
    from desktop.utils.payment_tenders import method_bucket
    for row in rows:
        amount = float((row["amount"] if hasattr(row, "keys") else row[0]) or 0)
        method = (row["payment_method"] if hasattr(row, "keys") else row[1]) or ""
        key = method_bucket(method)
        totals[key] = money(totals[key] + amount)
    return totals


def sale_day_sql(alias: str = "") -> str:
    prefix = f"{alias}." if alias else ""
    return f"COALESCE(NULLIF({prefix}sale_date,''), date({prefix}created_at))"


def voided_sale_return_excluded_sql(alias: str = "") -> str:
    """SQL condition that drops a return row whose original sale was voided (3.1.117).

    Voiding a part-returned sale takes the whole sale out of the books, so its
    earlier return must leave every sales total too. Before this a report
    still counted the minus return amount and fell below P&L. A return with
    no linked sale stays counted. Use with FROM sales (no alias) or an alias.
    """
    row = alias or "sales"
    return (
        f"NOT EXISTS (SELECT 1 FROM sales vs_ WHERE vs_.id = {row}.original_sale_id "
        f"AND lower(COALESCE({row}.status,'')) = 'return' "
        "AND lower(COALESCE(vs_.status,'')) IN ('void','voided'))"
    )


def compute_financials(db, start: str, end: str) -> dict:
    start = str(start or "")[:10]
    end = str(end or start)[:10]
    if end < start:
        start, end = end, start
    day = sale_day_sql()
    sales = [dict(row) for row in db.execute(
        f"""SELECT id, total, amount_paid, change_amount, payment_method,
                  payment_tenders, status, discount
           FROM sales
           WHERE {day} BETWEEN ? AND ?
             AND status IN ('completed', 'return')
             AND {voided_sale_return_excluded_sql()}""",
        (start, end),
    ).fetchall()]
    try:
        voided = [dict(row) for row in db.execute(
            f"""SELECT total FROM sales
                WHERE {day} BETWEEN ? AND ?
                  AND lower(COALESCE(status,'')) IN ('void', 'voided')""",
            (start, end),
        ).fetchall()]
    except Exception:
        voided = []
    from desktop.utils.payment_tenders import collected_from_sales
    tender = collected_from_sales(sales)
    total_sales = money(sum(float(row.get("total") or 0) for row in sales))
    completed_ids = [int(row["id"]) for row in sales if (row.get("status") or "") == "completed"]

    later_by_sale = {}
    later_in_period = []
    try:
        later_rows = db.execute(
            """SELECT di.sale_id, dp.amount, dp.payment_method, date(dp.created_at) AS paid_on
               FROM debt_payments dp
               JOIN debt_invoices di ON di.id = dp.invoice_id
               WHERE COALESCE(dp.reversed,0)=0
                 AND COALESCE(dp.notes,'') NOT LIKE 'Initial payment%'"""
        ).fetchall()
    except Exception:
        later_rows = []
    for row in later_rows:
        sale_id = row["sale_id"] if hasattr(row, "keys") else row[0]
        amount = float((row["amount"] if hasattr(row, "keys") else row[1]) or 0)
        method = (row["payment_method"] if hasattr(row, "keys") else row[2]) or ""
        paid_on = str((row["paid_on"] if hasattr(row, "keys") else row[3]) or "")[:10]
        if sale_id:
            later_by_sale.setdefault(int(sale_id), 0.0)
            later_by_sale[int(sale_id)] = money(later_by_sale[int(sale_id)] + amount)
        if start <= paid_on <= end:
            later_in_period.append((amount, method))

    paid_sales = 0.0
    new_credit = 0.0
    sale_paid = {}
    for row in sales:
        if (row.get("status") or "") != "completed":
            continue
        value = money(row.get("total"))
        if value <= 0:
            continue
        kept = money(collected_from_sales([row]).get("collected"))
        paid = money(min(value, kept + later_by_sale.get(int(row["id"]), 0.0)))
        sale_paid[int(row["id"])] = paid
        # Paid sales is the money taken on the sale. A later repayment is
        # debt_repayments, not another sale.
        opening = money(min(value, kept))
        paid_sales = money(paid_sales + opening)
        new_credit = money(new_credit + max(0.0, value - opening))
    for row in sales:
        if (row.get("status") or "") != "return":
            continue
        refunded = abs(float(row.get("amount_paid") if row.get("amount_paid") is not None else row.get("total") or 0))
        paid_sales = money(paid_sales - refunded)

    extra = repayment_method_totals(db, start, end)
    repayments = money(sum(extra.values()))
    collections = money(float(tender.get("collected") or 0) + repayments)
    for key, amount in extra.items():
        field = f"{key}_collected"
        tender[field] = money(float(tender.get(field) or 0) + amount)
    tender["collected"] = collections

    profit = _profit_allocation(db, start, end, sale_paid)
    expenses, expenses_known = _expenses(db, start, end)
    net = None
    if expenses_known and profit.get("uncosted_lines", 0) == 0:
        net = money(profit["gross_profit"] - expenses)
    elif expenses_known:
        net = None

    outstanding = _outstanding(db)
    inventory = _inventory(db)
    supplier = _supplier_figures(db, start, end)
    cash_on_hand = _ledger_balance(db, "1000")
    mpesa_on_hand = _ledger_balance(db, "1010")
    return {
        "period_start": start,
        "period_end": end,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "total_sales": total_sales,
        "paid_sales": paid_sales,
        "new_credit": new_credit,
        "total_collected": collections,
        "debt_repayments": repayments,
        "cash_collected": money(tender.get("cash_collected")),
        "mpesa_collected": money(tender.get("mpesa_collected")),
        "card_collected": money(tender.get("card_collected")),
        "bank_collected": money(tender.get("bank_collected")),
        "other_collected": money(tender.get("other_collected")),
        "gross_profit": profit["gross_profit"],
        "realized_gross_profit": profit["realized_gross_profit"],
        "unrealized_gross_profit": profit["unrealized_gross_profit"],
        "cogs": profit["cogs"],
        "uncosted_sales": profit["uncosted_revenue"],
        "uncosted_lines": profit["uncosted_lines"],
        "uncosted_units": profit.get("uncosted_units", 0),
        "uncosted_products": profit.get("uncosted_products", 0),
        "profit_note": profit["note"],
        "expenses": expenses,
        "expenses_known": expenses_known,
        "net_operating_result": net,
        "outstanding_debt": outstanding["total"],
        "customers_with_debt": outstanding["customers"],
        "overdue_debt": outstanding["overdue"],
        "supplier_outstanding": supplier["outstanding"],
        "supplier_overdue": supplier["overdue_amount"],
        "supplier_invoiced": supplier["invoiced_period"],
        "supplier_paid": supplier["paid_period"],
        "cash_on_hand": cash_on_hand,
        "mpesa_on_hand": mpesa_on_hand,
        "inventory_cost_value": inventory["cost_value"],
        "inventory_layered_quantity": inventory["layered_quantity"],
        "inventory_unlayered_units": inventory["unlayered_units"],
        "inventory_retail_value": inventory["retail_value"],
        "product_count": inventory["products"],
        "stock_units": inventory["units"],
        "low_stock": inventory["low_stock"],
        "out_of_stock": inventory["out_of_stock"],
        "completed_sale_count": len(completed_ids),
        "discounts": money(sum(
            float(row.get("discount") or 0) for row in sales
            if (row.get("status") or "") == "completed"
        )),
        "void_count": len(voided),
        "void_total": money(sum(float(row.get("total") or 0) for row in voided)),
        "definitions": {
            "total_sales": "Valid sales in the period, including credit. Repayments are not sales.",
            "paid_sales": "Money taken on those sales, after refunds. A later repayment is not a sale.",
            "total_collected": "Money received in the period, including repayments of older debts.",
            "outstanding_debt": "Current unpaid balances. This is not rebuilt for a past date.",
            "gross_profit": "Net sales minus the cost recorded when the goods were sold.",
        },
    }


def management_view(role: str) -> bool:
    return (role or "").strip().lower() in ("viewer", "manager", "admin", "superadmin")


def public_financials(figures: dict, role: str) -> dict:
    """Cashiers receive the day's sales total and nothing managerial."""
    if management_view(role):
        return figures
    return {
        "period_start": figures.get("period_start"),
        "period_end": figures.get("period_end"),
        "updated_at": figures.get("updated_at"),
        "total_sales": figures.get("total_sales"),
        "total_transactions": figures.get("completed_sale_count"),
        "cashier_scope": "one_day",
    }


def _profit_allocation(db, start: str, end: str, sale_paid: dict) -> dict:
    from desktop.utils.stock_layers import ensure_cost_layers
    try:
        ensure_cost_layers(db)
    except Exception:
        return {
            "gross_profit": 0.0, "realized_gross_profit": 0.0,
            "unrealized_gross_profit": 0.0, "cogs": 0.0,
            "uncosted_revenue": 0.0, "uncosted_lines": 0,
            "uncosted_units": 0.0, "uncosted_products": 0,
            "note": "Cost records are not available, so profit is not shown.",
        }
    day = sale_day_sql("s")
    try:
        rows = db.execute(
            f"""SELECT s.id, s.total, si.product_id, COALESCE(si.total,0),
                      COALESCE(si.quantity,0),
                      COALESCE(si.quantity,0) - COALESCE(si.returned_qty,0),
                      (SELECT COALESCE(SUM(u.quantity),0) FROM cost_layer_uses u
                       WHERE u.sale_id=si.sale_id AND u.product_id=si.product_id
                         AND COALESCE(u.reversed,0)=0),
                      (SELECT COALESCE(SUM(u.quantity * u.unit_cost),0) FROM cost_layer_uses u
                       WHERE u.sale_id=si.sale_id AND u.product_id=si.product_id
                         AND COALESCE(u.reversed,0)=0)
               FROM sale_items si
               JOIN sales s ON s.id=si.sale_id
               WHERE {day} BETWEEN ? AND ?
                 AND COALESCE(s.status,'completed')='completed'""",
            (start, end),
        ).fetchall()
    except Exception:
        rows = []
    parsed = []
    line_sums = {}
    for row in rows:
        sale_id = int(row[0])
        item = {
            "sale_id": sale_id,
            "sale_total": float(row[1] or 0),
            "product_id": row[2],
            "line_total": float(row[3] or 0),
            "quantity": float(row[4] or 0),
            "net_qty": float(row[5] or 0),
            "covered_qty": float(row[6] or 0),
            "cogs": float(row[7] or 0),
        }
        parsed.append(item)
        line_sums[sale_id] = line_sums.get(sale_id, 0.0) + item["line_total"]
    by_sale = {}
    uncosted = 0.0
    uncosted_units = 0.0
    uncosted_lines = 0
    products = set()
    seen_cost = set()
    for item in parsed:
        sale_id = item["sale_id"]
        product_id = item["product_id"]
        net_qty = item["net_qty"]
        bucket = by_sale.setdefault(
            sale_id, {
                "revenue": 0.0, "sale_total": item["sale_total"],
                "cogs": 0.0, "costed": False,
            },
        )
        if net_qty <= 0.0001 or item["quantity"] <= 0.0001:
            continue
        # An order discount lives on the sale total, not on each line total.
        # A return keeps the discounted share, so the remaining lines use the same share.
        lines_net = line_sums.get(sale_id) or 0.0
        factor = (item["sale_total"] / lines_net) if lines_net > 0.009 else 1.0
        scaled = item["line_total"] * net_qty / item["quantity"] * factor
        covered = min(item["covered_qty"], net_qty)
        gap = round(net_qty - covered, 4)
        if covered > 0.0001:
            bucket["revenue"] += scaled * covered / net_qty
            key = (sale_id, int(product_id or 0))
            if key not in seen_cost:
                seen_cost.add(key)
                bucket["cogs"] += item["cogs"]
            bucket["costed"] = True
        if gap > 0.0001:
            uncosted += scaled * gap / net_qty
            uncosted_lines += 1
            uncosted_units += gap
            if product_id:
                products.add(int(product_id))
    gross = realized = 0.0
    cogs_total = 0.0
    for sale_id, bucket in by_sale.items():
        if not bucket["costed"]:
            continue
        profit = money(bucket["revenue"] - bucket["cogs"])
        sale_total = money(bucket["sale_total"])
        paid = money(sale_paid.get(sale_id, 0.0))
        ratio = 0.0 if sale_total <= 0 else min(1.0, paid / sale_total)
        part = money(profit * ratio)
        gross = money(gross + profit)
        realized = money(realized + part)
        cogs_total = money(cogs_total + bucket["cogs"])
    unrealized = money(gross - realized)
    note = ""
    if uncosted_lines:
        product_word = "product" if len(products) == 1 else "products"
        note = (
            f"{uncosted_lines} sold line(s) have an incomplete cost, "
            f"so {money(uncosted):,.2f} of sales is left out of this profit. "
            f"{round(uncosted_units, 2):,.2f} units across {len(products)} {product_word} "
            f"still need a buying price."
        )
    return {
        "gross_profit": gross,
        "realized_gross_profit": realized,
        "unrealized_gross_profit": unrealized,
        "cogs": cogs_total,
        "uncosted_revenue": money(uncosted),
        "uncosted_lines": uncosted_lines,
        "uncosted_units": round(uncosted_units, 4),
        "uncosted_products": len(products),
        "note": note,
    }


def _ledger_balance(db, code: str) -> float:
    """Posted debits minus credits. Supplier payments and expenses reduce this."""
    try:
        row = db.execute(
            """SELECT COALESCE(SUM(jl.debit),0) - COALESCE(SUM(jl.credit),0)
               FROM journal_lines jl
               JOIN journal_entries je ON je.id=jl.journal_id
               WHERE jl.account_code=? AND je.status='posted'
                 AND je.deleted_at IS NULL""",
            (code,),
        ).fetchone()
    except Exception:
        return 0.0
    return money(row[0] if row else 0)


def _expenses(db, start: str, end: str):
    try:
        row = db.execute(
            """SELECT COALESCE(SUM(amount),0)
               FROM expense_entries
               WHERE deleted_at IS NULL
                 AND date(expense_date) BETWEEN date(?) AND date(?)""",
            (start, end),
        ).fetchone()
    except Exception:
        return None, False
    return money(row[0] if row else 0), True


def _supplier_figures(db, start: str, end: str) -> dict:
    try:
        from desktop.utils.supplier_payables import shop_summary
        data = shop_summary(db, start, end)
        return {
            "outstanding": money(data.get("outstanding")),
            "overdue_amount": money(data.get("overdue_amount")),
            "invoiced_period": money(data.get("invoiced_period")),
            "paid_period": money(data.get("paid_period")),
        }
    except Exception:
        return {
            "outstanding": 0.0, "overdue_amount": 0.0,
            "invoiced_period": 0.0, "paid_period": 0.0,
        }


def _outstanding(db) -> dict:
    try:
        total = db.execute(
            """SELECT COALESCE(SUM(balance),0), COUNT(DISTINCT customer_id)
               FROM debt_invoices
               WHERE status NOT IN ('paid','cancelled','written_off')
                 AND COALESCE(balance,0) > 0.009"""
        ).fetchone()
        overdue = db.execute(
            """SELECT COALESCE(SUM(balance),0)
               FROM debt_invoices
               WHERE status NOT IN ('paid','cancelled','written_off')
                 AND due_date IS NOT NULL AND due_date < date('now')"""
        ).fetchone()
    except Exception:
        return {"total": 0.0, "customers": 0, "overdue": 0.0}
    return {
        "total": money(total[0] if total else 0),
        "customers": int(total[1] if total else 0),
        "overdue": money(overdue[0] if overdue else 0),
    }


def _inventory(db) -> dict:
    cost_value = 0.0
    layered_qty = 0.0
    try:
        from desktop.utils.stock_layers import ensure_cost_layers
        ensure_cost_layers(db)
        row = db.execute(
            "SELECT COALESCE(SUM(remaining_qty),0), COALESCE(SUM(remaining_qty * unit_cost),0) "
            "FROM cost_layers"
        ).fetchone()
        layered_qty = float(row[0] if row else 0)
        cost_value = money(row[1] if row else 0)
    except Exception:
        cost_value = 0.0
    if cost_value <= 0:
        try:
            row = db.execute(
                """SELECT COALESCE(SUM(stock * COALESCE(cost_price,0)),0)
                   FROM products WHERE COALESCE(is_active,1)=1"""
            ).fetchone()
            cost_value = money(row[0] if row else 0)
        except Exception:
            cost_value = 0.0
    products = units = low = out = 0
    retail = 0.0
    try:
        stats = db.execute(
            """SELECT COUNT(*),
                      COALESCE(SUM(stock),0),
                      COALESCE(SUM(CASE
                          WHEN stock > 0 AND COALESCE(min_stock,0) > 0 AND stock <= min_stock
                          THEN 1 ELSE 0 END),0),
                      COALESCE(SUM(CASE WHEN stock <= 0 THEN 1 ELSE 0 END),0),
                      COALESCE(SUM(stock * COALESCE(price,0)),0)
               FROM products WHERE COALESCE(is_active,1)=1"""
        ).fetchone()
        products = int(stats[0] or 0)
        units = money(stats[1])
        low = int(stats[2] or 0)
        out = int(stats[3] or 0)
        retail = money(stats[4])
    except Exception:
        pass
    return {
        "cost_value": cost_value,
        "layered_quantity": round(layered_qty, 4),
        "unlayered_units": round(max(units - layered_qty, 0), 4),
        "retail_value": retail,
        "products": products,
        "units": units,
        "low_stock": low,
        "out_of_stock": out,
    }
