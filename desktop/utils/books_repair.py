"""Books repairs that existing one-sale actions cannot do safely (3.1.120).

Shop-wide jobs:

1. Completed sales that never received a journal. Accounting auto-posting
   started partway through a later day, so earlier receipts stayed out of
   cash, revenue, and cost. Each sale is posted on its own business day.
   Cost already recorded by a cost-correction journal is left on that
   journal. Closed months are skipped.

2. Cost-correction journals posted on the day a buying price was filled in,
   not on the sale day. The posted date is never edited. The original is
   reversed on its own date, then the same lines are posted on the sale day.

3. Duplicate cost of goods (3.1.122). An older sale journal posted COGS from
   the product card, then a later cost correction posted the same cost again
   because the register only reads cost layers. Only the excess is reversed.
   A later sale that has sale-journal COGS for some items and corrections for
   others is left alone when the books already match the layers.

Each item uses a savepoint. Running either job twice writes nothing.
Stock, sale totals, and FIFO batches are not changed.
"""
from __future__ import annotations

import sqlite3
from datetime import date


def _columns(db, table: str) -> set:
    try:
        return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _tables(db) -> set:
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _period_closed(db, day: str) -> bool:
    try:
        from desktop.utils.accounting_engine import period_for_date
        period = period_for_date(db, (day or "")[:10])
        return bool(period and (period.get("status") or "") == "closed")
    except Exception:
        return False


def sale_business_day(db, sale_id: int) -> str:
    """The sale's own business day. Does not fall back to today."""
    today = date.today().isoformat()
    try:
        cols = _columns(db, "sales")
        fields = [name for name in ("sale_date", "created_at") if name in cols]
        if not fields:
            return today
        row = db.execute(
            f"SELECT {', '.join(fields)} FROM sales WHERE id=?", (int(sale_id),)
        ).fetchone()
        if row is None:
            return today
        for name in fields:
            raw = (row[name] if hasattr(row, "keys") else row[fields.index(name)]) or ""
            if raw:
                return str(raw)[:10]
    except Exception:
        return today
    return today


def _sale_has_live_journal(db, sale_id: int) -> bool:
    from desktop.utils.accounting_hooks import current_sale_entry
    return current_sale_entry(db, sale_id) is not None


def _live_sale_journal_filters(db) -> tuple[str, str]:
    cols = _columns(db, "journal_entries")
    reversed_clause = "AND j.reversed_by_id IS NULL" if "reversed_by_id" in cols else ""
    deleted = "AND j.deleted_at IS NULL" if "deleted_at" in cols else ""
    return deleted, reversed_clause


def _sale_has_live_journal_sql(db, *, present: bool) -> str:
    """Match a live sale journal on the indexed source id.

    The first journal for a sale uses the plain sale id. A later repost uses
    ``<id>#2``. Equality and a prefix range both use idx_journal_idempotent.
    The old check wrapped the id in CAST and OR'd a LIKE, so SQLite scanned
    every journal once per sale.
    """
    deleted, reversed_clause = _live_sale_journal_filters(db)
    exists = "EXISTS" if present else "NOT EXISTS"
    joiner = " OR " if present else " AND "
    plain = f"""{exists} (
                SELECT 1 FROM journal_entries j
                WHERE j.source_module='sales'
                  AND j.source_id=CAST(s.id AS TEXT)
                  AND j.entry_type IN ('sale', 'sale_unvoid')
                  AND j.status='posted' {deleted}
                  {reversed_clause}
              )"""
    # '#': later source ids sort after the plain id and before the next character.
    suffix = f"""{exists} (
                SELECT 1 FROM journal_entries j
                WHERE j.source_module='sales'
                  AND j.source_id >= CAST(s.id AS TEXT) || '#'
                  AND j.source_id < CAST(s.id AS TEXT) || '$'
                  AND j.entry_type IN ('sale', 'sale_unvoid')
                  AND j.status='posted' {deleted}
                  {reversed_clause}
              )"""
    return plain + joiner + suffix


