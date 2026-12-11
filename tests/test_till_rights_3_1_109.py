"""Till rights added in 3.1.109: discounts, the per-person discount cap, price
changes, removing cart lines and reprints. Two people in the same role can hold
different rights. Every role keeps its old behaviour until an admin changes it.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

NEW = ('sales.discount', 'sales.price_override', 'sales.remove_line', 'sales.reprint')
PEOPLE = (
    ("owner", "superadmin"), ("admin", "admin"), ("manager", "manager"),
    ("manager2", "manager"), ("cashier", "cashier"), ("cashier2", "cashier"),
    ("viewer", "viewer"),
)


class RoleDefaultTests(unittest.TestCase):
    def test_every_selling_role_keeps_old_behaviour(self):
        from desktop.utils.security import effective_actions
        for role in ('cashier', 'manager', 'admin', 'superadmin'):
            acts = effective_actions({'role': role, 'permission_grants': [], 'permission_denials': []})
            for action in NEW:
                self.assertIn(action, acts, (role, action))
        viewer = effective_actions({'role': 'viewer', 'permission_grants': [], 'permission_denials': []})
        self.assertIn('sales.reprint', viewer)
        self.assertNotIn('sales.discount', viewer)

    def test_new_actions_have_labels_and_a_tab(self):
        from desktop.utils.security import _ACTION_LABELS
        from desktop.utils.capability_modes import tab_for
        for action in NEW:
            self.assertIn(action, _ACTION_LABELS)
            self.assertIn(tab_for(action), ('sales', 'receipts'))

    def test_no_cap_by_default_and_never_for_superadmin(self):
        from desktop.utils.security import discount_limit_pct
        self.assertIsNone(discount_limit_pct({'role': 'cashier', 'discount_max_pct': None}))
        self.assertEqual(discount_limit_pct({'role': 'cashier', 'discount_max_pct': 10}), 10.0)
        self.assertIsNone(discount_limit_pct({'role': 'superadmin', 'discount_max_pct': 5}))

    def test_discount_denial_rules(self):
        from desktop.utils.security import discount_denial
        base = {'role': 'cashier', 'permission_grants': [], 'permission_denials': []}
        self.assertEqual(discount_denial(dict(base), 1000, 500), '')
        capped = dict(base, discount_max_pct=10)
        self.assertEqual(discount_denial(capped, 1000, 100), '')
        self.assertIn('limit', discount_denial(capped, 1000, 101))
        off = dict(base, permission_denials=['sales.discount'])
        self.assertIn('cannot give discounts', discount_denial(off, 1000, 1))
        self.assertEqual(discount_denial(off, 1000, 0), '')

    def test_mode_grant_needs_admin_and_held_right(self):
        from desktop.utils.capability_modes import mode_grant_denial
        cashier = {'role': 'cashier', 'permission_grants': [], 'permission_denials': []}
        admin = {'role': 'admin', 'permission_grants': [], 'permission_denials': []}
        owner = {'role': 'superadmin', 'permission_grants': [], 'permission_denials': []}
        self.assertTrue(mode_grant_denial(cashier, 'sales.void', 'direct'))
        self.assertEqual(mode_grant_denial(admin, 'sales.void', 'direct'), '')
        self.assertTrue(mode_grant_denial(admin, 'license.manage', 'direct'))
        self.assertEqual(mode_grant_denial(owner, 'license.manage', 'direct'), '')
        self.assertEqual(mode_grant_denial(cashier, 'sales.void', 'request'), '')
        denied_admin = dict(admin, permission_denials=['sales.discount'])
        self.assertTrue(mode_grant_denial(denied_admin, 'sales.discount', 'direct'))

    def test_cap_change_rules(self):
        from desktop.utils.security import clean_discount_cap_change
        owner = {'role': 'superadmin'}
        admin = {'role': 'admin', 'permission_grants': [], 'permission_denials': [], 'discount_max_pct': 20}
        cashier = {'role': 'cashier', 'permission_grants': [], 'permission_denials': []}
        self.assertEqual(clean_discount_cap_change(owner, 'cashier', '15')['value'], 15.0)
        self.assertIsNone(clean_discount_cap_change(owner, 'cashier', None)['value'])
        self.assertEqual(clean_discount_cap_change(owner, 'cashier', '101').get('status'), 400)
        self.assertEqual(clean_discount_cap_change(owner, 'cashier', '-1').get('status'), 400)
        self.assertEqual(clean_discount_cap_change(owner, 'cashier', 'abc').get('status'), 400)
        self.assertEqual(clean_discount_cap_change(owner, 'superadmin', '5').get('status'), 400)
        self.assertEqual(clean_discount_cap_change(cashier, 'cashier', '5').get('status'), 403)
        # A capped admin cannot hand out more than they have, or no limit at all.
        self.assertEqual(clean_discount_cap_change(admin, 'cashier', '25').get('status'), 403)
        self.assertEqual(clean_discount_cap_change(admin, 'cashier', None).get('status'), 403)
        self.assertEqual(clean_discount_cap_change(admin, 'cashier', '20')['value'], 20.0)

    def test_sync_carries_individual_rights(self):
        from backend.cloud_backup.sync_manager import ENTITY_FIELD_ALLOWLIST, ENTITY_FIELD_DENYLIST
        fields = ENTITY_FIELD_ALLOWLIST['user']
        for key in ('permission_grants', 'permission_denials', 'permission_modes', 'discount_max_pct', 'tab_permissions'):
            self.assertIn(key, fields)
        self.assertNotIn('password_hash', fields)
        self.assertIn('password_hash', ENTITY_FIELD_DENYLIST)


class ShopRightsTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db_path = os.path.join(self._tmpdir.name, "rights.db")
        for key in ("MBT_DATA_ROOT", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA"):
            os.environ[key] = self._tmpdir.name
        os.environ["MBT_TEST_INSTANCE"] = "1"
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
        for username, role in PEOPLE:
            db.execute(
                "INSERT INTO users (username, password_hash, role, full_name, is_active) VALUES (?,?,?,?,1)",
                (username, ac._hash_pw("test-pass-1"), role, username.title()),
            )
        db.commit()
        self.ids = {r["username"]: r["id"] for r in db.execute("SELECT id, username FROM users")}
        db.close()
        created = self._api("owner").create_product(
            {"name": "Sugar", "sku": "SUGAR", "price": 200, "cost_price": 100, "stock": 0})
        self.assertTrue(created.get("success"), created)
        self.pid = created["id"]
        db = ac._db()
        db.execute("UPDATE products SET stock=100 WHERE id=?", (self.pid,))
        db.commit()
        db.close()

    def tearDown(self):
        for item in self._patches:
            item.stop()
        self.ac._SCHEMA_READY = False
        self._tmpdir.cleanup()

    def _api(self, username):
        api = self.ac.APIClient()
        api._user_id = self.ids[username]
        api._username = username
        api._role = dict(PEOPLE)[username]
        return api

    def _payload(self, price=200, line_disc=0, cart_disc=0, qty=2):
        gross = price * qty
        disc = line_disc + cart_disc
        total = gross - disc
        return {
            "items": [{"product_id": self.pid, "quantity": qty, "unit_price": price,
                       "discount": line_disc, "total": gross - line_disc}],
            "subtotal": gross, "discount": disc, "tax": 0, "total": total,
            "payment_method": "Cash", "amount_paid": total,
        }

    def _user(self, username):
        db = self.ac._db()
        try:
            return dict(db.execute("SELECT * FROM users WHERE id=?", (self.ids[username],)).fetchone())
        finally:
            db.close()

    def _sales(self):
        db = self.ac._db()
        try:
            return db.execute("SELECT COUNT(*) FROM sales").fetchone()[0]
        finally:
            db.close()

    def test_column_added_and_defaults_to_no_cap(self):
        self.assertIn('discount_max_pct', self._user('cashier'))
        self.assertIsNone(self._user('cashier')['discount_max_pct'])

    def test_default_cashier_still_discounts_and_changes_price(self):
        res = self._api("cashier").create_sale(self._payload(line_disc=50, cart_disc=20))
        self.assertTrue(res.get("success"), res)
        res = self._api("cashier").create_sale(self._payload(price=150))
        self.assertTrue(res.get("success"), res)

    def test_two_cashiers_hold_different_rights(self):
        owner = self._api("owner")
        saved = owner.update_user(self.ids["cashier"], {"permission_override": [
            {"action": "sales.discount", "state": "off"},
            {"action": "sales.price_override", "state": "off"},
        ]})
        self.assertTrue(saved.get("success"), saved)
        before = self._sales()
        refused = self._api("cashier").create_sale(self._payload(line_disc=10))
        self.assertIn("cannot give discounts", refused.get("error", ""))
        refused = self._api("cashier").create_sale(self._payload(price=1))
        self.assertIn("cannot change the price", refused.get("error", ""))
        self.assertEqual(self._sales(), before)
        # Same role, untouched account.
        ok = self._api("cashier2").create_sale(self._payload(price=1, line_disc=1))
        self.assertTrue(ok.get("success"), ok)
        # Shelf price with no discount still sells for the restricted cashier.
        ok = self._api("cashier").create_sale(self._payload())
        self.assertTrue(ok.get("success"), ok)

    def test_cap_is_per_person_and_enforced_on_till(self):
        owner = self._api("owner")
        self.assertTrue(owner.update_user(self.ids["manager"], {"discount_max_pct": "10"}).get("success"))
        self.assertEqual(self._user("manager")["discount_max_pct"], 10.0)
        refused = self._api("manager").create_sale(self._payload(cart_disc=41))  # 41 of 400
        self.assertIn("limit is 10%", refused.get("error", ""))
        ok = self._api("manager").create_sale(self._payload(line_disc=20, cart_disc=20))
        self.assertTrue(ok.get("success"), ok)
        ok = self._api("manager2").create_sale(self._payload(cart_disc=200))
        self.assertTrue(ok.get("success"), ok)
        # Back to no limit.
        self.assertTrue(owner.update_user(self.ids["manager"], {"discount_max_pct": None}).get("success"))
        ok = self._api("manager").create_sale(self._payload(cart_disc=200))
        self.assertTrue(ok.get("success"), ok)

    def test_escalation_attempts_on_till(self):
        # Nobody changes their own cap.
        res = self._api("admin").update_user(self.ids["admin"], {"discount_max_pct": None})
        self.assertIn("own", res.get("error", ""))
        # A cashier or manager cannot set caps or modes for anyone.
        res = self._api("cashier").update_user(self.ids["cashier2"], {"discount_max_pct": 50})
        self.assertTrue(res.get("error"))
        res = self._api("manager").update_user(self.ids["cashier"], {"permission_modes": {"sales.void": "direct"}})
        self.assertTrue(res.get("error"))
        self.assertNotIn("sales.void", json.loads(self._user("cashier")["permission_grants"] or "[]"))
        # A capped admin cannot give a cashier more than their own cap.
        owner = self._api("owner")
        self.assertTrue(owner.update_user(self.ids["admin"], {"discount_max_pct": 5}).get("success"))
        res = self._api("admin").update_user(self.ids["cashier"], {"discount_max_pct": 50})
        self.assertEqual(res.get("status"), 403)
        # An admin denied a right cannot hand it out as a Direct mode.
        owner.update_user(self.ids["admin"], {"permission_override": {"action": "sales.void", "state": "off"}})
        res = self._api("admin").update_user(self.ids["cashier"], {"permission_modes": {"sales.void": "direct"}})
        self.assertEqual(res.get("status"), 403)
        # The owner cannot be capped or locked out.
        res = self._api("admin").update_user(self.ids["owner"], {"discount_max_pct": 1})
        self.assertTrue(res.get("error"))
        self.assertIsNone(self._user("owner")["discount_max_pct"])

    def test_permission_changes_are_audited(self):
        owner = self._api("owner")
        owner.update_user(self.ids["cashier"], {"discount_max_pct": 7})
        owner.update_user(self.ids["cashier"], {"permission_override": {"action": "sales.reprint", "state": "off"}})
        db = self.ac._db()
        try:
            rows = [r[0] for r in db.execute(
                "SELECT details FROM audit_log WHERE action='UPDATE_USER' ORDER BY id").fetchall()]
        finally:
            db.close()
        joined = " | ".join(str(r) for r in rows)
        self.assertIn("discount limit", joined)
        self.assertIn("override sales.reprint off", joined)

    def test_reprint_right(self):
        sale = self._api("cashier").create_sale(self._payload())
        self.assertTrue(sale.get("success"), sale)
        self._api("owner").update_user(self.ids["cashier"], {"permission_override": {"action": "sales.reprint", "state": "off"}})
        res = self._api("cashier").print_sale_document(sale["sale_id"], automatic=False, reprint=True)
        self.assertIn("cannot reprint", res.get("error", ""))
        res = self._api("cashier2")._reprint_refused()
        self.assertEqual(res, {})

    def _web(self):
        import backend.app as appmod
        appmod.DB_PATH = self._db_path
        appmod.init_db()
        return appmod.app.test_client()

    def _login(self, client, username):
        logged = client.post("/api/auth/login", json={"username": username, "password": "test-pass-1"})
        self.assertEqual(logged.status_code, 200, logged.get_json())
        body = logged.get_json()
        return {"Authorization": "Bearer " + body["token"]}, body["user"]

    def test_web_enforces_the_same_rights(self):
        client = self._web()
        owner_h, _ = self._login(client, "owner")
        r = client.put(f"/api/users/{self.ids['cashier']}", json={"discount_max_pct": 10}, headers=owner_h)
        self.assertEqual(r.status_code, 200, r.get_json())
        r = client.put(f"/api/users/{self.ids['cashier']}", json={"permission_override": {"action": "sales.price_override", "state": "off"}}, headers=owner_h)
        self.assertEqual(r.status_code, 200, r.get_json())
        listed = {u["username"]: u for u in client.get("/api/users", headers=owner_h).get_json()}
        self.assertEqual(listed["cashier"]["discount_max_pct"], 10.0)
        self.assertIsNone(listed["cashier2"]["discount_max_pct"])

        cash_h, me = self._login(client, "cashier")
        self.assertEqual(me.get("discount_max_pct"), 10.0)
        self.assertNotIn("sales.price_override", me["effective_permissions"])
        r = client.post("/api/sales", json=self._payload(cart_disc=100), headers=cash_h)
        self.assertEqual(r.status_code, 403, r.get_json())
        self.assertIn("limit", r.get_json()["error"])
        r = client.post("/api/sales", json=self._payload(price=120), headers=cash_h)
        self.assertEqual(r.status_code, 403, r.get_json())
        r = client.post("/api/sales", json=self._payload(cart_disc=40), headers=cash_h)
        self.assertEqual(r.status_code, 200, r.get_json())
        # Escalation through the web API.
        r = client.put(f"/api/users/{self.ids['cashier2']}", json={"discount_max_pct": 90}, headers=cash_h)
        self.assertEqual(r.status_code, 403)
        mgr_h, _ = self._login(client, "manager")
        r = client.put(f"/api/users/{self.ids['cashier']}", json={"permission_modes": {"sales.void": "direct"}}, headers=mgr_h)
        self.assertEqual(r.status_code, 403)
        admin_h, _ = self._login(client, "admin")
        r = client.put(f"/api/users/{self.ids['admin']}", json={"discount_max_pct": None}, headers=admin_h)
        self.assertEqual(r.status_code, 400)
        r = client.put(f"/api/users/{self.ids['cashier']}", json={"permission_modes": {"license.manage": "direct"}}, headers=admin_h)
        self.assertEqual(r.status_code, 403)

    def test_web_reprint_refused_when_switched_off(self):
        client = self._web()
        owner_h, _ = self._login(client, "owner")
        sale = self._api("cashier").create_sale(self._payload())
        client.put(f"/api/users/{self.ids['cashier']}", json={"permission_override": {"action": "sales.reprint", "state": "off"}}, headers=owner_h)
        cash_h, _ = self._login(client, "cashier")
        r = client.post(f"/api/sales/{sale['sale_id']}/document/print", json={"automatic": False, "reprint": True}, headers=cash_h)
        self.assertEqual(r.status_code, 403)


class SalesTabGateTests(ShopRightsTests):
    """The till screen keeps every button; a switched-off right explains itself."""

    def setUp(self):
        super().setUp()
        import backend.mpesa_service as ms
        if hasattr(ms, 'get_db_path'):
            p = patch('backend.mpesa_service.get_db_path', return_value=self._db_path)
            p.start()
            self._patches.append(p)

    def _tab(self, username):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PyQt5.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])
        from desktop.tabs.sales_tab import SalesTab
        api = self._api(username)
        tab = SalesTab(api, {'id': self.ids[username], 'username': username,
                             'role': dict(PEOPLE)[username], 'full_name': username},
                       self._db_path, lambda: {})
        tab.cart = [{'product_id': self.pid, 'product_name': 'Sugar', 'sku': 'SUGAR',
                     'quantity': 2, 'unit_price': 200.0, 'discount': 0.0, 'total': 400.0, 'unit': 'pcs'}]
        tab._refresh_cart()
        self.warned = []
        tab._refuse = lambda msg: self.warned.append(msg)
        return tab

    def test_default_cashier_unchanged(self):
        tab = self._tab('cashier')
        tab._set_line_disc(0, 50)
        self.assertEqual(tab.cart[0]['discount'], 50.0)
        tab._set_line_price(0, 180)
        self.assertEqual(tab.cart[0]['unit_price'], 180.0)
        tab._rm(0)
        self.assertEqual(tab.cart, [])
        self.assertEqual(self.warned, [])

    def test_switched_off_rights_refuse_but_keep_the_cart(self):
        owner = self._api('owner')
        owner.update_user(self.ids['cashier'], {'permission_override': [
            {'action': a, 'state': 'off'} for a in ('sales.discount', 'sales.price_override', 'sales.remove_line', 'sales.reprint')
        ]})
        tab = self._tab('cashier')
        tab._set_line_disc(0, 50)
        self.assertEqual(tab.cart[0]['discount'], 0.0)
        tab._set_line_price(0, 1)
        self.assertEqual(tab.cart[0]['unit_price'], 200.0)
        tab._rm(0)
        self.assertEqual(len(tab.cart), 1)
        tab._clear()
        self.assertEqual(len(tab.cart), 1)
        tab._reprint_receipt()
        self.assertEqual(len(self.warned), 5, self.warned)
        # Hold still parks the cart: it is saved first, so nothing is lost.
        tab._clear(force=True)
        self.assertEqual(tab.cart, [])
        # Every action button is still there.
        for name in ('_clr_btn', '_charge_btn'):
            self.assertIsNotNone(getattr(tab, name, None), name)

    def test_cap_clamps_line_discount(self):
        self._api('owner').update_user(self.ids['cashier'], {'discount_max_pct': 10})
        tab = self._tab('cashier')
        tab._set_line_disc(0, 100)
        self.assertEqual(tab.cart[0]['discount'], 40.0)
        self.assertEqual(len(self.warned), 1)


# Run the shop tests once, not again under the screen tests.
for _name in [n for n in dir(ShopRightsTests) if n.startswith('test_')]:
    setattr(SalesTabGateTests, _name, None)


if __name__ == "__main__":
    unittest.main()
