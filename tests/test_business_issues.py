"""Issues Centre rules: bad records are found, clean records are not."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest

os.environ["MBT_DATA_ROOT"] = tempfile.mkdtemp(prefix="mbt-issues-")
os.environ["MBT_TEST_INSTANCE"] = "1"

from desktop.utils.business_issues import (  # noqa: E402
    dismiss_issue,
    list_issues,
    scan,
    set_rule_mode,
    snooze_issue,
    summary,
)
from desktop.utils.issue_repairs import repair_issue  # noqa: E402


def _db():
    path = tempfile.mktemp(suffix=".db")
    conn = sqlite3.connect(path)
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
            id INTEGER PRIMARY KEY, sale_id INTEGER, product_id INTEGER,
            product_name TEXT, quantity REAL, total REAL)"""
    )
    conn.execute(
        """CREATE TABLE cost_layer_uses (
            id INTEGER PRIMARY KEY, sale_id INTEGER, product_id INTEGER,
            quantity REAL, unit_cost REAL, reversed INTEGER DEFAULT 0)"""
    )
    conn.execute(
        """CREATE TABLE cost_layers (
            id INTEGER PRIMARY KEY, product_id INTEGER, remaining_qty REAL, unit_cost REAL)"""
    )
    conn.execute(
        """CREATE TABLE debt_invoices (
            id INTEGER PRIMARY KEY, invoice_number TEXT, sale_id INTEGER,
            customer_name TEXT, total_amount REAL, amount_paid REAL, balance REAL, status TEXT)"""
    )
    conn.execute(
        """CREATE TABLE journal_entries (
            id INTEGER PRIMARY KEY, entry_number TEXT, status TEXT, deleted_at TEXT)"""
    )
    conn.execute(
        """CREATE TABLE journal_lines (
            id INTEGER PRIMARY KEY, journal_id INTEGER, debit REAL, credit REAL)"""
    )
    conn.execute(
        """CREATE TABLE stock_consumptions (
            id INTEGER PRIMARY KEY, reference_no TEXT, voided INTEGER DEFAULT 0)"""
    )
    conn.execute(
        """CREATE TABLE stock_consumption_items (
            id INTEGER PRIMARY KEY, consumption_id INTEGER, product_name TEXT, quantity REAL)"""
    )
    conn.execute(
        """CREATE TABLE stocktakes (
            id INTEGER PRIMARY KEY, name TEXT, status TEXT, created_at TEXT)"""
    )
    conn.execute(
        """CREATE TABLE stock_receipts (
            id INTEGER PRIMARY KEY, receipt_number TEXT, reference_note TEXT)"""
    )
    conn.execute(
        """CREATE TABLE stock_receipt_lines (
            id INTEGER PRIMARY KEY, receipt_id INTEGER, product_name TEXT, quantity REAL)"""
    )
    conn.execute(
        """CREATE TABLE sync_queue (
            id INTEGER PRIMARY KEY, action_type TEXT, payload TEXT, status TEXT, created_at TEXT)"""
    )
    return conn


CASHIER = {"id": 2, "username": "cashier", "role": "cashier", "permission_grants": [], "permission_denials": []}
ADMIN = {"id": 1, "username": "admin", "role": "admin", "permission_grants": [], "permission_denials": []}
SUPER = {"id": 3, "username": "owner", "role": "superadmin", "permission_grants": [], "permission_denials": []}


