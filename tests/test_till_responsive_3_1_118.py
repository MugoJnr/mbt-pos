"""Short-screen Point of Sale, big-table speed and warm-up (3.1.118)."""
import os
import unittest
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt5.QtWidgets import (
    QApplication, QDialog, QFrame, QHeaderView, QLabel, QPushButton, QScrollArea,
    QTableWidget, QVBoxLayout, QWidget,
)

from desktop.pos import rail_fit
from desktop.utils import responsive
from desktop.utils import widgets


def _app():
    return QApplication.instance() or QApplication([])


class PickModeTests(unittest.TestCase):
    def test_tall_column_is_left_alone(self):
        self.assertEqual(rail_fit.pick_mode(850), rail_fit.NORMAL)   # 1920x1080
        self.assertEqual(rail_fit.pick_mode(600), rail_fit.NORMAL)

    def test_laptop_heights_are_compact(self):
        self.assertEqual(rail_fit.pick_mode(537), rail_fit.COMPACT)  # 1366x768
        self.assertEqual(rail_fit.pick_mode(490), rail_fit.COMPACT)  # 1280x720

    def test_very_short_columns_are_tight(self):
        self.assertEqual(rail_fit.pick_mode(326), rail_fit.TIGHT)    # 1024x600
        self.assertEqual(rail_fit.pick_mode(245), rail_fit.TIGHT)    # 1366x768 at 150 %

    def test_band_stops_flip_flopping(self):
        self.assertEqual(rail_fit.pick_mode(605, rail_fit.COMPACT), rail_fit.COMPACT)
        self.assertEqual(rail_fit.pick_mode(605, rail_fit.NORMAL), rail_fit.NORMAL)
        self.assertEqual(rail_fit.pick_mode(425, rail_fit.TIGHT), rail_fit.TIGHT)
        self.assertEqual(rail_fit.pick_mode(425, rail_fit.COMPACT), rail_fit.COMPACT)


class FakeRailTab(QWidget):
    """Same widget tree as the Classic / Explorer right column, without data."""

    def __init__(self, layout_id='product_explorer'):
        super().__init__()
        self._checkout_layout = layout_id
        self._totals_pinned = True
        self._checkout_sec_row = None
        right = QWidget(self)
        rl = QVBoxLayout(right)
        sale = QFrame()
        sale.setObjectName('posCartPanel')
        sale.setMinimumHeight(150)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        hl = QVBoxLayout(inner)
        hl.addWidget(QLabel('payment options'))
        scroll.setWidget(inner)
        scroll.setMinimumHeight(110)
        foot = QWidget()
        fl = QVBoxLayout(foot)
        wrap = QWidget()
        wrap.setMinimumHeight(68)
        wrap.setMaximumHeight(160)
        amt = QWidget()
        amt.setMinimumSize(120, 40)
        chg = QFrame()
        chg.setMinimumSize(120, 38)
        charge = QPushButton('Complete Sale')
        charge.setMinimumHeight(48)
        charge.setMaximumHeight(52)
        for w in (wrap, amt, chg, charge):
            fl.addWidget(w)
        rl.addWidget(sale, 1)
        rl.addWidget(scroll)
        rl.addWidget(foot)
        self._right_panel = right
        self._sale_panel = sale
        self._checkout_scroll = scroll
        self._explorer_scroll_lay = hl
        self._checkout_foot = foot
        self._sale_summary_wrap = wrap
        self._amount_paid_block = amt
        self._chg_frame = chg
        self._charge_btn = charge
        self.resize(600, 900)
        right.resize(600, 900)
        foot.resize(560, 260)


class RailFitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = _app()

    def _sizes(self, tab):
        return [(w.minimumHeight(), w.maximumHeight()) for w in (
            tab._sale_panel, tab._checkout_scroll, tab._sale_summary_wrap, tab._charge_btn)]

    def test_normal_mode_changes_nothing(self):
        tab = FakeRailTab()
        before = self._sizes(tab)
        rail_fit._apply(tab, rail_fit.NORMAL)
        self.assertEqual(self._sizes(tab), before)
        rl = tab._right_panel.layout()
        self.assertGreaterEqual(rl.indexOf(tab._sale_panel), 0)

    def test_compact_then_normal_puts_everything_back(self):
        tab = FakeRailTab()
        before = self._sizes(tab)
        fl = tab._checkout_foot.layout()
        order = [fl.itemAt(i).widget() for i in range(fl.count())]
        rail_fit._apply(tab, rail_fit.COMPACT)
        self.assertLess(tab._checkout_scroll.minimumHeight(), 110)
        self.assertEqual(tab._charge_btn.minimumHeight(), 44)
        # Amount Paid and Change share one row when the foot has the width.
        self.assertGreaterEqual(fl.indexOf(tab._rail_amt_row), 0)
        self.assertLess(fl.indexOf(tab._amount_paid_block), 0)
        rail_fit._apply(tab, rail_fit.NORMAL)
        self.assertEqual(self._sizes(tab), before)
        self.assertEqual([fl.itemAt(i).widget() for i in range(fl.count())], order)

    def test_tight_moves_cart_into_the_scroll_and_back(self):
        tab = FakeRailTab()
        rl = tab._right_panel.layout()
        rail_fit._apply(tab, rail_fit.TIGHT)
        self.assertLess(rl.indexOf(tab._sale_panel), 0)
        self.assertEqual(tab._explorer_scroll_lay.indexOf(tab._sale_panel), 0)
        rail_fit._apply(tab, rail_fit.NORMAL)
        self.assertEqual(rl.indexOf(tab._sale_panel), 0)
        self.assertLess(tab._explorer_scroll_lay.indexOf(tab._sale_panel), 0)

    def test_checkout_pro_is_not_touched(self):
        tab = FakeRailTab('checkout_pro')
        before = self._sizes(tab)
        tab._right_panel.resize(400, 300)
        self.assertEqual(rail_fit.update(tab), rail_fit.NORMAL)
        self.assertEqual(self._sizes(tab), before)


class BigTableTests(unittest.TestCase):
    def _filled(self, rows):
        _app()
        t = widgets.make_table(['Name', 'Qty'])
        t.setRowCount(rows)
        for r in range(min(rows, 5)):
            t.setItem(r, 0, widgets.tbl_item('row %d' % r))
        widgets.flush_table_sizes(t)
        return t

    def test_small_table_still_sizes_rows_to_contents(self):
        t = self._filled(20)
        self.assertEqual(t.verticalHeader().sectionResizeMode(0), QHeaderView.ResizeToContents)

    def test_big_table_uses_fixed_row_height(self):
        t = self._filled(widgets._BatchedHeader.BIG_TABLE_ROWS + 1)
        self.assertEqual(t.verticalHeader().sectionResizeMode(0), QHeaderView.Fixed)


class FakeInventory:
    """Just what InventoryTab._fill_rows / _fill_more use."""
    from desktop.tabs.inventory_tab import InventoryTab as _T
    _FILL_ALL_UP_TO = _T._FILL_ALL_UP_TO
    _FILL_FIRST = _T._FILL_FIRST
    _FILL_CHUNK = _T._FILL_CHUNK
    _fill_rows = _T._fill_rows
    _fill_more = _T._fill_more

    def __init__(self, n):
        self._tbl = QTableWidget(n, 6)
        self._row_products = [{'id': i, 'name': 'P%d' % i, 'stock': i % 3} for i in range(n)]
        self._fill_token = 1
        self.zero = []
        self.scheduled = 0

    def _populate_row(self, i, p, cur, can_edit, can_delete):
        self._tbl.setItem(i, 0, widgets.tbl_item(p['name']))

    def _apply_zero_stock_row(self, i):
        self.zero.append(i)

    def _schedule_visible_row_widgets(self):
        self.scheduled += 1


