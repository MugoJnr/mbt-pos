"""Void restock idempotency: exact sale reference, and void -> unvoid -> void (QA 3.1.116 full pass)."""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
TESTS = os.path.dirname(os.path.abspath(__file__))
if TESTS not in sys.path:
    sys.path.insert(0, TESTS)

from test_bug_bundle_3_1_112 import _Shop  # noqa: E402


class VoidRestoreRefTests(_Shop):
    def setUp(self):
        super().setUp()
        self.api = self.owner_api()
        self.sup = self.api.create_supplier({"name": "Void Ref Supplier"})["id"]

    def _sale(self, pid, token):
        return self.api.create_sale({
            "items": [{"product_id": pid, "product_name": "x", "quantity": 1, "unit_price": 100,
                       "discount": 0, "total": 100}],
            "subtotal": 100, "discount": 0, "tax": 0, "total": 100, "payment_method": "Cash",
            "amount_paid": 100, "cash_paid": 100, "client_token": token,
        })["sale_id"]

    def test_voiding_sale_2_after_sale_20_restocks_sale_2(self):
        self.api.receive_stock(1, 50, supplier_id=self.sup, unit_cost=50)
        self.api.receive_stock(2, 50, supplier_id=self.sup, unit_cost=50)
        ids = [self._sale(2 if i == 2 else 1, "vr%d" % i) for i in range(1, 21)]
        self.assertEqual((ids[1], ids[19]), (2, 20))
        self.assertTrue(self.api.void_sale(20, "void twenty").get("success"))
        self.assertTrue(self.api.void_sale(2, "void two").get("success"))
        self.assertEqual(self.stock(2), (50.0, 50.0))

    def test_void_unvoid_void_puts_the_stock_back_each_time(self):
        self.api.receive_stock(3, 20, supplier_id=self.sup, unit_cost=50)
        sid = self._sale(3, "vuv1")
        self.assertEqual(self.stock(3), (19.0, 19.0))
        self.assertTrue(self.api.void_sale(sid, "first").get("success"))
        self.assertEqual(self.stock(3), (20.0, 20.0))
        self.assertTrue(self.api.unvoid_sale(sid, "restore").get("success"))
        self.assertEqual(self.stock(3), (19.0, 19.0))
        self.assertTrue(self.api.void_sale(sid, "second").get("success"))
        self.assertEqual(self.stock(3), (20.0, 20.0))

    def test_restore_check_still_stops_a_double_restock(self):
        self.api.receive_stock(4, 10, supplier_id=self.sup, unit_cost=50)
        sid = self._sale(4, "dbl1")
        self.assertTrue(self.api.void_sale(sid, "once").get("success"))
        c = self.raw()
        try:
            self.assertTrue(self.api._has_void_restore(c, sid))
            self.assertFalse(self.api._has_void_restore(c, sid * 10))
        finally:
            c.close()
        self.assertEqual(self.stock(4), (10.0, 10.0))


if __name__ == "__main__":
    unittest.main()
