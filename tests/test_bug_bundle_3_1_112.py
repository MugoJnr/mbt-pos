"""Eight verified bugs from the 11-12 Dec 2026 audits (3.1.112).

1. A customer's credit limit was saved but never checked (web and till).
2. Voiding or editing a sale after a partial return put the returned goods
   back a second time, and an edit reset returned_qty (double refund).
3. Editing consumption 7 for product 1 restored batches of products 10-19
   and 100+ (LIKE 'CONSUMPTION:7:1%').
4. Reports payment filter missed sales saved as "Credit Sale" / "cash".
5. A return from a batch-split sale restored the newest batch and blended
   the line costs.
6. Web POS: a chosen-batch line and a normal line of the same product were
   added together on a quantity change and deleted together.
7. A stray "}; }" in the Qt stylesheet dropped every rule after it.
8. A negative selling price was reported as duplicate data.
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PIN = "246810"


class _Shop(unittest.TestCase):
    """A disposable shop database and the web app pointed at it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self._tmp.name, "qa.db")
        self._env = patch.dict(os.environ, {
            "MBT_DATA_ROOT": self._tmp.name,
            "APPDATA": os.path.join(self._tmp.name, "roaming"),
            "LOCALAPPDATA": os.path.join(self._tmp.name, "local"),
            "PROGRAMDATA": os.path.join(self._tmp.name, "programdata"),
            "MBT_TEST_INSTANCE": "1",
            "MBT_TEST_ALLOW_UNACTIVATED_WRITES": "1",
            "MBT_TEST_BCRYPT_ROUNDS": "4",
            "MBT_TEST_PIN_ITERATIONS": "1000",
        })
        self._env.start()
        self._patches = [
            patch("mbt_paths.get_db_path", return_value=self.db_path),
            patch("desktop.utils.api_client.get_db_path", return_value=self.db_path),
        ]
        for item in self._patches:
            item.start()
        import desktop.utils.api_client as ac
        from desktop.utils.security import _pin_hash
        ac._SCHEMA_READY = False
        self.ac = ac
        db = ac._db()
        for user, role in (("qa_owner", "superadmin"), ("qa_cash", "cashier")):
            db.execute(
                "INSERT INTO users (username,password_hash,role,full_name,is_active,tab_permissions) "
                "VALUES (?,?,?,?,1,'[]')",
                (user, ac._hash_pw(user + "-pass"), role, user),
            )
        for i in range(1, 15):
            db.execute(
                "INSERT INTO products (name,sku,price,cost_price,cost_confirmed,stock,min_stock,is_active) "
                "VALUES (?,?,100,50,1,0,1,1)",
                (f"P{i}", f"SKU{i}"),
            )
        db.execute("INSERT OR REPLACE INTO system_settings (key,value) VALUES ('superadmin_pin_hash',?)",
                   (_pin_hash(PIN),))
        db.commit()
        db.close()
        import backend.app as appmod
        self.appmod = appmod
        self._old_db_path = appmod.DB_PATH
        appmod.DB_PATH = self.db_path
        self.client = appmod.app.test_client()
        self.H = self.login("qa_owner")

    def tearDown(self):
        self.appmod.DB_PATH = self._old_db_path
        for item in reversed(self._patches):
            item.stop()
        self._env.stop()
        self.ac._SCHEMA_READY = False
        self._tmp.cleanup()

    # helpers
    def login(self, user):
        r = self.client.post("/api/auth/login", json={"username": user, "password": user + "-pass"})
        self.assertEqual(r.status_code, 200, r.get_json())
        return {"Authorization": "Bearer " + r.get_json()["token"]}

    def call(self, path, body=None, method="POST", headers=None):
        r = self.client.open("/api" + path, method=method, headers=headers or self.H, json=body)
        return r.status_code, r.get_json()

    def raw(self):
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def receive(self, pid, qty, cost, sell, token):
        _s, sup = self.call("/suppliers", {"name": "QA Supplier " + token, "phone": "0700000000"})
        sid = sup.get("id") or (sup.get("supplier") or {}).get("id")
        status, body = self.call("/stock-receipts", {
            "supplier_id": sid, "client_token": token,
            "lines": [{"product_id": pid, "quantity": qty, "unit_cost": cost, "sell_price": sell}],
            "payment_amount": 0, "payment_method": "cash",
        })
        self.assertLess(status, 400, body)

    def stock(self, pid):
        c = self.raw()
        try:
            row = c.execute(
                "SELECT stock, (SELECT COALESCE(SUM(remaining_qty),0) FROM cost_layers WHERE product_id=?) "
                "FROM products WHERE id=?", (pid, pid)).fetchone()
            return round(float(row[0]), 4), round(float(row[1]), 4)
        finally:
            c.close()

    def owner_api(self):
        api = self.ac.APIClient()
        api._user_id = 1
        api._username = "qa_owner"
        api._role = "superadmin"
        return api


