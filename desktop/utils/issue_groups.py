"""Issues grouped by product.

The scanner records one issue per receipt, per sale line or per batch. That is
the right unit for detecting a fault, but it is the wrong unit for fixing one:
a missing cost on one product shows up once for every receipt that sold it.

This module groups those records by product without changing them. Nothing here
creates, deletes or re-fingerprints a stored issue, so dismiss, snooze, history
and the one-issue repair keep working exactly as before. The group view is a
read of the same rows plus live receipt and batch facts, and the group repair
is a loop over the same single-issue repair inside one transaction.

Batches: a line is tied to a batch only when a batch really caused or holds the
problem. Sold units that had no batch to cost against belong to "No batch".
Fixing them records a one-off cost batch that is used up by that receipt, so
real stock batches, FIFO order and the product card are not changed.
"""
from __future__ import annotations

import sqlite3
from datetime import date

from desktop.utils.business_issues import (
    SEVERITY_RANK,
    _BY_CODE,
    can_manage,
    can_see,
    dismiss_issue,
    list_issues,
    scan,
    snooze_issue,
)
from desktop.utils.issue_repairs import repair_fields, repair_issue, uncosted_gaps

# Rules whose stored issues can be attributed to one product.
PRODUCT_RULES = (
    "SALE-UNCOSTED", "FIFO-SKIPPED", "RETURN-OVER",
    "BATCH-NO-COST", "BATCH-EXPIRED", "BATCH-NEAR-EXPIRY",
    "INV-NO-BUYING-PRICE", "INV-NEGATIVE-COST", "INV-SELL-BELOW-COST",
    "INV-NEGATIVE-STOCK", "INV-LOW-MARGIN", "INV-LAYER-GAP",
)

PROBLEM_TEXT = {
    "SALE-UNCOSTED": (
        "Sold with no buying cost",
        "{units:g} unit(s) on {receipts} receipt(s) were sold when no batch had stock to cost them against, "
        "so their profit is unknown. Enter the real buying price once and every receipt below is costed.",
    ),
    "FIFO-SKIPPED": (
        "Sold from a newer batch while an older one had stock",
        "{units:g} unit(s) on {receipts} receipt(s) were costed from a newer batch although an older batch "
        "still had stock. Moving them back restores first in, first out costing.",
    ),
    "RETURN-OVER": (
        "Returned more than was sold",
        "{receipts} receipt line(s) record more units returned than were sold ({units:g} too many in total).",
    ),
    "BATCH-NO-COST": (
        "Batch has no buying price",
        "{batches} batch(es) hold {units:g} unit(s) with no buying price. Set each batch's own price. "
        "The product card and the other batches are not changed.",
    ),
    "BATCH-EXPIRED": (
        "Expired batch still in stock",
        "{batches} expired batch(es) still hold {units:g} unit(s). Only those batches are written off.",
    ),
    "BATCH-NEAR-EXPIRY": (
        "Batch close to expiry",
        "{batches} batch(es) holding {units:g} unit(s) expire within seven days.",
    ),
    "INV-NO-BUYING-PRICE": ("No buying price on the product", "The product card has no buying price above zero."),
    "INV-NEGATIVE-COST": ("Negative buying price", "The product card stores a buying price below zero."),
    "INV-SELL-BELOW-COST": ("Priced below its buying price", "The shelf price is lower than the buying price."),
    "INV-NEGATIVE-STOCK": ("Negative stock", "Recorded stock is below zero."),
    "INV-LOW-MARGIN": ("Very small margin", "The shelf margin is under five percent."),
    "INV-LAYER-GAP": ("Stock and batches differ", "The quantity on hand and the remaining batches do not match."),
}

VALUE_LABEL = {
    "SALE-UNCOSTED": "Sales value with no cost",
    "FIFO-SKIPPED": "Cost difference against the older batch",
    "RETURN-OVER": "Value of the extra returned units",
    "BATCH-NO-COST": "Selling value of stock with no cost",
    "BATCH-EXPIRED": "Cost of the expired stock",
    "BATCH-NEAR-EXPIRY": "Cost of the stock near expiry",
}

