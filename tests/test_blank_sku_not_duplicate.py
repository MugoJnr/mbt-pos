"""A blank SKU or barcode is "no code", never a clash with another product.

Regression for the Edmus report (Dec 2026): editing JOYMAX FINISHER PELLET
50KG (no SKU, no barcode) and changing only its unit failed with
"Another product already uses this SKU / code." The dashboard edit form sends
sku "" and update_product wrote "" as-is. products.sku is UNIQUE, so SQLite
allows many NULLs but only one "". Once one blank-SKU product had been saved
from the dashboard, every other blank-SKU product failed to save.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def dashboard_form(name, unit="pcs", sku="", barcode=""):
    """Same body the dashboard edit form PUTs to /api/products/<id>."""
    return {
        "name": name, "sku": sku, "barcode": barcode, "category": "",
        "price": 100, "unit": unit, "allow_decimal_qty": 1, "min_stock": 0,
    }


class BlankSkuTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self.tmp.name, "blank-sku.db")
        for key in ("MBT_DATA_ROOT", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA"):
            os.environ[key] = self.tmp.name
        os.environ["MBT_TEST_INSTANCE"] = "1"
        self.patches = [
            patch.dict(os.environ, {"MBT_BOOTSTRAP_ADMIN_PASSWORD": ""}),
            patch("mbt_paths.get_db_path", return_value=self.db_path),
            patch("desktop.utils.api_client.get_db_path", return_value=self.db_path),
        ]
        for item in self.patches:
            item.start()
        import desktop.utils.api_client as ac
        ac._SCHEMA_READY = False
        ac._SCHEMA_READY_PATH = None
        self.ac = ac
        db = ac._db()
        db.execute("INSERT INTO users (id,username,password_hash,role) VALUES (1,'owner','x:y','superadmin')")
        db.commit()
        db.close()
        self.api = ac.APIClient()
        self.api._role = "superadmin"
        self.api._user_id = 1
        self.api._username = "owner"

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.ac._SCHEMA_READY = False
        self.ac._SCHEMA_READY_PATH = None
        self.tmp.cleanup()

    def _create(self, name, sku="", barcode=""):
        made = self.api.create_product({
            "name": name, "sku": sku, "barcode": barcode, "price": 100,
            "cost_price": 50, "stock": 0, "min_stock": 0, "unit": "pcs",
        })
        self.assertTrue(made.get("success"), made)
        return int(made["id"])

    def _row(self, pid):
        db = self.ac._db()
        try:
            return dict(db.execute("SELECT sku, barcode, unit FROM products WHERE id=?", (pid,)).fetchone())
        finally:
            db.close()

    def _ok(self, result):
        self.assertFalse(result.get("error"), result)

    def test_unit_change_on_a_second_blank_sku_product_saves(self):
        ropes = self._create("QA Ropes big")
        pellet = self._create("QA FINISHER PELLET 50KG")
        self._ok(self.api.update_product(ropes, dashboard_form("QA Ropes big")))
        self._ok(self.api.update_product(pellet, dashboard_form("QA FINISHER PELLET 50KG")))
        self._ok(self.api.update_product(pellet, dashboard_form("QA FINISHER PELLET 50KG", unit="bag")))
        self.assertEqual(self._row(pellet)["unit"], "bag")
        for pid in (ropes, pellet):
            self.assertIsNone(self._row(pid)["sku"])
            self.assertIsNone(self._row(pid)["barcode"])

    def test_whitespace_sku_is_blank_too(self):
        a = self._create("QA A")
        b = self._create("QA B")
        self._ok(self.api.update_product(a, dashboard_form("QA A", sku="   ", barcode="  ")))
        self._ok(self.api.update_product(b, dashboard_form("QA B", sku=" ", barcode="")))
        self.assertIsNone(self._row(a)["sku"])
        self.assertIsNone(self._row(b)["sku"])

    def test_old_empty_string_rows_are_cleaned_and_do_not_block(self):
        a = self._create("QA Legacy")
        b = self._create("QA Other")
        db = self.ac._db()
        db.execute("UPDATE products SET sku='', barcode='' WHERE id=?", (a,))
        db.commit()
        db.close()
        # Rows saved by older builds still hold "" until the schema check runs.
        self._ok(self.api.update_product(b, dashboard_form("QA Other", unit="bag")))
        self.ac._SCHEMA_READY = False
        self.ac._SCHEMA_READY_PATH = None
        self.ac._db().close()
        self.assertIsNone(self._row(a)["sku"])

    def test_a_product_keeps_its_own_code(self):
        pid = self._create("QA Coded", sku="QA-001", barcode="600100")
        self._ok(self.api.update_product(pid, dashboard_form("QA Coded", unit="bag", sku="QA-001", barcode="600100")))
        self._ok(self.api.update_product(pid, dashboard_form("QA Coded", sku=" QA-001 ", barcode="600100")))
        self.assertEqual(self._row(pid)["sku"], "QA-001")

    def test_a_real_duplicate_is_still_refused_and_named(self):
        self._create("QA First", sku="QA-DUP")
        second = self._create("QA Second", sku="QA-OTHER")
        refused = self.api.update_product(second, dashboard_form("QA Second", sku="QA-DUP"))
        self.assertIn("QA-DUP", refused.get("error", ""))
        self.assertIn("QA First", refused.get("error", ""))
        self.assertEqual(self._row(second)["sku"], "QA-OTHER")

    def test_clearing_a_code_is_allowed(self):
        self._create("QA Blank")
        pid = self._create("QA Was Coded", sku="QA-CLR")
        self._ok(self.api.update_product(pid, dashboard_form("QA Was Coded", sku="")))
        self.assertIsNone(self._row(pid)["sku"])


if __name__ == "__main__":
    unittest.main()