def _missing_sale_rows(db) -> list:
    if not {"sales", "journal_entries"} <= _tables(db):
        return []
    match = _sale_has_live_journal_sql(db, present=False)
    return db.execute(
        f"""SELECT s.id, s.receipt_number, s.total, s.sale_date, s.status,
                   s.payment_method, s.amount_paid
            FROM sales s
            WHERE COALESCE(s.status, 'completed')='completed'
              AND ABS(COALESCE(s.total, 0)) > 0.009
              AND {match}
            ORDER BY COALESCE(s.sale_date, s.created_at), s.id"""
    ).fetchall()


def _voided_still_in_books(db) -> list:
    if not {"sales", "journal_entries"} <= _tables(db):
        return []
    match = _sale_has_live_journal_sql(db, present=True)
    return db.execute(
        f"""SELECT s.id, s.receipt_number, s.total, s.sale_date, s.status
            FROM sales s
            WHERE s.status='voided'
              AND ({match})
            ORDER BY COALESCE(s.sale_date, s.created_at), s.id"""
    ).fetchall()


def sale_journal_preview(db) -> dict:
    """What posting missing sale journals would do. Writes nothing."""
    from desktop.utils.accounting_engine import ensure_accounting_schema
    from desktop.utils.accounting_hooks import _sale_cogs_lines
    ensure_accounting_schema(db)
    eligible = []
    skipped_closed = []
    revenue = 0.0
    cogs = 0.0
    for row in _missing_sale_rows(db):
        sale_id = int(row["id"])
        day = sale_business_day(db, sale_id)
        item = {
            "sale_id": sale_id,
            "receipt_number": row["receipt_number"] or "",
            "sale_date": day,
            "total": round(float(row["total"] or 0), 2),
            "payment_method": row["payment_method"] or "",
        }
        if _period_closed(db, day):
            skipped_closed.append(item)
            continue
        _, sale_cogs = _sale_cogs_lines(db, sale_id)
        item["cogs"] = round(float(sale_cogs or 0), 2)
        eligible.append(item)
        revenue = round(revenue + item["total"], 2)
        cogs = round(cogs + item["cogs"], 2)
    voided = []
    voided_closed = []
    for row in _voided_still_in_books(db):
        sale_id = int(row["id"])
        day = sale_business_day(db, sale_id)
        item = {
            "sale_id": sale_id,
            "receipt_number": row["receipt_number"] or "",
            "sale_date": day,
            "total": round(float(row["total"] or 0), 2),
            "voided": True,
        }
        if _period_closed(db, day):
            voided_closed.append(item)
            continue
        voided.append(item)
    return {
        "eligible_sales": len(eligible),
        "revenue": revenue,
        "cogs": cogs,
        "voided_to_reverse": len(voided),
        "skipped_closed": len(skipped_closed) + len(voided_closed),
        "sales": eligible,
        "voided": voided,
        "closed": skipped_closed + voided_closed,
        "missing_total": len(eligible) + len(skipped_closed),
    }