# What a whole-product fix needs, and whether one receipt can be overridden.
BULK = {
    "SALE-UNCOSTED": {
        "fields": ["unit_cost", "reason"],
        "override": "unit_cost",
        "level": "line",
        "label": "Enter the real buying price once. Every receipt listed is costed with it. Change one receipt's price to override it.",
    },
    "FIFO-SKIPPED": {
        "fields": ["confirm"],
        "override": None,
        "level": "line",
        "label": "Move every listed sale back onto the older batch that still had stock. A sale is skipped if that batch no longer has enough.",
    },
    "RETURN-OVER": {
        "fields": ["confirm"],
        "override": "returned_qty",
        "level": "line",
        "label": "Cap each returned quantity at the quantity sold, or enter the true returned quantity for one line.",
    },
    "BATCH-NO-COST": {
        "fields": ["unit_cost"],
        "override": "unit_cost",
        "level": "batch",
        "label": "Set a buying price for these batches. Give one batch its own price to override. Each batch is changed on its own.",
    },
    "BATCH-EXPIRED": {
        "fields": ["reason"],
        "override": None,
        "level": "batch",
        "label": "Write off the expired batches only. A reason is required.",
    },
}


def _cols(db, table: str) -> set:
    try:
        return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _num(value, default=0.0) -> float:
    try:
        return float(value if value is not None else default)
    except (TypeError, ValueError):
        return float(default)


def _row_get(row, key, default=None):
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


class _Facts:
    """Cached live facts about batches, products and receipt lines."""

    def __init__(self, db):
        self.db = db
        self.tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.layer_cols = _cols(db, "cost_layers") if "cost_layers" in self.tables else set()
        self._layers = {}
        self._products = {}
        self._lines = {}
        try:
            from desktop.utils.shop_time import shop_today
            self.today = shop_today()
        except Exception:  # pragma: no cover - shop_time is always present in the app
            self.today = date.today()

    def product(self, product_id: int) -> dict:
        pid = int(product_id)
        if pid not in self._products:
            row = None
            if "products" in self.tables:
                row = self.db.execute(
                    "SELECT id, name, sku, price, cost_price, stock, unit FROM products WHERE id=?",
                    (pid,),
                ).fetchone()
            self._products[pid] = {
                "product_id": pid,
                "name": (row["name"] if row else None) or f"Product {pid}",
                "sku": (row["sku"] if row else "") or "",
                "price": _num(row["price"]) if row else 0.0,
                "cost_price": None if (not row or row["cost_price"] is None) else _num(row["cost_price"]),
                "stock": _num(row["stock"]) if row else 0.0,
                "unit": (row["unit"] if row else "") or "",
            }
        return self._products[pid]

    def batch(self, layer_id) -> dict | None:
        if layer_id in (None, "", 0) or not self.layer_cols:
            return None
        lid = int(layer_id)
        if lid not in self._layers:
            row = self.db.execute("SELECT * FROM cost_layers WHERE id=?", (lid,)).fetchone()
            self._layers[lid] = self._describe(row) if row else {
                "layer_id": lid, "label": f"Batch {lid}", "flags": ["missing"],
                "unit_cost": None, "remaining_qty": 0.0,
            }
        return self._layers[lid]

    def _describe(self, row) -> dict:
        keys = set(row.keys())
        lid = int(row["id"])
        remaining = _num(row["remaining_qty"])
        raw_cost = row["unit_cost"]
        cost = None if raw_cost is None else _num(raw_cost)
        code = (row["batch_code"] if "batch_code" in keys else "") or ""
        expires = ""
        for key in ("expires_on", "expiry_date"):
            if key in keys and row[key]:
                expires = str(row[key])[:10]
                break
        flags = []
        if remaining < -0.0001:
            flags.append("negative")
        if remaining > 0.0001 and (cost is None or cost <= 0):
            flags.append("no_cost")
        if remaining > 0.0001 and expires:
            try:
                if date.fromisoformat(expires) < self.today:
                    flags.append("expired")
            except ValueError:
                pass
        if remaining <= 0.0001 and remaining >= -0.0001:
            flags.append("empty")
        label = f"Batch {lid}" + (f" ({code})" if code else "")
        return {
            "layer_id": lid,
            "label": label,
            "batch_code": code,
            "source_type": (row["source_type"] if "source_type" in keys else "") or "",
            "supplier": (row["supplier_name"] if "supplier_name" in keys else "") or "",
            "received": str((row["created_at"] if "created_at" in keys else "") or "")[:10],
            "expires_on": expires,
            "original_qty": _num(row["original_qty"]) if "original_qty" in keys else None,
            "remaining_qty": remaining,
            "unit_cost": cost,
            "flags": flags,
        }

    def product_batches(self, product_id: int, limit: int = 60) -> list:
        """Batches worth showing beside a product: stock in them, or something wrong with them."""
        if not self.layer_cols:
            return []
        rows = self.db.execute(
            "SELECT * FROM cost_layers WHERE product_id=? ORDER BY id", (int(product_id),)
        ).fetchall()
        out = []
        for row in rows:
            info = self._layers.get(int(row["id"])) or self._describe(row)
            self._layers[int(row["id"])] = info
            if info["flags"] == ["empty"]:
                continue
            out.append(info)
        return out[-limit:]

    def receipt_line(self, sale_id, product_id) -> dict:
        key = (int(sale_id), int(product_id))
        if key not in self._lines:
            sale = self.db.execute(
                """SELECT receipt_number, COALESCE(NULLIF(sale_date,''), created_at) AS sold_at
                   FROM sales WHERE id=?""",
                (key[0],),
            ).fetchone()
            line = self.db.execute(
                """SELECT COALESCE(SUM(quantity),0) AS qty, COALESCE(SUM(total),0) AS total
                   FROM sale_items WHERE sale_id=? AND product_id=?""",
                key,
            ).fetchone()
            qty = _num(line["qty"]) if line else 0.0
            total = _num(line["total"]) if line else 0.0
            self._lines[key] = {
                "sale_id": key[0],
                "receipt": (sale["receipt_number"] if sale else "") or f"#{key[0]}",
                "date": str((sale["sold_at"] if sale else "") or "")[:10],
                "sold_at": str((sale["sold_at"] if sale else "") or "")[:16].replace("T", " "),
                "sold_qty": qty,
                "line_total": round(total, 2),
                "unit_price": round(total / qty, 4) if qty else 0.0,
            }
        return dict(self._lines[key])


