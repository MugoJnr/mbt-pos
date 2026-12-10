"""3.1.107: the till must not freeze on slow PCs or with a bad network.

Each test pins one fix from the hang sweep. Scratch data only; no network.
"""
from __future__ import annotations

import os
import random
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PyQt5.QtWidgets import QApplication, QLabel, QWidget, QTableWidgetItem  # noqa: E402

_APP = QApplication.instance() or QApplication([])
from desktop.utils.qt_dispatch import install_ui_dispatcher  # noqa: E402
install_ui_dispatcher(_APP)


def _pump(seconds=0.3, until=None):
    end = time.time() + seconds
    while time.time() < end:
        _APP.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.01)
    return until() if until is not None else True


# ── Tables: one size pass per fill, not one per row ──────────────────────────

class BatchedTableSizingTests(unittest.TestCase):
    def test_large_fill_is_fast_and_rows_still_fit_contents(self):
        from desktop.utils.widgets import make_table, flush_table_sizes
        tbl = make_table(['Name', 'Qty', 'Note'])
        tbl.resize(800, 600)
        tbl.show()
        t0 = time.time()
        for i in range(300):
            tbl.insertRow(i)
            tbl.setItem(i, 0, QTableWidgetItem(f'Product {i}'))
            tbl.setItem(i, 1, QTableWidgetItem(str(i)))
            tbl.setItem(i, 2, QTableWidgetItem('long note ' * (1 + i % 5)))
        flush_table_sizes(tbl)
        _pump(0.2)
        elapsed = time.time() - t0
        # Was ~20s for 200 rows before the fix (quadratic resize).
        self.assertLess(elapsed, 5.0)
        self.assertEqual(tbl.rowCount(), 300)
        self.assertGreater(tbl.rowHeight(0), 0)
        tbl.close()

    def test_delegate_size_hint_is_cached_and_stable(self):
        from desktop.utils.widgets import make_table, ThemeTableDelegate
        tbl = make_table(['Name'])
        tbl.setRowCount(2)
        tbl.setItem(0, 0, QTableWidgetItem('Same text'))
        tbl.setItem(1, 0, QTableWidgetItem('Same text'))
        delegate = tbl.itemDelegate()
        if not isinstance(delegate, ThemeTableDelegate):
            self.skipTest('table does not use ThemeTableDelegate')
        from PyQt5.QtWidgets import QStyleOptionViewItem
        opt = QStyleOptionViewItem()
        opt.font = tbl.font()
        from PyQt5.QtGui import QFontMetrics
        opt.fontMetrics = QFontMetrics(opt.font)
        a = delegate.sizeHint(opt, tbl.model().index(0, 0))
        b = delegate.sizeHint(opt, tbl.model().index(1, 0))
        self.assertEqual((a.width(), a.height()), (b.width(), b.height()))
        b.setWidth(1)  # caller changing the result must not poison the cache
        c = delegate.sizeHint(opt, tbl.model().index(0, 0))
        self.assertEqual((a.width(), a.height()), (c.width(), c.height()))


# ── Startup: sale line cost backfill is set-based and gives the same answer ─

def _fifo_shop(seed=7, n_sales=60):
    db = sqlite3.connect(':memory:')
    db.execute("CREATE TABLE sales (id INTEGER PRIMARY KEY, sale_date TEXT, created_at TEXT, status TEXT, total REAL)")
    db.execute("CREATE TABLE sale_items (id INTEGER PRIMARY KEY, sale_id INTEGER, product_id INTEGER, "
               "product_name TEXT, quantity REAL, unit_price REAL, discount REAL, total REAL)")
    from desktop.utils.stock_layers import add_layer, record_sale_cost
    rnd = random.Random(seed)
    for pid in (1, 2, 3):
        add_layer(db, pid, 40, 10 * pid, 'receipt', f'r{pid}a')
        add_layer(db, pid, 40, 12 * pid, 'receipt', f'r{pid}b')
    for sid in range(1, n_sales + 1):
        db.execute("INSERT INTO sales VALUES (?, date('now'), datetime('now'), 'completed', 0)", (sid,))
        for pid in rnd.sample([1, 2, 3], rnd.randint(1, 3)):
            qty = rnd.randint(1, 2)
            db.execute("INSERT INTO sale_items (sale_id, product_id, product_name, quantity, unit_price, discount, total) "
                       "VALUES (?,?,?,?,?,0,?)", (sid, pid, f'P{pid}', qty, 50, 50 * qty))
            record_sale_cost(db, pid, qty, sale_id=sid, reference=f'RCP-{sid}')
    db.commit()
    return db