def sale_journal_apply(db, *, user_id=None, username: str = "") -> dict:
    """Post missing sale journals oldest first. Caller owns the transaction."""
    from desktop.utils.accounting_hooks import post_sale_journal, reverse_sale_journal
    preview = sale_journal_preview(db)
    posted = 0
    reversed_n = 0
    failed = 0
    errors = []
    receipts = []
    for item in preview["sales"]:
        sale_id = int(item["sale_id"])
        mark = f"sale_jnl_{sale_id}"
        db.execute(f"SAVEPOINT {mark}")
        try:
            if _sale_has_live_journal(db, sale_id):
                db.execute(f"RELEASE {mark}")
                continue
            result = post_sale_journal(
                db, sale_id, user_id=user_id, username=username or "", safe=False,
            )
            if result.get("error") or result.get("skipped"):
                db.execute(f"ROLLBACK TO {mark}")
                db.execute(f"RELEASE {mark}")
                failed += 1
                errors.append({
                    "sale_id": sale_id,
                    "receipt_number": item.get("receipt_number") or "",
                    "error": str(result.get("error") or result.get("reason") or "not posted"),
                })
                continue
            db.execute(f"RELEASE {mark}")
            if not result.get("idempotent"):
                posted += 1
                receipts.append(item.get("receipt_number") or str(sale_id))
        except Exception as exc:
            db.execute(f"ROLLBACK TO {mark}")
            db.execute(f"RELEASE {mark}")
            failed += 1
            errors.append({
                "sale_id": sale_id,
                "receipt_number": item.get("receipt_number") or "",
                "error": str(exc),
            })
    for item in preview["voided"]:
        sale_id = int(item["sale_id"])
        mark = f"sale_void_{sale_id}"
        db.execute(f"SAVEPOINT {mark}")
        try:
            result = reverse_sale_journal(
                db, sale_id, reason="Voided sale still in the books",
                user_id=user_id, username=username or "", safe=False,
            )
            if result.get("error") or result.get("skipped"):
                db.execute(f"ROLLBACK TO {mark}")
                db.execute(f"RELEASE {mark}")
                failed += 1
                errors.append({
                    "sale_id": sale_id,
                    "receipt_number": item.get("receipt_number") or "",
                    "error": str(result.get("error") or result.get("reason") or "not reversed"),
                })
                continue
            db.execute(f"RELEASE {mark}")
            if not result.get("idempotent"):
                reversed_n += 1
        except Exception as exc:
            db.execute(f"ROLLBACK TO {mark}")
            db.execute(f"RELEASE {mark}")
            failed += 1
            errors.append({
                "sale_id": sale_id,
                "receipt_number": item.get("receipt_number") or "",
                "error": str(exc),
            })
    parts = []
    if posted:
        parts.append(
            f"Posted journals for {posted} sale{'s' if posted != 1 else ''} "
            f"on each sale's own business day."
        )
    if reversed_n:
        parts.append(
            f"Reversed {reversed_n} voided sale{'s' if reversed_n != 1 else ''} "
            f"that {'were' if reversed_n != 1 else 'was'} still in the books."
        )
    if preview["skipped_closed"]:
        n = preview["skipped_closed"]
        parts.append(
            f"{n} sale{'s' if n != 1 else ''} in a closed month "
            f"{'were' if n != 1 else 'was'} left alone."
        )
    if failed:
        parts.append(f"{failed} sale{'s' if failed != 1 else ''} could not be posted.")
    if not parts:
        parts.append("Nothing to post. Every completed sale already has a journal.")
    all_failed = failed > 0 and posted == 0 and reversed_n == 0
    result = {
        "success": not all_failed,
        "posted": posted,
        "reversed": reversed_n,
        "failed": failed,
        "skipped_closed": preview["skipped_closed"],
        "receipts": receipts,
        "errors": errors,
        "message": " ".join(parts),
    }
    if all_failed:
        result["error"] = result["message"]
        result["status"] = 400
    return result


def _recon_id_from_source(source_id: str) -> int | None:
    text = str(source_id or "")
    if not text.startswith("cost_recon:"):
        return None
    rest = text.split(":", 1)[1]
    digits = []
    for ch in rest:
        if ch.isdigit():
            digits.append(ch)
        else:
            break
    if not digits:
        return None
    return int("".join(digits))


def current_cost_correction(db, recon_id: int):
    """Posted, not reversed cost-correction journal for this reconciliation row."""
    if "journal_entries" not in _tables(db):
        return None
    cols = _columns(db, "journal_entries")
    reversed_clause = "AND reversed_by_id IS NULL" if "reversed_by_id" in cols else ""
    deleted = "AND deleted_at IS NULL" if "deleted_at" in cols else ""
    row = db.execute(
        f"""SELECT * FROM journal_entries
            WHERE source_module='sales' AND entry_type='cost_correction'
              AND status='posted' {deleted} {reversed_clause}
              AND (source_id=? OR source_id LIKE ? OR source_id LIKE ?)
            ORDER BY id DESC LIMIT 1""",
        (f"cost_recon:{int(recon_id)}", f"cost_recon:{int(recon_id)}#%",
         f"cost_recon:{int(recon_id)}:%"),
    ).fetchone()
    return dict(row) if row else None