def _line(facts: _Facts, issue_id: int, sale_id, product_id, qty, **extra) -> dict:
    base = facts.receipt_line(sale_id, product_id)
    base.update({"issue_id": int(issue_id), "qty": round(_num(qty), 4)})
    base.update(extra)
    return base


def _entries(db, facts: _Facts, issue: dict) -> list:
    """Split one stored issue into (product, batch, lines) facts. Empty when it has no product."""
    code = issue["rule_code"]
    ev = issue.get("evidence") or {}
    iid = int(issue["id"])
    out = []
    if code == "SALE-UNCOSTED":
        try:
            sale_id = int(issue["entity_id"])
            gaps = uncosted_gaps(db, sale_id)
        except (TypeError, ValueError, sqlite3.Error):
            return []
        for gap in gaps:
            line = _line(
                facts, iid, sale_id, gap["product_id"], gap["gap_qty"],
                revenue=gap["revenue"], unit_cost=None,
                note="No batch had stock when this was sold.",
            )
            out.append({"product_id": gap["product_id"], "issue_id": iid, "batch": None,
                        "lines": [line], "units": gap["gap_qty"], "value": gap["revenue"]})
        return out
    if code == "FIFO-SKIPPED":
        pid = ev.get("product_id")
        if pid is None:
            return []
        qty = _num(ev.get("quantity"))
        used_cost = _num(ev.get("unit_cost"))
        older_cost = _num(ev.get("older_unit_cost"))
        diff = round(qty * (used_cost - older_cost), 2)
        line = _line(
            facts, iid, ev.get("sale_id"), pid, qty, unit_cost=used_cost,
            should_use_batch=facts.batch(ev.get("older_layer_id")),
            cost_difference=diff,
            note="An older batch still had stock.",
        )
        return [{"product_id": int(pid), "issue_id": iid, "batch": facts.batch(ev.get("layer_id")),
                 "lines": [line], "units": qty, "value": diff}]
    if code == "RETURN-OVER":
        try:
            row = db.execute(
                "SELECT product_id, quantity, returned_qty, total FROM sale_items WHERE id=?",
                (int(ev.get("sale_item_id") or issue["entity_id"]),),
            ).fetchone()
        except (TypeError, ValueError, sqlite3.Error):
            return []
        if row is None or row["product_id"] is None:
            return []
        sold = _num(row["quantity"])
        returned = _num(row["returned_qty"])
        excess = round(returned - sold, 4)
        price = _num(row["total"]) / sold if sold else 0.0
        line = _line(
            facts, iid, ev.get("sale_id"), row["product_id"], excess,
            returned_qty=returned, line_sold_qty=sold, unit_cost=None,
            note=f"Sold {sold:g}, returned {returned:g}.",
        )
        return [{"product_id": int(row["product_id"]), "issue_id": iid, "batch": None,
                 "lines": [line], "units": excess, "value": round(excess * price, 2)}]
    if code in ("BATCH-NO-COST", "BATCH-EXPIRED", "BATCH-NEAR-EXPIRY"):
        pid, lid = ev.get("product_id"), ev.get("layer_id")
        if pid is None or lid is None:
            return []
        batch = facts.batch(lid)
        remaining = _num(ev.get("remaining_qty"), batch["remaining_qty"] if batch else 0)
        product = facts.product(pid)
        if code == "BATCH-NO-COST":
            value = round(remaining * product["price"], 2)
        else:
            value = round(remaining * _num(batch["unit_cost"] if batch else 0), 2)
        lines = []
        if code == "BATCH-NO-COST" and "cost_layer_uses" in facts.tables:
            uses = db.execute(
                """SELECT id, sale_id, quantity, unit_cost FROM cost_layer_uses
                   WHERE layer_id=? AND COALESCE(reversed,0)=0 AND sale_id IS NOT NULL
                     AND (unit_cost IS NULL OR unit_cost <= 0)
                   ORDER BY id LIMIT 200""",
                (int(lid),),
            ).fetchall()
            for use in uses:
                lines.append(_line(
                    facts, iid, use["sale_id"], pid, use["quantity"], unit_cost=_num(use["unit_cost"]),
                    informational=True,
                    note="Already sold from this batch at no cost. Setting the batch price does not rewrite past sales.",
                ))
        return [{"product_id": int(pid), "issue_id": iid, "batch": batch,
                 "lines": lines, "units": remaining, "value": value}]
    pid = ev.get("product_id")
    if code.startswith("INV-") and pid is not None:
        return [{"product_id": int(pid), "issue_id": iid, "batch": None, "lines": [], "units": 0.0, "value": None}]
    return []


