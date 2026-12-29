"""3.1.122: original_total=0 sale journals, duplicate COGS repair, trial-balance dates.

Disposable shop only. Older web receipts stored original_total as the migration
default 0. Early sale journals posted COGS from the product card, then a later
cost correction posted the same cost again.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from datetime import date
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TABS = '["dashboard","sales","receipts","consumption","inventory","reports"]'
PIN = "135790"
TODAY = date.today().isoformat()
OCT = "2026-10-15"
NOV = "2026-11-05"


class _Shop(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db_path = os.path.join(self._tmp.name, "shop.db")
        self._env = patch.dict(os.environ, {
            "MBT_DATA_ROOT": self._tmp.name,
            "APPDATA": os.path.join(self._tmp.name, "roaming"),
            "LOCALAPPDATA": os.path.join(self._tmp.name, "local"),
            "PROGRAMDATA": os.path.join(self._tmp.name, "programdata"),
            "MBT_TEST_INSTANCE": "1",
        })
        self._env.start()
        self._patches = [
            patch("mbt_paths.get_db_path", return_value=self._db_path),
            patch("desktop.utils.api_client.get_db_path", return_value=self._db_path),
        ]
        for item in self._patches:
            item.start()
        import desktop.utils.api_client as ac
        ac._SCHEMA_READY = False
        self.ac = ac
        db = ac._db()
        for name, role in (("owner", "superadmin"), ("mercy", "cashier"), ("mgr", "manager"), ("ada", "admin")):
            db.execute(
                "INSERT INTO users (username, password_hash, role, full_name, is_active, tab_permissions) "
                "VALUES (?,?,?,?,1,?)",
                (name, ac._hash_pw(name + "-pass"), role, name.title(), TABS),
            )
        from desktop.utils.security import _pin_hash
        db.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('superadmin_pin_hash', ?)",
                   (_pin_hash(PIN),))
        db.commit()
        self.ids = {r["username"]: r["id"] for r in db.execute("SELECT id, username FROM users")}
        db.close()
        import backend.app as appmod
        appmod.DB_PATH = self._db_path
        self.client = appmod.app.test_client()
        self.owner = self._api("owner")
        self.admin = self._api("ada")

    def tearDown(self):
        for item in self._patches:
            item.stop()
        self._env.stop()
        self._tmp.cleanup()
        self.ac._SCHEMA_READY = False

    def _api(self, name):
        api = self.ac.APIClient()
        api._user_id = self.ids[name]
        api._username = name
        api._role = {"owner": "superadmin", "mercy": "cashier", "mgr": "manager", "ada": "admin"}[name]
        return api

    def _login(self, name):
        r = self.client.post("/api/auth/login", json={"username": name, "password": name + "-pass"})
        self.assertEqual(r.status_code, 200, r.get_json())
        return {"Authorization": "Bearer " + r.get_json()["token"]}

    def q(self, sql, *args):
        db = self.ac._db()
        try:
            return [dict(r) for r in db.execute(sql, args).fetchall()]
        finally:
            db.close()

    def stock_map(self):
        return {row["id"]: float(row["stock"]) for row in self.q("SELECT id, stock FROM products")}

    def fifo_map(self):
        return [
            (row["id"], row["product_id"], float(row["remaining_qty"]), float(row["unit_cost"]), row["source_type"])
            for row in self.q("SELECT id, product_id, remaining_qty, unit_cost, source_type FROM cost_layers ORDER BY id")
        ]

    def sale_totals(self):
        return {
            row["id"]: (float(row["total"]), row["status"], row["sale_date"], float(row["original_total"] or 0))
            for row in self.q("SELECT id, total, status, sale_date, original_total FROM sales")
        }

    def trial_balanced(self, as_of=None, start=None):
        from desktop.utils.accounting_engine import trial_balance
        db = self.ac._db()
        try:
            tb = trial_balance(db, as_of or TODAY, start)
        finally:
            db.close()
        self.assertEqual(round(float(tb["total_debit"]), 2), round(float(tb["total_credit"]), 2))
        self.assertTrue(tb.get("balanced"))
        return tb

    def cogs_5000(self):
        row = self.q(
            """SELECT COALESCE(SUM(l.debit - l.credit),0) AS n
               FROM journal_lines l JOIN journal_entries j ON j.id=l.journal_id
               WHERE l.account_code='5000' AND j.status='posted' AND j.deleted_at IS NULL"""
        )[0]
        return round(float(row["n"] or 0), 2)

    def product(self, name, price, cost, stock):
        made = self.owner.create_product({
            "name": name, "sku": name[:10].upper().replace(" ", ""), "price": price,
            "cost_price": cost, "stock": stock, "unit": "pcs",
        })
        self.assertTrue(made.get("success"), made)
        return made["id"]

    def sell(self, pid, qty, price, token, day, method="Cash", paid=None, customer_id=None,
             discount=0, change=0, electronic=0, original_total=None, tenders=None):
        subtotal = round(qty * price, 2)
        total = round(subtotal - discount, 2)
        body = {
            "items": [{"product_id": pid, "quantity": qty, "unit_price": price}],
            "subtotal": subtotal, "discount": discount, "tax": 0, "total": total,
            "payment_method": method, "amount_paid": (total + change) if paid is None else paid,
            "change_amount": change, "client_token": token, "sale_date": day,
        }
        if customer_id:
            body["customer_id"] = customer_id
        if electronic:
            body["electronic_paid"] = electronic
        if original_total is not None:
            body["original_total"] = original_total
        if tenders:
            body["payment_tenders"] = tenders
            body["payment_method"] = "Mixed"
        out = self.owner.create_sale(body)
        self.assertTrue(out.get("success"), out)
        return out

    def strip_sale_journals(self, sale_ids):
        db = self.ac._db()
        for sale_id in sale_ids:
            db.execute(
                "DELETE FROM journal_lines WHERE journal_id IN ("
                "SELECT id FROM journal_entries WHERE source_module='sales' "
                "AND (source_id=? OR source_id LIKE ?) AND entry_type IN ('sale','sale_unvoid'))",
                (str(sale_id), str(sale_id) + "#%"),
            )
            db.execute(
                "DELETE FROM journal_entries WHERE source_module='sales' "
                "AND (source_id=? OR source_id LIKE ?) AND entry_type IN ('sale','sale_unvoid')",
                (str(sale_id), str(sale_id) + "#%"),
            )
        db.commit()
        db.close()

    def force_original_total_zero(self, sale_ids):
        db = self.ac._db()
        for sale_id in sale_ids:
            db.execute("UPDATE sales SET original_total=0 WHERE id=?", (sale_id,))
        db.commit()
        db.close()

    def sale_revenue_credit(self, sale_id):
        row = self.q(
            """SELECT COALESCE(SUM(l.credit),0) AS n FROM journal_lines l
               JOIN journal_entries j ON j.id=l.journal_id
               WHERE l.account_code='4000' AND j.source_module='sales' AND j.source_id=?
                 AND j.entry_type='sale' AND j.reversed_by_id IS NULL""",
            str(sale_id),
        )[0]
        return round(float(row["n"] or 0), 2)

    def add_duplicate_correction(self, sale_id, product_id, qty, cost, day):
        from desktop.utils.accounting_engine import post_journal
        from desktop.utils.cost_reconciliation import ensure_reconciliation
        db = self.ac._db()
        try:
            ensure_reconciliation(db)
            db.execute(
                """INSERT INTO cost_reconciliations
                   (sale_id, product_id, product_name, quantity, previous_unit_cost, new_unit_cost,
                    revenue, reason, evidence, username, created_at, affects_historical_profit)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,1)""",
                (sale_id, product_id, "dup", qty, None, cost, None,
                 "later cost backfill", "qa", "owner", day + "T12:00:00"),
            )
            recon_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            posted = post_journal(
                db,
                [
                    {"account_code": "5000", "debit": round(qty * cost, 2), "memo": "dup cogs"},
                    {"account_code": "3200", "credit": round(qty * cost, 2), "memo": "dup equity"},
                ],
                description=f"Cost recorded later for sale {sale_id}",
                entry_date=day,
                source_module="sales",
                source_id=f"cost_recon:{int(recon_id)}",
                entry_type="cost_correction",
                username="owner",
            )
            self.assertTrue(posted.get("success"), posted)
            db.commit()
            return recon_id
        finally:
            db.close()


class OriginalTotalBackfill(_Shop):
    def test_zero_original_total_posts_discount_split_credit_change_and_cogs(self):
        rice = self.product("Zero Rice", 100, 40, 80)
        beans = self.product("Zero Beans", 80, 30, 80)
        customer = self.owner.create_customer({"name": "Amina Credit", "phone": "0700000001"})
        cid = customer.get("id") or customer.get("customer_id")

        discounted = self.sell(rice, 2, 100, "disc-1", OCT, discount=20)
        split = self.sell(
            beans, 2, 80, "split-1", OCT,
            tenders=[{"method": "Cash", "amount": 60}, {"method": "M-Pesa", "amount": 100}],
        )
        electronic = self.sell(rice, 1, 100, "elec-1", NOV, method="M-Pesa")
        changed = self.sell(rice, 1, 100, "chg-1", NOV, paid=150, change=50)
        credit = self.sell(beans, 1, 80, "cred-1", NOV, method="Credit Sale", paid=0, customer_id=cid)
        partial = self.sell(rice, 1, 100, "part-1", NOV, method="Credit Sale", paid=40, customer_id=cid)
        kept = self.sell(rice, 1, 100, "kept-1", NOV, original_total=100)
        voided = self.sell(beans, 1, 80, "void-1", OCT)
        self.owner.void_sale(voided["sale_id"], "wrong item")

        missing = [
            discounted["sale_id"], split["sale_id"], electronic["sale_id"],
            changed["sale_id"], credit["sale_id"], partial["sale_id"], kept["sale_id"],
        ]
        self.strip_sale_journals(missing)
        self.force_original_total_zero(missing + [voided["sale_id"]])
        db = self.ac._db()
        db.execute("UPDATE sales SET original_total=100 WHERE id=?", (kept["sale_id"],))
        db.commit()
        db.close()

        headers = self._login("owner")
        preview = self.client.get("/api/finance/sale-journals/backfill", headers=headers).get_json()
        self.assertGreaterEqual(int(preview["eligible_sales"]), 7)
        posted = self.client.post("/api/finance/sale-journals/backfill", headers=headers, json={}).get_json()
        self.assertTrue(posted.get("success"), posted)
        self.assertGreaterEqual(int(posted["posted"]), 7)
        self.assertEqual(int(posted.get("failed") or 0), 0)

        self.assertAlmostEqual(self.sale_revenue_credit(discounted["sale_id"]), 180.0, places=2)
        self.assertAlmostEqual(self.sale_revenue_credit(split["sale_id"]), 160.0, places=2)
        self.assertAlmostEqual(self.sale_revenue_credit(electronic["sale_id"]), 100.0, places=2)
        self.assertAlmostEqual(self.sale_revenue_credit(changed["sale_id"]), 100.0, places=2)
        self.assertAlmostEqual(self.sale_revenue_credit(credit["sale_id"]), 80.0, places=2)
        self.assertAlmostEqual(self.sale_revenue_credit(partial["sale_id"]), 100.0, places=2)
        self.assertAlmostEqual(self.sale_revenue_credit(kept["sale_id"]), 100.0, places=2)

        void_journal = self.q(
            "SELECT id FROM journal_entries WHERE source_module='sales' AND source_id=? "
            "AND entry_type='sale' AND reversed_by_id IS NULL",
            str(voided["sale_id"]),
        )
        self.assertEqual(void_journal, [])
        cogs = self.q(
            """SELECT COALESCE(SUM(l.debit),0) AS n FROM journal_lines l
               JOIN journal_entries j ON j.id=l.journal_id
               WHERE l.account_code='5000' AND j.source_id=? AND j.entry_type='sale'
                 AND j.reversed_by_id IS NULL""",
            str(discounted["sale_id"]),
        )[0]["n"]
        self.assertAlmostEqual(float(cogs), 80.0, places=2)
        self.trial_balanced()

    def test_backfill_reports_failure_when_nothing_posts(self):
        rice = self.product("Fail Rice", 50, 20, 10)
        sold = self.sell(rice, 1, 50, "fail-1", OCT)
        self.strip_sale_journals([sold["sale_id"]])
        headers = self._login("ada")
        with patch("desktop.utils.accounting_hooks.post_sale_journal", return_value={"error": "forced imbalance"}):
            posted = self.client.post("/api/finance/sale-journals/backfill", headers=headers, json={}).get_json()
        self.assertFalse(posted.get("success"), posted)
        self.assertEqual(int(posted.get("posted") or 0), 0)
        self.assertGreaterEqual(int(posted.get("failed") or 0), 1)
        self.assertTrue(posted.get("error") or posted.get("message"))

    def test_positive_original_total_is_preserved(self):
        from desktop.utils.accounting_hooks import effective_original_total, stored_original_total
        self.assertEqual(float(effective_original_total({
            "original_total": 95, "total": 100, "cash_rounding_adj": 5,
        })), 95.0)
        self.assertEqual(float(effective_original_total({
            "original_total": 0, "total": 180, "cash_rounding_adj": 0, "subtotal": 200,
        })), 180.0)
        self.assertEqual(stored_original_total(0, 180, 0), 180.0)
        self.assertEqual(stored_original_total(95, 100, 5), 95.0)


class DuplicateCogsRepair(_Shop):
    def _seed_duplicate(self, day=OCT):
        rice = self.product("Dup Rice", 100, 40, 40)
        sold = self.sell(rice, 2, 100, "dup-1", day)
        self.add_duplicate_correction(sold["sale_id"], rice, 2, 40, day)
        return rice, sold["sale_id"]

    def test_preview_apply_idempotent_and_books_match_layers(self):
        rice, sale_id = self._seed_duplicate()
        stock_before = self.stock_map()
        fifo_before = self.fifo_map()
        totals_before = self.sale_totals()
        headers = self._login("owner")
        preview = self.client.get("/api/finance/duplicate-cogs/repair", headers=headers).get_json()
        self.assertEqual(int(preview["eligible_sales"]), 1)
        self.assertAlmostEqual(float(preview["amount"]), 80.0, places=2)
        self.assertTrue(preview.get("can_apply"))
        before = self.cogs_5000()
        applied = self.client.post("/api/finance/duplicate-cogs/repair", headers=headers, json={}).get_json()
        self.assertTrue(applied.get("success"), applied)
        self.assertEqual(int(applied["repaired"]), 1)
        self.assertAlmostEqual(float(applied["amount"]), 80.0, places=2)
        self.assertAlmostEqual(self.cogs_5000(), before - 80.0, places=2)
        repair = self.q(
            "SELECT entry_date FROM journal_entries WHERE entry_type='cogs_duplicate_repair' "
            "AND reversed_by_id IS NULL"
        )
        self.assertEqual(repair[0]["entry_date"], OCT)
        kept = self.q(
            "SELECT id FROM journal_entries WHERE entry_type='cost_correction' "
            "AND reversed_by_id IS NULL AND deleted_at IS NULL"
        )
        self.assertTrue(kept)
        self.assertEqual(self.stock_map(), stock_before)
        self.assertEqual(self.fifo_map(), fifo_before)
        self.assertEqual(self.sale_totals(), totals_before)
        self.trial_balanced()

        again = self.client.post("/api/finance/duplicate-cogs/repair", headers=headers, json={}).get_json()
        self.assertEqual(int(again.get("repaired") or 0), 0)
        after = self.client.get("/api/finance/duplicate-cogs/repair", headers=headers).get_json()
        self.assertEqual(int(after["eligible_sales"]), 0)
        self.trial_balanced()

    def test_partial_item_sale_with_later_correction_is_left_alone(self):
        rice = self.product("Mix Rice", 100, 40, 40)
        sugar = self.product("Mix Sugar", 50, 0, 40)
        sold = self.owner.create_sale({
            "items": [
                {"product_id": rice, "quantity": 1, "unit_price": 100},
                {"product_id": sugar, "quantity": 2, "unit_price": 50},
            ],
            "subtotal": 200, "discount": 0, "tax": 0, "total": 200,
            "payment_method": "Cash", "amount_paid": 200,
            "client_token": "mix-1", "sale_date": NOV,
        })
        self.assertTrue(sold.get("success"), sold)
        db = self.ac._db()
        db.execute("UPDATE products SET cost_price=20 WHERE id=?", (sugar,))
        db.commit()
        db.close()
        filled = self.owner.apply_product_cost_backfill(sugar)
        self.assertTrue(filled.get("success"), filled)
        headers = self._login("owner")
        preview = self.client.get("/api/finance/duplicate-cogs/repair", headers=headers).get_json()
        self.assertEqual(int(preview["eligible_sales"]), 0)
        sale_cogs = self.q(
            """SELECT COALESCE(SUM(l.debit),0) AS n FROM journal_lines l
               JOIN journal_entries j ON j.id=l.journal_id
               WHERE l.account_code='5000' AND j.source_id=? AND j.entry_type='sale'
                 AND j.reversed_by_id IS NULL""",
            str(sold["sale_id"]),
        )[0]["n"]
        corr = self.q(
            """SELECT COALESCE(SUM(l.debit),0) AS n FROM journal_lines l
               JOIN journal_entries j ON j.id=l.journal_id
               WHERE l.account_code='5000' AND j.entry_type='cost_correction'
                 AND j.reversed_by_id IS NULL"""
        )[0]["n"]
        layers = self.q(
            "SELECT COALESCE(SUM(quantity * unit_cost),0) AS n FROM cost_layer_uses "
            "WHERE sale_id=? AND COALESCE(reversed,0)=0",
            sold["sale_id"],
        )[0]["n"]
        self.assertAlmostEqual(float(sale_cogs) + float(corr), float(layers), places=2)
        self.assertGreater(float(sale_cogs), 0)
        self.assertGreater(float(corr), 0)

    def test_closed_month_is_skipped(self):
        rice, sale_id = self._seed_duplicate(day="2026-09-20")
        db = self.ac._db()
        db.execute(
            "INSERT INTO accounting_periods (name, start_date, end_date, status) VALUES (?,?,?,?)",
            ("Closed September", "2026-09-01", "2026-09-30", "closed"),
        )
        db.commit()
        db.close()
        headers = self._login("owner")
        preview = self.client.get("/api/finance/duplicate-cogs/repair", headers=headers).get_json()
        self.assertEqual(int(preview["eligible_sales"]), 0)
        self.assertGreaterEqual(int(preview["skipped_closed"]), 1)
        applied = self.client.post("/api/finance/duplicate-cogs/repair", headers=headers, json={}).get_json()
        self.assertEqual(int(applied.get("repaired") or 0), 0)
        live = self.q(
            "SELECT id FROM journal_entries WHERE entry_type='cogs_duplicate_repair' AND reversed_by_id IS NULL"
        )
        self.assertEqual(live, [])

    def test_void_after_repair_does_not_reverse_cogs_twice(self):
        rice, sale_id = self._seed_duplicate()
        headers = self._login("owner")
        applied = self.client.post("/api/finance/duplicate-cogs/repair", headers=headers, json={}).get_json()
        self.assertEqual(int(applied["repaired"]), 1)
        after_repair = self.cogs_5000()
        voided = self.owner.void_sale(sale_id, "customer cancelled")
        self.assertTrue(voided.get("success"), voided)
        repair_live = self.q(
            "SELECT id FROM journal_entries WHERE entry_type='cogs_duplicate_repair' "
            "AND reversed_by_id IS NULL AND deleted_at IS NULL"
        )
        self.assertEqual(repair_live, [])
        # Sale COGS and the repair reverse each other. The later correction may
        # still sit in the books, matching the cost-correction history.
        self.trial_balanced()
        self.assertLessEqual(self.cogs_5000(), after_repair + 0.02)

    def test_cost_journal_does_not_duplicate_sale_cogs(self):
        rice = self.product("Cover Rice", 100, 40, 20)
        sold = self.sell(rice, 1, 100, "cover-1", OCT)
        from desktop.utils.cost_reconciliation import _post_cost_journal, ensure_reconciliation
        db = self.ac._db()
        try:
            ensure_reconciliation(db)
            db.execute(
                """INSERT INTO cost_reconciliations
                   (sale_id, product_id, product_name, quantity, previous_unit_cost, new_unit_cost,
                    revenue, reason, evidence, username, created_at, affects_historical_profit)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,1)""",
                (sold["sale_id"], rice, "Cover Rice", 1, None, 40, 100,
                 "should not duplicate", "qa", "owner", OCT + "T12:00:00"),
            )
            recon_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            before = db.execute(
                "SELECT COUNT(*) FROM journal_entries WHERE entry_type='cost_correction'"
            ).fetchone()[0]
            _post_cost_journal(db, recon_id, sold["sale_id"], "R1", "Cover Rice", 1, 40, "owner")
            after = db.execute(
                "SELECT COUNT(*) FROM journal_entries WHERE entry_type='cost_correction'"
            ).fetchone()[0]
            db.commit()
        finally:
            db.close()
        self.assertEqual(after, before)
        preview = self.owner.duplicate_cogs_repair_preview()
        self.assertEqual(int(preview.get("eligible_sales") or 0), 0)
        self.trial_balanced()

    def test_permissions(self):
        self._seed_duplicate()
        denied_mgr = self.client.post("/api/finance/duplicate-cogs/repair", headers=self._login("mgr"), json={})
        denied_cash = self.client.post("/api/finance/duplicate-cogs/repair", headers=self._login("mercy"), json={})
        self.assertEqual(denied_mgr.status_code, 403)
        self.assertEqual(denied_cash.status_code, 403)
        allowed = self.client.get("/api/finance/duplicate-cogs/repair", headers=self._login("mgr"))
        self.assertEqual(allowed.status_code, 200)
        self.assertFalse(allowed.get_json().get("can_apply"))


class TrialBalanceDates(_Shop):
    def test_as_of_and_start_exclude_out_of_range_journals(self):
        from desktop.utils.accounting_engine import balance_sheet, post_journal, trial_balance
        db = self.ac._db()
        try:
            from desktop.utils.accounting_engine import ensure_accounting_schema
            ensure_accounting_schema(db)
            post_journal(
                db,
                [
                    {"account_code": "1000", "debit": 100, "memo": "oct"},
                    {"account_code": "4000", "credit": 100, "memo": "oct"},
                ],
                description="October sale",
                entry_date=OCT,
                source_module="qa",
                source_id="tb-oct",
                entry_type="manual",
            )
            post_journal(
                db,
                [
                    {"account_code": "1000", "debit": 50, "memo": "nov"},
                    {"account_code": "4000", "credit": 50, "memo": "nov"},
                ],
                description="November sale",
                entry_date=NOV,
                source_module="qa",
                source_id="tb-nov",
                entry_type="manual",
            )
            db.commit()
            as_of_oct = trial_balance(db, "2026-10-31")
            period_nov = trial_balance(db, "2026-11-30", "2026-11-01")
            all_time = trial_balance(db, TODAY)
            sheet_oct = balance_sheet(db, "2026-10-31")
        finally:
            db.close()
        cash_oct = next(row for row in as_of_oct["accounts"] if row["code"] == "1000")
        cash_nov = next(row for row in period_nov["accounts"] if row["code"] == "1000")
        cash_all = next(row for row in all_time["accounts"] if row["code"] == "1000")
        self.assertAlmostEqual(float(cash_oct["raw_debit"]), 100.0, places=2)
        self.assertAlmostEqual(float(cash_nov["raw_debit"]), 50.0, places=2)
        self.assertAlmostEqual(float(cash_all["raw_debit"]), 150.0, places=2)
        self.assertTrue(as_of_oct["balanced"])
        self.assertTrue(period_nov["balanced"])
        assets_oct = {row["code"]: row["amount"] for row in sheet_oct["assets"]}
        self.assertAlmostEqual(float(assets_oct.get("1000") or 0), 100.0, places=2)


class MainTillDuplicateCogs(_Shop):
    def setUp(self):
        super().setUp()
        from PyQt5.QtWidgets import QApplication
        self._app = QApplication.instance() or QApplication(["mbt-dup-cogs"])
        self._tabs = []

    def tearDown(self):
        for tab in self._tabs:
            try:
                tab.deleteLater()
            except RuntimeError:
                pass
        self._app.processEvents()
        super().tearDown()

    def test_till_issues_and_finance_offer_duplicate_cogs_repair(self):
        from PyQt5.QtWidgets import QDialog, QMessageBox, QPushButton
        from desktop.tabs.inventory_tab import InventoryTab
        from desktop.tabs.finance_tab import FinanceTab
        rice = self.product("Till Rice", 100, 40, 20)
        sold = self.sell(rice, 1, 100, "till-dup", OCT)
        self.add_duplicate_correction(sold["sale_id"], rice, 1, 40, OCT)
        user = dict(self.q("SELECT * FROM users WHERE id=?", self.ids["owner"])[0])
        inv = InventoryTab(self.owner, user, self._db_path, lambda: {})
        inv.refresh()
        inv.show()
        self._app.processEvents()
        self._tabs.append(inv)
        seen = []

        def fake_exec(dialog):
            buttons = [btn.text() for btn in dialog.findChildren(QPushButton)]
            seen.append(buttons)
            if "Repair duplicate cost of goods" in buttons:
                next(btn for btn in dialog.findChildren(QPushButton) if btn.text() == "Repair duplicate cost of goods").click()
            return QDialog.Accepted

        from desktop.utils.qt_dispatch import install_ui_dispatcher
        install_ui_dispatcher()

        def _wait_until_repaired():
            deadline = time.time() + 8
            preview = self.owner.duplicate_cogs_repair_preview()
            while time.time() < deadline and int(preview.get("eligible_sales") or 0):
                self._app.processEvents()
                time.sleep(0.05)
                preview = self.owner.duplicate_cogs_repair_preview()
            return preview

        with patch.object(QDialog, "exec_", fake_exec), \
                patch.object(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes), \
                patch.object(QMessageBox, "information", lambda *a, **k: None):
            inv._open_issues()
            preview = _wait_until_repaired()
            for _ in range(10):
                self._app.processEvents()
            self.assertTrue(seen, seen)
            self.assertIn("Repair duplicate cost of goods", seen[0])
            self.assertEqual(int(preview.get("eligible_sales") or 0), 0)
            self.trial_balanced()

            rice2 = self.product("Finance Beans", 90, 30, 10)
            sold2 = self.sell(rice2, 1, 90, "till-dup-2", NOV)
            self.add_duplicate_correction(sold2["sale_id"], rice2, 1, 30, NOV)
            fin = FinanceTab(self.owner, user, self._db_path, lambda: {})
            self._tabs.append(fin)
            overview = fin._pages["overview"]
            overview.refresh()
            self.assertTrue(hasattr(overview, "_dup_cogs_btn"))
            overview._apply_duplicate_cogs()
            preview = _wait_until_repaired()
            for _ in range(10):
                self._app.processEvents()
        self.assertEqual(int(preview.get("eligible_sales") or 0), 0)


if __name__ == "__main__":
    unittest.main()