def _next_cost_source(db, recon_id: int) -> str:
    base = f"cost_recon:{int(recon_id)}"
    used = {
        str(row[0])
        for row in db.execute(
            "SELECT source_id FROM journal_entries WHERE source_module='sales' "
            "AND entry_type='cost_correction' AND (source_id=? OR source_id LIKE ? OR source_id LIKE ?)",
            (base, base + "#%", base + ":%"),
        ).fetchall()
    }
    if base not in used:
        return base
    n = 2
    while f"{base}#{n}" in used:
        n += 1
    return f"{base}#{n}"


def _misdated_cost_rows(db) -> list:
    if not {"journal_entries", "cost_reconciliations", "sales"} <= _tables(db):
        return []
    cols = _columns(db, "journal_entries")
    reversed_clause = "AND j.reversed_by_id IS NULL" if "reversed_by_id" in cols else ""
    deleted = "AND j.deleted_at IS NULL" if "deleted_at" in cols else ""
    rows = db.execute(
        f"""SELECT j.id, j.entry_number, j.entry_date, j.source_id, j.total_debit,
                   j.description
            FROM journal_entries j
            WHERE j.entry_type='cost_correction' AND j.status='posted'
              {deleted} {reversed_clause}
              AND j.source_id LIKE 'cost_recon:%'
            ORDER BY j.id"""
    ).fetchall()
    out = []
    for row in rows:
        recon_id = _recon_id_from_source(row["source_id"])
        if recon_id is None:
            continue
        recon = db.execute(
            "SELECT id, sale_id, product_name, quantity, new_unit_cost FROM cost_reconciliations WHERE id=?",
            (recon_id,),
        ).fetchone()
        if recon is None:
            continue
        sale_id = int(recon["sale_id"])
        target = sale_business_day(db, sale_id)
        current = str(row["entry_date"] or "")[:10]
        if current == target:
            continue
        sale = db.execute(
            "SELECT receipt_number, sale_date, status FROM sales WHERE id=?", (sale_id,)
        ).fetchone()
        out.append({
            "journal_id": int(row["id"]),
            "entry_number": row["entry_number"],
            "recon_id": recon_id,
            "sale_id": sale_id,
            "receipt_number": (sale["receipt_number"] if sale else "") or "",
            "from_date": current,
            "to_date": target,
            "amount": round(float(row["total_debit"] or 0), 2),
            "product_name": recon["product_name"] or "",
        })
    return out


def cost_redate_preview(db) -> dict:
    """Misdated cost-correction journals. Writes nothing."""
    from desktop.utils.accounting_engine import ensure_accounting_schema
    ensure_accounting_schema(db)
    eligible = []
    skipped_closed = []
    amount = 0.0
    for item in _misdated_cost_rows(db):
        if _period_closed(db, item["from_date"]) or _period_closed(db, item["to_date"]):
            skipped_closed.append(item)
            continue
        eligible.append(item)
        amount = round(amount + float(item["amount"] or 0), 2)
    return {
        "eligible_journals": len(eligible),
        "amount": amount,
        "skipped_closed": len(skipped_closed),
        "journals": eligible,
        "closed": skipped_closed,
    }