def _collect(db, user: dict, status: str, include_shadow: bool = False):
    """Attribute stored issues to products. Returns (entries_by_issue, ungrouped_issues)."""
    facts = _Facts(db)
    issues = list_issues(db, user, status, include_shadow=include_shadow, limit=20000)
    attributed = []
    ungrouped = []
    for issue in issues:
        if issue["rule_code"] not in PRODUCT_RULES:
            ungrouped.append(issue)
            continue
        entries = _entries(db, facts, issue)
        if not entries:
            ungrouped.append(issue)
            continue
        for entry in entries:
            entry["issue"] = issue
        attributed.extend(entries)
    return facts, attributed, ungrouped


def _round(value):
    return None if value is None else round(float(value), 2)


def _build_problem(facts: _Facts, product_id: int, code: str, entries: list) -> dict:
    rule = _BY_CODE[code]
    title, template = PROBLEM_TEXT.get(code, (rule["description"], rule["description"]))
    issue_ids = sorted({e["issue_id"] for e in entries})
    # One sub-group per batch. Lines with no batch share one "No batch" group.
    groups = {}
    for entry in entries:
        batch = entry["batch"]
        key = batch["layer_id"] if batch else None
        group = groups.setdefault(key, {
            "batch": batch, "issue_id": None, "lines": [], "units": 0.0, "value": 0.0, "has_value": False,
        })
        if BULK.get(code, {}).get("level") == "batch" and batch:
            group["issue_id"] = entry["issue_id"]
        group["lines"].extend(entry["lines"])
        group["units"] += _num(entry["units"])
        if entry["value"] is not None:
            group["value"] += _num(entry["value"])
            group["has_value"] = True
    batch_groups = []
    for key in sorted(groups, key=lambda k: (k is None, k or 0)):
        group = groups[key]
        group["lines"].sort(key=lambda l: (l["date"], l["sale_id"]), reverse=True)
        receipts = {l["sale_id"] for l in group["lines"]}
        batch_groups.append({
            "batch": group["batch"],
            "issue_id": group["issue_id"],
            "receipt_count": len(receipts),
            "units": round(group["units"], 4),
            "value_impact": _round(group["value"]) if group["has_value"] else None,
            "lines": group["lines"],
        })
    all_lines = [l for g in batch_groups for l in g["lines"]]
    receipts = {l["sale_id"] for l in all_lines}
    units = round(sum(g["units"] for g in batch_groups), 4)
    value = None
    if any(g["value_impact"] is not None for g in batch_groups):
        value = round(sum(g["value_impact"] or 0 for g in batch_groups), 2)
    description = template.format(
        units=units, receipts=len(receipts) or len(issue_ids), batches=len([g for g in batch_groups if g["batch"]]),
    )
    plan = repair_fields(code)
    bulk = BULK.get(code)
    return {
        "rule_code": code,
        "severity": rule["severity"],
        "title": title,
        "description": description,
        "issue_ids": issue_ids,
        "issue_count": len(issue_ids),
        "receipt_count": len(receipts),
        "line_count": len(all_lines),
        "units": units,
        "value_impact": None if value is None else {"amount": value, "label": VALUE_LABEL.get(code, "Value affected")},
        "batch_groups": batch_groups,
        "repair": plan,
        "bulk": None if not bulk else {**bulk, "supported": True},
        "groups_by_batch": any(g["batch"] for g in batch_groups),
    }