class CreditLimitTests(_Shop):
    def _customer(self, name, limit):
        c = self.raw()
        c.execute("INSERT INTO customers (name, phone, credit_limit, is_active) VALUES (?,?,?,1)",
                  (name, "0711000000", limit))
        cid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.commit()
        c.close()
        return cid

    def _sale(self, pid, qty, price, method, paid, cid, token):
        total = qty * price
        return {
            "items": [{"product_id": pid, "quantity": qty, "unit_price": price, "price": price,
                       "total": total, "batch_priced": True}],
            "subtotal": total, "discount": 0, "tax": 0, "total": total,
            "payment_method": method, "amount_paid": paid, "change_amount": 0,
            "customer_id": cid, "client_token": token,
        }

    def test_web_credit_sale_over_limit_is_refused_and_nothing_saved(self):
        self.receive(1, 20, 50, 100, "r1")
        cid = self._customer("Brian", 1000)
        status, body = self.call("/sales", self._sale(1, 8, 100, "Credit Sale", 0, cid, "s1"))
        self.assertLess(status, 400, body)  # 800 of 1000
        before = self.stock(1)
        status, body = self.call("/sales", self._sale(1, 3, 100, "Credit Sale", 0, cid, "s2"))
        self.assertEqual(status, 409, body)
        self.assertEqual(body.get("code"), "credit_limit")
        self.assertIn("800.00", body["error"])
        self.assertIn("300.00", body["error"])
        self.assertIn("1,000.00", body["error"])
        self.assertEqual(self.stock(1), before)
        c = self.raw()
        self.assertEqual(c.execute("SELECT COUNT(*) FROM sales WHERE client_token='s2'").fetchone()[0], 0)
        c.close()

    def test_cashier_is_refused_too(self):
        self.receive(1, 20, 50, 100, "r1")
        cid = self._customer("Brian", 500)
        status, body = self.call("/sales", self._sale(1, 6, 100, "Credit Sale", 0, cid, "s1"),
                                 headers=self.login("qa_cash"))
        self.assertIn(status, (403, 409), body)
        if status == 409:
            self.assertEqual(body.get("code"), "credit_limit")

    def test_zero_or_empty_limit_means_no_limit(self):
        self.receive(1, 50, 50, 100, "r1")
        for name, limit in (("Zero", 0), ("Empty", None)):
            cid = self._customer(name, limit)
            status, body = self.call("/sales", self._sale(1, 20, 100, "Credit Sale", 0, cid, "t" + name))
            self.assertLess(status, 400, body)

    def test_till_part_payment_counts_only_the_credit_portion(self):
        self.receive(2, 20, 50, 100, "r2")
        cid = self._customer("Amina", 500)
        api = self.owner_api()
        ok = api.create_sale(self._sale(2, 8, 100, "Part Payment", 400, cid, "p1"))
        self.assertTrue(ok.get("success"), ok)  # credit portion 400 of 500
        bad = api.create_sale(self._sale(2, 3, 100, "Part Payment", 100, cid, "p2"))
        self.assertEqual(bad.get("code"), "credit_limit", bad)  # 400 + 200 > 500
        self.assertIn("The sale was not recorded", bad["error"])
        self.assertEqual(self.stock(2)[0], 12.0)

    def test_helper_ignores_paid_and_cancelled_invoices(self):
        api = self.owner_api()
        c = self.ac._db()
        try:
            cid = self._customer("Wanjiru", 100)
            cust = dict(c.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone())
            self.assertIsNone(api._credit_limit_error(c, cust, 100))
            self.assertIsNotNone(api._credit_limit_error(c, cust, 100.5))
            self.assertIsNone(api._credit_limit_error(c, dict(cust, credit_limit=0), 10 ** 6))
        finally:
            c.close()