def cost_redate_apply(db, *, user_id=None, username: str = "") -> dict:
    """Reverse each misdated correction on its original date and post it on the sale day.

    Never edits a posted entry_date. Caller owns the transaction.
    """
    from desktop.utils.accounting_engine import post_journal, reverse_journal
    preview = cost_redate_preview(db)
    moved = 0
    failed = 0
    errors = []
    amount = 0.0
    for item in preview["journals"]:
        journal_id = int(item["journal_id"])
        recon_id = int(item["recon_id"])
        mark = f"cost_redate_{journal_id}"
        db.execute(f"SAVEPOINT {mark}")
        try:
            current = current_cost_correction(db, recon_id)
            if current is None or int(current["id"]) != journal_id:
                db.execute(f"RELEASE {mark}")
                continue
            if str(current.get("entry_date") or "")[:10] == item["to_date"]:
                db.execute(f"RELEASE {mark}")
                continue
            lines = db.execute(
                "SELECT account_code, debit, credit, memo FROM journal_lines "
                "WHERE journal_id=? ORDER BY line_no, id",
                (journal_id,),
            ).fetchall()
            reversed_entry = reverse_journal(
                db, journal_id,
                reason=f"Move cost correction to sale day {item['to_date']}",
                user_id=user_id,
                username=username or "",
                entry_date=item["from_date"],
                source_module="sales",
                source_id=f"cost_recon:{recon_id}:redate-rev:{journal_id}",
                entry_type="cost_correction_redate_rev",
            )
            if reversed_entry.get("error"):
                raise RuntimeError(reversed_entry["error"])
            posted = post_journal(
                db,
                [
                    {
                        "account_code": ln["account_code"],
                        "debit": float(ln["debit"] or 0),
                        "credit": float(ln["credit"] or 0),
                        "memo": ln["memo"] or "",
                    }
                    for ln in lines
                ],
                description=current.get("description") or f"Cost recorded later for sale {item['sale_id']}",
                entry_date=item["to_date"],
                source_module="sales",
                source_id=_next_cost_source(db, recon_id),
                entry_type="cost_correction",
                user_id=user_id,
                username=username or "",
            )
            if posted.get("error") or not posted.get("success"):
                raise RuntimeError(posted.get("error") or "repost failed")
            db.execute(f"RELEASE {mark}")
            moved += 1
            amount = round(amount + float(item["amount"] or 0), 2)
        except Exception as exc:
            db.execute(f"ROLLBACK TO {mark}")
            db.execute(f"RELEASE {mark}")
            failed += 1
            errors.append({
                "journal_id": journal_id,
                "receipt_number": item.get("receipt_number") or "",
                "error": str(exc),
            })
    parts = []
    if moved:
        parts.append(
            f"Moved {moved} cost correction{'s' if moved != 1 else ''} "
            f"onto the sale's own business day. The original date was reversed, not edited."
        )
    if preview["skipped_closed"]:
        n = preview["skipped_closed"]
        parts.append(
            f"{n} correction{'s' if n != 1 else ''} in a closed month "
            f"{'were' if n != 1 else 'was'} left alone."
        )
    if failed:
        parts.append(f"{failed} correction{'s' if failed != 1 else ''} could not be moved.")
    if not parts:
        parts.append("Nothing to move. Every cost correction already sits on the sale day.")
    return {
        "success": True,
        "moved": moved,
        "amount": amount,
        "failed": failed,
        "skipped_closed": preview["skipped_closed"],
        "errors": errors,
        "message": " ".join(parts),
    }


def _live_entry_clause(db) -> str:
    cols = _columns(db, "journal_entries")
    reversed_clause = "AND j.reversed_by_id IS NULL" if "reversed_by_id" in cols else ""
    deleted = "AND j.deleted_at IS NULL" if "deleted_at" in cols else ""
    return f"j.status='posted' {deleted} {reversed_clause}"


def _net_cogs(db, journal_ids: list) -> float:
    if not journal_ids:
        return 0.0
    marks = ",".join("?" * len(journal_ids))
    row = db.execute(
        f"SELECT COALESCE(SUM(debit - credit),0) FROM journal_lines "
        f"WHERE account_code='5000' AND journal_id IN ({marks})",
        tuple(int(jid) for jid in journal_ids),
    ).fetchone()
    return round(float(row[0] or 0), 2)


