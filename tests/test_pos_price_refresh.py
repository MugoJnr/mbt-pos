"""A price edited elsewhere must reach the open sales screen and its cart.

Regression for the Edmus report: the dashboard showed the new selling price,
but the till's product cards and untouched cart lines kept the old one until
the cashier left the sales screen.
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


class PosPriceRefreshTests(unittest.TestCase):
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
        import backend.mpesa_service  # noqa: F401  (patched below by name)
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
        for name, sku, price in (("Ropes big", "R1", 120), ("Epsom", "E1", 13)):
            db.execute(
                "INSERT INTO products (name, sku, price, cost_price, stock, unit, is_active, category) "
                "VALUES (?,?,?,?,?,?,1,'Shop')", (name, sku, price, 5, 20, "pcs"))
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
        # Hide only. Deleting the tab races the layout timers it queued.
        try:
            self.tab.hide()
        except Exception:
            pass
        self.__class__._kept.append(self.tab)
        for item in self._patches:
            item.stop()
        self._tmpdir.cleanup()

    def _edit_price_elsewhere(self, name, price):
        """What the web dashboard does: write the same database."""
        db = self.ac._db()
        db.execute("UPDATE products SET price=?, updated_at='2026-12-07T17:00:00' WHERE name=?",
                   (price, name))
        db.commit()
        db.close()

    def _card_prices(self):
        from desktop.utils.pos_components import ProductCard
        return {
            c.product().get("name"): c._price.text()
            for c in self.tab._prod_grid.findChildren(ProductCard)
        }

    def _product(self, name):
        return next(p for p in self.tab.products if p["name"] == name)

    def test_cards_show_a_price_edited_while_the_screen_stays_open(self):
        self.assertIn("120", self._card_prices()["Ropes big"])
        self._edit_price_elsewhere("Ropes big", 140)
        self.tab._check_catalog_changes()
        self.app.processEvents()
        self.assertIn("140", self._card_prices()["Ropes big"])
        self.assertEqual(self._product("Ropes big")["price"], 140)
        self.assertIn("13", self._card_prices()["Epsom"])

    def test_nothing_reloads_when_prices_did_not_change(self):
        with patch.object(self.tab.api, "get_products") as gp:
            self.tab._check_catalog_changes()
            gp.assert_not_called()

    def test_deactivated_and_new_products_are_noticed(self):
        db = self.ac._db()
        db.execute("UPDATE products SET is_active=0 WHERE name='Epsom'")
        db.execute(
            "INSERT INTO products (name, sku, price, cost_price, stock, unit, is_active, category) "
            "VALUES ('Kaolin','K1',0,1,5,'pcs',1,'Shop')")
        db.commit()
        db.close()
        self.tab._check_catalog_changes()
        names = {p["name"] for p in self.tab.products}
        self.assertNotIn("Epsom", names)
        self.assertIn("Kaolin", names)

    def test_untouched_cart_line_moves_to_the_new_price(self):
        self.tab._add(self._product("Ropes big"))
        self.tab._add(self._product("Ropes big"))
        self.assertEqual([(l["quantity"], l["unit_price"]) for l in self.tab.cart], [(2.0, 120.0)])
        self.tab.cart[0]["discount"] = 10.0
        self._edit_price_elsewhere("Ropes big", 140)
        self.tab._check_catalog_changes()
        line = self.tab.cart[0]
        self.assertEqual(line["unit_price"], 140.0)
        self.assertEqual(line["quantity"], 2.0)
        self.assertEqual(line["discount"], 10.0)
        self.assertEqual(line["total"], 270.0)

    def test_a_price_the_cashier_typed_is_not_overwritten(self):
        self.tab._add(self._product("Ropes big"))
        self.tab._set_line_price(0, 110)
        self._edit_price_elsewhere("Ropes big", 140)
        self.tab._check_catalog_changes()
        self.assertEqual(self.tab.cart[0]["unit_price"], 110.0)

    def test_other_cart_lines_are_not_touched(self):
        self.tab._add(self._product("Ropes big"))
        self.tab._add(self._product("Epsom"))
        self._edit_price_elsewhere("Ropes big", 140)
        self.tab._check_catalog_changes()
        prices = {l["product_name"]: l["unit_price"] for l in self.tab.cart}
        self.assertEqual(prices, {"Ropes big": 140.0, "Epsom": 13.0})

    def test_the_check_runs_by_itself_while_the_screen_is_shown(self):
        self.assertTrue(self.tab._price_watch_timer.isActive())
        self.assertLessEqual(self.tab._price_watch_timer.interval(), 10000)
        self.tab.hide()
        self.assertFalse(self.tab._price_watch_timer.isActive())

    def test_sale_is_recorded_at_the_price_on_the_cart_line(self):
        """The server trusts the cart line, so the cart line has to be right."""
        self.tab._add(self._product("Ropes big"))
        self._edit_price_elsewhere("Ropes big", 140)
        self.tab._check_catalog_changes()
        payload_line = self.tab.cart[0]
        self.assertEqual(payload_line["unit_price"], 140.0)

    def test_price_snapshot_reads_current_prices(self):
        self._edit_price_elsewhere("Epsom", 15)
        snap = self.api.product_price_snapshot()
        row = next(v for v in snap.values() if v["name"] == "Epsom")
        self.assertEqual(row["price"], 15.0)
        self.assertEqual(row["active"], 1)


if __name__ == "__main__":
    unittest.main()
