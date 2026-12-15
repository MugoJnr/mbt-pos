"""Focused tests for the 3.1.117 fixes (QA of 3.1.116, findings F1 to F9).

Every test runs on a throwaway database (see _Shop in test_bug_bundle_3_1_112).
"""
from __future__ import annotations

import json
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
TESTS = os.path.dirname(os.path.abspath(__file__))
if TESTS not in sys.path:
    sys.path.insert(0, TESTS)

from test_bug_bundle_3_1_112 import PIN, _Shop  # noqa: E402


def _src(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


class _Fix(_Shop):
    def setUp(self):
        super().setUp()
        self.api = self.owner_api()
        self.sup = self.api.create_supplier({"name": "Fix Supplier"})["id"]
        c = self.raw()
        self.cash_id = c.execute("SELECT id FROM users WHERE username='qa_cash'").fetchone()[0]
        # The cashier can open the sales screen (the fixture gives no screens).
        from desktop.utils.capability_modes import tab_for
        c.execute("UPDATE users SET tab_permissions=? WHERE id=?",
                  (json.dumps([tab_for("sales.create")]), self.cash_id))
        c.commit()
        c.close()
        c = self.ac._db()
        self.api._ensure_approval_table(c)
        c.commit()
        c.close()

    def body(self, pid, qty=1, price=100, method="Cash", paid=None, customer=None, token=None):
        amount = round(qty * price, 2)
        paid = amount if paid is None else paid
        out = {
            "items": [{"product_id": pid, "product_name": "P%d" % pid, "quantity": qty,
                       "unit_price": price, "discount": 0, "total": amount}],
            "subtotal": amount, "discount": 0, "tax": 0, "total": amount,
            "payment_method": method, "amount_paid": paid,
            "cash_paid": paid if method.lower() == "cash" else 0,
            "client_token": token or "t%d" % time.time_ns(),
        }
        if customer:
            out["customer_id"] = customer
        return out

    def cash_api(self):
        api = self.ac.APIClient()
        api._user_id, api._username, api._role = self.cash_id, "qa_cash", "cashier"
        return api

    def set_sale_mode(self, mode):
        status, res = self.call("/users/%d" % self.cash_id, {"permission_modes": {"sales.create": mode}},
                                method="PUT")
        self.assertLess(status, 300, res)

    def count(self, sql, *args):
        c = self.raw()
        try:
            return c.execute(sql, args).fetchone()[0]
        finally:
            c.close()


class VoidRestoreHelperTests(_Fix):
    """F1: one restore test for the till, the web and a backdated-sale disapproval."""

    def test_unvoid_cancels_the_restore_and_prefix_does_not_match(self):
        from desktop.utils.stock_layers import void_restore_active
        c = self.raw()
        try:
            ins = ("INSERT INTO stock_movements (product_id,product_name,movement_type,qty_before,"
                   "qty_change,qty_after,reference,reason) VALUES (1,'P1',?,0,1,1,?,'t')")
            c.execute(ins, ("VOID_RESTORE", "VOID_sale=20"))
            self.assertFalse(void_restore_active(c, 2))
            self.assertTrue(void_restore_active(c, 20))
            c.execute(ins, ("VOID_RESTORE", "VOID_sale=2"))
            self.assertTrue(void_restore_active(c, 2))
            c.execute(ins, ("UNVOID_DEDUCT", "UNVOID_sale=2"))
            self.assertFalse(void_restore_active(c, 2))
            self.assertTrue(void_restore_active(c, 20))
        finally:
            c.close()

    def test_backdate_disapproval_uses_the_shared_check(self):
        src = _src("backend/backdate_requests.py")
        self.assertIn("void_restore_active(db, sale['id'])", src)


class WebSaleModeTests(_Fix):
    """F2: the web POS honours the "Make a sale" mode like the till."""

    def setUp(self):
        super().setUp()
        self.api.receive_stock(5, 40, supplier_id=self.sup, unit_cost=50)

    def test_default_shop_cashier_still_sells_on_the_web(self):
        status, res = self.call("/sales", self.body(5), headers=self.login("qa_cash"))
        self.assertEqual(status, 200, res)
        self.assertTrue(res.get("sale_id"))

    def test_admin_pin_without_pin_asks_for_it_and_saves_nothing(self):
        self.set_sale_mode("admin_pin")
        n0 = self.count("SELECT COUNT(*) FROM sales")
        status, res = self.call("/sales", self.body(5), headers=self.login("qa_cash"))
        self.assertEqual(status, 428, res)
        self.assertEqual(res.get("choice_required"), "admin_pin")
        self.assertFalse(res.get("can_queue"))
        self.assertEqual(self.count("SELECT COUNT(*) FROM sales"), n0)
        self.assertEqual(self.count("SELECT COUNT(*) FROM cc_approvals"), 0)

    def test_admin_pin_with_a_valid_pin_records_the_sale(self):
        self.set_sale_mode("admin_pin")
        h = dict(self.login("qa_cash"), **{"X-MBT-Admin-Pin": PIN, "X-MBT-Admin-Pin-User": "qa_owner"})
        status, res = self.call("/sales", self.body(5), headers=h)
        self.assertEqual(status, 200, res)
        self.assertTrue(res.get("sale_id"), res)

    def test_admin_pin_with_a_wrong_pin_is_refused(self):
        self.set_sale_mode("admin_pin")
        h = dict(self.login("qa_cash"), **{"X-MBT-Admin-Pin": "000000", "X-MBT-Admin-Pin-User": "qa_owner"})
        status, res = self.call("/sales", self.body(5), headers=h)
        self.assertIn(status, (403, 429), res)
        self.assertEqual(self.count("SELECT COUNT(*) FROM sales"), 0)

    def test_pin_or_request_asks_then_queues_and_approval_books_it_to_the_cashier(self):
        self.set_sale_mode("pin_or_request")
        hc = self.login("qa_cash")
        status, res = self.call("/sales", self.body(5, qty=2), headers=hc)
        self.assertEqual(status, 428, res)
        self.assertEqual(res.get("choice_required"), "pin_or_request")
        status, res = self.call("/sales", self.body(5, qty=2),
                                headers=dict(hc, **{"X-MBT-Capability-Choice": "request"}))
        self.assertEqual(status, 200, res)
        self.assertTrue(res.get("pending_approval"), res)
        self.assertEqual(self.count("SELECT COUNT(*) FROM sales"), 0)
        self.assertEqual(self.stock(5), (40.0, 40.0))
        done = self.api.execute_approval(res["id"], "approve")
        self.assertFalse(done.get("error"), done)
        c = self.raw()
        try:
            row = c.execute("SELECT cashier_id, total, status FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        finally:
            c.close()
        self.assertEqual((int(row[0]), float(row[1]), row[2]), (int(self.cash_id), 200.0, "completed"))
        self.assertEqual(self.stock(5), (38.0, 38.0))

    def test_request_mode_queues_without_asking(self):
        self.set_sale_mode("request")
        status, res = self.call("/sales", self.body(5), headers=self.login("qa_cash"))
        self.assertEqual(status, 200, res)
        self.assertTrue(res.get("pending_approval"), res)
        self.assertEqual(self.count("SELECT COUNT(*) FROM sales"), 0)
        meta = json.loads(self.count("SELECT meta_json FROM cc_approvals WHERE type='sale_create'"))
        self.assertNotIn("pin", json.dumps(meta).lower().replace("pin_or", ""))

    def test_queued_sale_is_still_checked_first(self):
        self.set_sale_mode("request")
        body = self.body(5)
        body["total"] = 1
        status, res = self.call("/sales", body, headers=self.login("qa_cash"))
        self.assertEqual(status, 400, res)
        self.assertEqual(self.count("SELECT COUNT(*) FROM cc_approvals"), 0)

    def test_web_prompt_knows_the_pin_only_form(self):
        self.assertIn('kind === "admin_pin"', _src("web/dashboard-ui/src/lib/api.ts"))
        self.assertIn("info.pinOnly", _src("web/dashboard-ui/src/components/pin-or-request-prompt.tsx"))
        self.assertIn("res.pending_approval", _src("web/dashboard-ui/src/routes/pos.tsx"))


class VoidAfterReturnReportTests(_Fix):
    """F3: a voided part-returned sale leaves every sales total, like P&L."""

    def _sold_three_returned_one_then_voided(self):
        self.api.receive_stock(6, 20, supplier_id=self.sup, unit_cost=50)
        sale = self.api.create_sale(self.body(6, qty=3, price=160))
        self.assertTrue(sale.get("success"), sale)
        c = self.raw()
        line = c.execute("SELECT id FROM sale_items WHERE sale_id=?", (sale["sale_id"],)).fetchone()[0]
        c.close()
        ret = self.api.return_sale(sale["sale_id"], [{"sale_item_id": line, "quantity": 1}], "torn")
        self.assertTrue(ret.get("success"), ret)
        self.assertTrue(self.api.void_sale(sale["sale_id"], "wrong sale").get("success"))
        return sale["sale_id"]

    def test_reports_summary_and_financials_are_zero(self):
        self._sold_three_returned_one_then_voided()
        from desktop.utils.financials import compute_financials
        from desktop.utils.shop_time import shop_today
        day = shop_today().isoformat()
        c = self.raw()
        try:
            figures = compute_financials(c, day, day)
        finally:
            c.close()
        self.assertEqual(float(figures["total_sales"]), 0.0)
        status, res = self.call("/reports/summary?start=%s&end=%s" % (day, day), method="GET")
        self.assertEqual(status, 200, res)
        self.assertEqual(float(res["summary"]["total_sales"]), 0.0)
        self.assertEqual(int(res["summary"]["total_transactions"]), 0)
        self.assertEqual(res.get("top_products") or [], [])
        till = self.api.get_report_summary(day, day)
        self.assertEqual(float((till.get("summary") or till).get("returns_total") or 0), 0.0)

    def test_return_of_a_voided_sale_goes_to_the_portal_as_voided(self):
        self.appmod.init_db()  # the server start adds the sync triggers
        sale_id = self._sold_three_returned_one_then_voided()
        from backend.cloud_backup.sync_manager import (
            return_of_voided_sale_payload, serialize_entity_payload,
        )
        c = self.raw()
        try:
            ret = c.execute("SELECT * FROM sales WHERE original_sale_id=?", (sale_id,)).fetchone()
            resent = c.execute(
                "SELECT COUNT(*) FROM sync_outbox WHERE entity_type='sale' AND row_id=?",
                (str(ret["id"]),)).fetchone()[0]
            payload = return_of_voided_sale_payload(c, serialize_entity_payload("sale", dict(ret)), dict(ret))
        finally:
            c.close()
        self.assertEqual(ret["status"], "return")
        self.assertEqual(payload["status"], "voided")
        self.assertGreaterEqual(resent, 2)  # once when made, again when its sale was voided

    def test_return_of_a_live_sale_is_unchanged(self):
        from backend.cloud_backup.sync_manager import return_of_voided_sale_payload
        self.api.receive_stock(7, 5, supplier_id=self.sup, unit_cost=50)
        sale = self.api.create_sale(self.body(7, qty=2))
        c = self.raw()
        line = c.execute("SELECT id FROM sale_items WHERE sale_id=?", (sale["sale_id"],)).fetchone()[0]
        c.close()
        self.assertTrue(self.api.return_sale(sale["sale_id"], [{"sale_item_id": line, "quantity": 1}], "x")
                        .get("success"))
        c = self.raw()
        try:
            ret = dict(c.execute("SELECT * FROM sales WHERE status='return'").fetchone())
            self.assertEqual(return_of_voided_sale_payload(c, dict(ret), ret)["status"], "return")
        finally:
            c.close()


class ApprovedRefundOwnerTests(_Fix):
    """F4: an approved return is the requester's; the approver is named."""

    def test_approved_return_is_booked_to_the_cashier(self):
        self.api.receive_stock(8, 10, supplier_id=self.sup, unit_cost=50)
        sale = self.api.create_sale(self.body(8, qty=2))
        c = self.raw()
        line = c.execute("SELECT id FROM sale_items WHERE sale_id=?", (sale["sale_id"],)).fetchone()[0]
        c.close()
        req = self.cash_api().return_sale(sale["sale_id"], [{"sale_item_id": line, "quantity": 1}], "torn bag")
        self.assertTrue(req.get("pending_approval"), req)
        done = self.api.execute_approval(req["id"], "approve")
        self.assertFalse(done.get("error"), done)
        c = self.raw()
        try:
            row = c.execute("SELECT cashier_id, cashier_name, notes FROM sales WHERE status='return'").fetchone()
        finally:
            c.close()
        self.assertEqual(int(row[0]), int(self.cash_id))
        self.assertEqual(row[1], "qa_cash")
        self.assertIn("Approved by qa_owner", row[2])

    def test_direct_return_is_still_the_person_who_did_it(self):
        self.api.receive_stock(9, 10, supplier_id=self.sup, unit_cost=50)
        sale = self.api.create_sale(self.body(9, qty=2))
        c = self.raw()
        line = c.execute("SELECT id FROM sale_items WHERE sale_id=?", (sale["sale_id"],)).fetchone()[0]
        c.close()
        self.assertTrue(self.api.return_sale(sale["sale_id"], [{"sale_item_id": line, "quantity": 1}], "x")
                        .get("success"))
        c = self.raw()
        try:
            row = c.execute("SELECT cashier_id, notes FROM sales WHERE status='return'").fetchone()
        finally:
            c.close()
        self.assertEqual(int(row[0]), 1)
        self.assertNotIn("Approved by", row[1])


class ExpenseDescriptionTests(_Fix):
    """F5: the API needs what the expense was for."""

    def test_blank_description_is_refused_on_the_api(self):
        status, res = self.call("/finance/expenses", {"amount": 500, "description": "  ",
                                                      "account_code": "6000", "pay_from_code": "1000"})
        self.assertEqual(status, 400, res)
        self.assertIn("what the expense was for", res.get("error", ""))

    def test_till_refuses_it_too_and_a_described_expense_saves(self):
        self.assertIn("error", self.api.accounting_create_expense({"amount": 200, "description": ""}))
        ok = self.api.accounting_create_expense({"amount": 200, "description": "Fuel",
                                                 "account_code": "6000", "pay_from_code": "1000"})
        self.assertFalse(ok.get("error"), ok)


class CreditInvoiceAfterReturnTests(_Fix):
    """F6: a return lowers what is owed; it is not a payment."""

    def test_unpaid_invoice_stays_open_after_a_return(self):
        self.api.receive_stock(10, 10, supplier_id=self.sup, unit_cost=50)
        cust = self.api.create_customer({"name": "Wanjiru", "phone": "0711000000"})
        cid = cust.get("customer_id") or cust.get("id")
        sale = self.api.create_sale(self.body(10, qty=2, price=350, method="Credit Sale", paid=0, customer=cid))
        self.assertTrue(sale.get("success"), sale)
        c = self.raw()
        line = c.execute("SELECT id FROM sale_items WHERE sale_id=?", (sale["sale_id"],)).fetchone()[0]
        c.close()
        self.assertTrue(self.api.return_sale(sale["sale_id"], [{"sale_item_id": line, "quantity": 1}], "x")
                        .get("success"))
        c = self.raw()
        try:
            inv = c.execute("SELECT status, balance, amount_paid FROM debt_invoices WHERE sale_id=?",
                            (sale["sale_id"],)).fetchone()
        finally:
            c.close()
        self.assertEqual(float(inv["balance"]), 350.0)
        self.assertNotIn(inv["status"], ("partial", "paid"))


class NoPinMessageTests(_Fix):
    """F7: nothing entered -> ask for the PIN; not a failed attempt."""

    def test_till_admin_pin_mode_without_pin_asks_for_it(self):
        self.set_sale_mode("admin_pin")
        self.api.receive_stock(11, 5, supplier_id=self.sup, unit_cost=50)
        res = self.cash_api().create_sale(self.body(11))
        self.assertIn("Enter a Super Admin username and PIN", res.get("error", ""))
        self.assertNotIn("not accepted", res.get("error", ""))


class SaleCeilingTests(_Fix):
    """F8: one sale is capped at KES 10,000,000 on the web and the till."""

    def test_web_refuses_a_twenty_million_sale(self):
        self.api.receive_stock(12, 5, supplier_id=self.sup, unit_cost=50)
        status, res = self.call("/sales", self.body(12, price=20_000_000))
        self.assertEqual(status, 400, res)
        self.assertIn("10,000,000", res.get("error", ""))
        self.assertEqual(self.count("SELECT COUNT(*) FROM sales"), 0)

    def test_till_refuses_it_too_and_ten_million_is_allowed(self):
        self.api.receive_stock(13, 5, supplier_id=self.sup, unit_cost=50)
        res = self.api.create_sale(self.body(13, price=20_000_000))
        self.assertIn("10,000,000", res.get("error", ""))
        ok = self.api.create_sale(self.body(13, price=10_000_000))
        self.assertTrue(ok.get("success"), ok)


class RequestsCentreExpiredTests(_Fix):
    """F9: the Requests Centre list says when a pending request has expired."""

    def test_old_pending_request_is_marked_expired(self):
        c = self.raw()
        try:
            self.api._ensure_approval_table(c)
            c.execute("INSERT INTO cc_approvals (type,title,details,amount,status,requested_by,requested_by_id,"
                      "meta_json,created_at) VALUES ('expense','Old','old',10,'pending','qa_cash',?,'{}',"
                      "datetime('now','-3 days'))", (self.cash_id,))
            c.execute("INSERT INTO cc_approvals (type,title,details,amount,status,requested_by,requested_by_id,"
                      "meta_json) VALUES ('expense','New','new',10,'pending','qa_cash',?,'{}')", (self.cash_id,))
            c.commit()
        finally:
            c.close()
        status, res = self.call("/requests-centre", method="GET")
        self.assertEqual(status, 200, res)
        by_ref = {row["reference"]: row for row in res.get("requests") or []}
        self.assertTrue(by_ref["Old"].get("expired"))
        self.assertFalse(by_ref["New"].get("expired"))
        self.assertIn("row.expired", _src("web/dashboard-ui/src/routes/requests.tsx"))


if __name__ == "__main__":
    unittest.main()