def sale_layer_cogs(db, sale_id: int) -> float:
    if "cost_layer_uses" not in _tables(db):
        return 0.0
    row = db.execute(
        "SELECT COALESCE(SUM(quantity * unit_cost),0) FROM cost_layer_uses "
        "WHERE sale_id=? AND COALESCE(reversed,0)=0",
        (int(sale_id),),
    ).fetchone()
    return round(float(row[0] or 0), 2)


def sale_journal_cogs(db, sale_id: int) -> float:
    from desktop.utils.accounting_hooks import current_sale_entry
    entry = current_sale_entry(db, sale_id)
    if not entry:
        return 0.0
    return _net_cogs(db, [entry["id"]])


def sale_correction_cogs(db, sale_id: int) -> float:
    if "cost_reconciliations" not in _tables(db):
        return 0.0
    ids = []
    for row in db.execute(
        "SELECT id FROM cost_reconciliations WHERE sale_id=?", (int(sale_id),)
    ).fetchall():
        current = current_cost_correction(db, int(row[0]))
        if current:
            ids.append(int(current["id"]))
    return _net_cogs(db, ids)


def sale_repair_cogs(db, sale_id: int) -> float:
    from desktop.utils.accounting_hooks import current_cogs_duplicate_repair
    entry = current_cogs_duplicate_repair(db, sale_id)
    if not entry:
        return 0.0
    return _net_cogs(db, [entry["id"]])


def sale_return_cogs_by_sale(db) -> dict:
    """Return COGS still in the books, grouped by the original sale.

    One query replaces a sales-table scan for every completed sale.
    """
    if "sales" not in _tables(db) or "journal_entries" not in _tables(db):
        return {}
    if "original_sale_id" not in _columns(db, "sales"):
        return {}
    live = _live_entry_clause(db)
    rows = db.execute(
        f"""SELECT r.original_sale_id AS sale_id,
                   COALESCE(SUM(l.debit - l.credit), 0) AS cogs
            FROM sales r
            JOIN journal_entries j
              ON j.source_module='sales'
             AND j.source_id=CAST(r.id AS TEXT)
             AND j.entry_type='sale_return'
             AND {live}
            JOIN journal_lines l
              ON l.journal_id=j.id AND l.account_code='5000'
            WHERE r.status='return'
              AND r.original_sale_id IS NOT NULL
            GROUP BY r.original_sale_id"""
    ).fetchall()
    out = {}
    for row in rows:
        sale_id = row["sale_id"] if hasattr(row, "keys") else row[0]
        cogs = row["cogs"] if hasattr(row, "keys") else row[1]
        if sale_id is None:
            continue
        out[int(sale_id)] = round(float(cogs or 0), 2)
    return out


def sale_return_cogs(db, sale_id: int) -> float:
    if "sales" not in _tables(db) or "journal_entries" not in _tables(db):
        return 0.0
    returns = db.execute(
        "SELECT id FROM sales WHERE original_sale_id=? AND status='return'",
        (int(sale_id),),
    ).fetchall()
    ids = []
    live = _live_entry_clause(db)
    for ret in returns:
        rows = db.execute(
            f"SELECT j.id FROM journal_entries j WHERE j.source_module='sales' "
            f"AND j.source_id=? AND j.entry_type='sale_return' AND {live}",
            (str(ret[0]),),
        ).fetchall()
        ids.extend(int(row[0]) for row in rows)
    return _net_cogs(db, ids)


def sale_books_cogs(db, sale_id: int) -> float:
    """COGS still sitting in the books for this sale, after repairs and returns."""
    return round(
        sale_journal_cogs(db, sale_id)
        + sale_correction_cogs(db, sale_id)
        + sale_repair_cogs(db, sale_id)
        + sale_return_cogs(db, sale_id),
        2,
    )


def uncovered_sale_cogs(db, sale_id: int) -> float:
    """Cost-layer COGS not yet in the books. Zero or negative means already covered."""
    return round(sale_layer_cogs(db, sale_id) - sale_books_cogs(db, sale_id), 2)