def grouped_issues(db, user: dict, status: str = "open", include_shadow: bool = False) -> dict:
    from desktop.utils.business_issues import summary

    facts, attributed, ungrouped = _collect(db, user, status, include_shadow)
    by_product = {}
    for entry in attributed:
        by_product.setdefault(entry["product_id"], {}).setdefault(entry["issue"]["rule_code"], []).append(entry)
    products = []
    all_receipts = set()
    for pid, rules in by_product.items():
        info = facts.product(pid)
        problems = [_build_problem(facts, pid, code, entries) for code, entries in rules.items()]
        problems.sort(key=lambda p: (-SEVERITY_RANK.get(p["severity"], 0), -p["receipt_count"], p["rule_code"]))
        receipts = set()
        issue_ids = set()
        for problem in problems:
            issue_ids.update(problem["issue_ids"])
            for group in problem["batch_groups"]:
                receipts.update(l["sale_id"] for l in group["lines"])
        all_receipts.update(receipts)
        impacts = [p["value_impact"]["amount"] for p in problems if p["value_impact"]]
        products.append({
            "product_id": pid,
            "product_name": info["name"],
            "sku": info["sku"],
            "unit": info["unit"],
            "stock": info["stock"],
            "price": info["price"],
            "cost_price": info["cost_price"],
            "severity": max((p["severity"] for p in problems), key=lambda s: SEVERITY_RANK.get(s, 0)),
            "headline": problems[0]["title"],
            "problem_count": len(problems),
            "problems": problems,
            "issue_count": len(issue_ids),
            "receipt_count": len(receipts),
            "units": round(sum(p["units"] for p in problems), 4),
            "value_impact": round(sum(abs(v) for v in impacts), 2) if impacts else None,
            "batches": facts.product_batches(pid),
        })
    products.sort(key=lambda p: (
        -SEVERITY_RANK.get(p["severity"], 0), -p["receipt_count"], -(p["value_impact"] or 0), p["product_name"].lower(),
    ))
    for item in ungrouped:
        item["repair"] = repair_fields(item.get("rule_code") or "")
    return {
        "products": products,
        "other": ungrouped,
        "totals": {
            "products": len(products),
            "receipts": len(all_receipts),
            "issues": sum(p["issue_count"] for p in products),
            "other": len(ungrouped),
        },
        "summary": summary(db, user),
    }


