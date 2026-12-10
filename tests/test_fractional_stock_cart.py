"""A product with less than one unit left can still be sold.

Regression for the Edmus report: a product with 0.5 left could not be added
to the cart, because the first tap always asked for 1 and 1 is more than 0.5.
The overselling check stays: the cart never asks for more than the stock.
New products start with decimal quantities allowed. Products that already
carry a choice, and whole-number products, keep what they have.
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


class FractionalStockCartTests(unittest.TestCase):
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
        self.ac = ac
        db = ac._db()
        db.execute(
            "INSERT INTO users (username, password_hash, role, full_name, is_active) "
            "VALUES ('owner', ?, 'superadmin', 'Owner', 1)", (ac._hash_pw("test-only"),))
        rows = (
            # name, sku, unit, stock, allow_decimal_qty
            ("Flour half", "F1", "kg", 0.5, None),
            ("Oil quarter", "O1", "l", 0.25, None),
            ("Rice odd", "R1", "kg", 2.5, None),
            ("Rice sixth", "R2", "kg", 2.6, None),
            ("Soap pieces", "S1", "pcs", 3, None),
            ("Soap odd stock", "S2", "pcs", 2.5, None),
            ("Pieces opt in", "P1", "pcs", 0.5, 1),
            ("Kg whole only", "W1", "kg", 3, 0),
            ("Empty", "E1", "kg", 0, None),
        )
        for name, sku, unit, stock, flag in rows:
            db.execute(
                "INSERT INTO products (name, sku, price, cost_price, stock, unit, is_active, "
                "category, allow_decimal_qty) VALUES (?,?,?,?,?,?,1,'Shop',?)",
                (name, sku, 100, 40, stock, unit, flag))
        db.commit()
        db.close()
        self.api = ac.APIClient()
        self.api._user_id = 1
        self.api._username = "owner"
        self.api._role = "superadmin"
        from desktop.tabs.sales_tab import SalesTab
        self.tab = SalesTab(
            self.api,
            {"id": 1, "username": "owner", "role": "superadmin", "full_name": "Owner"},
            self._db_path, lambda: {})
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

    def _qty(self, name):
        return round(sum(l["quantity"] for l in self.tab.cart if l["base_name"] == name), 4)

    def _notice(self):
        lbl = getattr(self.tab, "_stock_notice_lbl", None)
        return "" if lbl is None else lbl.text()

    # --- the reported bug -------------------------------------------------
    def test_half_a_kilo_left_adds_the_half(self):
        self.tab._add(self._product("Flour half"))
        self.assertEqual(self._qty("Flour half"), 0.5)
        self.assertEqual(self._notice(), "")

    def test_a_quarter_litre_left_adds_the_quarter(self):
        self.tab._add(self._product("Oil quarter"))
        self.assertEqual(self._qty("Oil quarter"), 0.25)

    def test_the_last_half_of_fractional_stock_can_be_added(self):
        p = self._product("Rice odd")
        self.tab._add(p)
        self.assertEqual(self._qty("Rice odd"), 1.0)
        for _ in range(6):
            self.tab._add(p)
        self.assertEqual(self._qty("Rice odd"), 2.5)
        self.tab._add(p)
        self.assertEqual(self._qty("Rice odd"), 2.5)
        self.assertIn("only has", self._notice())

    def test_a_remainder_smaller_than_one_step_is_added_as_the_remainder(self):
        p = self._product("Rice sixth")
        for _ in range(8):
            self.tab._add(p)
        self.assertEqual(self._qty("Rice sixth"), 2.6)

    def test_scan_of_a_half_kilo_product_reaches_the_cart(self):
        self.tab._search.setText("F1")
        self.tab._on_enter() if hasattr(self.tab, "_on_enter") else self.tab._add(
            self._product("Flour half"), from_scan=True)
        self.assertEqual(self._qty("Flour half"), 0.5)

    def test_sale_of_the_remaining_half_goes_through_and_stock_hits_zero(self):
        self.tab._add(self._product("Flour half"))
        line = self.tab.cart[0]
        sale = self.api.create_sale({
            "items": [{
                "product_id": line["product_id"], "product_name": line["product_name"],
                "quantity": line["quantity"], "unit_price": line["unit_price"],
                "discount": 0, "total": line["total"], "unit": "kg",
            }],
            "subtotal": line["total"], "total": line["total"],
            "payment_method": "Cash", "amount_paid": line["total"],
        })
        self.assertFalse(sale.get("error"), sale)
        db = self.ac._db()
        stock = db.execute("SELECT stock FROM products WHERE sku='F1'").fetchone()[0]
        db.close()
        self.assertEqual(stock, 0)

    # --- overselling protection kept -------------------------------------
    def test_more_than_the_stock_is_still_blocked(self):
        p = self._product("Flour half")
        self.tab._add(p)
        self.tab._add(p)
        self.assertEqual(self._qty("Flour half"), 0.5)
        self.assertIn("only has", self._notice())
        self.tab._qty(0, 0.6)
        self.app.processEvents()
        self.assertTrue(self.tab._cart_stock_block())

    def test_typed_quantity_of_exactly_the_stock_passes_the_cart_check(self):
        self.tab._add(self._product("Flour half"))
        self.assertEqual(self.tab._cart_stock_block(), "")

    def test_empty_product_is_still_refused(self):
        self.tab._add(self._product("Empty"))
        self.assertEqual(self.tab.cart, [])
        self.assertIn("out of stock", self._notice())

    # --- whole-number products unaffected --------------------------------
    def test_piece_product_still_steps_by_one(self):
        p = self._product("Soap pieces")
        for _ in range(3):
            self.tab._add(p)
        self.assertEqual(self._qty("Soap pieces"), 3.0)
        self.tab._add(p)
        self.assertEqual(self._qty("Soap pieces"), 3.0)

    def test_piece_product_with_odd_stock_never_gets_a_fraction(self):
        p = self._product("Soap odd stock")
        for _ in range(4):
            self.tab._add(p)
        self.assertEqual(self._qty("Soap odd stock"), 2.0)

    def test_whole_only_choice_on_a_kilo_product_is_kept(self):
        p = self._product("Kg whole only")
        self.tab._add(p)
        self.tab._add(p)
        self.assertEqual(self._qty("Kg whole only"), 2.0)

    def test_piece_product_that_opted_in_to_decimals_sells_its_half(self):
        self.tab._add(self._product("Pieces opt in"))
        self.assertEqual(self._qty("Pieces opt in"), 0.5)

    def test_whole_product_with_less_than_one_left_is_not_sold_as_a_fraction(self):
        db = self.ac._db()
        db.execute("UPDATE products SET stock=0.5 WHERE sku='S1'")
        db.commit()
        db.close()
        self.tab.refresh(force=True, defer_grid=False)
        self.tab._add(self._product("Soap pieces"))
        self.assertEqual(self.tab.cart, [])


class NewProductDecimalDefaultTests(unittest.TestCase):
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
        self.ac = ac
        db = ac._db()
        db.execute(
            "INSERT INTO users (username, password_hash, role, full_name, is_active) "
            "VALUES ('owner', ?, 'superadmin', 'Owner', 1)", (ac._hash_pw("test-only"),))
        db.commit()
        db.close()
        self.api = ac.APIClient()
        self.api._user_id = 1
        self.api._username = "owner"
        self.api._role = "superadmin"

    def tearDown(self):
        for item in self._patches:
            item.stop()
        self._tmpdir.cleanup()

    def _flag(self, sku):
        db = self.ac._db()
        row = db.execute("SELECT allow_decimal_qty FROM products WHERE sku=?", (sku,)).fetchone()
        db.close()
        return row[0]

    def _create(self, **extra):
        data = {"name": extra.pop("name"), "sku": extra.pop("sku"), "price": 10,
                "cost_price": 5, "stock": 0, "unit": extra.pop("unit", "pcs")}
        data.update(extra)
        made = self.api.create_product(data)
        self.assertFalse(made.get("error"), made)

    def test_fresh_database_has_the_per_product_decimal_column(self):
        db = self.ac._db()
        cols = {r[1] for r in db.execute("PRAGMA table_info(products)").fetchall()}
        db.close()
        self.assertIn("allow_decimal_qty", cols)

    def test_the_form_choice_of_a_new_product_is_stored(self):
        # The till and web forms send "Allow decimal quantities" for a new product.
        self._create(name="New one", sku="N1", allow_decimal_qty=1)
        self.assertEqual(self._flag("N1"), 1)

    def test_a_new_product_saved_with_halves_can_be_sold_in_halves(self):
        from desktop.utils.quantities import parse_quantity
        self._create(name="New two", sku="N2", allow_decimal_qty=1)
        self.assertEqual(parse_quantity("0.5", "pcs", decimal_qty=self._flag("N2")), 0.5)

    def test_a_caller_that_sends_no_choice_still_follows_the_unit(self):
        # Imports and older callers are not changed by the form default.
        self._create(name="Plain", sku="N5")
        self.assertIsNone(self._flag("N5"))

    def test_an_explicit_choice_on_a_new_product_is_kept(self):
        self._create(name="Whole", sku="N3", allow_decimal_qty=0)
        self._create(name="Follow", sku="N4", allow_decimal_qty=None)
        self.assertEqual(self._flag("N3"), 0)
        self.assertIsNone(self._flag("N4"))

    def test_existing_products_are_not_changed_by_opening_the_database(self):
        db = self.ac._db()
        db.execute("INSERT INTO products (name, sku, price, stock, unit) VALUES ('Old','OLD',1,1,'pcs')")
        db.execute("INSERT INTO products (name, sku, price, stock, unit, allow_decimal_qty) "
                   "VALUES ('Old whole','OLD2',1,1,'kg',0)")
        db.commit()
        db.close()
        self.ac._SCHEMA_READY = False
        db = self.ac._db()
        db.close()
        self.assertIsNone(self._flag("OLD"))
        self.assertEqual(self._flag("OLD2"), 0)

    def test_the_new_product_form_starts_on_allow_decimals_and_saved_products_keep_theirs(self):
        from PyQt5.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from desktop.tabs.inventory_tab import _ProdDlg
        fresh = _ProdDlg(None)
        self.assertEqual(fresh.decimals.currentData(), 1)
        self.assertEqual(fresh.data()["allow_decimal_qty"], 1)
        saved = _ProdDlg(None, {"id": 5, "name": "Old", "unit": "pcs", "allow_decimal_qty": None})
        self.assertIsNone(saved.decimals.currentData())
        whole = _ProdDlg(None, {"id": 6, "name": "Old", "unit": "kg", "allow_decimal_qty": 0})
        self.assertEqual(whole.decimals.currentData(), 0)


if __name__ == "__main__":
    unittest.main()