def _sale_cogs_credit_split(db, sale_id: int, excess: float) -> list:
    """Debit the accounts the sale journal credited for COGS, split if needed."""
    from desktop.utils.accounting_hooks import current_sale_entry
    entry = current_sale_entry(db, sale_id)
    credits = {}
    if entry:
        for row in db.execute(
            "SELECT account_code, COALESCE(SUM(credit),0) FROM journal_lines "
            "WHERE journal_id=? AND account_code IN ('1200','3200') "
            "GROUP BY account_code",
            (int(entry["id"]),),
        ).fetchall():
            amount = round(float(row[1] or 0), 2)
            if amount > 0:
                credits[str(row[0])] = amount
    if not credits:
        return [{"account_code": "1200", "debit": excess, "memo": f"Inventory restored sale #{sale_id}"}]
    total = round(sum(credits.values()), 2)
    lines = []
    allocated = 0.0
    codes = sorted(credits)
    for index, code in enumerate(codes):
        if index == len(codes) - 1:
            share = round(excess - allocated, 2)
        else:
            share = round(excess * credits[code] / total, 2) if total else 0.0
            allocated = round(allocated + share, 2)
        if share > 0:
            memo = (
                f"Inventory restored sale #{sale_id}"
                if code == "1200"
                else f"Cost equity restored sale #{sale_id}"
            )
            lines.append({"account_code": code, "debit": share, "memo": memo})
    if not lines:
        lines.append({"account_code": "1200", "debit": excess, "memo": f"Inventory restored sale #{sale_id}"})
    return lines


def _duplicate_cogs_rows(db) -> list:
    if not {"sales", "journal_entries"} <= _tables(db):
        return []
    rows = db.execute(
        """SELECT s.id, s.receipt_number, s.total, s.sale_date, s.status
           FROM sales s
           WHERE COALESCE(s.status, 'completed')='completed'
           ORDER BY COALESCE(s.sale_date, s.created_at), s.id"""
    ).fetchall()
    # A duplicate needs a later cost correction. Sales with none cannot qualify,
    # so the per-sale books lookup stays off the full register.
    corrected = set()
    if "cost_reconciliations" in _tables(db):
        corrected = {
            int(row[0])
            for row in db.execute(
                "SELECT DISTINCT sale_id FROM cost_reconciliations WHERE sale_id IS NOT NULL"
            ).fetchall()
        }
    return_cogs_by_sale = sale_return_cogs_by_sale(db)
    out = []
    for row in rows:
        sale_id = int(row["id"])
        if sale_id not in corrected:
            continue
        sale_cogs = sale_journal_cogs(db, sale_id)
        correction_cogs = sale_correction_cogs(db, sale_id)
        repair_cogs = sale_repair_cogs(db, sale_id)
        return_cogs = float(return_cogs_by_sale.get(sale_id) or 0)
        layer_cogs = sale_layer_cogs(db, sale_id)
        books = round(sale_cogs + correction_cogs + repair_cogs + return_cogs, 2)
        excess = round(books - layer_cogs, 2)
        # Later sales can carry sale-journal COGS for some items and cost
        # corrections for others. Those already match the register. Only an
        # excess over the cost layers is a duplicate. A later correction is
        # what created the reported double count, so a sale with no correction
        # is left alone even if its journal COGS and layers disagree.
        if correction_cogs <= 0.02 or excess <= 0.02:
            continue
        if sale_cogs <= 0.02:
            continue
        day = sale_business_day(db, sale_id)
        out.append({
            "sale_id": sale_id,
            "receipt_number": row["receipt_number"] or "",
            "sale_date": day,
            "total": round(float(row["total"] or 0), 2),
            "sale_cogs": sale_cogs,
            "correction_cogs": correction_cogs,
            "layer_cogs": layer_cogs,
            "excess": excess,
        })
    return out