def _members(db, user, product_id: int, rule_code: str, status: str = "open"):
    facts, attributed, _ = _collect(db, user, status)
    spread = {}
    for entry in attributed:
        spread.setdefault(entry["issue_id"], set()).add(entry["product_id"])
    seen = {}
    for entry in attributed:
        if entry["product_id"] == int(product_id) and entry["issue"]["rule_code"] == rule_code:
            entry["shared"] = len(spread[entry["issue_id"]]) > 1
            seen.setdefault(entry["issue_id"], entry)
    return facts, [seen[k] for k in sorted(seen)]


def _issue_selection(members, body):
    ids = body.get("issue_ids")
    if ids in (None, "", []):
        return members, None
    try:
        wanted = {int(i) for i in ids}
    except (TypeError, ValueError):
        return None, {"error": "issue_ids must be a list of numbers.", "status": 400}
    known = {m["issue_id"] for m in members}
    if not wanted <= known:
        return None, {"error": "One of those issues is not an open issue of this product and problem.", "status": 400}
    return [m for m in members if m["issue_id"] in wanted], None


def _overrides(body) -> tuple[dict, dict | None]:
    raw = body.get("overrides") or {}
    if not isinstance(raw, dict):
        return {}, {"error": "overrides must be a map of issue id to value.", "status": 400}
    out = {}
    for key, value in raw.items():
        try:
            out[int(key)] = round(float(value), 4)
        except (TypeError, ValueError):
            return {}, {"error": f"The override for issue {key} is not a number.", "status": 400}
    return out, None


def _issue_payload(db, code: str, member: dict, body: dict, overrides: dict) -> dict:
    iid = member["issue_id"]
    if code == "SALE-UNCOSTED":
        return {
            "unit_cost": overrides.get(iid, body.get("unit_cost")),
            "reason": body.get("reason"),
            "product_id": member["product_id"],
        }
    if code == "FIFO-SKIPPED":
        return {"confirm": True}
    if code == "BATCH-NO-COST":
        return {"unit_cost": overrides.get(iid, body.get("unit_cost"))}
    if code == "BATCH-EXPIRED":
        return {"action": "write_off", "reason": body.get("reason")}
    if code == "RETURN-OVER":
        line = member["lines"][0]
        return {"returned_qty": overrides.get(iid, line["line_sold_qty"])}
    return {}