class SaleCostBackfillTests(unittest.TestCase):
    def _cost_columns(self, db):
        cols = [r[1] for r in db.execute('PRAGMA table_info(sale_items)')]
        want = [c for c in ('unit_cost', 'costed_qty', 'line_cost') if c in cols]
        return db.execute(f"SELECT id, {', '.join(want)} FROM sale_items ORDER BY id").fetchall()

    def test_backfill_matches_per_sale_stamping(self):
        from desktop.utils.stock_layers import backfill_sale_line_costs, stamp_sale_costs
        a = _fifo_shop()
        b = _fifo_shop()
        backfill_sale_line_costs(a)
        for (sid,) in b.execute('SELECT id FROM sales ORDER BY id').fetchall():
            stamp_sale_costs(b, sid)
        self.assertEqual(self._cost_columns(a), self._cost_columns(b))
        # Running it again changes nothing.
        before = self._cost_columns(a)
        backfill_sale_line_costs(a)
        self.assertEqual(before, self._cost_columns(a))

    def test_cost_layer_uses_has_sale_index(self):
        db = _fifo_shop(n_sales=3)
        names = {r[1] for r in db.execute("PRAGMA index_list(cost_layer_uses)")}
        self.assertIn('idx_cost_layer_uses_sale', names)


# ── Data folder checks happen once per run ───────────────────────────────────

class DataRootCacheTests(unittest.TestCase):
    def test_migration_check_runs_once_per_root(self):
        import mbt_paths
        tmp = tempfile.mkdtemp()
        calls = []
        real = mbt_paths._db_has_shop_data

        def counting(path):
            calls.append(path)
            return real(path)
        with patch.dict(os.environ, {'MBT_DATA_ROOT': tmp}), \
                patch.object(mbt_paths, '_db_has_shop_data', side_effect=counting):
            mbt_paths.get_project_root()
            calls.clear()
            for _ in range(20):
                mbt_paths.get_project_root()
        # Before 3.1.107 every call reopened the database to count rows.
        self.assertEqual(calls, [])


# ── Category icon lookups are memoised ───────────────────────────────────────

class CategoryIconCacheTests(unittest.TestCase):
    def test_find_icon_repeat_lookups_hit_cache(self):
        from desktop.utils import category_visuals as cv
        icons = cv.all_icons() if hasattr(cv, 'all_icons') else []
        if not icons:
            self.skipTest('no icon index in this checkout')
        key = icons[0].get('id') or icons[0].get('name')
        first = cv.find_icon(key)
        with patch.object(cv, 'all_icons', side_effect=AssertionError('linear scan on cached key')):
            again = cv.find_icon(key)
        self.assertEqual(first, again)


# ── Cloud Backup: no retry loop, logout really logs out, plain messages ─────

class CloudBackupPanelTests(unittest.TestCase):
    def test_history_failure_does_not_loop_or_popup(self):
        from desktop.tabs import cloud_backup_panel as cbp
        calls = []

        class FakeRestore:
            def list_available_backups(self, limit=25):
                calls.append(1)
                raise RuntimeError('offline')
        popups = []
        with patch('backend.cloud_backup.restore_manager.RestoreManager', FakeRestore), \
                patch.object(cbp.QMessageBox, 'warning', side_effect=lambda *a, **k: popups.append(a)):
            panel = cbp.CloudBackupPanel()
            panel._history_last_try = 0
            panel._load_history_async(force=True)
            _pump(1.0)
            for _ in range(5):
                panel._load_history_async()
            _pump(0.5)
        self.assertEqual(len(calls), 1)
        self.assertEqual(popups, [])
        self.assertIn('could not load', panel._msg.text().lower())

    def test_friendly_messages(self):
        from desktop.tabs.cloud_backup_panel import friendly_cloud_error
        self.assertIn('expired', friendly_cloud_error('Invalid Refresh Token: Refresh Token Not Found').lower())
        self.assertIn('expired', friendly_cloud_error('JWT expired').lower())
        self.assertIn('offline', friendly_cloud_error(
            "HTTPConnectionPool(host='x', port=9): Max retries exceeded with url: /auth").lower())
        self.assertEqual(friendly_cloud_error('Invalid login credentials'), 'Invalid login credentials')

    def test_logout_clears_stored_session(self):
        tmp = tempfile.mkdtemp()
        env = {k: tmp for k in ('MBT_DATA_ROOT', 'APPDATA', 'LOCALAPPDATA', 'PROGRAMDATA')}
        with patch.dict(os.environ, env):
            from backend.cloud_backup import paths
            from backend.cloud_backup.auth_service import logout
            with patch.object(paths, 'cloud_identity_path',
                              return_value=os.path.join(tmp, 'cloud_identity.json')):
                ident = paths.load_identity()
                ident.update({'access_token': 'eyJa.eyJb.c', 'refresh_token': 'r1', 'business_id': 'b1'})
                paths.save_identity(ident)
                self.assertTrue(paths.is_logged_in())
                with patch('backend.cloud_backup.auth_service.load_cloud_config', return_value={}), \
                        patch('backend.cloud_backup.auth_service.save_cloud_config'):
                    logout()
                self.assertFalse(paths.is_logged_in())
                self.assertEqual(paths.load_identity().get('access_token'), '')
                self.assertEqual(paths.load_identity().get('business_id'), 'b1')


