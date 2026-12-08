"""The product's decimal choice also rules deliveries, sale returns and supplier returns.

Follow-up to the Edmus decimal report. These paths parsed the quantity with no
unit or flag, so a whole-unit product could take 0.5 on a sale return, a
supplier return of 0.5 could be held for approval before anything refused it,
and a new product added on a delivery ignored the decimal choice on the form.
"""
from __future__ import annotations

import os
import sys
import unittest
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import tests.test_decimal_override_stock_paths as _base_mod  # noqa: E402


class DecimalFlagRemainingPathTests(unittest.TestCase):
    # Same fixture as the decimal override tests, without running those tests twice.
    PIN = _base_mod.DecimalOverrideStockPathTests.PIN
    setUp = _base_mod.DecimalOverrideStockPathTests.setUp
    tearDown = _base_mod.DecimalOverrideStockPathTests.tearDown
    _product = _base_mod.DecimalOverrideStockPathTests._product
    _stock = _base_mod.DecimalOverrideStockPathTests._stock

    def _supplier(self):
        made = self.api.create_supplier({"name": "QA Feeds"})
        self.assertTrue(made.get("success"), made)
        return made["id"]

    def _flag(self, pid):
        db = self.ac._db()
        try:
            return db.execute("SELECT allow_decimal_qty FROM products WHERE id=?", (pid,)).fetchone()[0]
        finally:
            db.close()

    def _sell(self, pid, qty, token):
        sale = self.api.create_sale({
            "items": [{"product_id": pid, "quantity": qty, "unit_price": 100}],
            "subtotal": 100 * qty, "discount": 0, "tax": 0, "total": 100 * qty,
            "payment_method": "Cash", "amount_paid": 100 * qty, "client_token": token,
        })
        self.assertTrue(sale.get("success"), sale)
        db = self.ac._db()
        try:
            item = db.execute("SELECT id FROM sale_items WHERE sale_id=?", (int(sale["sale_id"]),)).fetchone()
        finally:
            db.close()
        return int(sale["sale_id"]), int(item["id"])

    def test_delivery_fractions_follow_the_product_choice(self):
        sup = self._supplier()
        ok = self.api.receive_delivery(sup, [{"product_id": self.pellet, "quantity": "2.5", "unit_cost": 60}])
        self.assertTrue(ok.get("success"), ok)
        self.assertAlmostEqual(self._stock(self.pellet), 80.75)
        refused = self.api.receive_delivery(sup, [{"product_id": self.soap, "quantity": "2.5", "unit_cost": 60}])
        self.assertIn("whole units", refused.get("error", ""))
        forced = self.api.receive_delivery(sup, [{"product_id": self.flour, "quantity": "1.5", "unit_cost": 60}])
        self.assertIn("whole units", forced.get("error", ""))
        rejected = self.api.receive_delivery(sup, [{"product_id": self.soap, "quantity": 2,
                                                    "rejected_qty": "0.5", "unit_cost": 60}])
        self.assertIn("whole units", rejected.get("error", ""))
        ordered = self.api.receive_delivery(sup, [{"product_id": self.soap, "quantity": 2,
                                                   "ordered_qty": "2.5", "unit_cost": 60}])
        self.assertIn("whole units", ordered.get("error", ""))
        self.assertAlmostEqual(self._stock(self.soap), 78.25)

    def test_new_product_on_a_delivery_uses_the_form_choice(self):
        sup = self._supplier()
        allowed = self.api.receive_delivery(sup, [{
            "quantity": "2.5", "unit_cost": 60, "sell_price": 100,
            "new_product": {"name": "QA Quarter Bag", "sku": "QA-QB", "unit": "pcs", "allow_decimal_qty": 1},
        }])
        self.assertTrue(allowed.get("success"), allowed)
        db = self.ac._db()
        try:
            row = db.execute("SELECT id, stock FROM products WHERE sku='QA-QB'").fetchone()
        finally:
            db.close()
        self.assertAlmostEqual(float(row["stock"]), 2.5)
        self.assertEqual(self._flag(row["id"]), 1)
        # No choice on the form: pcs follows the unit and stays whole.
        default = self.api.receive_delivery(sup, [{
            "quantity": "2.5", "unit_cost": 60, "sell_price": 100,
            "new_product": {"name": "QA Whole Tin", "sku": "QA-WT", "unit": "pcs"},
        }])
        self.assertIn("whole units", default.get("error", ""))
        whole = self.api.receive_delivery(sup, [{
            "quantity": "1.5", "unit_cost": 60, "sell_price": 100,
            "new_product": {"name": "QA Whole Sack", "sku": "QA-WS", "unit": "kg", "allow_decimal_qty": 0},
        }])
        self.assertIn("whole units", whole.get("error", ""))

    def test_sale_return_refuses_fractions_of_whole_unit_products(self):
        sale_id, item_id = self._sell(self.soap, 2, "ret-soap")
        refused = self.api.return_sale(sale_id, [{"sale_item_id": item_id, "quantity": "0.5"}], "QA")
        self.assertIn("whole units", refused.get("error", ""))
        ok = self.api.return_sale(sale_id, [{"sale_item_id": item_id, "quantity": 1}], "QA")
        self.assertTrue(ok.get("success"), ok)

    def test_sale_return_keeps_fractions_for_allow_decimal_products(self):
        sale_id, item_id = self._sell(self.pellet, 2, "ret-pellet")
        ok = self.api.return_sale(sale_id, [{"sale_item_id": item_id, "quantity": "0.5"}], "QA")
        self.assertTrue(ok.get("success"), ok)

    def test_an_old_fractional_sale_of_a_whole_unit_item_can_still_come_back(self):
        sale_id, item_id = self._sell(self.soap, 2, "ret-legacy")
        # Older builds let 1.5 of a pcs item through. That sale must stay returnable.
        db = self.ac._db()
        db.execute("UPDATE sale_items SET quantity=1.5 WHERE id=?", (item_id,))
        db.commit()
        db.close()
        ok = self.api.return_sale(sale_id, [{"sale_item_id": item_id, "quantity": "0.5"}], "QA")
        self.assertTrue(ok.get("success"), ok)

    def test_supplier_return_refuses_fractions_before_any_hold(self):
        sup = self._supplier()
        got = self.api.receive_delivery(sup, [{"product_id": self.soap, "quantity": 4, "unit_cost": 60}])
        self.assertTrue(got.get("success"), got)
        earlier = (date.today() - timedelta(days=3)).isoformat()
        # A cashier's past-dated return is parked for approval, so the check has
        # to happen first or a 0.5 return of a whole-unit item waits in the queue.
        db = self.ac._db()
        db.execute("INSERT INTO users (id,username,password_hash,role) VALUES (2,'till','x:y','cashier')")
        db.commit()
        db.close()
        self.api._role, self.api._user_id, self.api._username = "cashier", 2, "till"
        try:
            refused = self.api.return_receipt_line(got["receipt_id"], self.soap, "0.5", reason="damaged",
                                                   business_date=earlier, backdate_reason="Late paperwork",
                                                   client_token="ret-held")
        finally:
            self.api._role, self.api._user_id, self.api._username = "superadmin", 1, "owner"
        self.assertIn("whole units", refused.get("error", ""))
        db = self.ac._db()
        try:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            held = 0
            if "dated_action_requests" in tables:
                held = db.execute("SELECT COUNT(*) FROM dated_action_requests").fetchone()[0]
        finally:
            db.close()
        self.assertEqual(held, 0)
        pellet = self.api.receive_delivery(sup, [{"product_id": self.pellet, "quantity": 4, "unit_cost": 60}])
        self.assertTrue(pellet.get("success"), pellet)
        ok = self.api.return_receipt_line(pellet["receipt_id"], self.pellet, "0.5", reason="damaged",
                                          pin=self.PIN, client_token="ret-half")
        self.assertTrue(ok.get("success"), ok)


if __name__ == "__main__":
    unittest.main()