class InventoryChunkTests(unittest.TestCase):
    def _drain(self, app, inv):
        import time
        end = time.monotonic() + 10
        while time.monotonic() < end:
            app.processEvents()
            if inv.scheduled:
                return

    def test_big_list_fills_every_row_in_chunks(self):
        app = _app()
        n = 1300
        inv = FakeInventory(n)
        prods = inv._row_products
        inv._fill_rows(prods, 0, inv._FILL_FIRST, 'KES', True, True, per_row_style=True)
        self.assertIsNone(inv._tbl.item(inv._FILL_FIRST + 1, 0))
        inv._fill_more(1, prods, inv._FILL_FIRST, 'KES', True, True)
        self._drain(app, inv)
        names = [inv._tbl.item(r, 0).text() for r in range(n)]
        self.assertEqual(names, ['P%d' % i for i in range(n)])
        self.assertEqual(sorted(inv.zero), [i for i in range(n) if i % 3 == 0])

    def test_newer_fill_stops_the_old_one(self):
        app = _app()
        inv = FakeInventory(900)
        prods = inv._row_products
        inv._fill_token = 2          # a search started meanwhile
        inv._fill_more(1, prods, 0, 'KES', True, True)
        app.processEvents()
        self.assertIsNone(inv._tbl.item(0, 0))


class DialogScrollTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = _app()

    def test_dialog_taller_than_screen_gets_a_scroll(self):
        avail = self._app.primaryScreen().availableGeometry()
        dlg = QDialog()
        lay = QVBoxLayout(dlg)
        ok = QPushButton('Confirm')
        for _ in range(4):
            box = QWidget()
            box.setMinimumHeight(avail.height() // 3)
            lay.addWidget(box)
        lay.addWidget(ok)
        responsive.fit_window_to_screen(dlg)
        self.assertTrue(dlg.property('mbtFitScroll'))
        scroll = dlg.findChild(QScrollArea, 'mbtFitScroll')
        self.assertIsNotNone(scroll)
        self.assertIs(ok.window(), dlg)               # same widgets, now scrollable
        self.assertLessEqual(dlg.minimumHeight(), avail.height())

    def test_dialog_that_fits_has_no_scroll(self):
        dlg = QDialog()
        lay = QVBoxLayout(dlg)
        lay.addWidget(QPushButton('OK'))
        responsive.fit_window_to_screen(dlg)
        self.assertFalse(dlg.property('mbtFitScroll'))
        self.assertIsNone(dlg.findChild(QScrollArea, 'mbtFitScroll'))


class UserActivityTests(unittest.TestCase):
    def test_untracked_means_idle(self):
        with mock.patch.object(responsive, '_ACTIVITY', None):
            self.assertGreater(responsive.seconds_since_user_input(), 60)

    def test_key_press_resets_the_clock(self):
        from PyQt5.QtCore import QEvent, Qt
        from PyQt5.QtGui import QKeyEvent
        act = responsive.UserActivity()
        act.last -= 100
        with mock.patch.object(responsive, '_ACTIVITY', act):
            self.assertGreater(responsive.seconds_since_user_input(), 50)
            act.eventFilter(None, QKeyEvent(QEvent.KeyPress, Qt.Key_A, Qt.NoModifier, 'a'))
            self.assertLess(responsive.seconds_since_user_input(), 1)


class WarmUpTests(unittest.TestCase):
    def test_warm_up_waits_while_the_user_is_busy(self):
        _app()
        from desktop import main as main_mod

        class Win:
            def __init__(self):
                self._nav = {'a': 1, 'b': 2}
                self._tabs = {}
                self.built = []

            def _ensure_tab(self, tid):
                self.built.append(tid)
                self._tabs[tid] = object()

            def _warm_remaining_tabs(self):
                pass

        win = Win()
        with mock.patch.object(main_mod, 'seconds_since_user_input', return_value=0.5), \
                mock.patch.object(main_mod.QTimer, 'singleShot') as later:
            main_mod.MainWindow._warm_remaining_tabs(win)
        self.assertEqual(win.built, [])
        later.assert_called_once()
        with mock.patch.object(main_mod, 'seconds_since_user_input', return_value=30.0), \
                mock.patch.object(main_mod.QTimer, 'singleShot'):
            main_mod.MainWindow._warm_remaining_tabs(win)
        self.assertEqual(win.built, ['a'])


class FinanceConstructionTests(unittest.TestCase):
    def test_goto_can_skip_refresh(self):
        from desktop.tabs import finance_tab
        src = open(finance_tab.__file__, encoding='utf-8').read()
        self.assertIn("self._goto('overview', refresh=False)", src)
        self.assertIn('def _goto(self, key: str, refresh: bool = True)', src)


if __name__ == '__main__':
    unittest.main()