class ReturnThenVoidOrEditTests(_Shop):
    def _sold_five_returned_two(self):
        self.receive(2, 10, 50, 100, "t1")
        status, sale = self.call("/sales", {
            "items": [{"product_id": 2, "quantity": 5, "price": 100, "unit_price": 100, "batch_priced": True}],
            "total": 500, "amount_paid": 500, "payment_method": "Cash"})
        self.assertLess(status, 400, sale)
        sid = sale["sale_id"]
        _s, d = self.call(f"/sales/{sid}", None, "GET")
        items = d.get("items") or (d.get("sale") or {}).get("items")
        status, ret = self.call(f"/sales/{sid}/return", {
            "items": [{"sale_item_id": items[0]["id"], "quantity": 2}],
            "reason": "Customer changed mind", "refund_method": "cash",
            "condition": "sellable", "pin": PIN, "pin_username": "qa_owner"})
        self.assertLess(status, 400, ret)
        self.assertEqual(self.stock(2), (7.0, 7.0))
        return sid, items[0]["id"]

    def test_void_after_partial_return_restores_only_what_was_kept(self):
        sid, _line = self._sold_five_returned_two()
        status, body = self.call(f"/sales/{sid}/void-now", {"reason": "Wrong sale"})
        self.assertLess(status, 400, body)
        self.assertEqual(self.stock(2), (10.0, 10.0))

    def test_restoring_the_void_takes_back_only_what_was_kept(self):
        sid, _line = self._sold_five_returned_two()
        self.call(f"/sales/{sid}/void-now", {"reason": "Wrong sale"})
        out = self.owner_api().unvoid_sale(sid, "Voided by mistake")
        self.assertTrue(out.get("success"), out)
        self.assertEqual(self.stock(2), (7.0, 7.0))

    def test_edit_keeps_returned_qty_and_counts_stock_once(self):
        sid, _line = self._sold_five_returned_two()
        api = self.owner_api()
        r = api.edit_sale(sid, {"reason": "Fix price", "items": [
            {"product_id": 2, "quantity": 5, "unit_price": 90}],
            "total": 450, "amount_paid": 450, "payment_method": "cash"})
        self.assertTrue(r.get("success"), r)
        self.assertEqual(self.stock(2), (7.0, 7.0))
        c = self.raw()
        rows = c.execute("SELECT id, quantity, returned_qty FROM sale_items WHERE sale_id=?", (sid,)).fetchall()
        c.close()
        self.assertEqual([(float(r[1]), float(r[2])) for r in rows], [(5.0, 2.0)])
        # Only the 3 still kept can be returned again.
        status, body = self.call(f"/sales/{sid}/return", {
            "items": [{"sale_item_id": rows[0][0], "quantity": 4}], "reason": "Again",
            "refund_method": "cash", "condition": "sellable", "pin": PIN, "pin_username": "qa_owner"})
        self.assertTrue(status >= 400 or (body or {}).get("error"), body)

    def test_edit_quantity_down_moves_only_the_difference(self):
        sid, _line = self._sold_five_returned_two()
        r = self.owner_api().edit_sale(sid, {"reason": "Fix count", "items": [
            {"product_id": 2, "quantity": 3, "unit_price": 100}],
            "total": 300, "amount_paid": 300, "payment_method": "cash"})
        self.assertTrue(r.get("success"), r)
        # Customer keeps 1 of 3 (2 returned): 10 - 1 = 9.
        self.assertEqual(self.stock(2), (9.0, 9.0))

    def test_edit_below_returned_quantity_is_refused(self):
        sid, _line = self._sold_five_returned_two()
        r = self.owner_api().edit_sale(sid, {"reason": "Bad edit", "items": [
            {"product_id": 2, "quantity": 1, "unit_price": 100}],
            "total": 100, "amount_paid": 100, "payment_method": "cash"})
        self.assertIn("already", r.get("error", ""))
        self.assertEqual(self.stock(2), (7.0, 7.0))

    def test_void_without_returns_is_unchanged(self):
        self.receive(3, 10, 50, 100, "t3")
        status, sale = self.call("/sales", {
            "items": [{"product_id": 3, "quantity": 4, "price": 100, "unit_price": 100, "batch_priced": True}],
            "total": 400, "amount_paid": 400, "payment_method": "Cash"})
        self.call(f"/sales/{sale['sale_id']}/void-now", {"reason": "Wrong"})
        self.assertEqual(self.stock(3), (10.0, 10.0))


