"""A product's "Allow decimal quantities" choice wins over its unit everywhere.

Regression for the Edmus report (Dec 2026): JOYMAX FINISHER PELLET 50KG is
unit 'pcs' with Allow decimal quantities saved, the till sells it in quarter
bags, but the dashboard Adjust stock form refused "Set counted quantity"
28.75 with "... is sold in whole units." because the form checked the unit
only. Stocktake counts, restock lists and supplier returns had the same gap.
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class DecimalOverrideStockPathTests(unittest.TestCase):
    PIN = "123456"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self.tmp.name, "decimal-override.db")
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
        from desktop.utils.security import _pin_hash
        ac._SCHEMA_READY = False
        ac._SCHEMA_READY_PATH = None
        self.ac = ac
        self.api = ac.APIClient()
        self.api._role = "superadmin"
        self.api._user_id = 1
        self.api._username = "owner"
        db = ac._db()
        db.execute("INSERT INTO users (id,username,password_hash,role) VALUES (1,'owner','x:y','superadmin')")
        db.execute("INSERT OR REPLACE INTO system_settings (key,value) VALUES (?,?)",
                   ("superadmin_pin_hash", _pin_hash(self.PIN)))
        db.commit()
        db.close()
        self.pellet = self._product("QA FINISHER PELLET 50KG", "QA-PELLET", "pcs", allow="1")
        self.soap = self._product("QA Bar Soap", "QA-SOAP", "pcs", allow="")
        self.flour = self._product("QA Flour", "QA-FLOUR", "kg", allow="0")

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.ac._SCHEMA_READY = False
        self.ac._SCHEMA_READY_PATH = None
        self.tmp.cleanup()

    def _product(self, name, sku, unit, allow):
        created = self.api.create_product({
            "name": name, "sku": sku, "barcode": sku, "price": 100, "cost_price": 60,
            "stock": 0, "min_stock": 1, "unit": unit,
        })
        self.assertTrue(created.get("success"), created)
        pid = int(created["id"])
        db = self.ac._db()
        db.execute("UPDATE products SET stock=78.25 WHERE id=?", (pid,))
        db.commit()
        db.close()
        # Same field and value shape the dashboard edit form sends.
        saved = self.api.update_product(pid, {"allow_decimal_qty": None if allow == "" else int(allow)})
        self.assertTrue(saved.get("success", True) and not saved.get("error"), saved)
        return pid

    def _stock(self, pid):
        db = self.ac._db()
        try:
            return float(db.execute("SELECT stock FROM products WHERE id=?", (pid,)).fetchone()["stock"])
        finally:
            db.close()

    def test_saved_override_is_returned_to_the_dashboard(self):
        rows = {int(p["id"]): p for p in self.api.get_products()}
        self.assertEqual(rows[self.pellet]["allow_decimal_qty"], 1)
        self.assertIsNone(rows[self.soap]["allow_decimal_qty"])
        self.assertEqual(rows[self.flour]["allow_decimal_qty"], 0)

    def test_set_counted_quantity_keeps_quarter_bags_when_allowed(self):
        done = self.api.adjust_stock(self.pellet, 28.75, "Stock Count Correction",
                                     pin=self.PIN, expected_stock=78.25)
        self.assertTrue(done.get("success"), done)
        self.assertEqual(self._stock(self.pellet), 28.75)
        by_direction = self.api.adjust_stock(self.pellet, "set", "30.5", "Stock Count Correction",
                                             pin=self.PIN, expected_stock=28.75)
        self.assertTrue(by_direction.get("success"), by_direction)
        self.assertEqual(self._stock(self.pellet), 30.5)

    def test_whole_unit_rules_still_hold_without_the_override(self):
        refused = self.api.adjust_stock(self.soap, 28.75, "Stock Count Correction",
                                        pin=self.PIN, expected_stock=78.25)
        self.assertIn("whole units", refused.get("error", ""))
        forced = self.api.adjust_stock(self.flour, 2.5, "Stock Count Correction",
                                       pin=self.PIN, expected_stock=78.25)
        self.assertIn("whole units", forced.get("error", ""))
        self.assertEqual(self._stock(self.soap), 78.25)
        self.assertEqual(self._stock(self.flour), 78.25)
        cleared = self.api.adjust_stock(self.soap, 78, "Stock Count Correction",
                                        pin=self.PIN, expected_stock=78.25)
        self.assertTrue(cleared.get("success"), cleared)

    def test_stocktake_count_honours_the_override(self):
        from desktop.utils.stocktake import record_count, start_stocktake
        db = self.ac._db()
        try:
            sid = start_stocktake(db, "QA count")["id"]
            ok = record_count(db, sid, self.pellet, 28.75)
            self.assertTrue(ok.get("success"), ok)
            refused = record_count(db, sid, self.soap, 28.75)
            self.assertIn("whole units", refused.get("error", ""))
            forced = record_count(db, sid, self.flour, 0.5)
            self.assertIn("whole units", forced.get("error", ""))
        finally:
            db.close()

    def test_restock_line_honours_the_override(self):
        from backend import restock_requests as restock
        admin = {"id": 1, "user_id": 1, "username": "owner", "full_name": "Owner", "role": "admin",
                 "shop_id": None, "permission_grants": [], "permission_denials": []}

        def call(fn, *args):
            db = self.ac._db()
            try:
                out = fn(db, *args)
                (db.commit if out.get("success") else db.rollback)()
                return out
            finally:
                db.close()

        made = call(restock.create_request, admin, {"name": "QA Restock", "priority": "normal"})
        self.assertTrue(made.get("success"), made)
        rid = made["request"]["id"]
        added = call(restock.add_line, admin, rid, {
            "version": made["request"]["version"], "product_id": self.pellet, "quantity": 2.5,
        })
        self.assertTrue(added.get("success"), added)
        refused = call(restock.add_line, admin, rid, {
            "version": added["request"]["version"], "product_id": self.soap, "quantity": 2.5,
        })
        self.assertIn("whole", refused.get("error", "").lower())
        sent = call(restock.submit_request, admin, rid, added["request"]["version"])
        self.assertTrue(sent.get("success"), sent)

    def test_sale_and_adjust_agree_on_the_same_product(self):
        from backend.sale_lines import fill_sale_line
        db = self.ac._db()
        try:
            line = fill_sale_line(db, {"product_id": self.pellet, "quantity": "0.25", "unit_price": "100"})
            self.assertEqual(line["quantity"], 0.25)
            with self.assertRaises(ValueError):
                fill_sale_line(db, {"product_id": self.soap, "quantity": "0.25", "unit_price": "100"})
            # A client cannot unlock fractions by sending its own flag.
            with self.assertRaises(ValueError):
                fill_sale_line(db, {"product_id": self.soap, "quantity": "0.25", "unit_price": "100",
                                    "allow_decimal_qty": 1})
        finally:
            db.close()


class DashboardQuantityCallSiteTests(unittest.TestCase):
    """Every dashboard check that knows the product passes its decimal choice."""

    FILES = ("web/dashboard-ui/src/routes/inventory.tsx",
             "web/dashboard-ui/src/routes/consumption.tsx",
             "web/dashboard-ui/src/routes/pos.tsx",
             "web/dashboard-ui/src/routes/backdating.tsx")
    # Every call names a unit and a decimal choice now, new delivery products included.
    ALLOWED_WITHOUT_CHOICE = ()

    @staticmethod
    def _calls(text):
        for match in re.finditer(r"parseQuantity\(", text):
            depth, i = 0, match.end() - 1
            while i < len(text):
                if text[i] == "(":
                    depth += 1
                elif text[i] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            yield text[match.start():i + 1]

    def test_unit_aware_checks_carry_the_product_choice(self):
        missing = []
        for rel in self.FILES:
            with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
                text = fh.read()
            for call in self._calls(text):
                inner = call[len("parseQuantity("):-1]
                depth, args = 0, 1
                for ch in inner:
                    if ch in "({[":
                        depth += 1
                    elif ch in ")}]":
                        depth -= 1
                    elif ch == "," and depth == 0:
                        args += 1
                if "decimalQty" in call or call in self.ALLOWED_WITHOUT_CHOICE:
                    continue
                missing.append(f"{rel}: {call}")
        self.assertEqual(missing, [], "\n".join(missing))

    def test_stock_adjust_form_uses_the_selected_product_choice(self):
        with open(os.path.join(ROOT, "web/dashboard-ui/src/routes/inventory.tsx"), encoding="utf-8") as fh:
            text = fh.read()
        expected = ('parseQuantity(adjQty, selectedProduct?.unit, { allowZero: adjDir === "set", '
                    'decimalQty: selectedProduct?.allow_decimal_qty })')
        self.assertTrue(expected in text, "Adjust stock form ignores the product's decimal choice")


if __name__ == "__main__":
    unittest.main()