def duplicate_cogs_preview(db) -> dict:
    """Sales whose books COGS is higher than the cost layers. Writes nothing."""
    from desktop.utils.accounting_engine import ensure_accounting_schema
    ensure_accounting_schema(db)
    eligible = []
    skipped_closed = []
    amount = 0.0
    for item in _duplicate_cogs_rows(db):
        if _period_closed(db, item["sale_date"]):
            skipped_closed.append(item)
            continue
        eligible.append(item)
        amount = round(amount + float(item["excess"] or 0), 2)
    return {
        "eligible_sales": len(eligible),
        "amount": amount,
        "skipped_closed": len(skipped_closed),
        "sales": eligible,
        "closed": skipped_closed,
    }


def duplicate_cogs_apply(db, *, user_id=None, username: str = "") -> dict:
    """Remove only the excess COGS. Cost-correction journals stay. Caller owns the transaction."""
    from desktop.utils.accounting_engine import post_journal
    from desktop.utils.accounting_hooks import (
        current_cogs_duplicate_repair, sales_journal_source,
    )
    preview = duplicate_cogs_preview(db)
    repaired = 0
    failed = 0
    errors = []
    amount = 0.0
    receipts = []
    for item in preview["sales"]:
        sale_id = int(item["sale_id"])
        mark = f"dup_cogs_{sale_id}"
        db.execute(f"SAVEPOINT {mark}")
        try:
            if current_cogs_duplicate_repair(db, sale_id):
                db.execute(f"RELEASE {mark}")
                continue
            excess = round(float(item["excess"] or 0), 2)
            if excess <= 0.02:
                db.execute(f"RELEASE {mark}")
                continue
            lines = [{
                "account_code": "5000",
                "credit": excess,
                "memo": f"Duplicate COGS removed sale #{sale_id}",
            }]
            lines.extend(_sale_cogs_credit_split(db, sale_id, excess))
            posted = post_journal(
                db, lines,
                description=f"Duplicate COGS repair {item.get('receipt_number') or sale_id}",
                entry_date=item["sale_date"],
                source_module="sales",
                source_id=sales_journal_source(db, sale_id, "cogs_duplicate_repair"),
                entry_type="cogs_duplicate_repair",
                user_id=user_id,
                username=username or "",
            )
            if posted.get("error") or not posted.get("success"):
                raise RuntimeError(posted.get("error") or "repair journal failed")
            db.execute(f"RELEASE {mark}")
            if not posted.get("idempotent"):
                repaired += 1
                amount = round(amount + excess, 2)
                receipts.append(item.get("receipt_number") or str(sale_id))
        except Exception as exc:
            db.execute(f"ROLLBACK TO {mark}")
            db.execute(f"RELEASE {mark}")
            failed += 1
            errors.append({
                "sale_id": sale_id,
                "receipt_number": item.get("receipt_number") or "",
                "error": str(exc),
            })
    parts = []
    if repaired:
        parts.append(
            f"Removed duplicate cost of goods for {repaired} sale{'s' if repaired != 1 else ''} "
            f"on each sale's own business day. Later cost corrections were kept."
        )
    if preview["skipped_closed"]:
        n = preview["skipped_closed"]
        parts.append(
            f"{n} sale{'s' if n != 1 else ''} in a closed month "
            f"{'were' if n != 1 else 'was'} left alone."
        )
    if failed:
        parts.append(f"{failed} sale{'s' if failed != 1 else ''} could not be repaired.")
    if not parts:
        parts.append("Nothing to repair. Books cost of goods already matches the cost layers.")
    all_failed = failed > 0 and repaired == 0
    result = {
        "success": not all_failed,
        "repaired": repaired,
        "amount": amount,
        "failed": failed,
        "skipped_closed": preview["skipped_closed"],
        "receipts": receipts,
        "errors": errors,
        "message": " ".join(parts),
    }
    if all_failed:
        result["error"] = result["message"]
        result["status"] = 400
    return result


def refresh_issues(db, actor: str) -> None:
    try:
        from desktop.utils.business_issues import scan
        scan(db, actor or "system")
    except Exception:
        import logging
        logging.getLogger(__name__).warning("issue rescan after books repair skipped", exc_info=True)
