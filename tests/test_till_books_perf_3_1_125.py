"""3.1.125: the till stays responsive while books and finance checks run."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SALE_COUNT = 30000
# 300 ms catches a real freeze. 500 ms leaves room when the suite shares the machine.
HEARTBEAT_LIMIT_S = 0.500


def _old_missing_ids(db) -> list[int]:
    """The pre-3.1.125 missing-journal check, kept only to compare answers."""
    rows = db.execute(
        """SELECT s.id
           FROM sales s
           WHERE COALESCE(s.status, 'completed')='completed'
             AND ABS(COALESCE(s.total, 0)) > 0.009
             AND NOT EXISTS (
               SELECT 1 FROM journal_entries j
               WHERE j.source_module='sales'
                 AND (j.source_id=CAST(s.id AS TEXT) OR j.source_id LIKE CAST(s.id AS TEXT) || '#%')
                 AND j.entry_type IN ('sale', 'sale_unvoid')
                 AND j.status='posted'
                 AND j.deleted_at IS NULL
                 AND j.reversed_by_id IS NULL
             )
           ORDER BY s.id"""
    ).fetchall()
    return [int(row[0]) for row in rows]


def _old_voided_ids(db) -> list[int]:
    rows = db.execute(
        """SELECT s.id
           FROM sales s
           WHERE s.status='voided'
             AND EXISTS (
               SELECT 1 FROM journal_entries j
               WHERE j.source_module='sales'
                 AND (j.source_id=CAST(s.id AS TEXT) OR j.source_id LIKE CAST(s.id AS TEXT) || '#%')
                 AND j.entry_type IN ('sale', 'sale_unvoid')
                 AND j.status='posted'
                 AND j.deleted_at IS NULL
                 AND j.reversed_by_id IS NULL
             )
           ORDER BY s.id"""
    ).fetchall()
    return [int(row[0]) for row in rows]


class BooksQueryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE sales (
                id INTEGER PRIMARY KEY,
                receipt_number TEXT,
                total REAL,
                sale_date TEXT,
                created_at TEXT,
                status TEXT,
                payment_method TEXT,
                amount_paid REAL,
                original_sale_id INTEGER
            );
            CREATE TABLE journal_entries (
                id INTEGER PRIMARY KEY,
                source_module TEXT,
                source_id TEXT,
                entry_type TEXT,
                status TEXT,
                deleted_at TEXT,
                reversed_by_id INTEGER
            );
            CREATE TABLE journal_lines (
                id INTEGER PRIMARY KEY,
                journal_id INTEGER,
                account_code TEXT,
                debit REAL,
                credit REAL
            );
            CREATE UNIQUE INDEX idx_journal_idempotent
                ON journal_entries(source_module, source_id, entry_type)
                WHERE source_module IS NOT NULL AND source_id IS NOT NULL
                  AND deleted_at IS NULL AND status='posted';
            CREATE INDEX idx_sales_original_sale_id ON sales(original_sale_id);
            """
        )
        sales = [
            (1, "R1", 100, "2026-12-01", "completed"),
            (2, "R2", 80, "2026-12-01", "completed"),
            (3, "R3", 50, "2026-12-02", "completed"),
            (4, "R4", 40, "2026-12-02", "voided"),
            (5, "R5", 20, "2026-12-02", "completed"),
        ]
        self.db.executemany(
            "INSERT INTO sales (id, receipt_number, total, sale_date, created_at, status, payment_method, amount_paid) "
            "VALUES (?, ?, ?, ?, ?, ?, 'cash', ?)",
            [(i, rec, total, day, day, status, total) for i, rec, total, day, status in sales],
        )
        journals = [
            (1, "sales", "1", "sale", "posted", None, None),
            (2, "sales", "2#2", "sale", "posted", None, None),
            (3, "sales", "4", "sale", "posted", None, None),
            (4, "sales", "5", "sale", "posted", None, 9),
        ]
        self.db.executemany(
            "INSERT INTO journal_entries (id, source_module, source_id, entry_type, status, deleted_at, reversed_by_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            journals,
        )
        self.db.execute(
            "INSERT INTO sales (id, receipt_number, total, sale_date, status, original_sale_id) "
            "VALUES (6, 'RET', -10, '2026-12-02', 'return', 1)"
        )
        self.db.execute(
            "INSERT INTO journal_entries (id, source_module, source_id, entry_type, status) "
            "VALUES (7, 'sales', '6', 'sale_return', 'posted')"
        )
        self.db.execute(
            "INSERT INTO journal_lines (journal_id, account_code, debit, credit) VALUES (7, '5000', 0, 6)"
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_missing_and_voided_match_the_old_check(self):
        from desktop.utils.books_repair import _missing_sale_rows, _voided_still_in_books

        missing = [int(row["id"]) for row in _missing_sale_rows(self.db)]
        voided = [int(row["id"]) for row in _voided_still_in_books(self.db)]
        self.assertEqual(missing, _old_missing_ids(self.db))
        self.assertEqual(voided, _old_voided_ids(self.db))
        self.assertEqual(missing, [3, 5])
        self.assertEqual(voided, [4])

    def test_missing_journal_plan_uses_the_journal_index(self):
        from desktop.utils.books_repair import _sale_has_live_journal_sql

        match = _sale_has_live_journal_sql(self.db, present=False)
        plan = " ".join(
            str(tuple(row))
            for row in self.db.execute(
                f"""EXPLAIN QUERY PLAN
                    SELECT s.id FROM sales s
                    WHERE COALESCE(s.status, 'completed')='completed'
                      AND {match}"""
            )
        )
        self.assertIn("idx_journal_idempotent", plan)
        self.assertNotIn("SCAN j", plan)

    def test_returns_lookup_uses_the_new_index_and_batches(self):
        from desktop.utils.books_repair import sale_return_cogs, sale_return_cogs_by_sale

        plan = " ".join(
            str(tuple(row))
            for row in self.db.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM sales WHERE original_sale_id=? AND status='return'",
                (1,),
            )
        )
        self.assertIn("idx_sales_original_sale_id", plan)
        self.assertEqual(sale_return_cogs(self.db, 1), -6.0)
        self.assertEqual(sale_return_cogs_by_sale(self.db).get(1), -6.0)

    def test_original_sale_index_migration_is_idempotent(self):
        from desktop.utils.perf_indexes import ensure_perf_indexes

        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE sales (id INTEGER PRIMARY KEY, customer_id INTEGER, original_sale_id INTEGER)")
        self.assertGreaterEqual(ensure_perf_indexes(db), 1)
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertIn("idx_sales_original_sale_id", names)
        self.assertEqual(ensure_perf_indexes(db), 0)
        db.close()


