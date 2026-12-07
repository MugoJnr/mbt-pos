"""One delivery can register new products and keep existing ones on the same receipt."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class MixedDeliveryTests(unittest.TestCase):
    def setUp(self):
        self._prior_bootstrap = os.environ.pop("MBT_BOOTSTRAP_ADMIN_PASSWORD", None)
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db_path = os.path.join(self._tmpdir.name, "mixed.db")
        os.environ["MBT_DATA_ROOT"] = self._tmpdir.name
        os.environ["APPDATA"] = self._tmpdir.name
        os.environ["LOCALAPPDATA"] = self._tmpdir.name
        os.environ["PROGRAMDATA"] = self._tmpdir.name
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
        db.execute(
            "INSERT INTO users (username, password_hash, role, full_name, is_active) "
            "VALUES (?,?,?,?,1)",
            ("owner", ac._hash_pw("owner-pass"), "superadmin", "Owner"),
        )
        db.execute(
            "INSERT INTO users (username, password_hash, role, full_name, is_active, permission_grants) "
            "VALUES (?,?,?,?,1,?)",
            ("receiver", ac._hash_pw("receiver-pass"), "cashier", "Receiver", '["inventory.receive"]'),
        )
        db.commit()
        db.close()
        self.api = ac.APIClient()
        self.api._role = "admin"
        self.api._username = "qa-admin"
        self.api._user_id = 1
        self.supplier = self.api.create_supplier({"name": "Mixed Millers", "phone": "0700000000"})["id"]
        self.sugar = self._product("Sugar 2kg", "QA-SUGAR", 100, 140)
        self.oil = self._product("Cooking oil 1L", "QA-OIL", 200, 260)
        self.soap = self._product("Laundry soap", "QA-SOAP", 50, 70)

    def tearDown(self):
        for item in self._patches:
            item.stop()
        self._tmpdir.cleanup()
        self.ac._SCHEMA_READY = False
        if self._prior_bootstrap is not None:
            os.environ["MBT_BOOTSTRAP_ADMIN_PASSWORD"] = self._prior_bootstrap

    def _product(self, name, sku, cost, price):
        created = self.api.create_product({
            "name": name, "sku": sku, "price": price, "cost_price": cost, "stock": 0, "unit": "pcs",
        })
        self.assertTrue(created.get("success"), created)
        return created["id"]

    def test_one_receipt_keeps_existing_products_and_creates_new_ones(self):
        saved = self.api.receive_delivery(
            self.supplier,
            [
                {"product_id": self.sugar, "quantity": 10, "unit_cost": 180, "sell_price": 220},
                {"product_id": self.oil, "quantity": 15, "unit_cost": 250, "sell_price": 300},
                {"product_id": self.soap, "quantity": 20, "unit_cost": 70, "sell_price": 90},
                {"quantity": 8, "unit_cost": 120, "sell_price": 160, "new_product": {
                    "name": "New product A", "sku": "QA-NEW-A", "unit": "pcs",
                }},
                {"quantity": 12, "unit_cost": 80, "sell_price": 110, "new_product": {
                    "name": "New product B", "sku": "QA-NEW-B", "unit": "pcs",
                }},
            ],
            reference="MIX-1",
            client_token="mix-once",
        )
        self.assertTrue(saved.get("success"), saved)
        self.assertEqual(len(saved.get("lines") or []), 5)
        db = self.ac._db()
        receipts = db.execute("SELECT COUNT(*) FROM stock_receipts").fetchone()[0]
        products = {
            row["name"]: row
            for row in db.execute("SELECT id, name, sku, price, cost_price, stock FROM products").fetchall()
        }
        layers = db.execute(
            "SELECT product_id, original_qty, remaining_qty, purchase_unit_cost, sell_price FROM cost_layers"
        ).fetchall()
        db.close()
        self.assertEqual(receipts, 1)
        self.assertEqual(products["Sugar 2kg"]["stock"], 10)
        self.assertEqual(products["Sugar 2kg"]["cost_price"], 180)
        self.assertEqual(products["Cooking oil 1L"]["stock"], 15)
        self.assertEqual(products["Laundry soap"]["stock"], 20)
        self.assertEqual(products["New product A"]["stock"], 8)
        self.assertEqual(products["New product A"]["price"], 160)
        self.assertEqual(products["New product A"]["sku"], "QA-NEW-A")
        self.assertEqual(products["New product B"]["stock"], 12)
        self.assertEqual(products["New product B"]["price"], 110)
        by_product = {}
        for layer in layers:
            by_product.setdefault(layer["product_id"], []).append(layer)
        self.assertEqual(len(by_product[products["Sugar 2kg"]["id"]]), 1)
        self.assertEqual(by_product[products["New product A"]["id"]][0]["purchase_unit_cost"], 120)
        self.assertEqual(by_product[products["New product A"]["id"]][0]["remaining_qty"], 8)
        self.assertEqual(by_product[products["New product B"]["id"]][0]["sell_price"], 110)

    def test_second_delivery_does_not_rewrite_the_first_batch(self):
        first = self.api.receive_delivery(
            self.supplier,
            [{"product_id": self.sugar, "quantity": 10, "unit_cost": 180, "sell_price": 220}],
            client_token="sugar-a",
        )
        self.assertTrue(first.get("success"), first)
        second = self.api.receive_delivery(
            self.supplier,
            [{"product_id": self.sugar, "quantity": 4, "unit_cost": 190, "sell_price": 230}],
            client_token="sugar-b",
        )
        self.assertTrue(second.get("success"), second)
        db = self.ac._db()
        layers = db.execute(
            "SELECT purchase_unit_cost, original_qty, remaining_qty FROM cost_layers WHERE product_id=? ORDER BY id",
            (self.sugar,),
        ).fetchall()
        stock = db.execute("SELECT stock FROM products WHERE id=?", (self.sugar,)).fetchone()["stock"]
        db.close()
        self.assertEqual(stock, 14)
        self.assertEqual([row["purchase_unit_cost"] for row in layers], [180, 190])
        self.assertEqual([row["remaining_qty"] for row in layers], [10, 4])

    def test_duplicate_sku_is_refused_and_rolls_back(self):
        saved = self.api.receive_delivery(
            self.supplier,
            [
                {"product_id": self.sugar, "quantity": 2, "unit_cost": 180, "sell_price": 220},
                {"quantity": 3, "unit_cost": 10, "sell_price": 20, "new_product": {
                    "name": "Not sugar", "sku": "QA-SUGAR", "unit": "pcs",
                }},
            ],
            client_token="mix-conflict",
        )
        self.assertIn("QA-SUGAR", saved.get("error") or "")
        db = self.ac._db()
        receipts = db.execute("SELECT COUNT(*) FROM stock_receipts").fetchone()[0]
        stock = db.execute("SELECT stock FROM products WHERE id=?", (self.sugar,)).fetchone()["stock"]
        names = [row[0] for row in db.execute("SELECT name FROM products").fetchall()]
        db.close()
        self.assertEqual(receipts, 0)
        self.assertEqual(stock, 0)
        self.assertNotIn("Not sugar", names)

    def test_receive_without_create_cannot_register_a_product(self):
        self.api._role = "cashier"
        self.api._user_id = 2
        saved = self.api.receive_delivery(
            self.supplier,
            [{"quantity": 1, "unit_cost": 10, "sell_price": 15, "new_product": {
                "name": "Blocked product", "sku": "QA-BLOCK", "unit": "pcs",
            }}],
            client_token="mix-blocked",
        )
        self.assertEqual(saved.get("status"), 403)
        self.assertIn("cannot register", saved.get("error") or "")
        db = self.ac._db()
        count = db.execute("SELECT COUNT(*) FROM products WHERE name='Blocked product'").fetchone()[0]
        db.close()
        self.assertEqual(count, 0)

    def test_retry_does_not_create_the_product_again(self):
        payload = [{"quantity": 6, "unit_cost": 40, "sell_price": 55, "new_product": {
            "name": "Retry product", "sku": "QA-RETRY", "unit": "pcs",
        }}]
        first = self.api.receive_delivery(self.supplier, payload, client_token="mix-retry")
        second = self.api.receive_delivery(self.supplier, payload, client_token="mix-retry")
        self.assertTrue(first.get("success"), first)
        self.assertTrue(second.get("duplicate"), second)
        db = self.ac._db()
        copies = db.execute("SELECT COUNT(*) FROM products WHERE sku='QA-RETRY'").fetchone()[0]
        stock = db.execute("SELECT stock FROM products WHERE sku='QA-RETRY'").fetchone()["stock"]
        db.close()
        self.assertEqual(copies, 1)
        self.assertEqual(stock, 6)


if __name__ == "__main__":
    unittest.main()