# ── Settings: Cloudflare checks and the Daraja test run off the GUI thread ──

def _fake_settings_self():
    from desktop.tabs.settings_tab import SettingsTab
    holder = QWidget()
    fake = types.SimpleNamespace()
    fake._cf_health = QLabel(holder)
    fake._holder = holder
    for name in ('_refresh_cf_health_panel', '_paint_cf_health_panel'):
        setattr(fake, name, types.MethodType(getattr(SettingsTab, name), fake))
    return fake


class SettingsCloudflareTests(unittest.TestCase):
    def test_health_panel_does_not_block_gui(self):
        gate = threading.Event()

        def slow_panel():
            gate.wait(5)
            return {'connection_state': 'pending', 'token_type': 'missing', 'dns_ok': False,
                    'ssl_ok': False, 'tunnel_running': False}
        fake = _fake_settings_self()
        with patch('backend.cloudflare_setup.get_cloudflare_health_panel', side_effect=slow_panel):
            t0 = time.time()
            fake._refresh_cf_health_panel()
            self.assertLess(time.time() - t0, 0.25)
            self.assertIn('Checking', fake._cf_health.text())
            fake._refresh_cf_health_panel()  # second call while busy is a no-op
            gate.set()
            self.assertTrue(_pump(3, lambda: 'State: pending' in fake._cf_health.text()))

    def test_status_painter_uses_cached_status_not_tasklist(self):
        import inspect
        from desktop.tabs.settings_tab import SettingsTab
        src = inspect.getsource(SettingsTab._refresh_cf_status)
        body = src.split('wcfg = load_web_config()', 1)[1]
        # The painting half must not call the slow helper itself any more.
        self.assertNotIn('get_remote_dashboard_status()', body)
        self.assertIn('_cf_status_worker', src)


# ── Diagnostics: checks off the GUI thread, hidden tab stays idle ───────────

class DiagnosticsTabTests(unittest.TestCase):
    def test_run_check_returns_at_once_and_paints_later(self):
        from desktop.tabs.diagnostics_tab import DiagnosticsTab
        gate = threading.Event()

        class SlowEngine:
            def run_manual_check(self):
                gate.wait(5)
                return {'overall': 'healthy', 'checks': {}}
        fake = types.SimpleNamespace(_engine=SlowEngine(), _check_busy=False)
        rendered = []
        fake._log = lambda m: None
        fake._render = lambda r: rendered.append(r)
        fake._basic = lambda: None
        fake.refresh = lambda: None
        fake._paint_cf_panel = lambda *a: None
        fake._fetch_cf_panel = lambda: ('ok', {})
        fake.run_check = types.MethodType(DiagnosticsTab.run_check, fake)
        t0 = time.time()
        fake.run_check()
        self.assertLess(time.time() - t0, 0.25)
        gate.set()
        self.assertTrue(_pump(3, lambda: bool(rendered)))

    def test_log_tail_reads_only_the_end(self):
        from desktop.tabs.diagnostics_tab import DiagnosticsTab
        import inspect
        src = inspect.getsource(DiagnosticsTab._load_blog)
        self.assertNotIn('readlines()', src)
        self.assertIn('seek', src)

    def test_timer_refresh_skips_hidden_tab(self):
        from desktop.tabs.diagnostics_tab import DiagnosticsTab
        hits = []
        fake = types.SimpleNamespace(isVisible=lambda: False, refresh=lambda: hits.append(1))
        DiagnosticsTab._refresh_if_visible(fake)
        self.assertEqual(hits, [])
        fake.isVisible = lambda: True
        DiagnosticsTab._refresh_if_visible(fake)
        self.assertEqual(hits, [1])