class ConsumptionReferenceScopeTests(unittest.TestCase):
    def test_restore_does_not_touch_products_sharing_a_prefix(self):
        from desktop.utils.stock_layers import (
            add_layer, consume_available_cost, ensure_cost_layers, restore_reference_quantity,
        )
        db = sqlite3.connect(":memory:")
        ensure_cost_layers(db)
        for pid, cost in ((1, 50), (12, 900), (100, 7)):
            add_layer(db, pid, 10, cost, "purchase", f"L{pid}")
            consume_available_cost(db, pid, 4, reference=f"CONSUMPTION:7:{pid}")
        consume_available_cost(db, 1, 1, reference="CONSUMPTION:7:1:REV:2026-12-12T10:00:00")
        out = restore_reference_quantity(db, "CONSUMPTION:7:1", 5)
        self.assertTrue(out.get("success"), out)
        left = dict(db.execute("SELECT product_id, remaining_qty FROM cost_layers").fetchall())
        self.assertEqual(left, {1: 10.0, 12: 6.0, 100: 6.0})

    def test_too_much_is_still_refused(self):
        from desktop.utils.stock_layers import (
            add_layer, consume_available_cost, ensure_cost_layers, restore_reference_quantity,
        )
        db = sqlite3.connect(":memory:")
        ensure_cost_layers(db)
        add_layer(db, 1, 10, 50, "purchase", "A")
        add_layer(db, 12, 10, 900, "purchase", "B")
        consume_available_cost(db, 1, 2, reference="CONSUMPTION:7:1")
        consume_available_cost(db, 12, 3, reference="CONSUMPTION:7:12")
        self.assertIn("error", restore_reference_quantity(db, "CONSUMPTION:7:1", 3))


class ConsumptionEditApiTests(_Shop):
    def test_edit_consumption_leaves_other_products_alone(self):
        _s, sup = self.call("/suppliers", {"name": "QA Supplier", "phone": "0700000000"})
        sid = sup.get("id") or (sup.get("supplier") or {}).get("id")
        self.call("/stock-receipts", {"supplier_id": sid, "client_token": "t1", "lines": [
            {"product_id": 1, "quantity": 10, "unit_cost": 50, "sell_price": 100},
            {"product_id": 12, "quantity": 10, "unit_cost": 900, "sell_price": 1500}],
            "payment_amount": 0, "payment_method": "cash"})
        _s, d = self.call("/departments", {"name": "Kitchen"})
        did = d.get("id") or (d.get("department") or {}).get("id")
        _s, c = self.call("/consumptions", {"department_id": did, "reason": "Staff meal", "notes": "",
                                            "taken_by": "qa", "client_token": "c1", "items": [
                                                {"product_id": 1, "quantity": 4},
                                                {"product_id": 12, "quantity": 3}]})
        cid = c.get("id") or c.get("consumption_id") or (c.get("consumption") or {}).get("id")
        status, body = self.call(f"/consumptions/{cid}", {"edit_reason": "Wrong count", "reason": "Staff meal",
                                                          "items": [{"product_id": 1, "quantity": 2},
                                                                    {"product_id": 12, "quantity": 3}]}, "PUT")
        self.assertLess(status, 400, body)
        self.assertEqual(self.stock(1), (8.0, 8.0))
        self.assertEqual(self.stock(12), (7.0, 7.0))


