"""A cashier who may change selling prices can reach the control and use it (3.1.111).

Report (Edmus, 12 Dec 2026): Mercy (cashier) had the Inventory tab, View
inventory, "Change a selling price without waiting for approval" and "Set a
selling price on one delivery batch", with "Edit product details" on Request
approval. The product list had no Edit button and the Product window had no
"Edit product details" button.

Cause: choosing Request approval for an activity the person does not already
hold REMOVES the standing right (apply_mode_change: "Request approval adds
nothing"). The web and the till drew the Edit control from that list of held
rights, so a Request person never saw it, although update_product and
hold_update were written to take their edits (price saved at once, the rest
queued for an administrator). A person who held only inventory.direct_price
had no way in at all: update_product refused with "You cannot change this
product."

Fix: product_edit_level() says full / request / price / none; both screens use
it; update_product lets the price alone through for a direct_price holder.
Nothing else is loosened: names, codes, buying price, stock, removal and photos
stay with the rights that guarded them.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_APP = None


def _app():
    global _APP
    from PyQt5.QtWidgets import QApplication
    _APP = QApplication.instance() or QApplication([])
    return _APP


INVENTORY_TABS = '["dashboard","sales","receipts","consumption","inventory"]'


class _Base(unittest.TestCase):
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
        for name, role in (("admin", "admin"), ("mercy", "cashier"), ("plain", "cashier"),
                           ("viewer", "viewer"), ("mgr", "manager")):
            db.execute(
                "INSERT INTO users (username, password_hash, role, full_name, is_active, tab_permissions) "
                "VALUES (?,?,?,?,1,?)",
                (name, ac._hash_pw(name + "-pass"), role, name.title(), INVENTORY_TABS),
            )
        db.commit()
        self.ids = {r["username"]: r["id"] for r in db.execute("SELECT id, username FROM users").fetchall()}
        db.close()
        admin = self._api("admin")
        made = admin.create_product({"name": "Maize Flour", "sku": "MF-1", "price": 100, "cost_price": 60,
                                     "stock": 10, "unit": "pcs", "min_stock": 3})
        self.pid = made["id"]

    def tearDown(self):
        for item in self._patches:
            item.stop()
        self._env.stop()
        self._tmp.cleanup()
        self.ac._SCHEMA_READY = False

    def _api(self, name):
        api = self.ac.APIClient()
        api._user_id = self.ids[name]
        api._username = name
        api._role = {"admin": "admin", "mercy": "cashier", "plain": "cashier", "viewer": "viewer",
                     "mgr": "manager"}[name]
        return api

    def _user(self, name):
        db = self.ac._db()
        try:
            return dict(db.execute("SELECT * FROM users WHERE id=?", (self.ids[name],)).fetchone())
        finally:
            db.close()

    def _set(self, name, *, grants=(), denials=(), modes=None):
        db = self.ac._db()
        db.execute(
            "UPDATE users SET permission_grants=?, permission_denials=?, permission_modes=? WHERE id=?",
            (json.dumps(sorted(grants)), json.dumps(sorted(denials)), json.dumps(modes or {}), self.ids[name]),
        )
        db.commit()
        db.close()

    def _mercy(self):
        """Exactly what Users & Access saved for Mercy on Edmus."""
        from desktop.utils.capability_modes import apply_mode_change
        grants, denials, modes = [], [], {}
        for action, mode in (
            ("inventory.view", "direct"),
            ("inventory.direct_price", "direct"),
            ("inventory.batch_price", "direct"),
            ("inventory.edit_info", "request"),
        ):
            out = apply_mode_change("cashier", grants, denials, modes, action, mode)
            grants, denials, modes = out["permission_grants"], out["permission_denials"], out["permission_modes"]
        self._set("mercy", grants=grants, denials=denials, modes=modes)

    def _product(self):
        db = self.ac._db()
        try:
            return dict(db.execute("SELECT * FROM products WHERE id=?", (self.pid,)).fetchone())
        finally:
            db.close()

    def _pending(self):
        db = self.ac._db()
        try:
            return db.execute("SELECT COUNT(*) FROM cc_approvals WHERE status='pending'").fetchone()[0]
        except Exception:
            return 0
        finally:
            db.close()


class ProductEditLevelTests(_Base):
    def test_request_mode_cashier_gets_the_edit_control(self):
        from backend.product_requests import product_edit_level
        self._mercy()
        user = self._user("mercy")
        # The cause: Request removes the held right, so the old check said no.
        from desktop.utils.security import effective_actions
        self.assertNotIn("inventory.edit_info", effective_actions(user))
        self.assertEqual(product_edit_level(user), "request")

    def test_direct_price_alone_is_price_only(self):
        from backend.product_requests import product_edit_level
        self._set("plain", grants=["inventory.direct_price", "inventory.view"])
        self.assertEqual(product_edit_level(self._user("plain")), "price")

    def test_full_editor_and_nobody_and_viewer(self):
        from backend.product_requests import product_edit_level
        self.assertEqual(product_edit_level(self._user("admin")), "full")
        self.assertEqual(product_edit_level(self._user("mgr")), "full")
        self.assertEqual(product_edit_level(self._user("plain")), "")
        self.assertEqual(product_edit_level(self._user("viewer")), "")
        self._set("viewer", grants=["inventory.direct_price"])
        self.assertEqual(product_edit_level(self._user("viewer")), "")

    def test_denied_edit_info_with_price_right_is_price_only(self):
        from backend.product_requests import product_edit_level
        self._set("mgr", denials=["inventory.edit_info"], grants=["inventory.direct_price"])
        self.assertEqual(product_edit_level(self._user("mgr")), "price")


class SellingPriceWriteTests(_Base):
    def test_request_mode_cashier_price_saves_at_once(self):
        self._mercy()
        res = self._api("mercy").update_product(self.pid, {"price": 120})
        self.assertTrue(res.get("success"), res)
        self.assertFalse(res.get("pending_approval"))
        self.assertEqual(self._product()["price"], 120)
        self.assertEqual(self._pending(), 0)

    def test_request_mode_cashier_full_form_with_unchanged_fields(self):
        self._mercy()
        p = self._product()
        form = {"name": p["name"], "sku": p["sku"], "barcode": p["barcode"] or "", "category": p["category"] or "",
                "price": 135, "unit": p["unit"], "min_stock": p["min_stock"], "allow_decimal_qty": p["allow_decimal_qty"]}
        res = self._api("mercy").update_product(self.pid, form)
        self.assertTrue(res.get("success"), res)
        self.assertEqual(self._product()["price"], 135)
        self.assertEqual(self._pending(), 0)

    def test_request_mode_cashier_other_fields_wait(self):
        self._mercy()
        res = self._api("mercy").update_product(self.pid, {"name": "Renamed", "cost_price": 1, "price": 150})
        self.assertTrue(res.get("pending_approval"), res)
        after = self._product()
        self.assertEqual(after["price"], 150)
        self.assertEqual(after["name"], "Maize Flour")
        self.assertEqual(after["cost_price"], 60)
        self.assertEqual(self._pending(), 1)

    def test_price_only_cashier_changes_the_price_and_nothing_else(self):
        self._set("plain", grants=["inventory.direct_price", "inventory.view"])
        api = self._api("plain")
        res = api.update_product(self.pid, {"price": 111})
        self.assertTrue(res.get("success"), res)
        self.assertEqual(self._product()["price"], 111)
        before = self._product()
        for body in ({"price": 5, "name": "X"}, {"price": 5, "cost_price": 1}, {"price": 5, "sku": "ZZ"},
                     {"price": 5, "unit": "kg"}, {"price": 5, "min_stock": 99}, {"price": 5, "is_active": 0},
                     {"name": "Only a name"}, {"price": 5, "stock": 500}):
            out = api.update_product(self.pid, dict(body))
            self.assertFalse(out.get("success"), (body, out))
            self.assertIn(out.get("status"), (400, 403), (body, out))
        after = self._product()
        for key in ("name", "sku", "cost_price", "unit", "min_stock", "is_active", "stock", "price"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(self._pending(), 0)

    def test_price_only_form_with_unchanged_fields_is_fine(self):
        self._set("plain", grants=["inventory.direct_price"])
        p = self._product()
        res = self._api("plain").update_product(self.pid, {
            "name": p["name"], "sku": p["sku"], "price": 99, "unit": p["unit"], "min_stock": p["min_stock"]})
        self.assertTrue(res.get("success"), res)
        self.assertEqual(self._product()["price"], 99)

    def test_negative_price_refused(self):
        self._set("plain", grants=["inventory.direct_price"])
        self.assertFalse(self._api("plain").update_product(self.pid, {"price": -4}).get("success"))
        self.assertEqual(self._product()["price"], 100)

    def test_no_rights_still_refused(self):
        res = self._api("plain").update_product(self.pid, {"price": 1})
        self.assertEqual(res.get("status"), 403)
        self.assertEqual(self._product()["price"], 100)

    def test_viewer_still_refused_even_with_the_price_right(self):
        self._set("viewer", grants=["inventory.direct_price"])
        self.assertEqual(self._api("viewer").update_product(self.pid, {"price": 1}).get("status"), 403)
        self.assertEqual(self._product()["price"], 100)

    def test_hidden_inventory_tab_still_blocks(self):
        self._set("plain", grants=["inventory.direct_price"])
        db = self.ac._db()
        db.execute("UPDATE users SET tab_permissions=? WHERE id=?", ('["dashboard","sales"]', self.ids["plain"]))
        db.commit()
        db.close()
        out = self._api("plain").update_product(self.pid, {"price": 1})
        self.assertEqual(out.get("status"), 403)
        self.assertEqual(self._product()["price"], 100)

    def test_stock_adjust_and_delete_stay_blocked_for_the_cashier(self):
        self._mercy()
        api = self._api("mercy")
        self.assertFalse(api.adjust_stock(self.pid, 99, "x").get("success"))
        self.assertFalse(api.delete_product(self.pid).get("success"))
        self.assertEqual(self._product()["stock"], 10)
        self.assertEqual(self._product()["is_active"], 1)
        # Taking a product out of the list through the edit form needs the delete right too.
        out = api.update_product(self.pid, {"is_active": 0})
        self.assertFalse(out.get("success") and not out.get("pending_approval"), out)
        self.assertEqual(self._product()["is_active"], 1)

    def test_price_change_is_audited(self):
        self._mercy()
        self._api("mercy").update_product(self.pid, {"price": 123})
        db = self.ac._db()
        row = db.execute("SELECT details FROM audit_log WHERE action='UPDATE_PRODUCT' ORDER BY id DESC LIMIT 1").fetchone()
        db.close()
        self.assertIsNotNone(row)
        self.assertIn("price", row[0])

    def test_batch_price_right_is_untouched(self):
        self._mercy()
        from desktop.utils.security import has_permission
        self.assertTrue(has_permission(self._user("mercy"), "inventory.batch_price"))


class WebPayloadTests(_Base):
    def setUp(self):
        super().setUp()
        import backend.app as appmod
        appmod.DB_PATH = self._db_path
        self.client = appmod.app.test_client()

    def _headers(self, name):
        r = self.client.post("/api/auth/login", json={"username": name, "password": name + "-pass"})
        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        return {"Authorization": "Bearer " + body["token"]}, body["user"]

    def test_login_and_me_carry_the_edit_level(self):
        self._mercy()
        headers, user = self._headers("mercy")
        self.assertEqual(user["product_edit"], "request")
        me = self.client.get("/api/auth/me", headers=headers).get_json()
        self.assertEqual(me["product_edit"], "request")
        self._set("plain", grants=["inventory.direct_price"])
        _, user = self._headers("plain")
        self.assertEqual(user["product_edit"], "price")
        _, user = self._headers("admin")
        self.assertEqual(user["product_edit"], "full")

    def test_put_product_price_over_http(self):
        self._mercy()
        headers, _ = self._headers("mercy")
        res = self.client.put("/api/products/%d" % self.pid, json={"price": 177}, headers=headers)
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(self._product()["price"], 177)
        res = self.client.put("/api/products/%d" % self.pid, json={"price": 178, "name": "Nope"}, headers=headers)
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertTrue(res.get_json().get("pending_approval"))
        self.assertEqual(self._product()["name"], "Maize Flour")
        self.assertEqual(self._product()["price"], 178)

    def test_put_product_price_only_over_http(self):
        self._set("plain", grants=["inventory.direct_price"])
        headers, _ = self._headers("plain")
        res = self.client.put("/api/products/%d" % self.pid, json={"price": 155}, headers=headers)
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(self._product()["price"], 155)
        res = self.client.put("/api/products/%d" % self.pid, json={"price": 1, "cost_price": 1}, headers=headers)
        self.assertEqual(res.status_code, 403, res.get_json())
        self.assertEqual(self._product()["cost_price"], 60)
        self.assertEqual(self._product()["price"], 155)
        res = self.client.delete("/api/products/%d" % self.pid, headers=headers)
        self.assertEqual(res.status_code, 403)


class TillInventoryTabTests(_Base):
    def tearDown(self):
        for tab in getattr(self, '_tabs', []):
            try:
                tab.deleteLater()
            except RuntimeError:
                pass
        if _APP is not None:
            _APP.processEvents()
        super().tearDown()

    def _tab(self, name):
        _app()
        from desktop.tabs.inventory_tab import InventoryTab
        user = self._user(name)
        tab = InventoryTab(self._api(name), user, self._db_path, lambda: {})
        tab.refresh()
        self._tabs = getattr(self, '_tabs', []) + [tab]
        return tab

    def _row_menu_labels(self, tab):
        from PyQt5.QtWidgets import QMenu
        labels = []
        with patch.object(QMenu, "exec_", lambda self_, *a, **k: labels.extend(
                a.text() for a in self_.actions() if a.text())):
            tab._open_row_menu(self.pid, *tab._row_perms, tab._tbl.viewport())
        return labels

    def test_request_cashier_sees_edit_in_the_row_menu(self):
        self._mercy()
        tab = self._tab("mercy")
        self.assertEqual(tab._edit_level, "request")
        self.assertIn("Edit product", self._row_menu_labels(tab))
        self.assertNotIn("Remove", self._row_menu_labels(tab))

    def test_price_only_cashier_sees_change_selling_price(self):
        self._set("plain", grants=["inventory.direct_price", "inventory.view"])
        tab = self._tab("plain")
        self.assertEqual(tab._edit_level, "price")
        labels = self._row_menu_labels(tab)
        self.assertIn("Change selling price", labels)
        self.assertNotIn("Remove", labels)

    def test_cashier_without_the_right_has_no_edit(self):
        self._set("plain", grants=["inventory.view"])
        tab = self._tab("plain")
        self.assertEqual(tab._edit_level, "")
        self.assertNotIn("Edit product", self._row_menu_labels(tab))
        self.assertNotIn("Change selling price", self._row_menu_labels(tab))

    def test_dialog_levels(self):
        self._mercy()
        _app()
        from desktop.tabs.inventory_tab import _ProdDlg
        p = self._product()
        price = _ProdDlg(None, p, role="cashier", user=self._user("mercy"), edit_level="price")
        self.assertFalse(price.name.isEnabled())
        self.assertFalse(price.cost.isEnabled())
        self.assertTrue(price.price.isEnabled())
        price.price.setValue(140)
        self.assertEqual(price.data(), {"price": 140})
        req = _ProdDlg(None, p, role="cashier", user=self._user("mercy"), edit_level="request")
        self.assertTrue(req.name.isEnabled())
        self.assertIn("name", req.data())
        full = _ProdDlg(None, p, role="admin", user=self._user("admin"))
        self.assertTrue(full.name.isEnabled())

    def test_till_dialog_price_saves_through_the_api(self):
        self._set("plain", grants=["inventory.direct_price"])
        _app()
        from desktop.tabs.inventory_tab import _ProdDlg
        dlg = _ProdDlg(None, self._product(), role="cashier", user=self._user("plain"), edit_level="price")
        dlg.price.setValue(188)
        res = self._api("plain").update_product(self.pid, dlg.data())
        self.assertTrue(res.get("success"), res)
        self.assertEqual(self._product()["price"], 188)


class RoleNameVersusOwnRightsTests(_Base):
    """3.1.111 sweep: a person's own grants and denials decide, not the role name."""

    def _sale(self):
        admin = self._api("admin")
        res = admin.create_sale({
            "items": [{"product_id": self.pid, "quantity": 1, "unit_price": 100, "discount": 0}],
            "subtotal": 100, "discount": 0, "tax": 0, "total": 100,
            "payment_method": "Cash", "amount_paid": 100, "change_amount": 0,
        })
        sid = res.get("id") or res.get("sale_id")
        self.assertTrue(sid, res)
        return sid

    def test_void_follows_the_grant_and_the_denial(self):
        sid = self._sale()
        # A cashier with no void right is refused outright.
        out = self._api("plain").void_sale(sid, "mistake")
        self.assertIn("Insufficient permissions", out.get("error", ""))
        # Granted: she is not refused for her role. Anyone but the Super Admin still needs a PIN.
        self._set("plain", grants=["sales.void"])
        out = self._api("plain").void_sale(sid, "mistake")
        self.assertNotIn("Insufficient permissions", out.get("error", ""), out)
        self.assertFalse(out.get("success"), out)
        # A manager whose void right was taken away is refused, not waved through.
        self._set("mgr", denials=["sales.void"])
        out = self._api("mgr").void_sale(sid, "mistake")
        self.assertIn("Insufficient permissions", out.get("error", ""))

    def test_cancel_invoice_follows_the_right(self):
        self.assertIn("Insufficient", self._api("mgr").cancel_invoice(1, "x").get("error", ""))
        self._set("mgr", grants=["debt.cancel"])
        self.assertNotIn("Insufficient", self._api("mgr").cancel_invoice(1, "x").get("error", ""))
        self._set("admin", denials=["debt.cancel"])
        self.assertIn("Insufficient", self._api("admin").cancel_invoice(1, "x").get("error", ""))

    def test_supplier_delivery_correction_follows_the_right(self):
        db = self.ac._db()
        try:
            out = self._api("mgr")._stock_reduce_authorized(db, "", "correct_receipt")
            self.assertIn("Only an administrator", out["error"])
            self._set("mgr", grants=["supplier.manage"])
            out = self._api("mgr")._stock_reduce_authorized(db, "", "correct_receipt")
            self.assertNotIn("Only an administrator", (out or {}).get("error", ""))
        finally:
            db.close()

    def test_request_mode_activities_are_listed_and_work(self):
        from desktop.utils.capability_modes import requested_actions
        self._mercy()
        self.assertEqual(requested_actions(self._user("mercy")), ["inventory.edit_info"])
        from desktop.utils.capability_modes import apply_mode_change
        out = apply_mode_change("cashier", [], [], {}, "inventory.create", "request")
        self._set("plain", grants=out["permission_grants"], denials=out["permission_denials"], modes=out["permission_modes"])
        self.assertIn("inventory.create", requested_actions(self._user("plain")))
        before = self._count()
        res = self._api("plain").create_product({"name": "Asked For", "price": 5})
        self.assertTrue(res.get("pending_approval"), res)
        self.assertEqual(self._count(), before)
        self.assertEqual(requested_actions(self._user("admin")), [])
        self.assertEqual(requested_actions(self._user("viewer")), [])

    def _count(self):
        db = self.ac._db()
        try:
            return db.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        finally:
            db.close()

    def test_login_payload_lists_request_modes(self):
        import backend.app as appmod
        appmod.DB_PATH = self._db_path
        client = appmod.app.test_client()
        self._mercy()
        res = client.post("/api/auth/login", json={"username": "mercy", "password": "mercy-pass"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["user"]["request_modes"], ["inventory.edit_info"])
        token = res.get_json()["token"]
        me = client.get("/api/auth/me", headers={"Authorization": "Bearer " + token}).get_json()
        self.assertEqual(me["request_modes"], ["inventory.edit_info"])
        # Tabs and rights still come through as before.
        self.assertIn("inventory", me["tab_permissions"])
        self.assertIn("inventory.direct_price", me["effective_permissions"])
        self.assertNotIn("inventory.edit_info", me["effective_permissions"])

    def test_non_grantable_rights_stay_out_of_reach(self):
        from desktop.utils.security import effective_actions, NOT_GRANTABLE
        self._set("plain", grants=["inventory.adjust_stock", "users.edit", "settings.edit", "sales.edit", "license.manage"])
        held = effective_actions(self._user("plain"))
        for action in ("inventory.adjust_stock", "users.edit", "settings.edit", "sales.edit", "license.manage"):
            self.assertIn(action, NOT_GRANTABLE)
            self.assertNotIn(action, held)
        self.assertFalse(self._api("plain").adjust_stock(self.pid, 1, "x").get("success"))
        self.assertEqual(self._product()["stock"], 10)

    def test_till_finance_reports_follow_the_right(self):
        from desktop.tabs.finance_tab import _can_see_reports
        self.assertFalse(_can_see_reports(self._user("plain")))
        self._set("plain", grants=["accounting.view_reports"])
        self.assertTrue(_can_see_reports(self._user("plain")))

    def test_return_dialog_uses_the_refund_right(self):
        import inspect
        from desktop.dialogs import return_sale_dialog, receive_stock_dialog
        from desktop.tabs import supplier_debt_panel
        self.assertIn("'sales.refund'", inspect.getsource(return_sale_dialog))
        self.assertNotIn("role in ('admin', 'superadmin', 'manager')", inspect.getsource(return_sale_dialog))
        src = inspect.getsource(receive_stock_dialog)
        self.assertIn("has_permission(held, 'supplier.manage')", src)
        self.assertIn("'supplier.pay'", inspect.getsource(supplier_debt_panel))


if __name__ == "__main__":
    unittest.main()
