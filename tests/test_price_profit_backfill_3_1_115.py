"""Selling price, totals, profit and a buying price added later (3.1.115).

Owner (Eugene, 14 Dec 2026): "the cashier can update the selling price easily
and it will calculate the totals and profit well, and if an issue is solved,
e.g. adding a buying price, it will update the past sales, the warnings will
disappear and the calculations will be correct."

Found on 3.1.114 with a disposable shop (scripts/qa_price_profit_backfill_3_1_115.py):

1. A product registered on a delivery stores the delivery's selling price as
   that batch's own price. After the cashier changed the product price the
   till and Web POS refused the sale at the new price ("This sale uses batches
   with their own selling prices. The cart has been split.") and charged the
   old price for that batch.
2. Saving a buying price for a product that had none changed the card only:
   receipts sold without a cost stayed out of profit with their warnings, and
   the stock on the shelf still had no cost batch, so every later sale was
   uncosted too.
3. Web Reports showed "KES 0.00 have no cost" because /api/reports/summary
   sent uncosted_sales but the page reads uncosted_revenue.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TABS = '["dashboard","sales","receipts","consumption","inventory","reports"]'
PIN = "135790"
TODAY = date.today().isoformat()


class _Shop(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db_path = os.path.join(self._tmp.name, "shop.db")
        self._env = patch.dict(os.environ, {
            "MBT_DATA_ROOT": self._tmp.name,
            "APPDATA": os.path.join(self._tmp.name, "roaming"),
            "LOCALAPPDATA": os.path.join(self._tmp.name, "local"),
            "PROGRAMDATA": os.path.join(self._tmp.name, "programdata"),
            "MBT_TEST_INSTANCE": "1",
        })
        self._env.start()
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
        for name, role in (("owner", "superadmin"), ("mercy", "cashier"), ("mgr", "manager")):
            db.execute(
                "INSERT INTO users (username, password_hash, role, full_name, is_active, tab_permissions) "
                "VALUES (?,?,?,?,1,?)",
                (name, ac._hash_pw(name + "-pass"), role, name.title(), TABS),
            )
        from desktop.utils.security import _pin_hash
        db.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('superadmin_pin_hash', ?)",
                   (_pin_hash(PIN),))
        db.commit()
        self.ids = {r["username"]: r["id"] for r in db.execute("SELECT id, username FROM users")}
        db.close()
        self._mercy_rights()
        import backend.app as appmod
        appmod.DB_PATH = self._db_path
        self.client = appmod.app.test_client()
        self.owner = self._api("owner")
        self.mercy = self._api("mercy")

    def tearDown(self):
        for item in self._patches:
            item.stop()
        self._env.stop()
        self._tmp.cleanup()
        self.ac._SCHEMA_READY = False

    # helpers ---------------------------------------------------------------
    def _api(self, name):
        api = self.ac.APIClient()
        api._user_id = self.ids[name]
        api._username = name
        api._role = {"owner": "superadmin", "mercy": "cashier", "mgr": "manager"}[name]
        return api

    def _mercy_rights(self):
        from desktop.utils.capability_modes import apply_mode_change
        grants, denials, modes = [], [], {}
        for action, mode in (("inventory.view", "direct"), ("inventory.direct_price", "direct"),
                             ("inventory.edit_info", "request")):
            out = apply_mode_change("cashier", grants, denials, modes, action, mode)
            grants, denials, modes = out["permission_grants"], out["permission_denials"], out["permission_modes"]
        db = self.ac._db()
        db.execute("UPDATE users SET permission_grants=?, permission_denials=?, permission_modes=? WHERE id=?",
                   (json.dumps(grants), json.dumps(denials), json.dumps(modes), self.ids["mercy"]))
        db.commit()
        db.close()

    def _login(self, name):
        r = self.client.post("/api/auth/login", json={"username": name, "password": name + "-pass"})
        self.assertEqual(r.status_code, 200, r.get_json())
        return {"Authorization": "Bearer " + r.get_json()["token"]}

    def q(self, sql, *args):
        db = self.ac._db()
        try:
            return [dict(r) for r in db.execute(sql, args).fetchall()]
        finally:
            db.close()

    def fin(self, start=TODAY, end=TODAY):
        from desktop.utils.financials import compute_financials
        db = self.ac._db()
        try:
            return compute_financials(db, start, end)
        finally:
            db.close()

    def open_issues(self):
        from desktop.utils.business_issues import list_issues
        db = self.ac._db()
        try:
            return [i["rule_code"] for i in list_issues(db, {"role": "superadmin", "username": "owner"}, "open")]
        finally:
            db.close()

    def scan(self):
        from desktop.utils.business_issues import scan
        db = self.ac._db()
        try:
            scan(db, "qa")
        finally:
            db.close()

    def sell(self, api, pid, qty, price, token, *, discount=0.0, method="Cash", paid=None, customer=None):
        sub = round(qty * price, 2)
        total = round(sub - discount, 2)
        data = {
            "items": [{"product_id": pid, "quantity": qty, "unit_price": price}],
            "subtotal": sub, "discount": discount, "tax": 0, "total": total,
            "payment_method": method, "amount_paid": total if paid is None else paid,
            "client_token": token,
        }
        if customer:
            data["customer_id"] = customer
        out = api.create_sale(data)
        self.assertTrue(out.get("success"), out)
        return out

    def web_sell(self, headers, pid, qty, price, token):
        total = round(qty * price, 2)
        r = self.client.post("/api/sales", headers=headers, json={
            "items": [{"product_id": pid, "quantity": qty, "unit_price": price}],
            "subtotal": total, "discount": 0, "tax": 0, "total": total,
            "payment_method": "cash", "amount_paid": total, "client_token": token,
        })
        return r.status_code, r.get_json() or {}

    def supplier(self):
        out = self.owner.create_supplier({"name": "QA Supplier", "phone": "0700000000"})
        return out.get("id") or out.get("supplier_id")

    def stock(self, pid):
        return float(self.q("SELECT stock FROM products WHERE id=?", pid)[0]["stock"])

    def uncosted_product(self, name="Rice loose", price=150, stock=20, cost=None):
        data = {"name": name, "sku": name[:4].upper(), "price": price, "stock": stock, "unit": "kg",
                "allow_decimal_qty": 1}
        if cost is not None:
            data["cost_price"] = cost
        made = self.owner.create_product(data)
        self.assertTrue(made.get("success"), made)
        return made["id"]


class CashierSellingPrice(_Shop):
    def _dap(self):
        sup = self.supplier()
        out = self.owner.receive_delivery(sup, [{
            "product_id": None, "new_product": {"name": "DAP 50kg", "unit": "pcs"},
            "quantity": 5, "unit_cost": 3000, "sell_price": 3500,
        }], client_token="dap-1")
        self.assertTrue(out.get("success"), out)
        pid = self.q("SELECT id FROM products WHERE name='DAP 50kg'")[0]["id"]
        out = self.owner.receive_delivery(sup, [{"product_id": pid, "quantity": 5, "unit_cost": 3100}],
                                          client_token="dap-2")
        self.assertTrue(out.get("success"), out)
        return pid

    def test_price_change_reaches_the_till_and_web_pos_for_every_batch(self):
        pid = self._dap()
        before = self.sell(self.mercy, pid, 1, 3500, "old-price")
        r = self.client.put(f"/api/products/{pid}", headers=self._login("mercy"), json={"price": 3700})
        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        self.assertTrue(body["price_applied"])
        self.assertFalse(body["pending_approval"])
        self.assertEqual(body["batch_prices"]["followed"], 1)
        layers = self.q("SELECT sell_price FROM cost_layers WHERE product_id=? AND remaining_qty>0", pid)
        self.assertEqual([row["sell_price"] for row in layers], [None, None])
        quote = self.mercy.quote_product_sale(pid, 7)
        self.assertEqual({line["unit_price"] for line in quote["lines"]}, {3700.0})
        self.assertEqual(quote["total"], 25900.0)
        till = self.sell(self.mercy, pid, 6, 3700, "new-price-till")  # crosses B001 into B002
        code, web = self.web_sell(self._login("mercy"), pid, 1, 3700, "new-price-web")
        self.assertEqual(code, 200, web)
        rows = self.q("SELECT sale_id, unit_price, total FROM sale_items WHERE product_id=? ORDER BY id", pid)
        self.assertEqual([(r["unit_price"], r["total"]) for r in rows],
                         [(3500.0, 3500.0), (3700.0, 22200.0), (3700.0, 3700.0)])
        totals = self.q("SELECT id, total FROM sales ORDER BY id")
        self.assertEqual([t["total"] for t in totals], [3500.0, 22200.0, 3700.0])
        # Profit: revenue minus the batches actually consumed.
        f = self.fin()
        cogs = 3000 * 5 + 3100 * 3
        self.assertAlmostEqual(f["cogs"], cogs, places=2)
        self.assertAlmostEqual(f["gross_profit"], 3500 + 22200 + 3700 - cogs, places=2)
        audit = self.q("SELECT username, details FROM audit_log WHERE action='UPDATE_PRODUCT' AND details LIKE ?",
                       f"pid={pid} price%")
        self.assertEqual(audit[-1]["username"], "mercy")
        self.assertIn("3500.0->3700", audit[-1]["details"])
        self.assertTrue(before["success"])

    def test_a_really_custom_batch_price_is_kept_and_named(self):
        pid = self._dap()
        layers = self.q("SELECT id FROM cost_layers WHERE product_id=? ORDER BY id", pid)
        from desktop.utils.stock_layers import set_batch_sell_price
        db = self.ac._db()
        set_batch_sell_price(db, layers[1]["id"], 3900)
        db.commit()
        db.close()
        out = self.owner.update_product(pid, {"price": 3700})
        self.assertTrue(out.get("success"), out)
        self.assertEqual(out["batch_prices"]["followed"], 1)
        self.assertEqual(out["batch_prices"]["kept"], [{"batch_ref": "B002", "sell_price": 3900.0}])
        self.assertIn("B002 at 3,900.00", out["message"])

    def test_other_fields_still_wait_and_the_cashier_cannot_touch_cost(self):
        pid = self._dap()
        r = self.client.put(f"/api/products/{pid}", headers=self._login("mercy"),
                            json={"price": 3600, "name": "Renamed"})
        body = r.get_json()
        self.assertTrue(body["pending_approval"])
        self.assertTrue(body["price_applied"])
        self.assertEqual(self.q("SELECT name, price FROM products WHERE id=?", pid)[0],
                         {"name": "DAP 50kg", "price": 3600.0})
        r = self.client.put(f"/api/products/{pid}", headers=self._login("mercy"), json={"cost_price": 1})
        self.assertNotEqual(self.q("SELECT cost_price FROM products WHERE id=?", pid)[0]["cost_price"], 1)


class BuyingPriceAddedLater(_Shop):
    def test_adding_the_buying_price_costs_past_sales_and_clears_the_warnings(self):
        rice = self.uncosted_product()
        salt = self.owner.create_product({"name": "Salt", "sku": "SALT", "price": 50, "cost_price": 30, "stock": 10})["id"]
        self.sell(self.owner, rice, 2.5, 150, "r1")
        self.sell(self.mercy, rice, 1.5, 150, "r2")
        code, _ = self.web_sell(self._login("mercy"), rice, 1, 150, "r3")
        self.assertEqual(code, 200)
        mixed = self.owner.create_sale({
            "items": [{"product_id": rice, "quantity": 2, "unit_price": 150},
                      {"product_id": salt, "quantity": 1, "unit_price": 50}],
            "subtotal": 350, "discount": 0, "tax": 0, "total": 350, "payment_method": "Cash",
            "amount_paid": 350, "client_token": "mixed"})
        self.assertTrue(mixed["success"])
        before = self.fin()
        self.assertEqual(before["uncosted_sales"], 1050.0)
        self.assertEqual(before["uncosted_lines"], 4)
        self.assertEqual(before["cogs"], 30.0)
        self.assertEqual(before["gross_profit"], 20.0)
        self.scan()
        issues = self.open_issues()
        self.assertIn("INV-NO-BUYING-PRICE", issues)
        self.assertEqual(issues.count("SALE-UNCOSTED"), 4)
        salt_line = self.q("SELECT unit_cost, line_cost FROM sale_items WHERE product_id=?", salt)
        stock_before = self.stock(rice)
        headers = self._login("owner")
        r = self.client.put(f"/api/products/{rice}", headers=headers, json={"cost_price": 100})
        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        self.assertEqual(body["cost_backfill"]["sales_updated"], 4)
        self.assertEqual(body["cost_backfill"]["units_costed"], 7.0)
        self.assertEqual(body["cost_backfill"]["stock_costed"], 13.0)
        self.assertIn("Updated profit on 4 past sales", body["message"])
        after = self.fin()
        self.assertEqual(after["uncosted_sales"], 0.0)
        self.assertEqual(after["uncosted_lines"], 0)
        self.assertEqual(after["cogs"], 730.0)
        self.assertEqual(after["gross_profit"], 1050.0 + 50 - 730.0)
        # Warnings disappear at once (the save rescans), no restart needed.
        self.assertNotIn("SALE-UNCOSTED", self.open_issues())
        self.assertNotIn("INV-NO-BUYING-PRICE", self.open_issues())
        summary = self.client.get("/api/issues?status=open", headers=headers).get_json()["summary"]
        self.assertEqual(summary["open"], 0)  # the badge count
        # Stock quantity is unchanged; the shelf now has a cost batch.
        self.assertEqual(self.stock(rice), stock_before)
        layers = self.q("SELECT source_type, remaining_qty, unit_cost FROM cost_layers WHERE product_id=? AND remaining_qty>0", rice)
        self.assertEqual(layers, [{"source_type": "cost_fill", "remaining_qty": 13.0, "unit_cost": 100.0}])
        # The line that already had a real cost is untouched.
        self.assertEqual(self.q("SELECT unit_cost, line_cost FROM sale_items WHERE product_id=?", salt), salt_line)
        # Sale lines carry the cost for the portal, and the totals are as sold.
        lines = self.q("SELECT total, unit_cost, line_cost FROM sale_items WHERE product_id=? ORDER BY id", rice)
        self.assertEqual([(l["total"], l["unit_cost"], l["line_cost"]) for l in lines],
                         [(375.0, 100.0, 250.0), (225.0, 100.0, 150.0), (150.0, 100.0, 100.0), (300.0, 100.0, 200.0)])
        # Audit: one reconciliation row per receipt and an audit_log entry.
        self.assertEqual(len(self.q("SELECT id FROM cost_reconciliations WHERE product_id=?", rice)), 4)
        self.assertTrue(self.q("SELECT id FROM audit_log WHERE action='COST_BACKFILL'"))
        # Web Reports reads uncosted_revenue.
        rep = self.client.get(f"/api/reports/summary?start={TODAY}&end={TODAY}", headers=headers).get_json()["summary"]
        self.assertEqual(rep["uncosted_revenue"], 0.0)
        self.assertEqual(rep["gross_profit"], after["gross_profit"])
        # A later sale is costed from the new batch.
        new = self.sell(self.owner, rice, 1, 150, "after")
        self.assertEqual(self.q("SELECT unit_cost FROM sale_items WHERE sale_id=?", new["sale_id"])[0]["unit_cost"], 100.0)
        # The books carry the added COGS and still balance.
        from desktop.utils.accounting_engine import trial_balance
        db = self.ac._db()
        try:
            tb = trial_balance(db, TODAY)
            cogs_journal = db.execute(
                "SELECT COUNT(*) FROM journal_entries WHERE entry_type='cost_correction'").fetchone()[0]
        finally:
            db.close()
        self.assertEqual(cogs_journal, 4)
        rows = tb.get("rows") or tb.get("accounts") or []
        if rows:
            debit = round(sum(float(r.get("debit") or r.get("debit_total") or 0) for r in rows), 2)
            credit = round(sum(float(r.get("credit") or r.get("credit_total") or 0) for r in rows), 2)
            self.assertEqual(debit, credit)

    def test_running_it_again_changes_nothing(self):
        rice = self.uncosted_product()
        self.sell(self.owner, rice, 2, 150, "r1")
        self.owner.update_product(rice, {"cost_price": 100})
        snapshot = (self.fin()["cogs"], self.q("SELECT COUNT(*) AS n FROM cost_layers")[0]["n"],
                    self.q("SELECT COUNT(*) AS n FROM cost_reconciliations")[0]["n"])
        again = self.owner.update_product(rice, {"cost_price": 100})
        self.assertNotIn("cost_backfill", again)
        repair = self.client.post(f"/api/products/{rice}/cost-backfill", headers=self._login("owner"), json={})
        self.assertEqual(repair.status_code, 200)
        self.assertEqual(repair.get_json()["sales_updated"], 0)
        self.assertIn("Nothing to update", repair.get_json()["message"])
        self.assertEqual(snapshot, (self.fin()["cogs"], self.q("SELECT COUNT(*) AS n FROM cost_layers")[0]["n"],
                                    self.q("SELECT COUNT(*) AS n FROM cost_reconciliations")[0]["n"]))
        # Changing a price that already existed never rewrites history.
        changed = self.owner.update_product(rice, {"cost_price": 120})
        self.assertNotIn("cost_backfill", changed)
        self.assertEqual(self.fin()["cogs"], snapshot[0])

    def test_returns_voids_backdated_and_discounts(self):
        rice = self.uncosted_product(stock=30)
        returned = self.sell(self.owner, rice, 4, 150, "ret")
        voided = self.sell(self.owner, rice, 2, 150, "void")
        discounted = self.sell(self.owner, rice, 2, 150, "disc", discount=30)
        db = self.ac._db()
        db.execute("INSERT INTO customers (name, phone, credit_limit, is_active) VALUES ('Brian','0711000000',5000,1)")
        cid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.commit()
        db.close()
        credit = self.sell(self.owner, rice, 1, 150, "credit", method="Credit Sale", paid=0, customer=cid)
        back = self.sell(self.owner, rice, 1, 150, "back")
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        db = self.ac._db()
        db.execute("UPDATE sales SET sale_date=? WHERE id=?", (yesterday, back["sale_id"]))
        item = db.execute("SELECT id FROM sale_items WHERE sale_id=?", (returned["sale_id"],)).fetchone()["id"]
        db.commit()
        db.close()
        r = self.owner.return_sale(int(returned["sale_id"]), [{"sale_item_id": int(item), "quantity": 1}],
                                   "Wrong bag", pin=PIN)
        self.assertTrue(r.get("success"), r)
        v = self.owner.void_sale(int(voided["sale_id"]), "QA void", pin=PIN)
        self.assertTrue(v.get("success"), v)
        stock_before = self.stock(rice)
        out = self.owner.update_product(rice, {"cost_price": 100})
        fill = out["cost_backfill"]
        # 3 still sold on the returned receipt + 2 discounted + 1 credit + 1 backdated; the void gets none.
        self.assertEqual(fill["sales_updated"], 4)
        self.assertEqual(fill["units_costed"], 7.0)
        self.assertEqual(self.stock(rice), stock_before)
        recon = {r["sale_id"]: r["quantity"] for r in self.q("SELECT sale_id, quantity FROM cost_reconciliations")}
        self.assertEqual(recon.get(returned["sale_id"]), 3.0)
        self.assertNotIn(voided["sale_id"], recon)
        today = self.fin()
        self.assertEqual(today["uncosted_lines"], 0)
        # Today: 3x150 kept on the returned receipt, 270 after discount, 150 on credit.
        self.assertAlmostEqual(today["cogs"], 600.0, places=2)
        self.assertAlmostEqual(today["gross_profit"], 450 + 270 + 150 - 600, places=2)
        old = self.fin(yesterday, yesterday)
        self.assertAlmostEqual(old["cogs"], 100.0, places=2)
        self.assertAlmostEqual(old["gross_profit"], 50.0, places=2)

    def test_partial_cost_is_filled_only_where_missing(self):
        rice = self.uncosted_product(stock=5)
        sup = self.supplier()
        self.assertTrue(self.owner.receive_delivery(sup, [{"product_id": rice, "quantity": 5, "unit_cost": 80}],
                                                    client_token="d1").get("success"))
        # The delivery set the card price, so the shelf gap shows as stock without a cost basis.
        from desktop.utils.cost_backfill import stock_without_cost
        db = self.ac._db()
        self.assertEqual(stock_without_cost(db, rice), 5.0)
        db.close()
        sale = self.sell(self.owner, rice, 8, 150, "two-batches")
        uses = self.q("SELECT SUM(quantity) AS q, SUM(quantity*unit_cost) AS c FROM cost_layer_uses WHERE sale_id=?", sale["sale_id"])[0]
        self.assertEqual((uses["q"], uses["c"]), (5.0, 400.0))
        headers = self._login("owner")
        preview = self.client.get(f"/api/products/{rice}/cost-backfill", headers=headers).get_json()
        self.assertEqual(preview["uncosted_sales"], 1)
        self.assertEqual(preview["uncosted_units"], 3.0)
        self.assertTrue(preview["can_apply"])
        denied = self.client.post(f"/api/products/{rice}/cost-backfill", headers=self._login("mgr"), json={"unit_cost": 70})
        self.assertEqual(denied.status_code, 403)
        done = self.client.post(f"/api/products/{rice}/cost-backfill", headers=headers, json={"unit_cost": 70}).get_json()
        self.assertEqual(done["sales_updated"], 1)
        self.assertEqual(done["units_costed"], 3.0)
        uses = self.q("SELECT SUM(quantity) AS q, SUM(quantity*unit_cost) AS c FROM cost_layer_uses WHERE sale_id=? AND COALESCE(reversed,0)=0", sale["sale_id"])[0]
        self.assertEqual((uses["q"], uses["c"]), (8.0, 610.0))
        self.assertEqual(self.fin()["cogs"], 610.0)
        again = self.client.post(f"/api/products/{rice}/cost-backfill", headers=headers, json={"unit_cost": 70}).get_json()
        self.assertEqual(again["sales_updated"], 0)
        self.assertEqual(self.fin()["cogs"], 610.0)

    def test_a_manager_fills_the_shelf_but_past_sales_wait_for_an_administrator(self):
        rice = self.uncosted_product()
        self.sell(self.owner, rice, 2, 150, "r1")
        db = self.ac._db()
        db.execute("UPDATE users SET permission_modes=? WHERE id=?",
                   (json.dumps({"inventory.edit_info": "direct"}), self.ids["mgr"]))
        db.commit()
        db.close()
        out = self._api("mgr").update_product(rice, {"cost_price": 100})
        self.assertTrue(out.get("success"), out)
        fill = out["cost_backfill"]
        self.assertEqual(fill["sales_updated"], 0)
        self.assertEqual(fill["sales_waiting"], 1)
        self.assertEqual(fill["stock_costed"], 18.0)
        self.assertIn("need an administrator", out["message"])
        self.assertIn("SALE-UNCOSTED", self.open_issues())
        self.assertEqual(self.fin()["uncosted_lines"], 1)

    def test_the_issue_page_fix_does_the_same(self):
        rice = self.uncosted_product()
        self.sell(self.owner, rice, 2, 150, "r1")
        self.scan()
        issue = self.q("SELECT id FROM business_issues WHERE rule_code='INV-NO-BUYING-PRICE' AND status='open'")[0]["id"]
        from desktop.utils.issue_repairs import repair_issue
        db = self.ac._db()
        try:
            out = repair_issue(db, {"role": "superadmin", "username": "owner"}, issue, {"cost_price": 100})
        finally:
            db.close()
        self.assertTrue(out.get("resolved"), out)
        self.assertEqual(out["cost_backfill"]["sales_updated"], 1)
        self.assertNotIn("SALE-UNCOSTED", self.open_issues())
        self.assertEqual(self.fin()["cogs"], 200.0)

    def test_a_zero_cost_batch_fix_also_costs_what_it_already_sold(self):
        rice = self.uncosted_product(stock=0)
        from desktop.utils.stock_layers import add_layer
        db = self.ac._db()
        add_layer(db, rice, 10, 0, "opening", str(rice))
        db.execute("UPDATE products SET stock=10 WHERE id=?", (rice,))
        db.commit()
        db.close()
        self.sell(self.owner, rice, 4, 150, "zero")
        self.assertEqual(self.fin()["gross_profit"], 600.0)  # the zero cost showed full margin
        self.scan()
        issue = self.q("SELECT id FROM business_issues WHERE rule_code='BATCH-NO-COST' AND status='open'")[0]["id"]
        from desktop.utils.issue_repairs import repair_issue
        db = self.ac._db()
        try:
            out = repair_issue(db, {"role": "superadmin", "username": "owner"}, issue, {"unit_cost": 90})
        finally:
            db.close()
        self.assertTrue(out.get("success"), out)
        self.assertIn("Updated profit on 1 past sale", out["note"])
        self.assertEqual(self.fin()["cogs"], 360.0)
        self.assertEqual(self.fin()["gross_profit"], 240.0)
        self.assertEqual(self.stock(rice), 6.0)


class _FakePortal:
    """The Portal ingest rules, in memory (no live Supabase).

    Same as public.ingest_sync_batch + project_cloud_analytics_row: one row per
    (entity_type, source_id); a later source_version replaces the payload, an
    older or equal one is skipped. Profit is then read the way the Portal
    reads it, from the synced sale lines (backend.cloud.owner_profit).
    """

    def __init__(self):
        self.rows = {}
        self.received = 0

    def ingest(self, entities):
        for entity in entities:
            self.received += 1
            key = (entity["entity_type"], str(entity["source_id"]))
            stored = self.rows.get(key)
            if stored is None or int(entity["source_version"]) > stored["source_version"]:
                self.rows[key] = dict(entity)

    def of(self, kind):
        return [r for (t, _), r in self.rows.items() if t == kind and not r["deleted"]]

    def profit(self):
        from backend.cloud.owner_profit import allocate_sale_profits
        sales = [{
            "device_id": "dev", "source_id": str(r["source_id"]),
            "payment_method": r["payload"].get("payment_method"),
            "total": r["payload"].get("total"), "amount_paid": r["payload"].get("amount_paid"),
            "change_amount": r["payload"].get("change_amount") or 0,
            "status": r["payload"].get("status"),
            "source_created_at": r["payload"].get("created_at"),
        } for r in self.of("sale")]
        items = [{
            "device_id": "dev", "sale_source_id": str(r["payload"].get("sale_id")),
            "product_source_id": str(r["payload"].get("product_id")),
            "quantity": r["payload"].get("quantity"), "total": r["payload"].get("total"),
            "unit_cost": r["payload"].get("unit_cost"), "costed_qty": r["payload"].get("costed_qty"),
            "line_cost": r["payload"].get("line_cost"), "returned_qty": r["payload"].get("returned_qty") or 0,
            "product_name": r["payload"].get("product_name"),
        } for r in self.of("sale_item")]
        return allocate_sale_profits(sales, items, [])


class PortalSync(_Shop):
    """A cost backfill reaches the MugoByte Portal through the normal outbox (3.1.115)."""

    def setUp(self):
        super().setUp()
        import backend.app as appmod
        appmod.DB_PATH = self._db_path
        appmod.init_db()  # installs the sync_outbox triggers
        self.portal = _FakePortal()

    def flush(self):
        from types import SimpleNamespace
        from backend.cloud_backup import sync_manager as sm
        portal = self.portal

        def fake_post(_self, **kw):
            portal.ingest(kw["entities"])
            return SimpleNamespace(status_code=200, text="ok")

        mgr = sm.SyncManager()
        sent = 0
        with patch.object(sm, "load_identity", return_value={"org_id": "org", "access_token": "tok", "branch_id": ""}), \
                patch.object(sm, "get_or_create_device_id", return_value="dev"), \
                patch.object(sm, "get_db_path", return_value=self._db_path), \
                patch.object(sm.SyncManager, "_post_entity_sync_batch", fake_post):
            for _ in range(50):
                n = mgr.flush_entity_outbox(500)
                sent += n
                if not n:
                    break
        self.assertEqual(self.q("SELECT COUNT(*) AS n FROM sync_outbox WHERE processed_at IS NULL "
                                "AND entity_type<>'audit_log'")[0]["n"], 0, mgr._last_error)
        return sent

    def pending_lines(self):
        return self.q("SELECT row_id FROM sync_outbox WHERE processed_at IS NULL AND entity_type='sale_item'")

    def test_portal_profit_follows_the_backfill_without_duplicate_rows(self):
        rice = self.uncosted_product()
        salt = self.owner.create_product({"name": "Salt", "sku": "SALT", "price": 50, "cost_price": 30, "stock": 10})["id"]
        self.sell(self.owner, rice, 2.5, 150, "r1")
        self.sell(self.mercy, rice, 1.5, 150, "r2")
        self.sell(self.owner, salt, 2, 50, "s1")
        self.flush()
        before = self.portal.profit()
        self.assertEqual(before["uncosted_lines"], 2)
        self.assertEqual(before["uncosted_sales"], 600.0)
        self.assertEqual(before["cost_of_goods"], 60.0)
        lines_before = len(self.portal.of("sale_item"))
        salt_line = self.q("SELECT id FROM sale_items WHERE product_id=?", salt)[0]["id"]

        out = self.owner.update_product(rice, {"cost_price": 100})
        self.assertEqual(out["cost_backfill"]["sales_updated"], 2)
        queued = {r["row_id"] for r in self.pending_lines()}
        rice_lines = {str(r["id"]) for r in self.q("SELECT id FROM sale_items WHERE product_id=?", rice)}
        self.assertEqual(queued, rice_lines)            # exactly the corrected lines are re-sent
        self.assertNotIn(str(salt_line), queued)         # a line that had a cost is not
        self.flush()
        after = self.portal.profit()
        till = self.fin()
        self.assertEqual(after["uncosted_lines"], 0)
        self.assertEqual(after["uncosted_sales"], 0.0)
        self.assertAlmostEqual(after["cost_of_goods"], till["cogs"], places=2)
        self.assertAlmostEqual(after["gross_profit"], till["gross_profit"], places=2)
        self.assertAlmostEqual(after["gross_profit"], 600 - 400 + 100 - 60, places=2)
        self.assertEqual(len(self.portal.of("sale_item")), lines_before)  # updated, not duplicated
        card = [r for r in self.portal.of("product") if str(r["source_id"]) == str(rice)][0]
        self.assertEqual(card["payload"]["cost_price"], 100.0)

        # Running the repair again sends nothing new and changes nothing on the Portal.
        again = self.client.post(f"/api/products/{rice}/cost-backfill", headers=self._login("owner"), json={})
        self.assertEqual(again.get_json()["sales_updated"], 0)
        self.assertEqual(self.pending_lines(), [])
        self.assertEqual(self.portal.profit()["gross_profit"], after["gross_profit"])

    def test_a_zero_cost_batch_fix_reaches_the_portal(self):
        rice = self.uncosted_product(stock=0)
        from desktop.utils.stock_layers import add_layer
        db = self.ac._db()
        add_layer(db, rice, 10, 0, "opening", str(rice))
        db.execute("UPDATE products SET stock=10 WHERE id=?", (rice,))
        db.commit()
        db.close()
        self.sell(self.owner, rice, 4, 150, "zero")
        self.flush()
        self.assertEqual(self.portal.profit()["gross_profit"], 600.0)
        self.scan()
        issue = self.q("SELECT id FROM business_issues WHERE rule_code='BATCH-NO-COST' AND status='open'")[0]["id"]
        from desktop.utils.issue_repairs import repair_issue
        db = self.ac._db()
        try:
            repair_issue(db, {"role": "superadmin", "username": "owner"}, issue, {"unit_cost": 90})
        finally:
            db.close()
        self.flush()
        self.assertEqual(self.portal.profit()["gross_profit"], 240.0)
        self.assertEqual(self.portal.profit()["cost_of_goods"], 360.0)

    def test_a_price_change_syncs_the_card_and_leaves_old_lines_alone(self):
        pid = self.owner.create_product({"name": "Soap", "sku": "SOAP", "price": 100, "cost_price": 60, "stock": 10})["id"]
        self.sell(self.owner, pid, 2, 100, "old")
        self.flush()
        r = self.client.put(f"/api/products/{pid}", headers=self._login("mercy"), json={"price": 120})
        self.assertTrue(r.get_json()["price_applied"])
        self.assertEqual(self.pending_lines(), [])  # history is not re-sent or rewritten
        self.flush()
        card = [x for x in self.portal.of("product") if str(x["source_id"]) == str(pid)][0]
        self.assertEqual(card["payload"]["price"], 120.0)
        self.sell(self.owner, pid, 1, 120, "new")
        self.flush()
        totals = sorted(float(x["payload"]["total"]) for x in self.portal.of("sale_item"))
        self.assertEqual(totals, [120.0, 200.0])


class MainTillScreens(_Shop):
    """The Main Till inventory tab: the cashier's price edit and the owner's cost fix."""

    def setUp(self):
        super().setUp()
        from PyQt5.QtWidgets import QApplication
        self._app = QApplication.instance() or QApplication([])
        self._tabs = []

    def tearDown(self):
        for tab in self._tabs:
            try:
                tab.deleteLater()
            except RuntimeError:
                pass
        self._app.processEvents()
        super().tearDown()

    def _tab(self, name):
        from desktop.tabs.inventory_tab import InventoryTab
        user = dict(self.q("SELECT * FROM users WHERE id=?", self.ids[name])[0])
        tab = InventoryTab(self._api(name), user, self._db_path, lambda: {})
        tab.refresh()
        self._tabs.append(tab)
        return tab

    def test_till_owner_saving_a_buying_price_reports_the_fixed_sales(self):
        from PyQt5.QtWidgets import QDialog, QMessageBox
        rice = self.uncosted_product()
        self.sell(self.owner, rice, 2, 150, "r1")
        tab = self._tab("owner")
        shown = []

        class FakeDlg:
            def __init__(self, *a, **k):
                pass

            def exec_(self):
                return QDialog.Accepted

            def data(self):
                return {"cost_price": 100}

            def photo_source(self):
                return ""

            def photo_cleared(self):
                return False

        with patch("desktop.tabs.inventory_tab._ProdDlg", FakeDlg), \
                patch("desktop.utils.quiet_ui.action_ok", lambda _parent, message: shown.append(message)), \
                patch.object(QMessageBox, "information", lambda *a, **k: shown.append(a[2])), \
                patch.object(QMessageBox, "question", lambda *a, **k: shown.append("ASKED") or QMessageBox.No):
            tab._edit(rice)
        self.assertTrue(any("Updated profit on 1 past sale" in str(text) for text in shown), shown)
        self.assertNotIn("ASKED", shown)  # nothing left to offer
        self.assertEqual(self.fin()["uncosted_lines"], 0)

    def test_till_offers_the_fix_for_stock_without_a_cost_basis(self):
        from PyQt5.QtWidgets import QMessageBox
        rice = self.uncosted_product(stock=5)
        sup = self.supplier()
        self.owner.receive_delivery(sup, [{"product_id": rice, "quantity": 5, "unit_cost": 80}], client_token="d1")
        self.sell(self.owner, rice, 8, 150, "two")
        tab = self._tab("owner")
        asked, shown = [], []
        with patch.object(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.Yes), \
                patch("desktop.utils.quiet_ui.action_ok", lambda _parent, message: shown.append(message)), \
                patch.object(QMessageBox, "information", lambda *a, **k: shown.append(a[2])):
            tab._offer_cost_fix(rice)
        self.assertTrue(asked and "3 units" in asked[0] and "80.00" in asked[0], asked)
        self.assertIn("Updated profit on 1 past sale", shown[0])
        self.assertEqual(self.fin()["cogs"], 640.0)

    def test_cashier_is_not_offered_the_cost_fix(self):
        from PyQt5.QtWidgets import QMessageBox
        rice = self.uncosted_product()
        self.sell(self.owner, rice, 2, 150, "r1")
        tab = self._tab("mercy")
        with patch.object(QMessageBox, "question", side_effect=AssertionError("cashier asked")):
            tab._offer_cost_fix(rice)


if __name__ == "__main__":
    unittest.main()