class ReportPaymentFilterTests(unittest.TestCase):
    def test_equivalent_names_filter_together(self):
        from web import web_routes as wr
        self.assertEqual(set(wr._payment_filter_names("Credit")), set(wr._payment_filter_names("Credit Sale")))
        self.assertIn("credit sale", wr._payment_filter_names("credit"))
        self.assertIn("bank transfer", wr._payment_filter_names("Bank"))
        self.assertIn("part payment", wr._payment_filter_names("Part Pay"))
        self.assertEqual(wr._payment_filter_names("Cash"), ["cash"])
        self.assertEqual(wr._payment_filter_names("Voucher"), ["voucher"])

    def test_dropdown_shows_one_entry_per_method(self):
        from web import web_routes as wr
        shown = wr._payment_dropdown(["Credit", "Credit Sale", "cash", "Cash", "Bank Transfer",
                                      "part payment", "Part Payment", "Voucher", "", None])
        self.assertEqual(shown, ["Bank", "Cash", "Credit", "Part Payment", "Voucher"])

    def test_sales_where_matches_every_spelling(self):
        from web import web_routes as wr
        import backend.app as appmod
        db = sqlite3.connect(":memory:")
        # original_sale_id: every shop database has it (returns); 3.1.117 reports read it.
        db.execute("CREATE TABLE sales (id INTEGER, sale_date TEXT, created_at TEXT, status TEXT, "
                   "payment_method TEXT, cashier_id INTEGER, cashier_name TEXT, receipt_number TEXT, "
                   "original_sale_id INTEGER)")
        for i, pm in enumerate(["Credit", "Credit Sale", "credit sale ", "Cash", "cash", "Bank Transfer"]):
            db.execute("INSERT INTO sales (id,sale_date,created_at,status,payment_method,cashier_id,"
                       "cashier_name,receipt_number) VALUES (?,?,?,?,?,?,?,?)",
                       (i, "2026-12-12", "2026-12-12 10:00", "completed", pm, 1, "x", f"R{i}"))
        with appmod.app.test_request_context("/"):
            for chosen, expected in (("Credit", 3), ("Credit Sale", 3), ("Cash", 2), ("Bank", 1)):
                where, params = wr._sales_where({"start": "2026-12-12", "end": "2026-12-12",
                                                 "payment": chosen}, "s")
                n = db.execute(f"SELECT COUNT(*) FROM sales s WHERE {where}", params).fetchone()[0]
                self.assertEqual(n, expected, chosen)


class BatchSplitReturnTests(_Shop):
    def test_return_restores_the_lines_own_batch_and_costs_stay_per_line(self):
        self.receive(3, 10, 50, 100, "t1")
        self.receive(3, 10, 70, 120, "t2")
        _s, q = self.call("/products/3/sell-quote?qty=12", None, "GET")
        items = [{"product_id": 3, "quantity": l["quantity"], "unit_price": l["unit_price"],
                  "price": l["unit_price"], "batch_priced": True, "product_name": l.get("label")}
                 for l in q["lines"]]
        self.assertEqual(len(items), 2, q)
        tot = sum(i["quantity"] * i["unit_price"] for i in items)
        status, sale = self.call("/sales", {"items": items, "total": tot, "amount_paid": tot,
                                            "payment_method": "Cash"})
        self.assertLess(status, 400, sale)
        sid = sale["sale_id"]
        c = self.raw()
        lines = c.execute("SELECT id, unit_price FROM sale_items WHERE sale_id=? ORDER BY id", (sid,)).fetchall()
        c.close()
        b1 = [l for l in lines if float(l[1]) == 100][0][0]
        status, r = self.call(f"/sales/{sid}/return", {"items": [{"sale_item_id": b1, "quantity": 2}],
                                                       "reason": "Customer changed mind", "refund_method": "cash",
                                                       "condition": "sellable", "pin": PIN,
                                                       "pin_username": "qa_owner"})
        self.assertLess(status, 400, r)
        c = self.raw()
        layers = {float(r[0]): float(r[1]) for r in c.execute(
            "SELECT unit_cost, remaining_qty FROM cost_layers WHERE product_id=3")}
        costs = {float(r[0]): (float(r[1]), float(r[2])) for r in c.execute(
            "SELECT unit_price, unit_cost, costed_qty FROM sale_items WHERE sale_id=?", (sid,))}
        c.close()
        self.assertEqual(layers, {50.0: 2.0, 70.0: 8.0})
        self.assertEqual(costs[100.0], (50.0, 8.0))
        self.assertEqual(costs[120.0], (70.0, 2.0))

    def test_backfill_matches_stamp_for_linked_lines(self):
        from desktop.utils.stock_layers import (
            add_layer, backfill_sale_line_costs, ensure_cost_layers, ensure_sale_item_cost_columns,
            record_sale_cost,
        )
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE sale_items (id INTEGER PRIMARY KEY, sale_id INTEGER, product_id INTEGER, "
                   "quantity REAL)")
        ensure_cost_layers(db)
        ensure_sale_item_cost_columns(db)
        add_layer(db, 3, 10, 50, "purchase", "A")
        add_layer(db, 3, 10, 70, "purchase", "B")
        db.execute("INSERT INTO sale_items (id, sale_id, product_id, quantity) VALUES (1, 1, 3, 2)")
        db.execute("INSERT INTO sale_items (id, sale_id, product_id, quantity) VALUES (2, 1, 3, 10)")
        b_layer = db.execute("SELECT id FROM cost_layers WHERE unit_cost=70").fetchone()[0]
        record_sale_cost(db, 3, 2, sale_id=1, layer_id=b_layer, sale_item_id=1)
        record_sale_cost(db, 3, 10, sale_id=1, sale_item_id=2)
        stamped = db.execute("SELECT id, unit_cost, costed_qty FROM sale_items ORDER BY id").fetchall()
        self.assertEqual(stamped, [(1, 70.0, 2.0), (2, 50.0, 10.0)])
        db.execute("UPDATE sale_items SET unit_cost=NULL, costed_qty=NULL, line_cost=NULL")
        backfill_sale_line_costs(db)
        self.assertEqual(db.execute("SELECT id, unit_cost, costed_qty FROM sale_items ORDER BY id").fetchall(),
                         stamped)


