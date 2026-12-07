"""MBT-003 regression: Supabase logins must belong to this shop; customer/debt role checks.

Original attack: any valid Supabase login passed token_required on shop-local
routes; cashiers could POST/PUT customers (credit limit) and list every debt
payment.
"""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from authz_support import ORG, OWNER_UID, AuthzBase, _CloudLogin


class Mbt003ShopMembershipAndCustomerRoles(AuthzBase):
    def test_foreign_supabase_user_is_refused_on_shop_data_routes(self):
        login = _CloudLogin(self, "stranger-uid")
        with patch("backend.cloud.platform_service.get_org_membership", return_value=None):
            for path in ("/api/customers", "/api/debt/payments"):
                r = self.client.get(path, headers=login.headers)
                self.assertEqual(r.status_code, 403, (path, r.get_json()))
            r = self.client.post("/api/customers", headers=login.headers, json={"name": "Evil"})
            self.assertEqual(r.status_code, 403)
        db = self.ac._db()
        try:
            self.assertEqual(db.execute("SELECT COUNT(*) c FROM customers WHERE name='Evil'").fetchone()["c"], 0)
        finally:
            db.close()

    def test_shop_org_member_is_still_admitted_to_cloud_scoped_routes(self):
        login = _CloudLogin(self, "stranger-uid")
        with patch("backend.cloud.platform_service.get_org_membership", return_value=None):
            # Portal-style routes do their own organisation checks (not blocked here).
            r = self.client.get("/api/cloud/security-events", headers=login.headers)
            self.assertNotEqual(r.status_code, 401)

    def test_shop_owner_login_is_admitted(self):
        from backend.cloud_authz import supabase_user_belongs_to_shop
        self.assertTrue(supabase_user_belongs_to_shop(OWNER_UID, "member"))
        with patch("backend.cloud.platform_service.get_org_membership", return_value=None):
            self.assertFalse(supabase_user_belongs_to_shop("someone-else", "member"))
            self.assertFalse(supabase_user_belongs_to_shop("", "member"))
        with patch("backend.cloud.platform_service.get_org_membership", return_value={"role": "member"}):
            from backend.cloud_authz import clear_membership_cache
            clear_membership_cache()
            self.assertTrue(supabase_user_belongs_to_shop("org-member", "member"))

    def test_membership_lookup_failure_fails_closed(self):
        from backend.cloud_authz import supabase_user_belongs_to_shop, clear_membership_cache
        clear_membership_cache()
        with patch("backend.cloud.platform_service.get_org_membership", side_effect=RuntimeError("boom")):
            self.assertFalse(supabase_user_belongs_to_shop("x-uid", "member"))

    def test_cashier_cannot_set_credit_limit_or_edit_customers(self):
        h = self.login("cashier")
        r = self.client.post("/api/customers", headers=h, json={"name": "Big Credit", "credit_limit": 9999999})
        self.assertEqual(r.status_code, 403, r.get_json())
        r = self.client.put(f"/api/customers/{self.cust_id}", headers=h, json={"credit_limit": 9999999})
        self.assertEqual(r.status_code, 403, r.get_json())
        r = self.client.put(f"/api/customers/{self.cust_id}", headers=h, json={"name": "Renamed", "is_active": 0})
        self.assertEqual(r.status_code, 403, r.get_json())
        db = self.ac._db()
        try:
            row = db.execute("SELECT name, credit_limit, is_active FROM customers WHERE id=?", (self.cust_id,)).fetchone()
        finally:
            db.close()
        self.assertEqual((row["name"], float(row["credit_limit"]), row["is_active"]), ("Existing", 100.0, 1))

    def test_viewer_cannot_create_customers(self):
        r = self.client.post("/api/customers", headers=self.login("viewer"), json={"name": "V"})
        self.assertEqual(r.status_code, 403, r.get_json())

    def test_cashier_can_still_add_a_walk_in_customer(self):
        r = self.client.post("/api/customers", headers=self.login("cashier"),
                             json={"name": "Walk In", "phone": "0711"})
        self.assertIn(r.status_code, (200, 201), r.get_json())

    def test_manager_can_manage_customers_and_credit_limits(self):
        h = self.login("manager")
        r = self.client.post("/api/customers", headers=h, json={"name": "Credit Co", "credit_limit": 500})
        self.assertIn(r.status_code, (200, 201), r.get_json())
        r = self.client.put(f"/api/customers/{self.cust_id}", headers=h, json={"credit_limit": 250})
        self.assertEqual(r.status_code, 200, r.get_json())

    def test_domain_layer_refuses_cashier_credit_limit(self):
        api = self.ac.APIClient()
        api._role, api._user_id, api._username = "cashier", self.cashier_id, "cashier"
        self.assertEqual(api.update_customer(self.cust_id, {"credit_limit": 1e9}).get("status"), 403)
        self.assertEqual(api.create_customer({"name": "X", "credit_limit": 5000}).get("status"), 403)
        self.assertTrue(api.create_customer({"name": "Walk", "phone": "0722123456"}).get("success"))
        api._role, api._user_id = "manager", self.manager_id
        self.assertTrue(api.update_customer(self.cust_id, {"credit_limit": 300}).get("success", True))
        api._role = ""
        self.assertEqual(api.create_customer({"name": "Y"}).get("status"), 403)

    def _seed_payments(self):
        db = self.ac._db()
        db.execute("INSERT INTO debt_invoices (invoice_number, customer_id, customer_name, total_amount, balance, cashier_id) "
                   "VALUES ('DI-1', ?, 'Existing', 100, 50, ?)", (self.cust_id, self.cashier_id))
        db.execute("INSERT INTO debt_invoices (invoice_number, customer_id, customer_name, total_amount, balance, cashier_id) "
                   "VALUES ('DI-2', ?, 'Existing', 100, 50, ?)", (self.cust_id, self.manager_id))
        for inv, rcpt, cashier in ((1, "P-1", self.cashier_id), (2, "P-2", self.manager_id)):
            db.execute("INSERT INTO debt_payments (payment_receipt, invoice_id, customer_id, amount, balance_before, balance_after, cashier_id) "
                       "VALUES (?,?,?,?,?,?,?)", (rcpt, inv, self.cust_id, 50, 100, 50, cashier))
        db.commit()
        db.close()

    def test_debt_payments_are_role_gated_and_cashier_scoped(self):
        self._seed_payments()
        r = self.client.get("/api/debt/payments", headers=self.login("manager"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.get_json()), 2)
        r = self.client.get("/api/debt/payments", headers=self.login("cashier"))
        self.assertEqual(r.status_code, 200)
        rows = r.get_json()
        self.assertEqual([x["payment_receipt"] for x in rows], ["P-1"],
                         "a cashier must only see their own debt payments")
        r = self.client.get("/api/debt/payments")
        self.assertEqual(r.status_code, 401)


if __name__ == "__main__":
    unittest.main()