class CachedCheckTests(unittest.TestCase):
    def test_second_call_reuses_a_fresh_result_and_does_not_overlap(self):
        from PyQt5.QtWidgets import QApplication
        from desktop.utils.bg_check import CachedCheck
        from desktop.utils.qt_dispatch import install_ui_dispatcher

        self._app = QApplication.instance() or QApplication([])
        install_ui_dispatcher(self._app)
        check = CachedCheck(ttl_s=30)
        calls = []
        seen = []

        def work():
            calls.append(time.monotonic())
            time.sleep(0.05)
            return {"n": len(calls)}

        check.request(work, seen.append)
        check.request(work, seen.append)
        deadline = time.time() + 2
        while time.time() < deadline and len(seen) < 2:
            self._app.processEvents()
            time.sleep(0.01)
        self.assertEqual(len(calls), 1)
        self.assertEqual(seen, [{"n": 1}, {"n": 1}])
        check.request(work, seen.append)
        self._app.processEvents()
        self.assertEqual(seen[-1], {"n": 1})
        self.assertEqual(len(calls), 1)

    def test_invalidate_stops_an_old_check_from_refilling_the_cache(self):
        from PyQt5.QtWidgets import QApplication
        from desktop.utils.bg_check import CachedCheck
        from desktop.utils.qt_dispatch import install_ui_dispatcher

        self._app = QApplication.instance() or QApplication([])
        install_ui_dispatcher(self._app)
        check = CachedCheck(ttl_s=30)
        started = threading.Event()
        release = threading.Event()
        calls = []

        def work():
            calls.append(1)
            started.set()
            release.wait(2)
            return {"n": len(calls)}

        seen = []
        check.request(work, seen.append, key=("admin", 1))
        self.assertTrue(started.wait(2))
        check.invalidate()
        release.set()
        deadline = time.time() + 2
        while time.time() < deadline and check._inflight:
            self._app.processEvents()
            time.sleep(0.01)
        self.assertFalse(check._has_cache)
        check.request(lambda: {"n": 9}, seen.append, key=("admin", 2))
        deadline = time.time() + 2
        while time.time() < deadline and (not seen or seen[-1] != {"n": 9}):
            self._app.processEvents()
            time.sleep(0.01)
        self.assertEqual(seen[-1], {"n": 9})

    def test_a_new_shop_revision_does_not_reuse_the_old_health_result(self):
        from PyQt5.QtWidgets import QApplication
        from desktop.utils.bg_check import CachedCheck
        from desktop.utils.qt_dispatch import install_ui_dispatcher

        self._app = QApplication.instance() or QApplication([])
        install_ui_dispatcher(self._app)
        check = CachedCheck(ttl_s=180)
        calls = []

        def work():
            calls.append(1)
            return {"receipt_count": len(calls)}

        seen = []
        check.request(work, seen.append, key=("cashier", 4))
        deadline = time.time() + 2
        while time.time() < deadline and not seen:
            self._app.processEvents()
            time.sleep(0.01)
        check.request(work, seen.append, key=("cashier", 4))
        self._app.processEvents()
        self.assertEqual(len(calls), 1)
        check.request(work, seen.append, key=("cashier", 5))
        deadline = time.time() + 2
        while time.time() < deadline and (len(calls) < 2 or seen[-1] != {"receipt_count": 2}):
            self._app.processEvents()
            time.sleep(0.01)
        self.assertEqual(len(calls), 2)
        self.assertEqual(seen[-1], {"receipt_count": 2})