class WebPosChosenBatchLineTests(unittest.TestCase):
    def test_set_qty_keeps_a_chosen_batch_line_separate(self):
        src = open(os.path.join(ROOT, "web", "dashboard-ui", "src", "routes", "pos.tsx"), encoding="utf-8").read()
        body = src[src.index("const setQty = "):src.index("const setLineDiscount")]
        self.assertIn("if (line?.fifo_override) {", body)
        self.assertIn("setCart((c) => c.filter((l) => lineKey(l) !== key));", body)
        self.assertIn("l.product_id === productId && !l.fifo_override", body)
        self.assertIn("l.product_id !== productId || l.fifo_override", body)
        self.assertNotIn("setCart((c) => c.filter((l) => l.product_id !== productId));", body)


class ThemeStylesheetTests(unittest.TestCase):
    def test_no_stray_brace_and_qt_parses_the_whole_sheet(self):
        src = open(os.path.join(ROOT, "desktop", "utils", "theme.py"), encoding="utf-8").read()
        self.assertNotIn("}}; }}", src)
        from PyQt5.QtCore import qInstallMessageHandler
        from PyQt5.QtWidgets import QApplication, QDialogButtonBox, QVBoxLayout, QWidget
        app = QApplication.instance() or QApplication([])
        msgs = []
        old = qInstallMessageHandler(lambda _t, _c, m: msgs.append(m))
        try:
            from desktop.utils import theme
            sheet = theme.MBT_STYLESHEET
            self.assertEqual(sheet.count("{"), sheet.count("}"))
            previous = app.styleSheet()
            app.setStyleSheet(sheet)
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.addWidget(QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel))
            w.show()
            app.processEvents()
            w.close()
            app.setStyleSheet(previous)
        finally:
            qInstallMessageHandler(old)
        self.assertFalse([m for m in msgs if "parse" in m.lower()], msgs)


class NegativePriceTests(_Shop):
    def test_negative_selling_price_gets_a_clear_message(self):
        out = self.owner_api().create_product({"name": "Neg", "sku": "QA-NEG", "price": -5, "cost_price": 1})
        self.assertEqual(out.get("error"), "Selling price cannot be negative.")
        status, body = self.call("/products", {"name": "Neg", "sku": "QA-NEG2", "price": -5, "cost_price": 1})
        self.assertGreaterEqual(status, 400)
        self.assertIn("cannot be negative", body.get("error", ""))
        self.assertNotIn("duplicates", body.get("error", ""))

    def test_zero_and_positive_prices_still_save(self):
        api = self.owner_api()
        for i, price in enumerate((0, 25.5)):
            out = api.create_product({"name": f"Ok{i}", "sku": f"QA-OK{i}", "price": price, "cost_price": 1})
            self.assertNotIn("negative", str(out.get("error", "")), out)


if __name__ == "__main__":
    unittest.main()
