"""Issues grouped by product: one row per product, receipts underneath, one fix for all of them."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("MBT_DATA_ROOT", tempfile.mkdtemp(prefix="mbt-issues-grp-"))
os.environ["MBT_TEST_INSTANCE"] = "1"

from desktop.utils.business_issues import list_issues, scan  # noqa: E402
from desktop.utils.issue_groups import (  # noqa: E402
    dismiss_product_group,
    grouped_issues,
    repair_product_group,
    snooze_product_group,
)
from desktop.utils.issue_repairs import repair_issue  # noqa: E402
from desktop.utils.stock_layers import ensure_cost_layers  # noqa: E402

ADMIN = {"id": 1, "username": "admin", "role": "admin", "permission_grants": [], "permission_denials": []}
CASHIER = {"id": 2, "username": "cashier", "role": "cashier", "permission_grants": [], "permission_denials": []}


def _real_db():
    """The cost tables come from the app's own creator, so NOT NULL columns are real."""
    conn = sqlite3.connect(tempfile.mktemp(suffix=".db"))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE products (
            id INTEGER PRIMARY KEY, name TEXT, sku TEXT, price REAL, cost_price REAL,
            stock REAL, unit TEXT, is_active INTEGER DEFAULT 1)"""
    )
    conn.execute(
        """CREATE TABLE sales (
            id INTEGER PRIMARY KEY, receipt_number TEXT, total REAL, amount_paid REAL,
            payment_method TEXT, status TEXT, sale_date TEXT, created_at TEXT, mpesa_ref TEXT)"""
    )
    conn.execute(
        """CREATE TABLE sale_items (
            id INTEGER PRIMARY KEY, sale_id INTEGER, product_id INTEGER, product_name TEXT,
            quantity REAL, unit_price REAL, total REAL, returned_qty REAL DEFAULT 0)"""
    )
    ensure_cost_layers(conn)
    conn.commit()
    return conn


def _sale(db, sale_id, receipt, items, day="2026-12-01"):
    """items: (product_id, name, qty, unit_price). Money is paid in full so no other issue fires."""
    total = sum(q * p for _, _, q, p in items)
    db.execute(
        "INSERT INTO sales VALUES (?,?,?,?,?,?,?,?,?)",
        (sale_id, receipt, total, total, "cash", "completed", day, f"{day}T10:00:00", ""),
    )
    for pid, name, qty, price in items:
        db.execute(
            "INSERT INTO sale_items (sale_id, product_id, product_name, quantity, unit_price, total) VALUES (?,?,?,?,?,?)",
            (sale_id, pid, name, qty, price, qty * price),
        )


def _layer(db, product_id, remaining, cost, code=None, source="purchase", created="2026-11-01 08:00:00", original=None):
    cur = db.execute(
        """INSERT INTO cost_layers (product_id, source_type, source_id, original_qty, remaining_qty,
                                    unit_cost, created_at, batch_code)
           VALUES (?,?,?,?,?,?,?,?)""",
        (product_id, source, f"src-{product_id}-{created}-{remaining}-{cost}", original or max(remaining, 1),
         remaining, cost, created, code),
    )
    return cur.lastrowid


def _use(db, layer_id, product_id, sale_id, qty, cost):
    db.execute(
        "INSERT INTO cost_layer_uses (layer_id, product_id, sale_id, quantity, unit_cost) VALUES (?,?,?,?,?)",
        (layer_id, product_id, sale_id, qty, cost),
    )


def _issues(db, code, user=ADMIN):
    return [i for i in list_issues(db, user, "open", limit=5000) if i["rule_code"] == code]


def _row(result, product_id):
    return next(p for p in result["products"] if p["product_id"] == product_id)


def _problem(row, code):
    return next(p for p in row["problems"] if p["rule_code"] == code)


class UncostedByProductTests(unittest.TestCase):
    def setUp(self):
        self.db = _real_db()
        db = self.db
        db.execute("INSERT INTO products VALUES (1,'Ropes big','R1',140,40,9,'pcs',1)")
        db.execute("INSERT INTO products VALUES (2,'Nails','N1',20,5,100,'pcs',1)")
        # Ropes were sold on five receipts with no batch to cost against. Receipt 3 also sold Nails.
        for n in range(1, 6):
            items = [(1, "Ropes big", n, 140)]
            if n == 3:
                items.append((2, "Nails", 10, 20))
            _sale(db, n, f"RCP-{n}", items, day=f"2026-12-0{n}")
        # An unrelated problem that has no product, so it must stay out of the product rows.
        db.execute("UPDATE sales SET amount_paid=10 WHERE id=5")
        db.commit()
        scan(db)

    def tearDown(self):
        self.db.close()

    def test_one_row_per_product_with_every_receipt_inside(self):
        flat = _issues(self.db, "SALE-UNCOSTED")
        self.assertEqual(len(flat), 5)  # the stored scan output is untouched
        result = grouped_issues(self.db, ADMIN)
        ids = [p["product_id"] for p in result["products"]]
        self.assertEqual(sorted(ids), [1, 2])
        ropes = _row(result, 1)
        problem = _problem(ropes, "SALE-UNCOSTED")
        self.assertEqual(problem["receipt_count"], 5)
        self.assertEqual(problem["units"], 1 + 2 + 3 + 4 + 5)
        self.assertEqual(problem["value_impact"]["amount"], 15 * 140)
        self.assertEqual(ropes["receipt_count"], 5)
        lines = problem["batch_groups"][0]["lines"]
        self.assertEqual(len(lines), 5)
        sample = next(l for l in lines if l["receipt"] == "RCP-4")
        self.assertEqual((sample["qty"], sample["unit_price"], sample["date"]), (4, 140, "2026-12-04"))
        self.assertIsNone(sample["unit_cost"])
        self.assertIsNone(problem["batch_groups"][0]["batch"])  # no batch had stock
        self.assertTrue(problem["bulk"]["supported"])
        nails = _row(result, 2)
        self.assertEqual(_problem(nails, "SALE-UNCOSTED")["receipt_count"], 1)
        self.assertEqual(result["totals"]["products"], 2)
        self.assertEqual(result["totals"]["receipts"], 5)

    def test_problems_with_no_product_stay_in_other(self):
        result = grouped_issues(self.db, ADMIN)
        self.assertEqual({i["rule_code"] for i in result["other"]}, {"SALE-PAY-SHORT"})

    def test_cashier_sees_no_cost_rows(self):
        result = grouped_issues(self.db, CASHIER)
        self.assertEqual(result["products"], [])

    def test_one_fix_costs_every_receipt_and_leaves_batches_alone(self):
        before_layers = self.db.execute("SELECT COUNT(*) FROM cost_layers").fetchone()[0]
        out = repair_product_group(self.db, ADMIN, 1, "SALE-UNCOSTED", {"unit_cost": 30, "reason": "Supplier invoice 14"})
        self.assertTrue(out["success"], out)
        self.assertEqual(len(out["applied"]), 5)
        uses = self.db.execute(
            "SELECT sale_id, product_id, quantity, unit_cost FROM cost_layer_uses WHERE product_id=1 ORDER BY sale_id"
        ).fetchall()
        self.assertEqual([(u["quantity"], u["unit_cost"]) for u in uses], [(n, 30) for n in range(1, 6)])
        # Nails on receipt 3 got no cost from the Ropes fix.
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM cost_layer_uses WHERE product_id=2").fetchone()[0], 0)
        # Each use sits on a one-off batch that is used up, so FIFO stock is unchanged.
        extra = self.db.execute("SELECT source_type, remaining_qty, original_qty FROM cost_layers").fetchall()
        self.assertEqual(len(extra), before_layers + 5)
        self.assertTrue(all(r["source_type"] == "reconciliation" and r["remaining_qty"] == 0 for r in extra))
        self.assertEqual(self.db.execute("SELECT cost_price, stock FROM products WHERE id=1").fetchone()[:], (40, 9))
        self.assertEqual(
            self.db.execute("SELECT SUM(total) FROM sales").fetchone()[0],
            sum(r["total"] for r in self.db.execute("SELECT total FROM sales")),
        )
        # Sale line snapshot columns follow the new cost.
        line = self.db.execute("SELECT unit_cost, costed_qty FROM sale_items WHERE sale_id=2 AND product_id=1").fetchone()
        self.assertEqual((line["unit_cost"], line["costed_qty"]), (30, 2))
        audit = self.db.execute("SELECT COUNT(*), MIN(reason) FROM cost_reconciliations").fetchone()
        self.assertEqual(tuple(audit), (5, "Supplier invoice 14"))
        # Ropes are gone from the grouped view. Receipt 3 still has Nails, so its issue is still open.
        result = grouped_issues(self.db, ADMIN)
        self.assertEqual([p["product_id"] for p in result["products"]], [2])
        self.assertEqual(out["resolved"], 4)
        self.assertEqual(out["still_open"], 1)

    def test_same_request_twice_changes_nothing_the_second_time(self):
        body = {"unit_cost": 30, "reason": "Supplier invoice 14"}
        repair_product_group(self.db, ADMIN, 1, "SALE-UNCOSTED", body)
        snapshot = [tuple(r) for r in self.db.execute("SELECT * FROM cost_layer_uses ORDER BY id")]
        layers = [tuple(r) for r in self.db.execute("SELECT * FROM cost_layers ORDER BY id")]
        again = repair_product_group(self.db, ADMIN, 1, "SALE-UNCOSTED", body)
        self.assertTrue(again["success"])
        self.assertEqual(again["applied"], [])
        self.assertEqual(snapshot, [tuple(r) for r in self.db.execute("SELECT * FROM cost_layer_uses ORDER BY id")])
        self.assertEqual(layers, [tuple(r) for r in self.db.execute("SELECT * FROM cost_layers ORDER BY id")])

    def test_one_receipt_can_be_overridden(self):
        target = next(i for i in _issues(self.db, "SALE-UNCOSTED") if i["entity_id"] == "4")
        out = repair_product_group(self.db, ADMIN, 1, "SALE-UNCOSTED", {
            "unit_cost": 30, "reason": "Supplier invoice 14", "overrides": {str(target["id"]): 45},
        })
        self.assertTrue(out["success"], out)
        costs = {r["sale_id"]: r["unit_cost"] for r in self.db.execute(
            "SELECT sale_id, unit_cost FROM cost_layer_uses WHERE product_id=1")}
        self.assertEqual(costs, {1: 30, 2: 30, 3: 30, 4: 45, 5: 30})

    def test_a_chosen_subset_is_fixed_and_the_rest_left_open(self):
        picked = [i["id"] for i in _issues(self.db, "SALE-UNCOSTED") if i["entity_id"] in ("1", "2")]
        out = repair_product_group(self.db, ADMIN, 1, "SALE-UNCOSTED", {
            "unit_cost": 30, "reason": "Supplier invoice 14", "issue_ids": picked,
        })
        self.assertEqual(len(out["applied"]), 2)
        self.assertEqual(self.db.execute("SELECT COUNT(DISTINCT sale_id) FROM cost_layer_uses").fetchone()[0], 2)
        bad = repair_product_group(self.db, ADMIN, 1, "SALE-UNCOSTED", {
            "unit_cost": 30, "reason": "Supplier invoice 14", "issue_ids": [999999],
        })
        self.assertEqual(bad["status"], 400)

    def test_bad_input_changes_nothing(self):
        for body in ({}, {"unit_cost": 0, "reason": "x1"}, {"unit_cost": 30}, {"unit_cost": "abc", "reason": "ok ok"}):
            out = repair_product_group(self.db, ADMIN, 1, "SALE-UNCOSTED", body)
            self.assertEqual(out.get("status"), 400, (body, out))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM cost_layer_uses").fetchone()[0], 0)
        self.assertFalse(self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='cost_reconciliations'").fetchone())
        self.assertEqual(
            repair_product_group(self.db, ADMIN, 1, "SALE-UNCOSTED", {
                "unit_cost": 30, "reason": "fine", "overrides": {"1": "x"}})["status"], 400)

    def test_a_failure_part_way_rolls_back_every_receipt(self):
        real = __import__("desktop.utils.cost_reconciliation", fromlist=["apply_cost"]).apply_cost
        calls = {"n": 0}

        def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 3:
                return {"error": "The cost could not be recorded."}
            return real(*args, **kwargs)

        with patch("desktop.utils.cost_reconciliation.apply_cost", flaky):
            out = repair_product_group(self.db, ADMIN, 1, "SALE-UNCOSTED", {"unit_cost": 30, "reason": "Supplier invoice 14"})
        self.assertEqual(out["status"], 400)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM cost_layer_uses").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM cost_layers").fetchone()[0], 0)
        self.assertEqual(len(_issues(self.db, "SALE-UNCOSTED")), 5)

    def test_cashier_cannot_fix_and_dry_run_writes_nothing(self):
        denied = repair_product_group(self.db, CASHIER, 1, "SALE-UNCOSTED", {"unit_cost": 30, "reason": "nope"})
        self.assertEqual(denied["status"], 403)
        plan = repair_product_group(self.db, ADMIN, 1, "SALE-UNCOSTED", {"dry_run": True})
        self.assertEqual(len(plan["would_fix"]), 5)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM cost_layer_uses").fetchone()[0], 0)

    def test_the_single_receipt_fix_now_works_on_the_real_schema(self):
        issue = next(i for i in _issues(self.db, "SALE-UNCOSTED") if i["entity_id"] == "1")
        out = repair_issue(self.db, ADMIN, issue["id"], {"unit_cost": 25})
        self.assertTrue(out["success"], out)
        self.assertTrue(out["resolved"])

    def test_a_receipt_with_two_uncosted_products_needs_a_product_choice(self):
        issue = next(i for i in _issues(self.db, "SALE-UNCOSTED") if i["entity_id"] == "3")
        out = repair_issue(self.db, ADMIN, issue["id"], {"unit_cost": 25})
        self.assertEqual(out["status"], 400)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM cost_layer_uses").fetchone()[0], 0)
        ok = repair_issue(self.db, ADMIN, issue["id"], {"unit_cost": 25, "product_id": 2})
        self.assertTrue(ok["success"], ok)
        self.assertEqual(
            [r["product_id"] for r in self.db.execute("SELECT product_id FROM cost_layer_uses")], [2])

    def test_dismiss_skips_a_receipt_shared_with_another_product(self):
        out = dismiss_product_group(self.db, ADMIN, 1, "SALE-UNCOSTED", {"reason": "Counted by hand"})
        self.assertEqual(len(out["applied"]), 4)
        self.assertEqual(len(out["skipped"]), 1)  # receipt 3 also holds Nails
        self.assertEqual(len(_issues(self.db, "SALE-UNCOSTED")), 1)
        snoozed = snooze_product_group(self.db, ADMIN, 2, "SALE-UNCOSTED", {"reason": "Later", "days": 2})
        self.assertEqual(snoozed["applied"], [])


class ReturnedUnitsTests(unittest.TestCase):
    def test_a_returned_unit_needs_no_cost_and_the_fix_clears_the_issue(self):
        db = _real_db()
        try:
            db.execute("INSERT INTO products VALUES (1,'Ropes big','R1',140,40,9,'pcs',1)")
            _sale(db, 1, "RCP-1", [(1, "Ropes big", 2, 140)])
            _sale(db, 2, "RCP-2", [(1, "Ropes big", 1, 140)])
            db.execute("UPDATE sale_items SET returned_qty=1 WHERE sale_id=1")  # half returned
            db.execute("UPDATE sale_items SET returned_qty=1 WHERE sale_id=2")  # all returned
            db.commit()
            scan(db)
            problem = _problem(_row(grouped_issues(db, ADMIN), 1), "SALE-UNCOSTED")
            self.assertEqual(problem["receipt_count"], 1)
            self.assertEqual(problem["units"], 1)
            self.assertEqual(problem["value_impact"]["amount"], 140)
            out = repair_product_group(db, ADMIN, 1, "SALE-UNCOSTED", {"unit_cost": 30, "reason": "Invoice 1"})
            self.assertEqual((len(out["applied"]), out["resolved"], out["still_open"]), (1, 1, 0))
            self.assertEqual(db.execute("SELECT SUM(quantity) FROM cost_layer_uses").fetchone()[0], 1)
            self.assertEqual(_issues(db, "SALE-UNCOSTED"), [])
        finally:
            db.close()


class BatchAwareTests(unittest.TestCase):
    def setUp(self):
        self.db = _real_db()

    def tearDown(self):
        self.db.close()

    def test_missing_batch_costs_are_grouped_by_batch_and_fixed_per_batch(self):
        db = self.db
        db.execute("INSERT INTO products VALUES (10,'Feed','F',200,50,175,'kg',1)")
        good = _layer(db, 10, 50, 100, code="OLD")
        blank = _layer(db, 10, 100, 0, code="NEW-A", created="2026-11-10 08:00:00")
        zero = _layer(db, 10, 20, 0, code="NEW-B", created="2026-11-12 08:00:00")
        negative = _layer(db, 10, -5, 90, code="ODD", created="2026-11-14 08:00:00")
        _sale(db, 1, "RCP-A", [(10, "Feed", 4, 200)])
        _sale(db, 2, "RCP-B", [(10, "Feed", 6, 200)])
        _use(db, blank, 10, 1, 4, 0)  # already sold from the batch with no price
        _use(db, zero, 10, 2, 6, 0)
        db.commit()
        scan(db)
        result = grouped_issues(db, ADMIN)
        row = _row(result, 10)
        problem = _problem(row, "BATCH-NO-COST")
        self.assertEqual(problem["issue_count"], 2)
        self.assertEqual(problem["units"], 120)
        groups = {g["batch"]["layer_id"]: g for g in problem["batch_groups"]}
        self.assertEqual(set(groups), {blank, zero})
        self.assertEqual(groups[blank]["batch"]["batch_code"], "NEW-A")
        self.assertIn("no_cost", groups[blank]["batch"]["flags"])
        self.assertEqual([l["receipt"] for l in groups[blank]["lines"]], ["RCP-A"])
        self.assertTrue(groups[blank]["lines"][0]["informational"])
        self.assertEqual(problem["receipt_count"], 2)
        self.assertEqual(groups[blank]["value_impact"], 100 * 200)
        panel = {b["layer_id"]: b for b in row["batches"]}
        self.assertIn("negative", panel[negative]["flags"])  # a negative batch is shown, not hidden
        self.assertNotIn("no_cost", panel[good]["flags"])

        out = repair_product_group(db, ADMIN, 10, "BATCH-NO-COST", {
            "unit_cost": 110, "overrides": {str(groups[zero]["issue_id"]): 120},
        })
        self.assertTrue(out["success"], out)
        costs = {r["id"]: (r["unit_cost"], r["remaining_qty"]) for r in db.execute("SELECT * FROM cost_layers")}
        self.assertEqual(costs[good], (100, 50))
        self.assertEqual(costs[blank], (110, 100))
        self.assertEqual(costs[zero], (120, 20))
        self.assertEqual(costs[negative], (90, -5))
        self.assertEqual(db.execute("SELECT cost_price FROM products WHERE id=10").fetchone()[0], 50)
        # 3.1.115 (owner, 14 Dec 2026: "if an issue is solved ... it will update the past sales"):
        # units already sold from a batch that had no price were recorded at cost 0 and showed a
        # full margin. They now take the batch's new price; the receipts' totals do not change.
        uses = {r[0]: r[1] for r in db.execute("SELECT sale_id, unit_cost FROM cost_layer_uses")}
        self.assertEqual(uses, {1: 110, 2: 120})
        self.assertEqual(db.execute("SELECT COUNT(*) FROM cost_layer_uses WHERE unit_cost=0").fetchone()[0], 0)

    def test_batch_fix_never_overwrites_a_price_and_is_idempotent(self):
        db = self.db
        db.execute("INSERT INTO products VALUES (10,'Feed','F',200,50,100,'kg',1)")
        blank = _layer(db, 10, 100, 0)
        db.commit()
        scan(db)
        first = repair_product_group(db, ADMIN, 10, "BATCH-NO-COST", {"unit_cost": 110})
        self.assertEqual(len(first["applied"]), 1)
        # A person fixed the price again before a stale second request arrived.
        db.execute("UPDATE cost_layers SET unit_cost=111 WHERE id=?", (blank,))
        db.commit()
        again = repair_product_group(db, ADMIN, 10, "BATCH-NO-COST", {"unit_cost": 999})
        self.assertEqual(again["applied"], [])
        self.assertEqual(db.execute("SELECT unit_cost FROM cost_layers WHERE id=?", (blank,)).fetchone()[0], 111)

    def test_older_batch_skipped_is_grouped_by_batch_used_and_moved_without_double_counting(self):
        db = self.db
        db.execute("INSERT INTO products VALUES (20,'Salt','S',60,40,14,'kg',1)")
        older = _layer(db, 20, 10, 50, code="JAN", created="2026-10-01 08:00:00", original=10)
        newer = _layer(db, 20, 4, 60, code="FEB", created="2026-11-01 08:00:00", original=10)
        for n in (1, 2, 3):
            _sale(db, n, f"RCP-{n}", [(20, "Salt", 2, 60)], day=f"2026-12-0{n}")
            _use(db, newer, 20, n, 2, 60)
        db.commit()
        scan(db)
        flat = _issues(db, "FIFO-SKIPPED")
        self.assertEqual(len(flat), 3)
        row = _row(grouped_issues(db, ADMIN), 20)
        problem = _problem(row, "FIFO-SKIPPED")
        self.assertEqual(problem["receipt_count"], 3)
        self.assertEqual([g["batch"]["layer_id"] for g in problem["batch_groups"]], [newer])
        line = problem["batch_groups"][0]["lines"][0]
        self.assertEqual(line["should_use_batch"]["layer_id"], older)
        self.assertEqual(problem["value_impact"]["amount"], 3 * 2 * (60 - 50))
        total_before = db.execute("SELECT SUM(remaining_qty) FROM cost_layers").fetchone()[0]
        out = repair_product_group(db, ADMIN, 20, "FIFO-SKIPPED", {})
        self.assertTrue(out["success"], out)
        self.assertEqual(len(out["applied"]), 3)
        rem = {r["id"]: r["remaining_qty"] for r in db.execute("SELECT id, remaining_qty FROM cost_layers")}
        self.assertEqual(rem, {older: 4, newer: 10})
        self.assertEqual(db.execute("SELECT SUM(remaining_qty) FROM cost_layers").fetchone()[0], total_before)
        self.assertEqual(
            {(r["layer_id"], r["unit_cost"]) for r in db.execute("SELECT layer_id, unit_cost FROM cost_layer_uses")},
            {(older, 50)},
        )
        again = repair_product_group(db, ADMIN, 20, "FIFO-SKIPPED", {})
        self.assertEqual(again["applied"], [])
        self.assertEqual(
            {r["id"]: r["remaining_qty"] for r in db.execute("SELECT id, remaining_qty FROM cost_layers")}, rem)

    def test_fifo_move_stops_when_the_older_batch_runs_out(self):
        db = self.db
        db.execute("INSERT INTO products VALUES (20,'Salt','S',60,40,9,'kg',1)")
        older = _layer(db, 20, 3, 50, created="2026-10-01 08:00:00", original=10)
        newer = _layer(db, 20, 6, 60, created="2026-11-01 08:00:00", original=10)
        for n in (1, 2):
            _sale(db, n, f"RCP-{n}", [(20, "Salt", 2, 60)], day=f"2026-12-0{n}")
            _use(db, newer, 20, n, 2, 60)
        db.commit()
        scan(db)
        before = db.execute("SELECT SUM(remaining_qty) FROM cost_layers").fetchone()[0]
        out = repair_product_group(db, ADMIN, 20, "FIFO-SKIPPED", {})
        self.assertEqual(len(out["applied"]), 1)
        self.assertEqual(len(out["skipped"]), 1)
        rem = {r["id"]: r["remaining_qty"] for r in db.execute("SELECT id, remaining_qty FROM cost_layers")}
        self.assertEqual(rem, {older: 1, newer: 8})
        self.assertEqual(db.execute("SELECT SUM(remaining_qty) FROM cost_layers").fetchone()[0], before)
        self.assertGreaterEqual(out["still_open"], 1)

    def test_expired_batch_write_off_touches_only_expired_batches(self):
        db = self.db
        db.execute("INSERT INTO products VALUES (30,'Milk','M',100,60,30,'l',1)")
        old = _layer(db, 30, 10, 60, code="OLD")
        fresh = _layer(db, 30, 20, 60, code="FRESH", created="2026-11-20 08:00:00")
        db.execute("UPDATE cost_layers SET expires_on='2020-01-01' WHERE id=?", (old,))
        db.execute("UPDATE cost_layers SET expires_on='2099-01-01' WHERE id=?", (fresh,))
        db.execute("ALTER TABLE cost_layers ADD COLUMN expiry_date TEXT")
        db.execute("UPDATE cost_layers SET expiry_date=expires_on")
        db.commit()
        scan(db)
        row = _row(grouped_issues(db, ADMIN), 30)
        problem = _problem(row, "BATCH-EXPIRED")
        self.assertEqual([g["batch"]["layer_id"] for g in problem["batch_groups"]], [old])
        no_reason = repair_product_group(db, ADMIN, 30, "BATCH-EXPIRED", {})
        self.assertEqual(no_reason["status"], 400)
        out = repair_product_group(db, ADMIN, 30, "BATCH-EXPIRED", {"reason": "Binned"})
        self.assertTrue(out["success"], out)
        rem = {r["id"]: r["remaining_qty"] for r in db.execute("SELECT id, remaining_qty FROM cost_layers")}
        self.assertEqual(rem, {old: 0, fresh: 20})
        self.assertEqual(db.execute("SELECT stock FROM products WHERE id=30").fetchone()[0], 20)

    def test_over_returned_lines_are_capped_only_after_confirmation(self):
        db = self.db
        db.execute("INSERT INTO products VALUES (40,'Cup','C',50,20,10,'pcs',1)")
        for n in (1, 2):
            _sale(db, n, f"RCP-{n}", [(40, "Cup", 2, 50)])
            db.execute("UPDATE sale_items SET returned_qty=5 WHERE sale_id=?", (n,))
        db.commit()
        scan(db)
        problem = _problem(_row(grouped_issues(db, ADMIN), 40), "RETURN-OVER")
        self.assertEqual((problem["receipt_count"], problem["units"]), (2, 6))
        self.assertEqual(repair_product_group(db, ADMIN, 40, "RETURN-OVER", {})["status"], 400)
        item = next(i for i in _issues(db, "RETURN-OVER") if i["evidence"]["sale_id"] == 2)
        out = repair_product_group(db, ADMIN, 40, "RETURN-OVER", {"confirm": True, "overrides": {str(item["id"]): 1}})
        self.assertTrue(out["success"], out)
        got = {r["sale_id"]: r["returned_qty"] for r in db.execute("SELECT sale_id, returned_qty FROM sale_items")}
        self.assertEqual(got, {1: 2, 2: 1})
        self.assertEqual(db.execute("SELECT stock FROM products WHERE id=40").fetchone()[0], 10)

    def test_a_problem_without_a_whole_product_fix_says_so(self):
        db = self.db
        db.execute("INSERT INTO products VALUES (50,'Bare','B',80,NULL,4,'kg',1)")
        db.commit()
        scan(db)
        problem = _problem(_row(grouped_issues(db, ADMIN), 50), "INV-NO-BUYING-PRICE")
        self.assertIsNone(problem["bulk"])
        self.assertEqual(problem["issue_count"], 1)
        out = repair_product_group(db, ADMIN, 50, "INV-NO-BUYING-PRICE", {"cost_price": 10})
        self.assertEqual(out["status"], 422)


if __name__ == "__main__":
    unittest.main()