def repair_product_group(db, user: dict, product_id: int, rule_code: str, body: dict | None = None) -> dict:
    """Fix one problem of one product across all its open issues, or a chosen subset.

    All-or-nothing for bad input. An issue that was already fixed (or whose
    batch cannot take the move any more) is skipped, never applied twice, so
    sending the same request again changes nothing.
    """
    body = body or {}
    rule = _BY_CODE.get(rule_code)
    if rule is None:
        return {"error": "That issue type does not exist.", "status": 404}
    if rule_code not in BULK:
        return {"error": "This problem cannot be fixed for the whole product at once. Use the single fix on its row.", "status": 422}
    if not can_see(user, rule["needs"]) or not can_manage(user, rule["severity"]):
        return {"error": "You cannot correct this issue.", "status": 403}
    if rule_code == "RETURN-OVER" and not body.get("confirm") and not body.get("dry_run"):
        return {"error": "Confirm the change to the returned quantities.", "status": 400}
    if rule_code == "SALE-UNCOSTED" and not body.get("dry_run") and len(str(body.get("reason") or "").strip()) < 3:
        return {"error": "Enter a reason, for example the supplier invoice. It is saved with each cost.", "status": 400}
    overrides, error = _overrides(body)
    if error:
        return error
    facts, members = _members(db, user, product_id, rule_code)
    members, error = _issue_selection(members, body)
    if error:
        return error
    actor = str((user or {}).get("username") or (user or {}).get("full_name") or "user")
    if body.get("dry_run"):
        return {
            "success": True, "dry_run": True, "product_id": int(product_id), "rule_code": rule_code,
            "would_fix": [m["issue_id"] for m in members],
        }
    if not members:
        return {"success": True, "applied": [], "skipped": [], "resolved": 0, "still_open": 0,
                "note": "Nothing left to fix. These were already corrected.", "product_id": int(product_id),
                "rule_code": rule_code}
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    applied, skipped = [], []
    prefix = f"Product fix ({facts.product(product_id)['name']}): "
    for index, member in enumerate(members):
        payload = _issue_payload(db, rule_code, member, body, overrides)
        db.execute(f"SAVEPOINT grp_{index}")
        result = repair_issue(db, user, member["issue_id"], payload, bulk=True, note_prefix=prefix)
        if result.get("error"):
            db.execute(f"ROLLBACK TO grp_{index}")
            db.execute(f"RELEASE grp_{index}")
            status = int(result.get("status") or 400)
            if status == 409:
                skipped.append({"issue_id": member["issue_id"], "reason": result["error"]})
                continue
            db.rollback()
            return {
                "error": result["error"], "status": status,
                "failed": {"issue_id": member["issue_id"]}, "applied": [], "skipped": [],
                "note": "Nothing was changed.",
            }
        db.execute(f"RELEASE grp_{index}")
        applied.append({"issue_id": member["issue_id"], "note": result.get("note", "")})
    db.commit()
    scan(db, actor)
    ids = [m["issue_id"] for m in members]
    marks = ",".join("?" for _ in ids)
    rows = db.execute(f"SELECT status FROM business_issues WHERE id IN ({marks})", ids).fetchall()
    resolved = sum(1 for r in rows if r["status"] == "resolved")
    still_open = sum(1 for r in rows if r["status"] == "open")
    return {
        "success": True,
        "product_id": int(product_id),
        "rule_code": rule_code,
        "applied": applied,
        "skipped": skipped,
        "resolved": resolved,
        "still_open": still_open,
        "note": (f"Corrected {len(applied)} of {len(ids)} for this product. "
                 f"{resolved} resolved" + (f", {len(skipped)} skipped" if skipped else "")
                 + (f", {still_open} still open" if still_open else "") + "."),
    }


def _loop_state_change(db, user, product_id, rule_code, body, fn):
    if rule_code not in _BY_CODE:
        return {"error": "That issue type does not exist.", "status": 404}
    facts, members = _members(db, user, product_id, rule_code)
    members, error = _issue_selection(members, body)
    if error:
        return error
    done, skipped = [], []
    for member in members:
        if member.get("shared"):
            # One receipt issue can hold several products. Hiding it for one product would hide the others.
            skipped.append({"issue_id": member["issue_id"],
                            "reason": "This receipt also has other products with problems. Use the single action on it."})
            continue
        result = fn(member["issue_id"])
        if result.get("error"):
            status = int(result.get("status") or 400)
            if status == 409:
                skipped.append({"issue_id": member["issue_id"], "reason": result["error"]})
                continue
            return {**result, "applied": done, "skipped": skipped}
        done.append(member["issue_id"])
    return {"success": True, "product_id": int(product_id), "rule_code": rule_code, "applied": done, "skipped": skipped}


def dismiss_product_group(db, user, product_id, rule_code, body=None) -> dict:
    body = body or {}
    reason = str(body.get("reason") or "")
    return _loop_state_change(db, user, product_id, rule_code, body, lambda i: dismiss_issue(db, user, i, reason))


def snooze_product_group(db, user, product_id, rule_code, body=None) -> dict:
    body = body or {}
    reason = str(body.get("reason") or "")
    days = body.get("days") or 1
    return _loop_state_change(db, user, product_id, rule_code, body, lambda i: snooze_issue(db, user, i, days, reason))
