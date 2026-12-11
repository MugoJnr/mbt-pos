"""A product sold from several batches shows each batch tag, never cut off.

Report (Edmus, 11 Dec 2026): "when a product was selected in cart it divided
itself in three". That is batch pricing doing its job: when the quantity
reaches into batches with different selling prices the till makes one cart
line per batch ("Product - B001", "Product - B002" ...). The tag sat at the
end of a narrow name column and was cut off, so the three lines looked like
the same product. The batch tag now has its own pill under the name.

Pricing, stock and costing are not touched; these tests also pin that.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

DOT = "\u00b7"


class SplitBatchNameTests(unittest.TestCase):
    def test_batch_lines_split_into_name_and_tag(self):
        from desktop.utils.pos_components import split_batch_name
        self.assertEqual(
            split_batch_name({'product_name': f'Maize Flour 2kg {DOT} B002', 'batch_priced': True}),
            ('Maize Flour 2kg', 'B002'))
        self.assertEqual(
            split_batch_name({'product_name': f'Rice {DOT} B010', 'fifo_override': True}),
            ('Rice', 'B010'))
        self.assertEqual(
            split_batch_name({'product_name': f'Rice {DOT} B3', 'layer_id': 7}), ('Rice', 'B3'))

    def test_other_lines_are_left_alone(self):
        from desktop.utils.pos_components import split_batch_name
        self.assertEqual(split_batch_name({'product_name': 'Soap'}), ('Soap', ''))
        # One batch (not split): same name as before.
        self.assertEqual(split_batch_name({'product_name': 'Soap', 'batch_priced': False}), ('Soap', ''))
        # A product whose own name looks like a tag is only split when it is batch priced.
        self.assertEqual(split_batch_name({'product_name': f'Part {DOT} B12'}), (f'Part {DOT} B12', ''))
        self.assertEqual(split_batch_name({'product_name': ''}), ('Item', ''))
        self.assertEqual(split_batch_name({}), ('Item', ''))


class CartBatchDisplayTests(unittest.TestCase):
    _kept: list = []

    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db_path = os.path.join(self._tmpdir.name, "shop.db")
        os.environ["MBT_DATA_ROOT"] = self._tmpdir.name
        os.environ["APPDATA"] = os.path.join(self._tmpdir.name, "roaming")
        os.environ["LOCALAPPDATA"] = os.path.join(self._tmpdir.name, "local")
        os.environ["PROGRAMDATA"] = os.path.join(self._tmpdir.name, "programdata")
        os.environ["MBT_TEST_INSTANCE"] = "1"
        import backend.mpesa_service  # noqa: F401
        self._patches = [
            patch("mbt_paths.get_db_path", return_value=self._db_path),
            patch("desktop.utils.api_client.get_db_path", return_value=self._db_path),
            patch("backend.mpesa_service.get_db_path", return_value=self._db_path),
        ]
        for item in self._patches:
            item.start()
        import desktop.utils.api_client as ac
        ac._SCHEMA_READY = False
        db = ac._db()
        db.execute(
            "INSERT INTO users (username, password_hash, role, full_name, is_active) "
            "VALUES ('owner', ?, 'superadmin', 'Owner', 1)", (ac._hash_pw("test-only"),))
        for i, name in enumerate(("Plain", "Three batches"), start=1):
            db.execute(
                "INSERT INTO products (name, sku, price, cost_price, stock, unit, is_active, category) "
                "VALUES (?,?,?,?,?,?,1,'Shop')", (name, f"S{i}", 100, 40, 9, "pcs"))
        from desktop.utils.stock_layers import ensure_cost_layers
        ensure_cost_layers(db)
        for n, (qty, sell) in enumerate(((2, 100), (2, 110), (5, 120))):
            db.execute(
                "INSERT INTO cost_layers (product_id, source_type, source_id, original_qty, "
                "remaining_qty, unit_cost, sell_price, created_at) VALUES (2,'qa',?,?,?,40,?,?)",
                (f"q{n}", qty, qty, sell, f"2026-01-0{n + 1} 00:00:00"))
        db.commit()
        db.close()
        self.api = ac.APIClient()
        self.api._user_id, self.api._username, self.api._role = 1, "owner", "superadmin"
        from desktop.tabs.sales_tab import SalesTab
        self.tab = SalesTab(
            self.api, {"id": 1, "username": "owner", "role": "superadmin", "full_name": "Owner"},
            self._db_path, lambda: {})
        self.tab.resize(1366, 768)
        self.tab.show()
        self.tab.refresh(force=True, defer_grid=False)
        self.app.processEvents()

    def tearDown(self):
        try:
            self.tab.hide()
        except Exception:
            pass
        self.__class__._kept.append(self.tab)
        for item in self._patches:
            item.stop()
        self._tmpdir.cleanup()

    def _product(self, name):
        return next(p for p in self.tab.products if p["name"] == name)

    def _fill_three_batches(self):
        for _ in range(6):
            self.tab._add(self._product("Three batches"))
        self.app.processEvents()
        return self.tab._cart_list._rows

    def test_three_batches_make_three_lines_with_priced_batches(self):
        rows = self._fill_three_batches()
        self.assertEqual(len(rows), 3)
        self.assertEqual(
            [(i['product_name'], i['quantity'], i['unit_price']) for i in self.tab.cart],
            [(f'Three batches {DOT} B001', 2.0, 100.0),
             (f'Three batches {DOT} B002', 2.0, 110.0),
             (f'Three batches {DOT} B003', 2.0, 120.0)])
        self.assertAlmostEqual(sum(i['total'] for i in self.tab.cart), 660.0)

    def test_each_batch_line_shows_its_own_visible_tag(self):
        rows = self._fill_three_batches()
        for row, tag in zip(rows, ('B001', 'B002', 'B003')):
            self.assertIsNotNone(row._batch_lbl)
            self.assertTrue(row._batch_lbl.isVisible())
            shown = row._batch_lbl.text()
            self.assertIn(shown, (tag, f'Batch {tag}'))
            # The pill is wide enough for its text: nothing is cut.
            need = row._batch_lbl.fontMetrics().horizontalAdvance(shown)
            self.assertGreaterEqual(row._batch_lbl.width(), need)
            # The name no longer carries the tag, so it cannot hide it.
            self.assertNotIn(tag, row._name.text())
            self.assertEqual(row._name.full_text(), 'Three batches')

    def test_tooltip_names_product_batch_and_unit_price(self):
        rows = self._fill_three_batches()
        tip = rows[1].toolTip() or rows[1]._name_box.toolTip()
        for part in ('Three batches', 'Batch B002', '110.00'):
            self.assertIn(part, tip)
        self.assertEqual(rows[1]._batch_lbl.toolTip(), tip)

    def test_rows_keep_their_height_and_controls(self):
        rows = self._fill_three_batches()
        from desktop.utils.pos_components import CART_ROW_H
        for row in rows:
            self.assertEqual(row.height(), CART_ROW_H)
            self.assertTrue(row._qty.isVisible())
            self.assertTrue(row._rm.isVisible())
            self.assertTrue(row._line_total.isVisible())
            # Name + pill fit inside the row without overlapping.
            self.assertLessEqual(row._name_box.sizeHint().height(), CART_ROW_H - 4)
            self.assertLessEqual(row._batch_lbl.geometry().bottom(), row._name_box.height())

    def test_single_batch_product_is_unchanged(self):
        self.tab._add(self._product("Plain"))
        self.tab._add(self._product("Plain"))
        self.app.processEvents()
        rows = self.tab._cart_list._rows
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]._batch_lbl)
        self.assertIsNone(rows[0]._name_box)
        self.assertEqual(rows[0]._name.text(), 'Plain')
        self.assertEqual(rows[0]._name.objectName(), 'posCartName')

    def test_selecting_rows_changes_nothing_but_the_highlight(self):
        rows = self._fill_three_batches()
        before = [dict(i) for i in self.tab.cart]
        from PyQt5.QtCore import Qt, QPoint
        from PyQt5.QtTest import QTest
        for idx, row in enumerate(rows):
            QTest.mouseClick(row, Qt.LeftButton, Qt.NoModifier, QPoint(30, row.height() // 2))
            self.app.processEvents()
            self.assertEqual(self.tab._cart_list.selected_index(), idx)
            self.assertEqual(len(self.tab._cart_list._rows), 3)
        self.assertEqual(self.tab.cart, before)

    def test_editing_a_price_keeps_the_tag_and_tooltip_price(self):
        rows = self._fill_three_batches()
        self.tab._set_line_price(1, 115.0)
        self.app.processEvents()
        row = self.tab._cart_list._rows[1]
        self.assertIn(row._batch_lbl.text(), ('B002', 'Batch B002'))
        self.assertIn('115.00', row._batch_lbl.toolTip())

    def test_removing_one_batch_line_keeps_the_other_tags(self):
        self._fill_three_batches()
        self.tab._cart_list.removeClicked.emit(0)
        self.app.processEvents()
        tags = [r._batch_lbl.text().replace('Batch ', '') for r in self.tab._cart_list._rows]
        self.assertEqual(tags, ['B002', 'B003'])

    def test_long_names_end_with_an_ellipsis_but_keep_the_tag(self):
        from desktop.utils.pos_components import CartLineRow
        item = {'product_id': 1, 'product_name': f'A very long product name for a shop shelf {DOT} B004',
                'sku': 'X', 'quantity': 1, 'unit_price': 50.0, 'discount': 0.0, 'total': 50.0,
                'unit': 'pcs', 'batch_priced': True}
        row = CartLineRow(item, density='table', index=1)
        row.resize(462, 56)
        row.show()
        self.app.processEvents()
        self.assertTrue(row._name.text().endswith('\u2026'))
        self.assertEqual(row._name.full_text(), 'A very long product name for a shop shelf')
        self.assertIn(row._batch_lbl.text(), ('B004', 'Batch B004'))
        self.assertIn('A very long product name for a shop shelf', row._batch_lbl.toolTip())
        row.hide()


if __name__ == "__main__":
    unittest.main()