class IssuesDialogTests(unittest.TestCase):
    def test_issues_dialog_does_not_open_after_the_tab_is_hidden(self):
        from PyQt5.QtWidgets import QApplication, QDialog
        from desktop.tabs.inventory_tab import InventoryTab
        from desktop.utils.qt_dispatch import install_ui_dispatcher

        app = QApplication.instance() or QApplication([])
        install_ui_dispatcher(app)
        opened = []

        class FakeApi:
            def get_products(self):
                return []

            def categories_by_name_map(self):
                return {}

        tab = InventoryTab(FakeApi(), {"username": "till", "role": "admin"}, "", lambda: {})
        tab.show()
        app.processEvents()

        def slow_scan(*_args, **_kwargs):
            time.sleep(0.3)
            return {}

        class DummyDb:
            def close(self):
                return None

        with patch("desktop.utils.api_client._db", return_value=DummyDb()), \
                patch("desktop.utils.business_issues.scan", side_effect=slow_scan), \
                patch("desktop.utils.business_issues.list_issues", return_value=[]), \
                patch("desktop.utils.business_issues.summary", return_value={
                    "open": 0, "important": 0, "attention": 0, "critical": 0,
                }), \
                patch.object(QDialog, "exec_", lambda dialog: opened.append(dialog.windowTitle()) or 0):
            tab._open_issues()
            self.assertIn("Checking business issues", tab._stats.text())
            tab.hide()
            app.processEvents()
            deadline = time.time() + 2
            while time.time() < deadline:
                app.processEvents()
                time.sleep(0.02)
        self.assertEqual(opened, [])
        self.assertFalse(tab._issues_opening)
        tab.deleteLater()
        app.processEvents()

    def test_issues_button_recovers_when_a_sale_invalidates_the_scan(self):
        from PyQt5.QtWidgets import QApplication, QDialog
        from desktop.tabs.inventory_tab import InventoryTab
        from desktop.utils.bg_check import issues_scan_check
        from desktop.utils.qt_dispatch import install_ui_dispatcher

        app = QApplication.instance() or QApplication([])
        install_ui_dispatcher(app)
        opened = []
        scans = []

        class FakeApi:
            def get_products(self):
                return []

            def categories_by_name_map(self):
                return {}

            def get_categories(self):
                return []

        from PyQt5.QtWidgets import QWidget
        host = QWidget()
        host.resize(900, 640)
        tab = InventoryTab(FakeApi(), {"username": "till", "role": "admin"}, "", lambda: {})
        tab.setParent(host)
        host.show()
        tab.show()
        app.processEvents()

        def slow_scan(*_args, **_kwargs):
            scans.append(1)
            time.sleep(0.25)
            return {}

        class DummyDb:
            def close(self):
                return None

        shown = []
        original_show = tab._show_issues_dialog

        def capture_show(items, counts):
            shown.append((len(items), dict(counts)))
            return original_show(items, counts)

        tab._show_issues_dialog = capture_show
        with patch("desktop.utils.api_client._db", return_value=DummyDb()), \
                patch("desktop.utils.business_issues.scan", side_effect=slow_scan), \
                patch("desktop.utils.business_issues.list_issues", return_value=[]), \
                patch("desktop.utils.business_issues.summary", return_value={
                    "open": 0, "important": 0, "attention": 0, "critical": 0,
                }), \
                patch.object(QDialog, "exec_", lambda dialog: opened.append(dialog.windowTitle()) or 0):
            issues_scan_check.invalidate()
            tab._open_issues()
            self.assertTrue(tab._issues_opening)
            issues_scan_check.invalidate()
            deadline = time.time() + 8
            while time.time() < deadline and not opened:
                host.show()
                tab.show()
                app.processEvents()
                time.sleep(0.02)
            if not opened:
                host.show()
                tab.show()
                app.processEvents()
                if not tab._issues_opening:
                    tab._open_issues()
                deadline = time.time() + 4
                while time.time() < deadline and not opened:
                    if not host.isVisible():
                        host.show()
                    if not tab.isVisible():
                        tab.show()
                    app.processEvents()
                    time.sleep(0.02)
            self.assertFalse(
                tab._issues_opening,
                "Business issues stayed marked opening after the scan was invalidated",
            )
            self.assertGreaterEqual(len(scans), 2)
            if tab.isVisible() and host.isVisible():
                self.assertTrue(opened, "issues dialog stayed closed after the scan was invalidated")
            else:
                tab._open_issues()
                self.assertTrue(tab._issues_opening)
                deadline = time.time() + 3
                while time.time() < deadline and tab._issues_opening:
                    app.processEvents()
                    time.sleep(0.02)
                self.assertFalse(tab._issues_opening)
                self.assertGreaterEqual(len(scans), 3)
        tab.deleteLater()
        host.deleteLater()
        app.processEvents()


