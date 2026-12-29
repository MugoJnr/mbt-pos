"""3.1.124: shop writes stay fast, lists refresh from a change counter, and feedback is honest."""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class InstantActionFeedbackTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db_path = os.path.join(self._tmpdir.name, "feedback.db")
        os.environ["MBT_DATA_ROOT"] = self._tmpdir.name
        self._patches = [
            patch("mbt_paths.get_db_path", return_value=self._db_path),
            patch("desktop.utils.api_client.get_db_path", return_value=self._db_path),
        ]
        for item in self._patches:
            item.start()
        import desktop.utils.api_client as ac
        from desktop.utils.shop_time import shop_today
        ac._SCHEMA_READY = False
        self.ac = ac
        self.yesterday = (shop_today() - timedelta(days=1)).isoformat()
        db = ac._db()
        db.execute(
            "INSERT INTO users (username, password_hash, role, full_name, is_active) VALUES (?,?,?,?,1)",
            ("cashier", ac._hash_pw("cashier-pass"), "cashier", "Ada Cashier"),
        )
        db.execute(
            "INSERT INTO users (username, password_hash, role, full_name, is_active) VALUES (?,?,?,?,1)",
            ("manager", ac._hash_pw("manager-pass"), "manager", "Shop Manager"),
        )
        db.execute(
            "INSERT INTO products (name, sku, price, cost_price, stock, is_active) VALUES (?,?,?,?,?,1)",
            ("Sugar", "SUG", 100, 60, 400),
        )
        db.commit()
        self.sugar = db.execute("SELECT id FROM products WHERE sku='SUG'").fetchone()["id"]
        db.close()
        import backend.app as appmod
        appmod.DB_PATH = self._db_path
        self.client = appmod.app.test_client()

    def tearDown(self):
        for item in self._patches:
            item.stop()
        self._tmpdir.cleanup()
        self.ac._SCHEMA_READY = False

    def _login(self, username):
        response = self.client.post(
            "/api/auth/login",
            json={"username": username, "password": f"{username}-pass"},
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        return {"Authorization": f"Bearer {response.get_json()['token']}"}

    def _submit_backdate(self, headers, reason="Power was out"):
        created = self.client.post("/api/backdate-requests", headers=headers, json={
            "business_date": self.yesterday,
            "reason": reason,
            "sales": [{
                "payment_method": "Cash",
                "amount_paid": 100,
                "lines": [{"product_id": self.sugar, "quantity": 1, "unit_price": 100}],
            }],
        })
        self.assertEqual(created.status_code, 200, created.get_json())
        body = created.get_json()
        submitted = self.client.post(
            f"/api/backdate-requests/{body['id']}/submit",
            headers=headers,
            json={"version": body["version"]},
        )
        self.assertEqual(submitted.status_code, 200, submitted.get_json())
        return body["id"]

    def test_pending_count_does_not_rebuild_the_full_centre(self):
        cashier = self._login("cashier")
        manager = self._login("manager")
        for index in range(12):
            self._submit_backdate(cashier, f"QA pending {index}")
        from backend.requests_centre import list_centre, pending_count

        class Counting:
            def __init__(self, conn):
                self.conn = conn
                self.n = 0

            def execute(self, *args, **kwargs):
                self.n += 1
                return self.conn.execute(*args, **kwargs)

            def __getattr__(self, name):
                return getattr(self.conn, name)

        db = self.ac._db()
        actor = {"id": 2, "role": "manager", "username": "manager"}
        counted = Counting(db)
        pending = pending_count(counted, actor)
        pending_queries = counted.n
        counted.n = 0
        listed = list_centre(counted, actor, {"limit": 1})
        db.close()
        self.assertGreaterEqual(pending, 12)
        self.assertEqual(pending, listed["counts"]["pending"])
        self.assertLessEqual(pending_queries, 8)
        self.assertLess(pending_queries, counted.n)

        started = time.perf_counter()
        response = self.client.get("/api/requests-centre/pending-count", headers=manager)
        elapsed_ms = (time.perf_counter() - started) * 1000
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()["pending"], pending)
        self.assertLess(elapsed_ms, 250)

    def test_backdate_list_uses_one_totals_query(self):
        cashier = self._login("cashier")
        for index in range(8):
            self._submit_backdate(cashier, f"QA list {index}")
        from backend.requests_centre import _backdates

        class Counting:
            def __init__(self, conn):
                self.conn = conn
                self.n = 0

            def execute(self, *args, **kwargs):
                self.n += 1
                return self.conn.execute(*args, **kwargs)

            def __getattr__(self, name):
                return getattr(self.conn, name)

        db = self.ac._db()
        counted = Counting(db)
        rows = _backdates(counted, {"id": 2, "role": "manager"})
        db.close()
        self.assertEqual(len(rows), 8)
        self.assertLessEqual(counted.n, 3)
        self.assertTrue(all(row.get("amount") == 100 for row in rows))

    def test_approve_bumps_revision_and_saves_before_the_reply(self):
        cashier = self._login("cashier")
        manager = self._login("manager")
        request_id = self._submit_backdate(cashier)
        before = self.client.get("/api/shop-revision", headers=manager).get_json()["revision"]
        started = time.perf_counter()
        approved = self.client.post(
            f"/api/backdate-requests/{request_id}/approve",
            headers=manager,
            json={},
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
        self.assertEqual(approved.status_code, 200, approved.get_json())
        self.assertEqual(approved.get_json().get("status"), "approved")
        self.assertLess(elapsed_ms, 1500)
        after = self.client.get("/api/shop-revision", headers=manager).get_json()["revision"]
        self.assertGreater(after, before)
        db = self.ac._db()
        sales = db.execute("SELECT COUNT(*) AS c FROM sales").fetchone()["c"]
        status = db.execute(
            "SELECT status FROM backdate_requests WHERE id=?", (request_id,)
        ).fetchone()["status"]
        db.close()
        self.assertEqual(sales, 1)
        self.assertEqual(status, "approved")
        pending = self.client.get("/api/requests-centre/pending-count", headers=manager).get_json()
        self.assertEqual(pending["pending"], 0)

    def test_failed_approve_does_not_look_saved(self):
        cashier = self._login("cashier")
        manager = self._login("manager")
        request_id = self._submit_backdate(cashier)
        rejected = self.client.post(
            f"/api/backdate-requests/{request_id}/approve",
            headers=cashier,
            json={},
        )
        self.assertIn(rejected.status_code, (400, 403))
        self.assertTrue((rejected.get_json() or {}).get("error"))
        db = self.ac._db()
        status = db.execute(
            "SELECT status FROM backdate_requests WHERE id=?", (request_id,)
        ).fetchone()["status"]
        sales = db.execute("SELECT COUNT(*) AS c FROM sales").fetchone()["c"]
        db.close()
        self.assertEqual(status, "submitted")
        self.assertEqual(sales, 0)

    def test_feedback_sources_are_wired(self):
        root = Path(ROOT)
        requests = (root / "web/dashboard-ui/src/routes/requests.tsx").read_text(encoding="utf-8")
        self.assertIn("confirmShopAction", requests)
        self.assertIn("notifyError", requests)
        approvals = (root / "web/dashboard-ui/src/routes/approvals.tsx").read_text(encoding="utf-8")
        self.assertIn("confirmShopAction", approvals)
        toast = (root / "desktop/utils/ui_polish.py").read_text(encoding="utf-8")
        self.assertIn('"ok": "✓"', toast)
        self.assertIn('"err": "✕"', toast)
        till = (root / "desktop/tabs/requests_centre_dialog.py").read_text(encoding="utf-8")
        self.assertIn("run_shop_action", till)
        self.assertIn("action_ok", till)
        shell = (root / "web/dashboard-ui/src/components/app-shell.tsx").read_text(encoding="utf-8")
        self.assertIn("useShopRevisionSync", shell)
        main = (root / "desktop/main.py").read_text(encoding="utf-8")
        self.assertIn("_poll_shop_revision", main)
        self.assertIn("_shop_view_is_busy", main)
        api = (root / "web/dashboard-ui/src/lib/api.ts").read_text(encoding="utf-8")
        self.assertIn("The shop did not confirm this change.", api)
        self.assertIn("POST_LONG", api)

    def test_busy_timeout_allows_a_short_lock_wait(self):
        from mbt_paths import configure_sqlite_connection
        db = self.ac._db()
        timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
        db.close()
        self.assertEqual(int(timeout), 3000)
        self.assertTrue(callable(configure_sqlite_connection))

    def test_revision_poll_does_not_wait_on_a_write_lock(self):
        manager = self._login("manager")
        holder = self.ac._db()
        holder.execute("BEGIN IMMEDIATE")
        holder.execute("UPDATE products SET stock=stock WHERE id=?", (self.sugar,))
        started = time.perf_counter()
        response = self.client.get("/api/shop-revision", headers=manager)
        elapsed_ms = (time.perf_counter() - started) * 1000
        holder.rollback()
        holder.close()
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertIn("revision", response.get_json())
        self.assertLess(elapsed_ms, 800)

    def test_audit_writes_do_not_bump_the_shop_counter(self):
        from backend.shop_revision import read_shop_revision_readonly
        before = read_shop_revision_readonly(self._db_path)
        db = self.ac._db()
        db.execute(
            "INSERT INTO audit_log (user_id, username, action, module, details) VALUES (1, 'manager', 'QA', 'test', 'noise')"
        )
        db.commit()
        db.close()
        after = read_shop_revision_readonly(self._db_path)
        self.assertEqual(after, before)

    def test_settings_refresh_is_skipped_while_unsaved(self):
        main = Path(ROOT, "desktop", "main.py").read_text(encoding="utf-8")
        self.assertNotIn("if tid == 'settings':", main)
        self.assertIn("_shop_refresh_pending", main)
        self.assertIn("has_unsaved", main)
        settings = Path(ROOT, "desktop", "tabs", "settings_tab.py").read_text(encoding="utf-8")
        self.assertIn("def has_unsaved", settings)

    def test_skipped_till_refresh_is_retried_when_the_view_is_free(self):
        from desktop.main import MainWindow

        class Tab:
            def __init__(self):
                self.refreshes = 0

            def refresh(self):
                self.refreshes += 1

            def has_unsaved(self):
                return False

        class Stub:
            def __init__(self):
                self.tab = Tab()
                self._shop_revision = 4
                self._shop_refresh_pending = False
                self._tabs = {"inventory": self.tab, "settings": self.tab}
                self._active_tab_id = "inventory"
                self.busy = True

            def _shop_view_is_busy(self, _tab):
                return self.busy

            def _apply_shop_revision(self, revision):
                return MainWindow._apply_shop_revision(self, revision)

        stub = Stub()
        MainWindow._apply_shop_revision(stub, 5)
        self.assertEqual(stub._shop_revision, 4)
        self.assertTrue(stub._shop_refresh_pending)
        self.assertEqual(stub.tab.refreshes, 0)
        stub.busy = False
        MainWindow._retry_pending_shop_refresh(stub)
        self.assertEqual(stub.tab.refreshes, 1)
        self.assertEqual(stub._shop_revision, 5)
        self.assertFalse(stub._shop_refresh_pending)

        stub._active_tab_id = "settings"
        stub.busy = True
        MainWindow._apply_shop_revision(stub, 6)
        self.assertEqual(stub.tab.refreshes, 1)
        stub.busy = False
        MainWindow._retry_pending_shop_refresh(stub)
        self.assertEqual(stub.tab.refreshes, 2)
        self.assertEqual(stub._shop_revision, 6)

    def test_remaining_actions_use_confirmed_feedback(self):
        root = Path(ROOT)
        till = {
            "desktop/tabs/inventory_tab.py": ["Product saved.", "Batch selling price saved.", "action_ok"],
            "desktop/tabs/receipts_tab.py": ["Receipt voided.", "action_ok"],
            "desktop/tabs/finance_tab.py": ["Expense updated.", "Expense deleted.", "Posted"],
            "desktop/tabs/consumption_tab.py": ["action_ok(self, saved_text)", "Consumption voided"],
            "desktop/tabs/debt_tab.py": ["action_ok(host, msg)", "self.accept()"],
            "desktop/dialogs/receive_stock_dialog.py": ["Delivery details saved.", "Void request sent"],
            "desktop/tabs/settings_tab.py": ["Super-Admin PIN updated."],
            "desktop/tabs/audio_settings_panel.py": ["Audio settings saved."],
            "desktop/tabs/reports_tab.py": ["Report schedule saved."],
        }
        for relative, needles in till.items():
            source = (root / relative).read_text(encoding="utf-8")
            for needle in needles:
                self.assertIn(needle, source, relative)
        web = {
            "web/dashboard-ui/src/routes/inventory.tsx": ["notifySuccess", "Photograph saved.", "Photograph removed.", "Batch selling price saved."],
            "web/dashboard-ui/src/routes/issues.tsx": ["notifySuccess", "notifyPartial", "Costs updated."],
            "web/dashboard-ui/src/routes/notes.tsx": ["notifySuccess(\"Note created\")"],
            "web/dashboard-ui/src/routes/receipts.tsx": ["notifySuccess(saved)"],
            "web/dashboard-ui/src/routes/settings.tsx": ["notifySuccess(\"Settings saved\")", "Category visuals saved"],
            "web/dashboard-ui/src/routes/mpesa.tsx": ["notifySuccess(\"Turned off.\")"],
            "web/dashboard-ui/src/components/mpesa/setup-wizard.tsx": ["notifySuccess"],
            "web/dashboard-ui/src/components/delivery-actions.tsx": ["notifySuccess(\"Saved.\")"],
            "web/dashboard-ui/src/routes/bulk-products.tsx": ["notifySuccess(`Imported"],
        }
        for relative, needles in web.items():
            source = (root / relative).read_text(encoding="utf-8")
            for needle in needles:
                self.assertIn(needle, source, relative)
        delivery = (root / "web/dashboard-ui/src/components/delivery-actions.tsx").read_text(encoding="utf-8")
        self.assertNotIn('toast.success("Saved."', delivery)

    def test_empty_success_body_is_not_treated_as_saved(self):
        source = Path(ROOT, "web/dashboard-ui/src/lib/action-result.ts").read_text(encoding="utf-8")
        self.assertIn("Object.keys(row).length === 0", source)
        api = Path(ROOT, "web/dashboard-ui/src/lib/api.ts").read_text(encoding="utf-8")
        self.assertIn("The shop did not confirm this change.", api)
        self.assertNotIn("r.json().catch(() => ({}))", api)


class TillToastFeedbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_success_toast_uses_a_green_check(self):
        from PyQt5.QtWidgets import QWidget
        from desktop.utils.ui_polish import ToastNotification
        host = QWidget()
        host.resize(640, 400)
        host.show()
        toast = ToastNotification("Saved.", tone="ok", parent=host)
        from PyQt5.QtWidgets import QLabel
        marks = [label.text() for label in toast.findChildren(QLabel)]
        self.assertIn("✓", marks)
        toast.deleteLater()
        host.deleteLater()

    def test_error_toast_uses_a_clear_failure_mark(self):
        from PyQt5.QtWidgets import QLabel, QWidget
        from desktop.utils.ui_polish import ToastNotification
        host = QWidget()
        host.resize(640, 400)
        host.show()
        toast = ToastNotification("PIN was not accepted.", tone="err", parent=host)
        marks = [label.text() for label in toast.findChildren(QLabel)]
        self.assertIn("✕", marks)
        self.assertIn("PIN was not accepted.", marks)
        toast.deleteLater()
        host.deleteLater()

    def test_dialog_success_toast_stays_on_the_parent_after_close(self):
        from PyQt5.QtWidgets import QDialog, QLabel, QMainWindow
        from desktop.utils.quiet_ui import action_ok
        from desktop.utils.ui_polish import ToastNotification

        host = QMainWindow()
        host.resize(640, 400)
        host.show()
        dialog = QDialog(host)
        dialog.resize(320, 180)
        dialog.show()
        action_ok(dialog, "Payment recorded PAY-1.")
        self.app.processEvents()
        visible = [toast for toast in ToastNotification._active if toast.isVisible()]
        self.assertTrue(visible)
        self.assertIs(visible[-1].parent(), host)
        dialog.accept()
        self.app.processEvents()
        self.assertTrue(visible[-1].isVisible())
        self.assertIn("Payment recorded PAY-1.", [label.text() for label in visible[-1].findChildren(QLabel)])
        toast = visible[-1]
        try:
            ToastNotification._active = [item for item in ToastNotification._active if item is not toast]
            toast.close()
            toast.deleteLater()
        except RuntimeError:
            pass
        dialog.deleteLater()
        host.deleteLater()
        self.app.processEvents()