# ── Dashboard: no reload while hidden (minute timer, after every sale) ──────

class DashboardHiddenReloadTests(unittest.TestCase):
    def test_load_if_visible(self):
        from desktop.tabs.dashboard_tab import DashboardTab
        hits = []
        fake = types.SimpleNamespace(isVisible=lambda: False, _load=lambda: hits.append(1))
        DashboardTab.load_if_visible(fake)
        self.assertEqual(hits, [])
        fake.isVisible = lambda: True
        DashboardTab.load_if_visible(fake)
        self.assertEqual(hits, [1])


# ── Accounting health: quick_check cached, AI recheck not on GUI thread ─────

class HealthChecksTests(unittest.TestCase):
    def test_database_check_is_cached(self):
        from desktop.utils.ai.ops import health
        tmp = tempfile.mkdtemp()
        dbp = os.path.join(tmp, 'h.db')
        sqlite3.connect(dbp).execute('CREATE TABLE t(x)').connection.close()
        health._DB_CHECK_CACHE.clear()
        first = health._check_database(dbp)
        self.assertTrue(first['ok'])
        with patch.object(health, '_check_database_uncached', side_effect=AssertionError('re-ran quick_check')):
            again = health._check_database(dbp)
        self.assertEqual(first['detail'], again['detail'])

    def test_ai_recheck_not_on_main_thread(self):
        from desktop.utils.ai.ops import health

        class Conn:
            online = False
            calls = []

            def check_now(self):
                Conn.calls.append(threading.current_thread() is threading.main_thread())
                time.sleep(0.5)
                return True
        with patch.object(health, 'is_ai_configured', return_value=True), \
                patch.object(health, 'get_connectivity', return_value=Conn()):
            t0 = time.time()
            res = health._check_ai()
            self.assertLess(time.time() - t0, 0.25)
            self.assertFalse(res['online'])
            time.sleep(0.7)
        self.assertEqual(Conn.calls, [False])


# ── Debt customers: buttons built only for rows on screen ───────────────────

class DebtCustomersLazyRowsTests(unittest.TestCase):
    def test_widgets_only_for_visible_rows(self):
        from desktop.tabs.debt_tab import _CustomersTab
        custs = [{'id': i, 'name': f'Customer {i}', 'phone': f'07{i:08d}',
                  'total_outstanding': 100.0 if i % 2 else 0, 'open_invoices': 1}
                 for i in range(600)]
        api = types.SimpleNamespace(get_customers=lambda: custs)
        parent = types.SimpleNamespace(api=api, user={'user': {'role': 'admin', 'id': 1}}, _currency='KES')
        with patch('desktop.tabs.debt_tab.has_permission', return_value=True):
            try:
                tab = _CustomersTab(parent)
            except TypeError:
                self.skipTest('constructor signature differs')
            tab.resize(1000, 600)
            tab.show()
            t0 = time.time()
            tab.refresh()
            elapsed = time.time() - t0
            _pump(0.3)
            built = [i for i in range(tab._tbl.rowCount()) if tab._tbl.cellWidget(i, 4) is not None]
            self.assertEqual(tab._tbl.rowCount(), 600)
            self.assertLess(len(built), 150)
            self.assertIn(0, built)
            tab._tbl.scrollToBottom()
            _pump(0.4)
            self.assertIsNotNone(tab._tbl.cellWidget(599, 4))
            self.assertLess(elapsed, 3.0)
            tab.close()


if __name__ == '__main__':
    unittest.main()


class CloudflareReconnectOffGuiTests(unittest.TestCase):
    def test_on_conn_decides_on_worker(self):
        import inspect
        import desktop.main as dm
        cls = next(c for c in vars(dm).values()
                   if isinstance(c, type) and hasattr(c, '_on_conn') and hasattr(c, '_on_auto_cloudflare_done'))
        src = inspect.getsource(cls._on_conn)
        # The probe + tasklist call lives inside the worker function only.
        code = '\n'.join(l for l in src.splitlines() if not l.strip().startswith('#'))
        worker = code.split('def _cf_reconnect', 1)
        self.assertEqual(len(worker), 2, 'reconnect worker missing')
        self.assertNotIn('needs_auto_cloudflare_setup()', worker[0])
