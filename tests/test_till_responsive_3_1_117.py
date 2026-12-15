"""Small-screen fit, hidden-tab refresh and performance indexes (3.1.117)."""
import os
import sqlite3
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt5.QtWidgets import QApplication, QDialog, QWidget

from desktop.utils.perf_indexes import PERF_INDEXES, ensure_perf_indexes
from desktop.utils.responsive import fit_window_to_screen, refresh_when_visible


class FakeTab:
    def __init__(self, visible):
        self.visible = visible
        self.calls = 0

    def isVisible(self):
        return self.visible

    def refresh(self):
        self.calls += 1


class RefreshWhenVisibleTests(unittest.TestCase):
    def test_hidden_tab_is_not_refreshed(self):
        tab = FakeTab(False)
        slot = refresh_when_visible(tab)
        slot()
        slot(1, 2)
        self.assertEqual(tab.calls, 0)

    def test_visible_tab_is_refreshed(self):
        tab = FakeTab(True)
        refresh_when_visible(tab)()
        self.assertEqual(tab.calls, 1)

    def test_deleted_widget_is_ignored(self):
        class Gone:
            def isVisible(self):
                raise RuntimeError('wrapped C/C++ object has been deleted')
        refresh_when_visible(Gone())()


class ScreenFitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def _avail(self):
        return self._app.primaryScreen().availableGeometry()

    def test_oversize_dialog_is_shrunk_to_the_screen(self):
        avail = self._avail()
        dlg = QDialog()
        dlg.resize(avail.width() + 700, avail.height() + 500)
        dlg.setMinimumSize(avail.width() + 400, avail.height() + 300)
        self.assertTrue(fit_window_to_screen(dlg))
        self.assertLessEqual(dlg.width(), avail.width())
        self.assertLessEqual(dlg.height(), avail.height())
        self.assertLessEqual(dlg.minimumWidth(), avail.width())
        self.assertLessEqual(dlg.minimumHeight(), avail.height())

    def test_fixed_size_dialog_stays_fixed_but_fits(self):
        avail = self._avail()
        dlg = QDialog()
        dlg.setFixedSize(avail.width() + 100, avail.height() + 100)
        fit_window_to_screen(dlg)
        self.assertEqual(dlg.minimumSize(), dlg.maximumSize())
        self.assertLessEqual(dlg.height(), avail.height())

    def test_dialog_that_fits_is_left_alone(self):
        dlg = QDialog()
        dlg.resize(300, 200)
        dlg.setMinimumSize(200, 150)
        self.assertFalse(fit_window_to_screen(dlg))
        self.assertEqual((dlg.width(), dlg.height()), (300, 200))
        self.assertEqual((dlg.minimumWidth(), dlg.minimumHeight()), (200, 150))


class PerfIndexTests(unittest.TestCase):
    def _db(self):
        db = sqlite3.connect(':memory:')
        db.executescript("""
            CREATE TABLE sales(id INTEGER PRIMARY KEY, customer_id INTEGER);
            CREATE TABLE sale_items(id INTEGER PRIMARY KEY, sale_id INTEGER, product_id INTEGER);
            CREATE TABLE journal_lines(id INTEGER PRIMARY KEY, journal_id INTEGER, account_code TEXT);
        """)
        return db

    def test_creates_indexes_and_skips_missing_tables(self):
        db = self._db()
        made = ensure_perf_indexes(db)
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertIn('idx_sale_items_sale', names)
        self.assertIn('idx_journal_lines_account', names)
        self.assertEqual(made, 5)  # sales, sale_items x2, journal_lines x2; other tables absent

    def test_is_idempotent(self):
        db = self._db()
        ensure_perf_indexes(db)
        self.assertEqual(ensure_perf_indexes(db), 0)

    def test_skips_a_table_missing_a_column(self):
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE sale_items(id INTEGER PRIMARY KEY, sale_id INTEGER)')
        ensure_perf_indexes(db)
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertIn('idx_sale_items_sale', names)
        self.assertNotIn('idx_sale_items_product', names)

    def test_join_uses_the_index_and_answer_is_unchanged(self):
        db = self._db()
        db.executemany('INSERT INTO sale_items(sale_id, product_id) VALUES (?,?)',
                       [(i % 50, i % 7) for i in range(500)])
        q = 'SELECT COUNT(*) FROM sale_items WHERE sale_id=?'
        before = db.execute(q, (3,)).fetchone()[0]
        ensure_perf_indexes(db)
        plan = ' '.join(str(r) for r in db.execute('EXPLAIN QUERY PLAN ' + q, (3,)))
        self.assertIn('idx_sale_items_sale', plan)
        self.assertEqual(db.execute(q, (3,)).fetchone()[0], before)

    def test_index_names_are_unique(self):
        names = [n for n, _t, _c in PERF_INDEXES]
        self.assertEqual(len(names), len(set(names)))


if __name__ == '__main__':
    unittest.main()