class IssueRuleTests(unittest.TestCase):
    def setUp(self):
        self.db = _db()

    def tearDown(self):
        self.db.close()

    def _codes(self, user=ADMIN, status="open"):
        return {item["rule_code"] for item in list_issues(self.db, user, status)}

    def test_clean_records_are_not_flagged(self):
        self.db.execute(
            "INSERT INTO products VALUES (1,'Sugar','QA',150,100,10,'kg',1)"
        )
        self.db.execute(
            """INSERT INTO sales VALUES (1,'RCP-1',150,150,'cash','completed','2026-11-15','2026-11-15T10:00:00','')"""
        )
        self.db.execute(
            "INSERT INTO sale_items VALUES (1,1,1,'Sugar',1,150)"
        )
        self.db.execute(
            "INSERT INTO cost_layer_uses VALUES (1,1,1,1,100,0)"
        )
        self.db.execute(
            "INSERT INTO journal_entries VALUES (1,'JE-1','posted',NULL)"
        )
        self.db.execute("INSERT INTO journal_lines VALUES (1,1,150,0)")
        self.db.execute("INSERT INTO journal_lines VALUES (2,1,0,150)")
        self.db.execute(
            "INSERT INTO debt_invoices VALUES (1,'INV-1',NULL,'Ada',100,40,60,'pending')"
        )
        self.db.commit()
        scan(self.db)
        self.assertEqual(self._codes(), set())
        self.assertEqual(summary(self.db, ADMIN)["open"], 0)

    def test_each_bad_record_is_found_once(self):
        self.db.execute("INSERT INTO products VALUES (1,'Bare','B',80,0,4,'kg',1)")
        self.db.execute("INSERT INTO products VALUES (2,'Minus','M',50,-5,1,'pcs',1)")
        self.db.execute("INSERT INTO products VALUES (3,'Loss','L',40,90,2,'pcs',1)")
        self.db.execute("INSERT INTO products VALUES (4,'Empty','E',10,5,-2,'pcs',1)")
        self.db.execute(
            "INSERT INTO sales VALUES (2,'RCP-U',80,80,'cash','completed','2026-11-15','2026-11-15T10:00:00','ABC')"
        )
        self.db.execute("INSERT INTO sale_items VALUES (2,2,1,'Bare',1,80)")
        self.db.execute(
            "INSERT INTO sales VALUES (3,'RCP-S',200,50,'cash','completed','2026-11-15','2026-11-15T10:00:00','ABC')"
        )
        self.db.execute(
            "INSERT INTO debt_invoices VALUES (2,'INV-BAD',NULL,'Bea',100,10,50,'pending')"
        )
        self.db.execute("INSERT INTO journal_entries VALUES (3,'JE-BAD','posted',NULL)")
        self.db.execute("INSERT INTO journal_lines VALUES (3,3,10,0)")
        self.db.execute("INSERT INTO journal_lines VALUES (4,3,0,4)")
        self.db.execute("INSERT INTO stock_consumptions VALUES (1,'AUTO-1',0)")
        self.db.execute("INSERT INTO stock_consumption_items VALUES (1,1,'Bare',0)")
        self.db.execute("INSERT INTO stock_receipts VALUES (1,'GRN-1','REF-1')")
        self.db.execute("INSERT INTO stock_receipts VALUES (2,'GRN-2','REF-1')")
        self.db.execute("INSERT INTO stock_receipt_lines VALUES (1,1,'Bare',0)")
        self.db.execute(
            "INSERT INTO sync_queue VALUES (1,'sale','{}','pending','2020-01-01T00:00:00')"
        )
        self.db.commit()
        first = scan(self.db)
        second = scan(self.db)
        codes = self._codes()
        self.assertIn("INV-NO-BUYING-PRICE", codes)
        self.assertIn("INV-NEGATIVE-COST", codes)
        self.assertIn("INV-SELL-BELOW-COST", codes)
        self.assertIn("INV-NEGATIVE-STOCK", codes)
        self.assertIn("SALE-UNCOSTED", codes)
        self.assertIn("SALE-PAY-SHORT", codes)
        self.assertIn("SALE-MPESA-DUP", codes)
        self.assertIn("DEBT-BALANCE", codes)
        self.assertIn("ACCT-UNBALANCED", codes)
        self.assertIn("CONSUME-BAD-QTY", codes)
        self.assertIn("DELIVERY-BAD-QTY", codes)
        self.assertIn("DELIVERY-DUP-REF", codes)
        self.assertIn("SYNC-WAITING", codes)
        self.assertNotIn("INV-LOW-MARGIN", codes)
        self.assertEqual(second["opened"], 0)
        self.assertGreater(first["detected"], 10)
        rows = self.db.execute(
            "SELECT fingerprint, COUNT(*) c FROM business_issues GROUP BY fingerprint HAVING c>1"
        ).fetchall()
        self.assertEqual(rows, [])

    def test_cashier_does_not_see_cost_or_dismiss_stock(self):
        self.db.execute("INSERT INTO products VALUES (1,'Bare','B',80,0,4,'kg',1)")
        self.db.execute("INSERT INTO products VALUES (4,'Empty','E',10,5,-2,'pcs',1)")
        self.db.commit()
        scan(self.db)
        cashier_codes = self._codes(CASHIER)
        self.assertNotIn("INV-NO-BUYING-PRICE", cashier_codes)
        self.assertNotIn("INV-NEGATIVE-STOCK", cashier_codes)
        self.assertIn("INV-NEGATIVE-STOCK", self._codes(ADMIN))
        issue = next(
            item for item in list_issues(self.db, ADMIN)
            if item["rule_code"] == "INV-NEGATIVE-STOCK"
        )
        denied = dismiss_issue(self.db, CASHIER, issue["id"], "not my job")
        self.assertEqual(denied["status"], 403)
        self.assertEqual(self._codes(CASHIER), set())

    def test_correction_resolves_and_dismiss_needs_a_reason(self):
        self.db.execute("INSERT INTO products VALUES (1,'Bare','B',80,0,4,'kg',1)")
        self.db.commit()
        scan(self.db)
        issue = list_issues(self.db, ADMIN)[0]
        self.assertEqual(dismiss_issue(self.db, ADMIN, issue["id"], "no")["status"], 400)
        saved = dismiss_issue(self.db, ADMIN, issue["id"], "Seasonal sample, price is intentional")
        self.assertEqual(saved["status"], "dismissed")
        scan(self.db)
        self.assertEqual(self._codes(ADMIN), set())
        self.assertEqual(self._codes(ADMIN, "dismissed"), {"INV-NO-BUYING-PRICE"})
        self.db.execute("UPDATE products SET cost_price=20 WHERE id=1")
        self.db.commit()
        scan(self.db)
        self.assertEqual(self._codes(ADMIN, "resolved"), {"INV-NO-BUYING-PRICE"})

    def test_critical_journal_cannot_be_snoozed_or_disabled(self):
        self.db.execute("INSERT INTO journal_entries VALUES (1,'JE-BAD','posted',NULL)")
        self.db.execute("INSERT INTO journal_lines VALUES (1,1,9,0)")
        self.db.commit()
        scan(self.db)
        issue = list_issues(self.db, SUPER)[0]
        self.assertEqual(issue["severity"], "critical")
        self.assertEqual(snooze_issue(self.db, SUPER, issue["id"], 1, "later")["status"], 403)
        self.assertEqual(dismiss_issue(self.db, ADMIN, issue["id"], "ignore it")["status"], 403)
        blocked = set_rule_mode(self.db, "ACCT-UNBALANCED", "disabled", "owner")
        self.assertEqual(blocked["status"], 403)

    def test_a_disabled_rule_stops_appearing(self):
        self.db.execute("INSERT INTO products VALUES (1,'Bare','B',80,0,4,'kg',1)")
        self.db.commit()
        scan(self.db)
        self.assertIn("INV-NO-BUYING-PRICE", self._codes())
        set_rule_mode(self.db, "INV-NO-BUYING-PRICE", "disabled", "owner")
        self.assertNotIn("INV-NO-BUYING-PRICE", self._codes())

    def test_shadow_margin_is_hidden_unless_requested(self):
        self.db.execute("INSERT INTO products VALUES (1,'Tight','T',100,96,3,'pcs',1)")
        self.db.commit()
        scan(self.db)
        self.assertEqual(self._codes(), set())
        shown = list_issues(self.db, SUPER, include_shadow=True)
        self.assertEqual({item["rule_code"] for item in shown}, {"INV-LOW-MARGIN"})

    def test_missing_batch_cost_is_repaired_without_touching_other_batches(self):
        self.db.execute("INSERT INTO products VALUES (10,'Feed','F',200,50,230,'kg',1)")
        self.db.execute("INSERT INTO cost_layers VALUES (1,10,50,100)")
        self.db.execute("INSERT INTO cost_layers VALUES (2,10,100,NULL)")
        self.db.execute("INSERT INTO cost_layers VALUES (3,10,80,120)")
        self.db.commit()
        scan(self.db)
        issues = [item for item in list_issues(self.db, ADMIN) if item["rule_code"] == "BATCH-NO-COST"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["entity_id"], "2")
        refused = repair_issue(self.db, CASHIER, issues[0]["id"], {"unit_cost": 110})
        self.assertEqual(refused["status"], 403)
        missing = repair_issue(self.db, ADMIN, issues[0]["id"], {})
        self.assertEqual(missing["status"], 400)
        self.assertIsNone(self.db.execute("SELECT unit_cost FROM cost_layers WHERE id=2").fetchone()[0])
        saved = repair_issue(self.db, ADMIN, issues[0]["id"], {"unit_cost": 110})
        self.assertTrue(saved["resolved"])
        self.assertEqual(self.db.execute("SELECT unit_cost FROM cost_layers WHERE id=1").fetchone()[0], 100)
        self.assertEqual(self.db.execute("SELECT unit_cost FROM cost_layers WHERE id=2").fetchone()[0], 110)
        self.assertEqual(self.db.execute("SELECT unit_cost FROM cost_layers WHERE id=3").fetchone()[0], 120)
        self.assertEqual(self.db.execute("SELECT cost_price FROM products WHERE id=10").fetchone()[0], 50)
        again = repair_issue(self.db, ADMIN, issues[0]["id"], {"unit_cost": 999})
        self.assertEqual(again["status"], 409)
        self.assertEqual(self.db.execute("SELECT unit_cost FROM cost_layers WHERE id=2").fetchone()[0], 110)
        self.assertEqual(self._codes(ADMIN), set())

    def test_debt_balance_uses_the_invoice_figures(self):
        self.db.execute(
            "INSERT INTO debt_invoices VALUES (7,'INV-7',1,'Asha',1000,400,1000,'open')"
        )
        self.db.commit()
        scan(self.db)
        issue = next(item for item in list_issues(self.db, ADMIN) if item["rule_code"] == "DEBT-BALANCE")
        saved = repair_issue(self.db, ADMIN, issue["id"], {})
        self.assertTrue(saved["resolved"])
        row = self.db.execute("SELECT total_amount, amount_paid, balance FROM debt_invoices WHERE id=7").fetchone()
        self.assertEqual((row[0], row[1], row[2]), (1000, 400, 600))

    def test_negative_stock_requires_a_counted_quantity_and_reason(self):
        self.db.execute("INSERT INTO products VALUES (4,'Empty','E',10,5,-2,'pcs',1)")
        self.db.execute("INSERT INTO products VALUES (5,'Fine','OK',10,5,3,'pcs',1)")
        self.db.commit()
        scan(self.db)
        issue = next(item for item in list_issues(self.db, ADMIN) if item["rule_code"] == "INV-NEGATIVE-STOCK")
        self.assertEqual(repair_issue(self.db, ADMIN, issue["id"], {"counted_qty": 0})["status"], 400)
        self.assertEqual(self.db.execute("SELECT stock FROM products WHERE id=4").fetchone()[0], -2)
        saved = repair_issue(self.db, ADMIN, issue["id"], {"counted_qty": 0, "reason": "Shelf count was zero"})
        self.assertTrue(saved["resolved"])
        self.assertEqual(self.db.execute("SELECT stock FROM products WHERE id=4").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT stock FROM products WHERE id=5").fetchone()[0], 3)

    def test_uncosted_sale_uses_the_entered_cost_not_the_product_card(self):
        # The repair writes through the app's real cost tables (batch id is NOT NULL there).
        from desktop.utils.stock_layers import ensure_cost_layers
        self.db.execute("DROP TABLE cost_layer_uses")
        self.db.execute("DROP TABLE cost_layers")
        ensure_cost_layers(self.db)
        self.db.execute("INSERT INTO products VALUES (1,'Sugar','QA',150,40,10,'kg',1)")
        self.db.execute(
            "INSERT INTO sales VALUES (1,'RCP-1',150,150,'cash','completed',date('now'),datetime('now'),'')"
        )
        self.db.execute("INSERT INTO sale_items VALUES (1,1,1,'Sugar',2,150)")
        self.db.commit()
        scan(self.db)
        issue = next(item for item in list_issues(self.db, ADMIN) if item["rule_code"] == "SALE-UNCOSTED")
        self.assertEqual(repair_issue(self.db, ADMIN, issue["id"], {})["status"], 400)
        saved = repair_issue(self.db, ADMIN, issue["id"], {"unit_cost": 90})
        self.assertTrue(saved["resolved"])
        use = self.db.execute("SELECT quantity, unit_cost FROM cost_layer_uses").fetchone()
        self.assertEqual((use[0], use[1]), (2, 90))
        self.assertEqual(self.db.execute("SELECT total FROM sales WHERE id=1").fetchone()[0], 150)
        self.assertEqual(self.db.execute("SELECT cost_price FROM products WHERE id=1").fetchone()[0], 40)

    def test_expiry_write_off_touches_only_the_expired_batch(self):
        from datetime import timedelta
        from desktop.utils.shop_time import shop_today
        today = shop_today()
        expired_on = (today - timedelta(days=30)).isoformat()
        near_on = (today + timedelta(days=3)).isoformat()
        later_on = (today + timedelta(days=40)).isoformat()
        self.db.execute("ALTER TABLE cost_layers ADD COLUMN expiry_date TEXT")
        self.db.execute("INSERT INTO products VALUES (1,'Feed','F',80,40,62,'kg',1)")
        self.db.execute(
            "INSERT INTO cost_layers (id, product_id, remaining_qty, unit_cost, expiry_date) VALUES (1,1,12,100,?)",
            (expired_on,))
        self.db.execute(
            "INSERT INTO cost_layers (id, product_id, remaining_qty, unit_cost, expiry_date) VALUES (2,1,20,110,?)",
            (near_on,))
        self.db.execute(
            "INSERT INTO cost_layers (id, product_id, remaining_qty, unit_cost, expiry_date) VALUES (3,1,30,120,?)",
            (later_on,))
        self.db.commit()
        scan(self.db)
        codes = {(item["rule_code"], item["entity_id"]) for item in list_issues(self.db, ADMIN)}
        self.assertIn(("BATCH-EXPIRED", "1"), codes)
        self.assertIn(("BATCH-NEAR-EXPIRY", "2"), codes)
        self.assertNotIn(("BATCH-EXPIRED", "3"), codes)
        expired = next(item for item in list_issues(self.db, ADMIN) if item["rule_code"] == "BATCH-EXPIRED")
        self.assertEqual(repair_issue(self.db, ADMIN, expired["id"], {})["status"], 400)
        saved = repair_issue(self.db, ADMIN, expired["id"], {"action": "write_off", "reason": "Expired on the shelf"})
        self.assertTrue(saved["resolved"])
        rows = self.db.execute("SELECT id, remaining_qty FROM cost_layers ORDER BY id").fetchall()
        self.assertEqual([tuple(row) for row in rows], [(1, 0), (2, 20), (3, 30)])
        self.assertEqual(self.db.execute("SELECT stock FROM products WHERE id=1").fetchone()[0], 50)
        near = [item for item in list_issues(self.db, ADMIN) if item["rule_code"] == "BATCH-NEAR-EXPIRY"]
        self.assertEqual(len(near), 1)

    def test_fifo_move_uses_the_older_batch_cost(self):
        self.db.execute("ALTER TABLE cost_layer_uses ADD COLUMN layer_id INTEGER")
        self.db.execute("INSERT INTO products VALUES (1,'Feed','F',80,40,130,'kg',1)")
        self.db.execute("INSERT INTO cost_layers VALUES (1,1,50,100)")
        self.db.execute("INSERT INTO cost_layers VALUES (2,1,100,110)")
        self.db.execute(
            "INSERT INTO sales VALUES (1,'RCP-1',1200,1200,'cash','completed',date('now'),datetime('now'),'')"
        )
        self.db.execute("INSERT INTO cost_layer_uses (id, sale_id, product_id, quantity, unit_cost, reversed, layer_id) VALUES (1,1,1,20,110,0,2)")
        self.db.commit()
        scan(self.db)
        issue = next(item for item in list_issues(self.db, ADMIN) if item["rule_code"] == "FIFO-SKIPPED")
        self.assertEqual(repair_issue(self.db, ADMIN, issue["id"], {})["status"], 400)
        saved = repair_issue(self.db, ADMIN, issue["id"], {"confirm": True})
        self.assertTrue(saved["resolved"])
        use = self.db.execute("SELECT layer_id, unit_cost FROM cost_layer_uses WHERE id=1").fetchone()
        self.assertEqual((use[0], use[1]), (1, 100))
        self.assertEqual(self.db.execute("SELECT remaining_qty FROM cost_layers WHERE id=1").fetchone()[0], 30)
        self.assertEqual(self.db.execute("SELECT remaining_qty FROM cost_layers WHERE id=2").fetchone()[0], 120)
        self.assertEqual(self.db.execute("SELECT total FROM sales WHERE id=1").fetchone()[0], 1200)
        self.assertEqual(self.db.execute("SELECT cost_price FROM products WHERE id=1").fetchone()[0], 40)
        self.assertEqual(repair_issue(self.db, ADMIN, issue["id"], {"confirm": True})["status"], 409)

    def test_over_return_is_capped_without_a_new_sale(self):
        self.db.execute("ALTER TABLE sale_items ADD COLUMN returned_qty REAL DEFAULT 0")
        self.db.execute("INSERT INTO products VALUES (1,'Sugar','QA',150,40,10,'kg',1)")
        self.db.execute(
            "INSERT INTO sales VALUES (1,'RCP-1',150,150,'cash','completed',date('now'),datetime('now'),'')"
        )
        self.db.execute("INSERT INTO sale_items (id, sale_id, product_id, product_name, quantity, total, returned_qty) VALUES (1,1,1,'Sugar',2,150,5)")
        self.db.commit()
        scan(self.db)
        issue = next(item for item in list_issues(self.db, ADMIN) if item["rule_code"] == "RETURN-OVER")
        self.assertEqual(repair_issue(self.db, ADMIN, issue["id"], {"returned_qty": 9})["status"], 400)
        saved = repair_issue(self.db, ADMIN, issue["id"], {"returned_qty": 2})
        self.assertTrue(saved["resolved"])
        self.assertEqual(self.db.execute("SELECT returned_qty FROM sale_items WHERE id=1").fetchone()[0], 2)
        self.assertEqual(self.db.execute("SELECT stock FROM products WHERE id=1").fetchone()[0], 10)

    def test_cashier_void_grant_is_removed_for_that_user_only(self):
        self.db.execute(
            """CREATE TABLE users (
                id INTEGER PRIMARY KEY, username TEXT, role TEXT, is_active INTEGER,
                permission_grants TEXT)"""
        )
        self.db.execute("INSERT INTO users VALUES (2,'mercy','cashier',1,?)", ('["inventory.adjust_stock","sales.refund"]',))
        self.db.execute("INSERT INTO users VALUES (3,'anne','cashier',1,'[]')")
        self.db.commit()
        scan(self.db)
        issue = next(item for item in list_issues(self.db, ADMIN) if item["rule_code"] == "PERM-DRIFT")
        self.assertEqual(issue["entity_id"], "2:inventory.adjust_stock")
        self.assertEqual(repair_issue(self.db, CASHIER, issue["id"], {"confirm": True})["status"], 403)
        saved = repair_issue(self.db, ADMIN, issue["id"], {"confirm": True})
        self.assertTrue(saved["resolved"])
        import json
        grants = json.loads(self.db.execute("SELECT permission_grants FROM users WHERE id=2").fetchone()[0])
        self.assertEqual(grants, ["sales.refund"])
        self.assertEqual(self.db.execute("SELECT permission_grants FROM users WHERE id=3").fetchone()[0], "[]")

    def test_missing_backup_is_marked_failed_without_a_restore(self):
        self.db.execute(
            """CREATE TABLE cc_backup_history (
                id INTEGER PRIMARY KEY, status TEXT, path TEXT, size_bytes INTEGER, detail TEXT)"""
        )
        self.db.execute("INSERT INTO cc_backup_history VALUES (1,'ok','C:/missing/backup.mbtenc',100,'')")
        self.db.execute("INSERT INTO cc_backup_history VALUES (2,'ok','C:/missing/MBT_POS_DB_local_now.zip',100,'')")
        self.db.commit()
        scan(self.db)
        issues = [item for item in list_issues(self.db, ADMIN) if item["rule_code"] == "BACKUP-UNVERIFIED"]
        self.assertEqual([item["entity_id"] for item in issues], ["2"])
        saved = repair_issue(self.db, ADMIN, issues[0]["id"], {"confirm": True})
        self.assertTrue(saved["resolved"])
        cloud = self.db.execute("SELECT status FROM cc_backup_history WHERE id=1").fetchone()
        row = self.db.execute("SELECT status, detail FROM cc_backup_history WHERE id=2").fetchone()
        self.assertEqual(cloud[0], "ok")
        self.assertEqual(row[0], "failed")
        self.assertIn("Not restored", row[1])

    def test_unbalanced_journal_gets_an_adjustment_and_stays_posted(self):
        self.db.execute("ALTER TABLE journal_entries ADD COLUMN source_id TEXT")
        self.db.execute("ALTER TABLE journal_entries ADD COLUMN description TEXT")
        self.db.execute("ALTER TABLE journal_entries ADD COLUMN total_debit REAL")
        self.db.execute("ALTER TABLE journal_entries ADD COLUMN total_credit REAL")
        self.db.execute("INSERT INTO journal_entries (id, entry_number, status, deleted_at) VALUES (1,'JE-BAD','posted',NULL)")
        self.db.execute("INSERT INTO journal_lines VALUES (1,1,9,0)")
        self.db.commit()
        scan(self.db)
        issue = next(item for item in list_issues(self.db, SUPER) if item["rule_code"] == "ACCT-UNBALANCED")
        saved = repair_issue(self.db, SUPER, issue["id"], {"debit_account": "Suspense", "credit_account": "Sales"})
        self.assertFalse(saved["resolved"])
        original = self.db.execute("SELECT debit, credit FROM journal_lines WHERE journal_id=1").fetchone()
        self.assertEqual((original[0], original[1]), (9, 0))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0], 2)
        again = repair_issue(self.db, SUPER, issue["id"], {"debit_account": "Suspense", "credit_account": "Sales"})
        self.assertEqual(again["status"], 409)

    def test_scan_of_three_hundred_products_stays_quick(self):
        for i in range(300):
            self.db.execute(
                "INSERT INTO products VALUES (?,?,?,?,?,?,?,1)",
                (i + 1, f"Item {i}", f"SKU-{i}", 100, 40, 5, "pcs"),
            )
        self.db.commit()
        started = time.perf_counter()
        scan(self.db)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 2.0)
        self.assertEqual(summary(self.db, ADMIN)["open"], 0)


if __name__ == "__main__":
    unittest.main()