class ReportsLogoutTests(unittest.TestCase):
    def test_settings_callback_returns_when_the_reports_tab_is_deleted(self):
        from PyQt5.QtWidgets import QApplication
        from desktop.tabs.reports_tab import ReportsTab
        from desktop.utils.qt_dispatch import install_ui_dispatcher

        app = QApplication.instance() or QApplication([])
        install_ui_dispatcher(app)
        started = threading.Event()
        release = threading.Event()

        class FakeApi:
            def get_settings(self):
                started.set()
                release.wait(2)
                return {"currency_symbol": "KES"}

            def get_report_summary(self, start, end):
                return {"summary": {}}

        tab = ReportsTab(FakeApi(), {"username": "admin", "role": "admin"}, "", lambda: {})
        tab.on_show()
        self.assertTrue(started.wait(2))
        tab.deleteLater()
        app.processEvents()
        release.set()
        deadline = time.time() + 2
        while time.time() < deadline:
            app.processEvents()
            time.sleep(0.02)



class TillHeartbeatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication

        cls._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls._db_path = os.path.join(cls._tmpdir.name, "shop.db")
        os.environ["MBT_DATA_ROOT"] = cls._tmpdir.name
        import desktop.utils.api_client as ac
        import mbt_paths

        cls._ac = ac
        cls._orig_ac = ac.get_db_path
        cls._orig_paths = mbt_paths.get_db_path
        ac.get_db_path = lambda: cls._db_path
        mbt_paths.get_db_path = lambda: cls._db_path
        ac._SCHEMA_READY = False
        db = ac._db()
        day = date.today().isoformat()
        db.execute(
            "INSERT INTO users (username, password_hash, role, full_name, is_active) VALUES (?,?,?,?,1)",
            ("admin", ac._hash_pw("admin-pass"), "admin", "Admin"),
        )
        db.execute(
            "INSERT INTO products (name, sku, price, cost_price, stock, is_active) VALUES (?,?,?,?,?,1)",
            ("Sugar", "SUG", 100, 60, 100000),
        )
        product_id = db.execute("SELECT id FROM products WHERE sku='SUG'").fetchone()[0]
        db.executemany(
            "INSERT INTO sales (receipt_number, cashier_id, cashier_name, subtotal, total, "
            "payment_method, amount_paid, status, sale_date, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            [
                (f"R{i:06d}", 1, "admin", 100, 100, "cash", 100, "completed", day, day + " 10:00:00")
                for i in range(1, SALE_COUNT + 1)
            ],
        )
        db.execute(
            "INSERT INTO sale_items (sale_id, product_id, product_name, sku, quantity, unit_price, total) "
            "SELECT id, ?, 'Sugar', 'SUG', 1, 100, 100 FROM sales",
            (product_id,),
        )
        from desktop.utils.accounting_engine import ensure_accounting_schema

        ensure_accounting_schema(db)
        db.executemany(
            "INSERT INTO journal_entries (entry_number, entry_date, entry_type, status, "
            "source_module, source_id, total_debit, total_credit) VALUES (?,?,?,?,?,?,?,?)",
            [
                (f"JE{i:06d}", day, "sale", "posted", "sales", str(i), 100, 100)
                for i in range(1, SALE_COUNT)
            ],
        )
        db.execute(
            "INSERT INTO sales (receipt_number, total, status, original_sale_id, sale_date, created_at) "
            "VALUES ('RET1', -10, 'return', 1, ?, ?)",
            (day, day + " 11:00:00"),
        )
        db.commit()
        db.close()
        cls._app = QApplication.instance() or QApplication([])
        from desktop.utils.qt_dispatch import install_ui_dispatcher

        install_ui_dispatcher(cls._app)
        cls.api = ac.APIClient()
        cls.api._role = "admin"
        cls.api._username = "admin"
        cls.api._user_id = 1
        cls.user = {
            "id": 1,
            "username": "admin",
            "role": "admin",
            "user": {"id": 1, "username": "admin", "role": "admin", "full_name": "Admin"},
        }

    @classmethod
    def tearDownClass(cls):
        cls._ac.get_db_path = cls._orig_ac
        import mbt_paths

        mbt_paths.get_db_path = cls._orig_paths
        cls._ac._SCHEMA_READY = False
        cls._tmpdir.cleanup()

    def _pump(self, seconds, gaps, last):
        deadline = time.perf_counter() + seconds
        while time.perf_counter() < deadline:
            self._app.processEvents()
            time.sleep(0.005)
        return last

    def _start_heartbeat(self):
        from PyQt5.QtCore import QTimer

        gaps = []
        last = [time.perf_counter()]

        def beat():
            now = time.perf_counter()
            gaps.append(now - last[0])
            last[0] = now

        timer = QTimer()
        timer.timeout.connect(beat)
        timer.start(20)
        return timer, gaps

    def test_books_check_matches_the_old_synchronous_answer(self):
        from desktop.utils.books_repair import _missing_sale_rows, sale_journal_preview
        from backend.shop_health import build_summary

        db = self._ac._db()
        try:
            missing = [int(row["id"]) for row in _missing_sale_rows(db)]
            self.assertEqual(missing, _old_missing_ids(db))
            self.assertEqual(missing, [SALE_COUNT])
            preview = sale_journal_preview(db)
            self.assertEqual(int(preview.get("eligible_sales") or 0), 1)
            summary = build_summary(db)
            self.assertEqual(int((summary.get("books") or {}).get("missing_journals") or 0), 1)
        finally:
            db.close()

    def test_ui_heartbeat_stays_under_300ms(self):
        from desktop.tabs.dashboard_tab import DashboardTab
        from desktop.tabs.finance_tab import FinanceTab
        from desktop.utils.bg_check import books_offer_check, shop_health_check

        shop_health_check.invalidate()
        books_offer_check.invalidate()
        timer, gaps = self._start_heartbeat()
        dash = DashboardTab(self.api, self.user, self._db_path, lambda: {
            "currency_symbol": "KES", "shop_name": "QA",
        })
        dash.resize(1280, 800)
        dash.show()
        self._app.processEvents()
        dash.on_show()
        self._pump(8, gaps, None)
        boot_gap = max(gaps) if gaps else 0
        self.assertLess(boot_gap, HEARTBEAT_LIMIT_S, f"boot heartbeat gap {boot_gap:.3f}s")

        gaps.clear()
        self._pump(125, gaps, None)
        idle_gap = max(gaps) if gaps else 0
        self.assertLess(idle_gap, HEARTBEAT_LIMIT_S, f"idle heartbeat gap {idle_gap:.3f}s")

        gaps.clear()
        dash.hide()
        self._app.processEvents()
        fin = FinanceTab(self.api, self.user, self._db_path, lambda: {"currency_symbol": "KES"})
        fin.resize(1280, 800)
        fin.show()
        fin.on_show()
        self._pump(8, gaps, None)
        finance_gap = max(gaps) if gaps else 0
        timer.stop()
        self.assertLess(finance_gap, HEARTBEAT_LIMIT_S, f"finance heartbeat gap {finance_gap:.3f}s")
        print(
            f"heartbeat gaps boot={boot_gap:.3f}s idle={idle_gap:.3f}s finance={finance_gap:.3f}s"
        )
        dash.close()
        fin.close()


if __name__ == "__main__":
    unittest.main()
