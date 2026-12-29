"""Bulk buying-price backfill for products that already have a saved cost (3.1.119).

A shop with hundreds of SALE-UNCOSTED receipts used to repair one product at a
time, and each repair ran a full Issues scan. This covers the shop-wide preview
and apply: eligible products only, one scan at the end, stock unchanged, books
balanced, and a second run writes nothing.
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
        for name, role in (("owner", "superadmin"), ("mercy", "cashier"), ("mgr", "manager")):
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
        api._role = {"owner": "superadmin", "mercy": "cashier", "mgr": "manager"}[name]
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

    def sell(self, pid, qty, price, token):
        total = round(qty * price, 2)
        out = self.owner.create_sale({
            "items": [{"product_id": pid, "quantity": qty, "unit_price": price}],
            "subtotal": total, "discount": 0, "tax": 0, "total": total,
            "payment_method": "Cash", "amount_paid": total, "client_token": token,
        })
        self.assertTrue(out.get("success"), out)
        return out

    def uncosted_then_priced(self, name, price, stock, cost, sales):
        made = self.owner.create_product({
            "name": name, "sku": name[:8].upper().replace(" ", ""), "price": price,
            "stock": stock, "unit": "pcs",
        })
        self.assertTrue(made.get("success"), made)
        pid = made["id"]
        for index in range(sales):
            self.sell(pid, 1, price, f"{name}-{index}")
        db = self.ac._db()
        db.execute("UPDATE products SET cost_price=? WHERE id=?", (cost, pid))
        db.commit()
        db.close()
        return pid

    def trial_balanced(self):
        from desktop.utils.accounting_engine import trial_balance
        db = self.ac._db()
        try:
            tb = trial_balance(db, TODAY)
        finally:
            db.close()
        rows = tb.get("rows") or tb.get("accounts") or []
        debit = round(sum(float(r.get("debit") or r.get("debit_total") or 0) for r in rows), 2)
        credit = round(sum(float(r.get("credit") or r.get("credit_total") or 0) for r in rows), 2)
        self.assertEqual(debit, credit)
        if "total_debit" in tb and "total_credit" in tb:
            self.assertEqual(round(float(tb["total_debit"]), 2), round(float(tb["total_credit"]), 2))
        return tb


class BulkPreviewAndApply(_Shop):
    def test_preview_counts_eligible_and_skips_products_without_a_buying_price(self):
        rice = self.uncosted_then_priced("Rice bulk", 150, 10, 80, 2)
        beans = self.uncosted_then_priced("Beans bulk", 90, 8, 40, 1)
        sugar = self.owner.create_product({
            "name": "Sugar bulk", "sku": "SUGARBULK", "price": 70, "stock": 6, "unit": "pcs",
        })["id"]
        self.sell(sugar, 1, 70, "sugar-1")
        db = self.ac._db()
        db.execute("UPDATE products SET cost_price=0 WHERE id=?", (sugar,))
        db.commit()
        db.close()
        headers = self._login("owner")
        preview = self.client.get("/api/products/cost-backfill/bulk", headers=headers).get_json()
        self.assertEqual(preview["eligible_products"], 2)
        self.assertEqual(preview["uncosted_sales"], 3)
        self.assertEqual(preview["uncosted_units"], 3.0)
        self.assertGreater(preview["stock_without_cost"], 0)
        self.assertGreaterEqual(preview["skipped_products"], 1)
        self.assertGreaterEqual(preview["skipped_no_buying_price"], 1)
        self.assertTrue(preview["can_apply"])
        self.assertEqual(self.q("SELECT cost_price FROM products WHERE id=?", rice)[0]["cost_price"], 80)
        self.assertEqual(self.q("SELECT cost_price FROM products WHERE id=?", beans)[0]["cost_price"], 40)

    def test_apply_costs_eligible_products_and_leaves_zero_cost_alone(self):
        rice = self.uncosted_then_priced("Rice apply", 150, 10, 80, 2)
        beans = self.uncosted_then_priced("Beans apply", 90, 8, 40, 1)
        sugar = self.owner.create_product({
            "name": "Sugar apply", "sku": "SUGARAPPLY", "price": 70, "stock": 6, "unit": "pcs",
        })["id"]
        self.sell(sugar, 1, 70, "sugar-a")
        db = self.ac._db()
        db.execute("UPDATE products SET cost_price=0 WHERE id=?", (sugar,))
        db.commit()
        db.close()
        stock_before = self.stock_map()
        headers = self._login("owner")
        done = self.client.post("/api/products/cost-backfill/bulk", headers=headers, json={}).get_json()
        self.assertTrue(done.get("success"), done)
        self.assertEqual(done["products_updated"], 2)
        self.assertEqual(done["sales_updated"], 3)
        self.assertEqual(self.stock_map(), stock_before)
        self.assertEqual(self.q("SELECT cost_price FROM products WHERE id=?", sugar)[0]["cost_price"], 0)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM cost_reconciliations WHERE product_id=?", sugar)[0]["n"], 0)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM cost_layers WHERE product_id=? AND remaining_qty>0", sugar)[0]["n"], 0)
        rice_layers = self.q(
            "SELECT remaining_qty, unit_cost FROM cost_layers WHERE product_id=? AND remaining_qty>0", rice)
        self.assertTrue(rice_layers)
        self.assertEqual(rice_layers[0]["unit_cost"], 80.0)
        beans_cost = self.q("SELECT unit_cost FROM sale_items WHERE product_id=?", beans)[0]["unit_cost"]
        self.assertEqual(beans_cost, 40.0)
        from desktop.utils.financials import compute_financials
        db = self.ac._db()
        try:
            fin = compute_financials(db, TODAY, TODAY)
        finally:
            db.close()
        self.assertEqual(fin["uncosted_lines"], 1)
        self.trial_balanced()

    def test_scan_runs_once_during_bulk_apply(self):
        self.uncosted_then_priced("Scan A", 50, 5, 20, 1)
        self.uncosted_then_priced("Scan B", 60, 5, 25, 1)
        self.uncosted_then_priced("Scan C", 70, 5, 30, 1)
        headers = self._login("owner")
        with patch("desktop.utils.business_issues.scan", wraps=__import__(
                "desktop.utils.business_issues", fromlist=["scan"]).scan) as scanned:
            done = self.client.post("/api/products/cost-backfill/bulk", headers=headers, json={})
        self.assertEqual(done.status_code, 200, done.get_json())
        self.assertLessEqual(scanned.call_count, 1)
        self.assertEqual(scanned.call_count, 1)

    def test_second_run_updates_nothing(self):
        self.uncosted_then_priced("Idem rice", 150, 10, 80, 2)
        headers = self._login("owner")
        first = self.client.post("/api/products/cost-backfill/bulk", headers=headers, json={}).get_json()
        self.assertGreater(first["sales_updated"], 0)
        recon = self.q("SELECT COUNT(*) AS n FROM cost_reconciliations")[0]["n"]
        layers = self.q("SELECT COUNT(*) AS n FROM cost_layers")[0]["n"]
        second = self.client.post("/api/products/cost-backfill/bulk", headers=headers, json={}).get_json()
        self.assertEqual(second["sales_updated"], 0)
        self.assertEqual(second["stock_costed"], 0)
        self.assertEqual(second["products_updated"], 0)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM cost_reconciliations")[0]["n"], recon)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM cost_layers")[0]["n"], layers)

    def test_manager_and_cashier_cannot_apply(self):
        self.uncosted_then_priced("Perm rice", 150, 10, 80, 1)
        denied_mgr = self.client.post("/api/products/cost-backfill/bulk", headers=self._login("mgr"), json={})
        self.assertEqual(denied_mgr.status_code, 403)
        denied_cash = self.client.post("/api/products/cost-backfill/bulk", headers=self._login("mercy"), json={})
        self.assertEqual(denied_cash.status_code, 403)
        preview_mgr = self.client.get("/api/products/cost-backfill/bulk", headers=self._login("mgr"))
        self.assertEqual(preview_mgr.status_code, 200)
        self.assertFalse(preview_mgr.get_json()["can_apply"])
        preview_cash = self.client.get("/api/products/cost-backfill/bulk", headers=self._login("mercy"))
        self.assertEqual(preview_cash.status_code, 403)

    def test_one_product_error_does_not_undo_the_others(self):
        good = self.uncosted_then_priced("Good bulk", 150, 10, 80, 1)
        bad = self.uncosted_then_priced("Bad bulk", 90, 8, 40, 1)
        from desktop.utils import cost_backfill
        real = cost_backfill.apply_buying_price

        def flaky(db, product_id, unit_cost, **kwargs):
            if int(product_id) == int(bad):
                return {"error": "forced failure", "status": 400}
            return real(db, product_id, unit_cost, **kwargs)

        with patch("desktop.utils.cost_backfill.apply_buying_price", side_effect=flaky):
            done = self.owner.apply_bulk_cost_backfill()
        self.assertTrue(done.get("success"), done)
        self.assertEqual(done["products_updated"], 1)
        self.assertEqual(len(done["errors"]), 1)
        self.assertEqual(done["errors"][0]["product_id"], bad)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM cost_reconciliations WHERE product_id=?", good)[0]["n"], 1)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM cost_reconciliations WHERE product_id=?", bad)[0]["n"], 0)

    def test_hundreds_of_uncosted_sales_finish_in_seconds(self):
        pids = []
        for index in range(40):
            pids.append(self.uncosted_then_priced(f"Fast {index:02d}", 50 + index, 6, 10 + index, 3))
        headers = self._login("owner")
        started = time.perf_counter()
        done = self.client.post("/api/products/cost-backfill/bulk", headers=headers, json={}).get_json()
        elapsed = time.perf_counter() - started
        self.assertTrue(done.get("success"), done)
        self.assertEqual(done["products_updated"], 40)
        self.assertEqual(done["sales_updated"], 120)
        self.assertLess(elapsed, 20.0, f"bulk apply took {elapsed:.2f}s")
        self.trial_balanced()

    def test_backfill_does_not_invent_fifo_skips_for_cost_correction_layers(self):
        rice = self.owner.create_product({
            "name": "Fifo rice", "sku": "FIFORICE", "price": 100, "stock": 8, "unit": "pcs",
        })["id"]
        self.sell(rice, 2, 100, "fifo-old")
        supplier = self.owner.create_supplier({"name": "QA Supplier", "phone": "0700000000"})
        received = self.owner.receive_delivery(
            supplier.get("id") or supplier.get("supplier_id"),
            [{"product_id": rice, "quantity": 5, "unit_cost": 30}],
            client_token="fifo-del",
        )
        self.assertTrue(received.get("success"), received)
        db = self.ac._db()
        db.execute("UPDATE products SET cost_price=30 WHERE id=?", (rice,))
        db.commit()
        db.close()
        done = self.owner.apply_product_cost_backfill(rice)
        self.assertTrue(done.get("success"), done)
        from desktop.utils.business_issues import list_issues, scan
        db = self.ac._db()
        try:
            scan(db, "qa")
            fifo = [item for item in list_issues(db, {"role": "superadmin", "username": "owner"}, "open")
                    if item["rule_code"] == "FIFO-SKIPPED"]
            recon = db.execute(
                "SELECT source_type, remaining_qty FROM cost_layers WHERE product_id=? AND source_type='reconciliation'",
                (rice,),
            ).fetchall()
        finally:
            db.close()
        self.assertTrue(recon)
        self.assertEqual(fifo, [])

    def test_a_real_newer_batch_sale_still_flags_fifo_skipped(self):
        from desktop.utils.stock_layers import add_layer
        db = self.ac._db()
        db.execute(
            "INSERT INTO products (name, sku, price, cost_price, stock, unit, is_active) VALUES (?,?,?,?,?,?,1)",
            ("Salt fifo", "SALTFIFO", 60, 40, 14, "kg"),
        )
        pid = db.execute("SELECT id FROM products WHERE sku='SALTFIFO'").fetchone()[0]
        older = add_layer(db, pid, 10, 50, "purchase", "JAN")
        newer = add_layer(db, pid, 4, 60, "purchase", "FEB")
        db.execute(
            "INSERT INTO sales (receipt_number, total, amount_paid, payment_method, status, sale_date, created_at) "
            "VALUES ('RCP-FIFO', 120, 120, 'cash', 'completed', date('now'), datetime('now'))"
        )
        sale_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute(
            "INSERT INTO cost_layer_uses (layer_id, product_id, sale_id, quantity, unit_cost, reversed) "
            "VALUES (?,?,?,?,?,0)",
            (newer["id"], pid, sale_id, 2, 60),
        )
        db.commit()
        from desktop.utils.business_issues import list_issues, scan
        scan(db, "qa")
        fifo = [item for item in list_issues(db, {"role": "superadmin", "username": "owner"}, "open")
                if item["rule_code"] == "FIFO-SKIPPED"]
        db.close()
        self.assertEqual(len(fifo), 1)
        self.assertEqual(fifo[0]["evidence"]["older_layer_id"], older["id"])

    def test_cost_correction_journal_uses_the_sale_business_day(self):
        from datetime import date, timedelta
        from desktop.utils.accounting_engine import profit_and_loss
        rice = self.owner.create_product({
            "name": "Dated rice", "sku": "DATEDRICE", "price": 150, "stock": 10, "unit": "pcs",
        })["id"]
        old = (date.today() - timedelta(days=40)).isoformat()
        sold = self.owner.create_sale({
            "items": [{"product_id": rice, "quantity": 1, "unit_price": 150}],
            "subtotal": 150, "discount": 0, "tax": 0, "total": 150,
            "payment_method": "Cash", "amount_paid": 150, "client_token": "dated-1",
            "sale_date": old,
        })
        self.assertTrue(sold.get("success"), sold)
        db = self.ac._db()
        db.execute("UPDATE products SET cost_price=80 WHERE id=?", (rice,))
        db.commit()
        db.close()
        done = self.owner.apply_product_cost_backfill(rice)
        self.assertTrue(done.get("success"), done)
        journals = self.q(
            "SELECT entry_date FROM journal_entries WHERE entry_type='cost_correction'")
        self.assertEqual([row["entry_date"] for row in journals], [old])
        db = self.ac._db()
        try:
            past = profit_and_loss(db, old, old)
            today = profit_and_loss(db, TODAY, TODAY)
        finally:
            db.close()
        self.assertEqual(float(past.get("total_cogs") or 0), 80.0)
        self.assertEqual(float(today.get("total_cogs") or 0), 0.0)
        self.assertEqual(float(today.get("total_income") or 0), 0.0)
        self.trial_balanced()

    def test_closed_sale_period_posts_the_cost_correction_today(self):
        from datetime import date, timedelta
        from desktop.utils.accounting_engine import seed_chart_of_accounts
        rice = self.owner.create_product({
            "name": "Closed rice", "sku": "CLOSEDRICE", "price": 150, "stock": 10, "unit": "pcs",
        })["id"]
        old = (date.today() - timedelta(days=40)).isoformat()
        sold = self.owner.create_sale({
            "items": [{"product_id": rice, "quantity": 1, "unit_price": 150}],
            "subtotal": 150, "discount": 0, "tax": 0, "total": 150,
            "payment_method": "Cash", "amount_paid": 150, "client_token": "closed-1",
            "sale_date": old,
        })
        self.assertTrue(sold.get("success"), sold)
        db = self.ac._db()
        seed_chart_of_accounts(db)
        db.execute(
            "INSERT INTO accounting_periods (name, start_date, end_date, status) VALUES (?,?,?,?)",
            ("Closed past month", old[:8] + "01", old, "closed"),
        )
        db.execute("UPDATE products SET cost_price=80 WHERE id=?", (rice,))
        db.commit()
        db.close()
        done = self.owner.apply_product_cost_backfill(rice)
        self.assertTrue(done.get("success"), done)
        journals = self.q(
            "SELECT entry_date FROM journal_entries WHERE entry_type='cost_correction'")
        self.assertEqual([row["entry_date"] for row in journals], [TODAY])
        self.trial_balanced()


class MainTillBulkBackfill(_Shop):
    def setUp(self):
        super().setUp()
        from PyQt5.QtWidgets import QApplication
        self._app = QApplication.instance() or QApplication([])
        self._tabs = []

    def tearDown(self):
        for tab in self._tabs:
            try:
                tab.deleteLater()
            except RuntimeError:
                pass
        self._app.processEvents()
        super().tearDown()

    def test_till_issues_dialog_offers_and_runs_bulk_backfill(self):
        from PyQt5.QtWidgets import QDialog, QMessageBox, QPushButton
        from desktop.tabs.inventory_tab import InventoryTab
        rice = self.uncosted_then_priced("Till rice", 150, 10, 80, 2)
        sugar = self.owner.create_product({
            "name": "Till sugar", "sku": "TILLSUGAR", "price": 70, "stock": 6, "unit": "pcs",
        })["id"]
        self.sell(sugar, 1, 70, "till-sugar")
        user = dict(self.q("SELECT * FROM users WHERE id=?", self.ids["owner"])[0])
        tab = InventoryTab(self.owner, user, self._db_path, lambda: {})
        tab.refresh()
        tab.show()
        self._app.processEvents()
        self._tabs.append(tab)
        seen = []

        def fake_exec(dialog):
            buttons = [btn.text() for btn in dialog.findChildren(QPushButton)]
            seen.append(buttons)
            if "Use saved buying prices" in buttons:
                apply_btn = next(
                    btn for btn in dialog.findChildren(QPushButton) if btn.text() == "Use saved buying prices"
                )
                apply_btn.click()
            return QDialog.Accepted

        from desktop.utils.qt_dispatch import install_ui_dispatcher
        install_ui_dispatcher()
        with patch.object(QDialog, "exec_", fake_exec), \
                patch.object(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes), \
                patch.object(QMessageBox, "information", lambda *a, **k: None):
            tab._open_issues()
            deadline = time.time() + 8
            while time.time() < deadline and not seen:
                self._app.processEvents()
                time.sleep(0.05)
        self.assertTrue(seen and "Use saved buying prices" in seen[0], seen)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM cost_reconciliations WHERE product_id=?", rice)[0]["n"], 2)
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM cost_reconciliations WHERE product_id=?", sugar)[0]["n"], 0)
