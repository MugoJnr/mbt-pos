"""MBT-028 regression: NaN/Infinity are refused wherever a request supplies a number.

Original weakness: float('nan') passed the try/except around request numbers
(qty, credit limit, sale lines) and every comparison with NaN is False, so
checks such as `stock < qty` were skipped. JSON bodies could also carry the
NaN/Infinity constants.
"""
from __future__ import annotations

import json

from authz_support import AuthzBase


class Mbt028FiniteNumbers(AuthzBase):
    def setUp(self):
        super().setUp()
        db = self.ac._db()
        db.execute("INSERT INTO products (name, sku, price, cost_price, stock, is_active) "
                   "VALUES ('Soap', 'SOAP-1', 80, 40, 6, 1)")
        db.commit()
        self.pid = db.execute("SELECT id FROM products WHERE sku='SOAP-1'").fetchone()["id"]
        db.close()
        self.boss = self.login("boss")

    def _stock(self):
        db = self.ac._db()
        try:
            return db.execute("SELECT stock FROM products WHERE id=?", (self.pid,)).fetchone()["stock"]
        finally:
            db.close()

    def test_quote_quantities_must_be_finite(self):
        for qty in ("nan", "inf", "-Infinity"):
            r = self.client.get(f"/api/products/{self.pid}/cost-quote?qty={qty}", headers=self.boss)
            self.assertEqual(r.status_code, 400, (qty, r.get_json()))
            r = self.client.get(f"/api/products/{self.pid}/sell-quote?qty={qty}", headers=self.boss)
            self.assertEqual(r.status_code, 400, (qty, r.get_json()))

    def _sales(self):
        db = self.ac._db()
        try:
            return [dict(r) for r in db.execute("SELECT total, amount_paid FROM sales").fetchall()]
        finally:
            db.close()

    def test_nan_total_cannot_skip_the_split_payment_cover_check(self):
        # Baseline recorded this: an 80 KES item, 1 KES paid, total stored as 'nan'.
        r = self.client.post("/api/sales", headers=self.boss, json={
            "items": [{"product_id": self.pid, "quantity": 1, "unit_price": 80}],
            "payment_method": "mixed", "cash_paid": 1, "electronic_paid": 0,
            "total": "nan", "amount_paid": 1,
        })
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertEqual(self._sales(), [])
        self.assertEqual(self._stock(), 6)

    def test_nan_amount_paid_is_not_stored(self):
        r = self.client.post("/api/sales", headers=self.boss, json={
            "items": [{"product_id": self.pid, "quantity": 1, "unit_price": 80}],
            "payment_method": "cash", "total": 80, "amount_paid": "nan",
        })
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertEqual(self._sales(), [])

    def test_nan_sale_quantity_is_refused_and_stock_unchanged(self):
        before = self._stock()
        r = self.client.post("/api/sales", headers=self.boss, json={
            "items": [{"product_id": self.pid, "quantity": "nan", "unit_price": 80}],
            "payment_method": "cash", "total": 80, "amount_paid": 80,
        })
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertEqual(self._stock(), before)

    def test_json_nan_constant_is_refused(self):
        body = '{"items": [{"product_id": %d, "quantity": NaN, "unit_price": 80}], "total": 80}' % self.pid
        r = self.client.post("/api/sales", headers={**self.boss, "Content-Type": "application/json"}, data=body)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self._stock(), 6)

    def test_infinite_credit_limit_is_refused(self):
        r = self.client.post("/api/customers", headers=self.boss,
                             json={"name": "Infinite", "phone": "0700000001", "credit_limit": "Infinity"})
        self.assertEqual(r.status_code, 400, r.get_json())
        db = self.ac._db()
        try:
            self.assertEqual(db.execute("SELECT COUNT(*) c FROM customers WHERE name='Infinite'").fetchone()["c"], 0)
        finally:
            db.close()

    def test_normal_numbers_still_work(self):
        r = self.client.get(f"/api/products/{self.pid}/cost-quote?qty=2", headers=self.boss)
        self.assertEqual(r.status_code, 200, r.get_json())
        r = self.client.post("/api/customers", headers=self.boss,
                             json={"name": "Normal", "phone": "0700000002", "credit_limit": 500})
        self.assertIn(r.status_code, (200, 201), r.get_json())
        r = self.client.post("/api/sales", headers=self.boss, json={
            "items": [{"product_id": self.pid, "quantity": 1, "unit_price": 80}],
            "payment_method": "cash", "total": 80, "amount_paid": 80,
        })
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self._stock(), 5)
