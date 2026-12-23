"""Books repairs that existing one-sale actions cannot do safely (3.1.120).

Two shop-wide jobs:

1. Completed sales that never received a journal. Accounting auto-posting
   started partway through a later day, so earlier receipts stayed out of
   cash, revenue, and cost. Each sale is posted on its own business day.
   Cost already recorded by a cost-correction journal is left on that
   journal. Closed months are skipped.

2. Cost-correction journals posted on the day a buying price was filled in,
   not on the sale day. The posted date is never edited. The original is
   reversed on its own date, then the same lines are posted on the sale day.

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


def _missing_sale_rows(db) -> list:
    if not {"sales", "journal_entries"} <= _tables(db):
        return []
    cols = _columns(db, "journal_entries")
    reversed_clause = "AND j.reversed_by_id IS NULL" if "reversed_by_id" in cols else ""
    deleted = "AND j.deleted_at IS NULL" if "deleted_at" in cols else ""
    return db.execute(
        f"""SELECT s.id, s.receipt_number, s.total, s.sale_date, s.status,
                   s.payment_method, s.amount_paid
            FROM sales s
            WHERE COALESCE(s.status, 'completed')='completed'
              AND ABS(COALESCE(s.total, 0)) > 0.009
              AND NOT EXISTS (
                SELECT 1 FROM journal_entries j
                WHERE j.source_module='sales'
                  AND (j.source_id=CAST(s.id AS TEXT) OR j.source_id LIKE CAST(s.id AS TEXT) || '#%')
                  AND j.entry_type IN ('sale', 'sale_unvoid')
                  AND j.status='posted' {deleted}
                  {reversed_clause}
              )
            ORDER BY COALESCE(s.sale_date, s.created_at), s.id"""
    ).fetchall()


def _voided_still_in_books(db) -> list:
    if not {"sales", "journal_entries"} <= _tables(db):
        return []
    cols = _columns(db, "journal_entries")
    reversed_clause = "AND j.reversed_by_id IS NULL" if "reversed_by_id" in cols else ""
    deleted = "AND j.deleted_at IS NULL" if "deleted_at" in cols else ""
    return db.execute(
        f"""SELECT s.id, s.receipt_number, s.total, s.sale_date, s.status
            FROM sales s
            WHERE s.status='voided'
              AND EXISTS (
                SELECT 1 FROM journal_entries j
                WHERE j.source_module='sales'
                  AND (j.source_id=CAST(s.id AS TEXT) OR j.source_id LIKE CAST(s.id AS TEXT) || '#%')
                  AND j.entry_type IN ('sale', 'sale_unvoid')
                  AND j.status='posted' {deleted}
                  {reversed_clause}
              )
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
    return {
        "success": True,
        "posted": posted,
        "reversed": reversed_n,
        "failed": failed,
        "skipped_closed": preview["skipped_closed"],
        "receipts": receipts,
        "errors": errors,
        "message": " ".join(parts),
    }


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


def refresh_issues(db, actor: str) -> None:
    try:
        from desktop.utils.business_issues import scan
        scan(db, actor or "system")
    except Exception:
        import logging
        logging.getLogger(__name__).warning("issue rescan after books repair skipped", exc_info=True)
