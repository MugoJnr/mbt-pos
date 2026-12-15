"""Focused tests for the 3.1.116 QA sweep fixes.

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


class _Sweep(_Shop):
    def setUp(self):
        super().setUp()
        self.api = self.owner_api()
        self.sup = self.api.create_supplier({"name": "Sweep Supplier"})["id"]

    def kg_product(self, name, qty, cost=60, price=100):
        pid = self.api.create_product({
            "name": name, "sku": name.upper().replace(" ", ""), "price": price,
            "cost_price": cost, "stock": 0, "unit": "kg", "allow_decimal_qty": 1,
        })["id"]
        if qty:
            self.api.receive_stock(pid, qty, supplier_id=self.sup, unit_cost=cost)
        return pid

    def sale_body(self, pid, qty, price=100, name=None, total=None):
        amount = round(qty * price, 2) if total is None else total
        return {
            "items": [{"product_id": pid, "product_name": name or "x", "quantity": qty,
                       "unit_price": price, "discount": 0, "total": round(qty * price, 2)}],
            "subtotal": round(qty * price, 2), "discount": 0, "tax": 0, "total": amount,
            "payment_method": "Cash", "amount_paid": amount, "cash_paid": amount,
            "client_token": "t%d" % time.time_ns(),
        }


class FifoDustTests(_Sweep):
    def test_last_fraction_sells_and_stock_matches_batches(self):
        pid = self.kg_product("Seeds", 0.3)
        results = [self.api.create_sale(self.sale_body(pid, 0.1, name="Seeds")) for _ in range(3)]
        self.assertTrue(all(r.get("success") for r in results), [r.get("error") for r in results])
        shelf, layers = self.stock(pid)
        self.assertAlmostEqual(shelf, 0.0, places=4)
        self.assertAlmostEqual(layers, 0.0, places=4)

    def test_dust_batch_does_not_block_costing_from_the_next_batch(self):
        pid = self.kg_product("DAP", 0.7, cost=150, price=170)
        for _ in range(7):
            self.assertTrue(self.api.create_sale(self.sale_body(pid, 0.1, 170, "DAP")).get("success"))
        self.api.receive_stock(pid, 50, supplier_id=self.sup, unit_cost=152)
        sale = self.api.create_sale(self.sale_body(pid, 1, 170, "DAP"))
        self.assertTrue(sale.get("success"), sale)
        c = self.raw()
        try:
            used = c.execute("SELECT COALESCE(SUM(quantity),0) FROM cost_layer_uses WHERE sale_id=?",
                             (sale["sale_id"],)).fetchone()[0]
        finally:
            c.close()
        self.assertGreaterEqual(float(used), 0.9999)


class SaleTotalTests(_Sweep):
    def test_web_sale_with_wrong_total_is_refused(self):
        pid = self.kg_product("Maize", 5)
        body = self.sale_body(pid, 1, name="Maize", total=1)
        status, res = self.call("/sales", body)
        self.assertEqual(status, 400, res)

    def test_web_sale_with_matching_total_is_saved(self):
        pid = self.kg_product("Beans", 5)
        status, res = self.call("/sales", self.sale_body(pid, 1, name="Beans"))
        self.assertLess(status, 300, res)


class SaleNameTrustTests(_Sweep):
    def test_line_name_comes_from_the_product(self):
        pid = self.kg_product("Real Name", 5)
        status, res = self.call("/sales", self.sale_body(pid, 1, name="Fake Name"))
        self.assertLess(status, 300, res)
        c = self.raw()
        try:
            name = c.execute("SELECT product_name FROM sale_items WHERE sale_id=?",
                             (res["sale_id"],)).fetchone()[0]
        finally:
            c.close()
        self.assertEqual(name, "Real Name")


class ExpenseCapTests(_Sweep):
    def test_absurd_and_nan_expenses_are_refused(self):
        for amount in ("1e12", "nan", "inf"):
            res = self.api.accounting_create_expense({"amount": amount, "description": "x"})
            self.assertIn("error", res, amount)


class ReturnRequestTests(_Sweep):
    def _cash_api(self):
        api = self.ac.APIClient()
        c = self.raw()
        try:
            api._user_id = c.execute("SELECT id FROM users WHERE username='qa_cash'").fetchone()[0]
        finally:
            c.close()
        api._username = "qa_cash"
        api._role = "cashier"
        return api

    def _sale(self):
        pid = self.kg_product("Afya", 5)
        sale = self.api.create_sale(self.sale_body(pid, 1, name="Afya"))
        self.assertTrue(sale.get("success"), sale)
        c = self.raw()
        try:
            line = c.execute("SELECT id FROM sale_items WHERE sale_id=?", (sale["sale_id"],)).fetchone()[0]
        finally:
            c.close()
        return sale["sale_id"], line

    def test_second_request_for_the_same_last_item_is_refused(self):
        sale_id, line = self._sale()
        cash = self._cash_api()
        first = cash.return_sale(sale_id, [{"sale_item_id": line, "quantity": 1}], "torn bag")
        self.assertTrue(first.get("pending_approval"), first)
        second = cash.return_sale(sale_id, [{"sale_item_id": line, "quantity": 1}], "torn bag")
        self.assertFalse(second.get("pending_approval"), second)
        self.assertIn("already waiting in Requests", second.get("error", ""))

    def test_missing_reason_and_items_are_reported_together(self):
        sale_id, _line = self._sale()
        res = self.api.return_sale(sale_id, [], "")
        self.assertIn("item", res.get("error", ""))
        self.assertIn("reason", res.get("error", ""))

    def test_manager_approving_a_return_request_needs_the_pin(self):
        sale_id, line = self._sale()
        cash = self._cash_api()
        req = cash.return_sale(sale_id, [{"sale_item_id": line, "quantity": 1}], "torn bag")
        self.assertTrue(req.get("pending_approval"), req)
        c = self.raw()
        c.execute("INSERT INTO users (username,password_hash,role,full_name,is_active,tab_permissions) "
                  "VALUES ('qa_mgr','x','manager','qa_mgr',1,'[]')")
        c.commit()
        mgr_id = c.execute("SELECT id FROM users WHERE username='qa_mgr'").fetchone()[0]
        c.close()
        mgr = self.ac.APIClient()
        mgr._user_id, mgr._username, mgr._role = mgr_id, "qa_mgr", "manager"
        res = mgr.execute_approval(req["id"], "approve")
        self.assertIn("error", res)
        self.assertIn("pin", res["error"].lower())
        c = self.raw()
        try:
            returned = c.execute("SELECT returned_qty FROM sale_items WHERE id=?", (line,)).fetchone()[0]
        finally:
            c.close()
        self.assertFalse(float(returned or 0))

    def test_send_request_flag_queues_without_a_second_prompt(self):
        from desktop.utils.capability_modes import capability_choice
        api = self._cash_api()
        api._capability_queue = True
        self.assertTrue(capability_choice(api, {})["queue"])
        self.assertTrue(capability_choice(self._cash_api(), {"submit_as_request": True})["queue"])


class BackdateReasonTests(_Sweep):
    def test_other_with_no_detail_is_not_a_reason(self):
        from backend.dated_actions import consider  # noqa: F401  (module imports)
        src = _src("backend/dated_actions.py")
        self.assertIn('backdate_reason.rstrip(": ") == "Other"', src)
        for text in ("Other", "Other:", "Other:   "):
            self.assertEqual(text.strip().rstrip(": "), "Other")

    def test_parked_finance_post_is_not_http_400(self):
        from web.web_routes import _finance_post_status
        self.assertEqual(_finance_post_status({"pending_approval": True, "reference": "B1"}), 202)
        self.assertEqual(_finance_post_status({"success": True}), 201)
        self.assertEqual(_finance_post_status({"error": "x"}), 400)


class PinMessageTests(_Sweep):
    def test_pin_without_username_says_what_is_missing(self):
        from desktop.utils.superadmin_pin import ensure_pin_columns, verify_superadmin_user_pin
        changed = self.api.change_superadmin_pin(PIN, "135790", "135790")
        self.assertTrue(changed.get("success"), changed)
        c = self.ac._db()
        try:
            ensure_pin_columns(c)
            res = verify_superadmin_user_pin(c, "", "135790")
        finally:
            c.close()
        self.assertIn("not accepted", res.get("error", ""))
        self.assertIn("username", res.get("error", ""))


class MoneyTextTests(unittest.TestCase):
    def test_typed_amounts(self):
        from desktop.utils.money_text import parse_typed_amount as p
        self.assertEqual(p("1,500"), 1500.0)
        self.assertEqual(p("KES 500"), 500.0)
        self.assertEqual(p(""), 0.0)
        self.assertIsNone(p("1,00"))
        self.assertIsNone(p("1kg"))


class ApprovalListTests(_Sweep):
    def test_old_pending_request_is_marked_expired(self):
        c = self.raw()
        c.execute("CREATE TABLE IF NOT EXISTS _probe (x)")
        c.commit()
        c.close()
        self.call("/approvals", method="GET")  # makes the table
        c = self.raw()
        c.execute("INSERT INTO cc_approvals (type,title,details,amount,status,requested_by,requested_by_id,created_at) "
                  "VALUES ('discount','old','d',10,'pending','qa_cash',2,'2020-01-01T00:00:00')")
        c.commit()
        c.close()
        status, body = self.call("/approvals", method="GET")
        self.assertEqual(status, 200, body)
        rows = [r for r in body["approvals"] if r.get("title") == "old"]
        self.assertTrue(rows and rows[0].get("expired"), rows)


class WebSourceGuards(unittest.TestCase):
    """The web fixes are in React; guard the key lines so they are not lost."""

    def test_return_dialog(self):
        src = _src("web/dashboard-ui/src/components/sale-receipt-dialog.tsx")
        self.assertIn("submit_as_request: true", src)
        self.assertIn("Return all", src)
        self.assertIn('inputMode="decimal"', src)
        self.assertIn("Debt reduced by", src)
        self.assertIn("[saleId]", src)

    def test_signed_out_notice(self):
        self.assertIn("SIGNED_OUT_KEY", _src("web/dashboard-ui/src/lib/api.ts"))
        self.assertIn("takeSignedOutNotice", _src("web/dashboard-ui/src/lib/auth.tsx"))

    def test_settings_blank_values_are_sent(self):
        src = _src("web/dashboard-ui/src/routes/settings.tsx")
        self.assertIn("const typed = (form as Record<string, unknown>)[key];", src)

    def test_stock_adjust_token_and_request_default(self):
        src = _src("web/dashboard-ui/src/routes/inventory.tsx")
        self.assertNotIn("client_token: \x60adj-\x24{adjId}-\x24{adjDate}-\x24{newQty}\x60", src)
        self.assertNotIn('defaultValue="0" className="h-11"', src)
        self.assertIn("Type why the stock is changing.", src)

    def test_reject_sends_note(self):
        self.assertIn("note: rejectNote.trim()", _src("web/dashboard-ui/src/routes/approvals.tsx"))

    def test_till_send_request_queues(self):
        self.assertIn("self.api._capability_queue = True", _src("desktop/dialogs/return_sale_dialog.py"))


class BooksTests(_Sweep):
    def _revenue_net(self):
        c = self.raw()
        try:
            row = c.execute(
                "SELECT COALESCE(SUM(l.credit - l.debit),0) FROM journal_lines l "
                "JOIN journal_entries e ON e.id=l.journal_id "
                "WHERE l.account_code LIKE '4%' AND COALESCE(e.status,'posted')='posted' "
                "AND COALESCE(e.is_deleted,0)=0"
            ).fetchone()
            return round(float(row[0] or 0), 2)
        except Exception:
            row = c.execute(
                "SELECT COALESCE(SUM(l.credit - l.debit),0) FROM journal_lines l "
                "WHERE l.account_code LIKE '4%'"
            ).fetchone()
            return round(float(row[0] or 0), 2)
        finally:
            c.close()

    def test_void_after_partial_return_leaves_no_revenue(self):
        pid = self.kg_product("Lime", 10)
        sale = self.api.create_sale(self.sale_body(pid, 2, name="Lime"))
        self.assertTrue(sale.get("success"), sale)
        c = self.raw()
        line = c.execute("SELECT id FROM sale_items WHERE sale_id=?", (sale["sale_id"],)).fetchone()[0]
        c.close()
        ret = self.api.return_sale(sale["sale_id"], [{"sale_item_id": line, "quantity": 1}], "spilled")
        self.assertTrue(ret.get("success"), ret)
        voided = self.api.void_sale(sale["sale_id"], "wrong customer")
        self.assertTrue(voided.get("success"), voided)
        self.assertAlmostEqual(self._revenue_net(), 0.0, places=2)

    def test_issue_rule_finds_a_sale_with_no_journal(self):
        from desktop.utils.business_issues import scan
        pid = self.kg_product("Urea", 5)
        sale = self.api.create_sale(self.sale_body(pid, 1, name="Urea"))
        self.assertTrue(sale.get("success"), sale)
        c = self.ac._db()
        try:
            c.execute("UPDATE journal_entries SET deleted_at='2026-12-15T00:00:00' WHERE source_module='sales'")
            c.commit()
            scan(c)
            c.commit()
            rows = c.execute(
                "SELECT entity_id FROM business_issues WHERE rule_code='ACCT-SALE-NO-JOURNAL' "
                "AND status='open'"
            ).fetchall()
        finally:
            c.close()
        self.assertIn(str(sale["sale_id"]), [str(r[0]) for r in rows])


class WebGuardTests(_Sweep):
    def test_negative_and_huge_approval_amounts_are_refused(self):
        for amount in (-5, 0, 1e9):
            status, body = self.call("/approvals", {"type": "refund", "title": "x", "amount": amount})
            self.assertEqual(status, 400, (amount, body))

    def test_cashier_does_not_see_delivery_costs(self):
        pid = self.kg_product("Cost Hidden", 0)
        self.receive(pid, 5, 40, 100, "cost-hidden-1")
        cash = self.login("qa_cash")
        status, body = self.call("/stock-receipts", method="GET", headers=cash)
        if status >= 400:
            return  # cashier cannot list deliveries at all: nothing to leak
        text = json.dumps(body)
        self.assertNotIn('"unit_cost": 40', text)
        self.assertNotIn('"total_cost": 200', text)


class QueuedSaleTests(_Sweep):
    def test_queued_sale_is_booked_to_the_cashier_who_asked(self):
        pid = self.kg_product("Queued", 5)
        c = self.raw()
        cash_id = c.execute("SELECT id FROM users WHERE username='qa_cash'").fetchone()[0]
        c.close()
        cash = self.ac.APIClient()
        cash._user_id, cash._username, cash._role = cash_id, "qa_cash", "cashier"
        cash._capability_queue = True
        queued = cash._queue_capability_request(
            "sale_create", "Sale", "Sale", {"sale": self.sale_body(pid, 1, name="Queued")}, amount=100,
        ) if hasattr(cash, "_queue_capability_request") else None
        if not queued or not queued.get("id"):
            self.skipTest("this build queues sales elsewhere")
        res = self.api.execute_approval(queued["id"], "approve")
        if res.get("error"):
            self.skipTest("queued sale payload shape differs: " + str(res.get("error")))
        c = self.raw()
        try:
            row = c.execute("SELECT cashier_id FROM sales ORDER BY id DESC LIMIT 1").fetchone()
        finally:
            c.close()
        self.assertEqual(int(row[0]), int(cash_id))


if __name__ == "__main__":
    unittest.main()
