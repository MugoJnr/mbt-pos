"""Admin PIN or Request and bulk approve (3.1.113).

1. A fourth per-activity method, pin_or_request ("Admin PIN or Request"):
   a valid Super Admin PIN runs the action now, Send to Requests queues it,
   a wrong PIN is refused without queuing, and with no choice nothing runs or
   queues (the screen asks). Super Admin is always Direct; locked Direct stays
   locked; a viewer stays read-only.
2. Bulk approve: Approve all pending / Approve filtered run every request
   through its own single-approval path; failures are reported per item and
   never undo the others; a cashier is refused; a manager cannot approve
   Super Admin-only or admin-only requests; each approval is audited.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PIN = "246810"
TABS = '["dashboard","sales","receipts","consumption","inventory","debt","settings"]'
ROLES = {"owner": "superadmin", "admin": "admin", "mgr": "manager", "mercy": "cashier",
         "plain": "cashier", "viewer": "viewer"}
_APP = None


def _app():
    global _APP
    from PyQt5.QtWidgets import QApplication
    _APP = QApplication.instance() or QApplication([])
    return _APP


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
        for name, role in ROLES.items():
            db.execute(
                "INSERT INTO users (username, password_hash, role, full_name, is_active, tab_permissions) "
                "VALUES (?,?,?,?,1,?)",
                (name, ac._hash_pw(name + "-pass"), role, name.title(), TABS),
            )
        db.commit()
        self.ids = {r["username"]: r["id"] for r in db.execute("SELECT id, username FROM users").fetchall()}
        from desktop.utils.superadmin_pin import ensure_pin_columns, set_superadmin_user_pin
        ensure_pin_columns(db)
        self.assertTrue(set_superadmin_user_pin(db, self.ids["owner"], PIN).get("success"))
        db.commit()
        db.close()
        made = self._api("admin").create_product({
            "name": "Maize Flour", "sku": "MF-1", "price": 100, "cost_price": 60,
            "stock": 10, "unit": "pcs", "min_stock": 3,
        })
        self.pid = made["id"]
        scarce = self._api("admin").create_product({
            "name": "Maize Germ", "sku": "MG-1", "price": 50, "cost_price": 30,
            "stock": 1, "unit": "pcs", "min_stock": 0,
        })
        self.scarce = scarce["id"]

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
        api._role = ROLES[name]
        return api

    def _user(self, name):
        db = self.ac._db()
        try:
            return dict(db.execute("SELECT * FROM users WHERE id=?", (self.ids[name],)).fetchone())
        finally:
            db.close()

    def _modes(self, name, role, pairs):
        from desktop.utils.capability_modes import apply_mode_change
        grants, denials, modes = [], [], {}
        for action, mode in pairs:
            out = apply_mode_change(role, grants, denials, modes, action, mode)
            self.assertNotIn("error", out, out)
            grants, denials, modes = out["permission_grants"], out["permission_denials"], out["permission_modes"]
        db = self.ac._db()
        db.execute(
            "UPDATE users SET permission_grants=?, permission_denials=?, permission_modes=? WHERE id=?",
            (json.dumps(grants), json.dumps(denials), json.dumps(modes), self.ids[name]),
        )
        db.commit()
        db.close()

    def _scalar(self, sql, params=()):
        db = self.ac._db()
        try:
            return db.execute(sql, params).fetchone()[0]
        finally:
            db.close()

    def _product(self, pid=None):
        db = self.ac._db()
        try:
            return dict(db.execute("SELECT * FROM products WHERE id=?", (pid or self.pid,)).fetchone())
        finally:
            db.close()


class FourModesTests(_Base):
    def test_modes_tuple_and_labels(self):
        from desktop.utils.capability_modes import MODE_HELP, MODE_LABELS, MODES
        self.assertEqual(MODES, ("direct", "admin_pin", "request", "pin_or_request"))
        self.assertEqual(MODE_LABELS["pin_or_request"], "Admin PIN or Request")
        self.assertIn("Super Admin PIN", MODE_HELP["pin_or_request"])

    def test_superadmin_always_direct(self):
        from desktop.utils.capability_modes import apply_mode_change, open_activity, resolve_mode
        owner = self._api("owner")
        for action in ("inventory.create", "inventory.adjust_stock", "sales.void"):
            self.assertEqual(resolve_mode(owner, action), "direct")
        self.assertTrue(open_activity(owner, "inventory.create", {}).get("proceed"))
        self.assertIn("error", apply_mode_change("superadmin", [], [], {}, "inventory.create", "pin_or_request"))

    def test_locked_direct_still_allows_the_three_other_modes(self):
        from desktop.utils.capability_modes import apply_mode_change
        self.assertIn("error", apply_mode_change("cashier", [], [], {}, "inventory.adjust_stock", "direct"))
        for mode in ("admin_pin", "request", "pin_or_request"):
            out = apply_mode_change("cashier", [], [], {}, "inventory.adjust_stock", mode)
            self.assertNotIn("error", out, (mode, out))
        viewer = apply_mode_change("viewer", [], [], {}, "inventory.create", "pin_or_request")
        self.assertNotIn("error", viewer)
        self.assertIn("error", apply_mode_change("viewer", [], [], {}, "inventory.create", "direct"))

    def test_pin_or_request_takes_the_standing_right_like_request(self):
        from desktop.utils.capability_modes import apply_mode_change, mode_grant_denial
        out = apply_mode_change("manager", [], [], {}, "inventory.create", "pin_or_request")
        self.assertIn("inventory.create", out["permission_denials"])
        self.assertNotIn("inventory.create", out["permission_grants"])
        self.assertEqual(mode_grant_denial({"role": "manager"}, "inventory.create", "pin_or_request"), "")

    def test_listed_in_request_and_pin_or_request_modes(self):
        from desktop.utils.capability_modes import pin_or_request_actions, requested_actions
        self._modes("mgr", "manager", [("inventory.create", "pin_or_request"), ("inventory.edit_info", "request")])
        user = self._user("mgr")
        self.assertEqual(requested_actions(user), ["inventory.create", "inventory.edit_info"])
        self.assertEqual(pin_or_request_actions(user), ["inventory.create"])
        self.assertEqual(pin_or_request_actions(self._user("owner")), [])

    def test_screen_shows_four_options(self):
        from desktop.utils.capability_modes import screen_for
        self._modes("mgr", "manager", [("inventory.create", "pin_or_request")])
        screen = screen_for(self._user("mgr"))
        self.assertEqual([m["id"] for m in screen["modes"]], ["direct", "admin_pin", "request", "pin_or_request"])
        self.assertEqual(screen["pin_or_request"], 1)


class PinOrRequestRuntimeTests(_Base):
    def setUp(self):
        super().setUp()
        self._modes("mgr", "manager", [("inventory.create", "pin_or_request")])

    def _count(self, name):
        return self._scalar("SELECT COUNT(*) FROM products WHERE name=?", (name,))

    def _queued(self):
        try:
            return self._scalar("SELECT COUNT(*) FROM cc_approvals WHERE status='pending'")
        except Exception:
            return 0

    def test_no_choice_asks_and_changes_nothing(self):
        res = self._api("mgr").create_product({"name": "Beans", "price": 80})
        self.assertEqual(res.get("choice_required"), "pin_or_request", res)
        self.assertEqual(res.get("status"), 428)
        self.assertEqual(self._count("Beans"), 0)
        self.assertEqual(self._queued(), 0)

    def test_valid_pin_runs_now(self):
        res = self._api("mgr").create_product({"name": "Beans", "price": 80, "pin": PIN, "pin_username": "owner"})
        self.assertTrue(res.get("success"), res)
        self.assertFalse(res.get("pending_approval"))
        self.assertEqual(self._count("Beans"), 1)
        self.assertEqual(self._queued(), 0)

    def test_invalid_pin_refused_without_queue(self):
        res = self._api("mgr").create_product({"name": "Beans", "price": 80, "pin": "000000", "pin_username": "owner"})
        self.assertIn("error", res)
        self.assertIn(res.get("status"), (403, 429))
        self.assertFalse(res.get("choice_required"))
        self.assertEqual(self._count("Beans"), 0)
        self.assertEqual(self._queued(), 0)

    def test_send_to_requests_queues(self):
        res = self._api("mgr").create_product({"name": "Beans", "price": 80, "submit_as_request": True})
        self.assertTrue(res.get("pending_approval"), res)
        self.assertEqual(self._count("Beans"), 0)
        self.assertEqual(self._queued(), 1)

    def test_previous_pin_does_not_leak_into_next_call(self):
        api = self._api("mgr")
        self.assertTrue(api.create_product({"name": "Beans", "price": 80, "pin": PIN, "pin_username": "owner"}).get("success"))
        queued = api.create_product({"name": "Peas", "price": 90, "submit_as_request": True})
        self.assertTrue(queued.get("pending_approval"), queued)
        self.assertEqual(self._count("Peas"), 0)

    def test_saved_mode_decision_paths(self):
        from desktop.utils.capability_modes import saved_mode_decision
        self._modes("mgr", "manager", [("inventory.delete", "pin_or_request")])
        api = self._api("mgr")
        self.assertEqual(saved_mode_decision(api, "inventory.delete").get("choice_required"), "pin_or_request")
        ok = saved_mode_decision(api, "inventory.delete", PIN, "owner")
        self.assertTrue(ok.get("proceed"), ok)
        bad = saved_mode_decision(api, "inventory.delete", "111111", "owner")
        self.assertIn("error", bad)
        self.assertFalse(bad.get("queue"))
        api._capability_queue = True
        self.assertTrue(saved_mode_decision(api, "inventory.delete").get("queue"))

    def test_till_prompt_retries_with_the_choice(self):
        api = self._api("mgr")
        api._choice_prompt = lambda info: {"pin": PIN, "pin_username": "owner"}
        res = api.create_product({"name": "Lentils", "price": 70})
        self.assertTrue(res.get("success"), res)
        self.assertEqual(self._count("Lentils"), 1)
        api._choice_prompt = lambda info: {"queue": True}
        res = api.create_product({"name": "Millet", "price": 70})
        self.assertTrue(res.get("pending_approval"), res)
        api._choice_prompt = lambda info: None
        res = api.create_product({"name": "Sorghum", "price": 70})
        self.assertEqual(res.get("choice_required"), "pin_or_request")
        self.assertEqual(self._count("Sorghum"), 0)

    def test_stock_adjust_pin_or_request(self):
        self._modes("plain", "cashier", [("inventory.adjust_stock", "pin_or_request")])
        api = self._api("plain")
        res = api.adjust_stock(self.pid, 12, "Stock Count Correction")
        self.assertEqual(res.get("choice_required"), "pin_or_request", res)
        self.assertEqual(self._product()["stock"], 10)
        api._capability_queue = True
        queued = api.adjust_stock(self.pid, 12, "Stock Count Correction")
        api._capability_queue = False
        self.assertTrue(queued.get("pending_approval"), queued)
        self.assertEqual(self._product()["stock"], 10)


class WebHeaderChoiceTests(_Base):
    def test_headers_carry_pin_or_queue_choice(self):
        from flask import Flask
        from desktop.utils.capability_modes import capability_choice
        app = Flask("t")
        api = self._api("mgr")
        with app.test_request_context("/api/products", method="POST", json={"name": "x"},
                                      headers={"X-MBT-Admin-Pin": PIN, "X-MBT-Admin-Pin-User": "owner"}):
            self.assertEqual(capability_choice(api), {"pin": PIN, "pin_username": "owner", "queue": False})
        with app.test_request_context("/api/products", method="POST", json={"name": "x"},
                                      headers={"X-MBT-Capability-Choice": "request"}):
            self.assertTrue(capability_choice(api)["queue"])
        with app.test_request_context("/api/products", method="POST", json={"name": "x"}):
            self.assertEqual(capability_choice(api), {"pin": "", "pin_username": "", "queue": False})

    def test_header_pin_creates_product_once(self):
        from flask import Flask
        self._modes("mgr", "manager", [("inventory.create", "pin_or_request")])
        app = Flask("t")
        with app.test_request_context("/api/products", method="POST", json={"name": "Teff"},
                                      headers={"X-MBT-Admin-Pin": PIN, "X-MBT-Admin-Pin-User": "owner"}):
            res = self._api("mgr").create_product({"name": "Teff", "price": 10})
        self.assertTrue(res.get("success"), res)
        self.assertEqual(self._scalar("SELECT COUNT(*) FROM products WHERE name='Teff'"), 1)


class MercyStyleTests(_Base):
    def setUp(self):
        super().setUp()
        self._modes("mercy", "cashier", [
            ("inventory.view", "direct"), ("inventory.direct_price", "direct"),
            ("inventory.edit_info", "pin_or_request"),
        ])

    def test_edit_level_is_request(self):
        from backend.product_requests import product_edit_level
        self.assertEqual(product_edit_level(self._user("mercy")), "request")

    def test_price_only_saves_at_once(self):
        res = self._api("mercy").update_product(self.pid, {"price": 130})
        self.assertTrue(res.get("success"), res)
        self.assertFalse(res.get("pending_approval"))
        self.assertEqual(self._product()["price"], 130)

    def test_other_fields_ask_before_writing(self):
        res = self._api("mercy").update_product(self.pid, {"name": "Renamed", "price": 140})
        self.assertEqual(res.get("choice_required"), "pin_or_request", res)
        self.assertEqual(self._product()["price"], 100)
        self.assertEqual(self._product()["name"], "Maize Flour")

    def test_other_fields_with_pin_apply(self):
        res = self._api("mercy").update_product(self.pid, {"name": "Renamed", "price": 140, "pin": PIN, "pin_username": "owner"})
        self.assertTrue(res.get("success"), res)
        self.assertEqual(self._product()["name"], "Renamed")

    def test_other_fields_queued_and_price_saved(self):
        res = self._api("mercy").update_product(self.pid, {"name": "Renamed", "price": 140, "submit_as_request": True})
        self.assertTrue(res.get("pending_approval"), res)
        self.assertEqual(self._product()["price"], 140)
        self.assertEqual(self._product()["name"], "Maize Flour")


class BulkApproveTests(_Base):
    def _yesterday(self):
        from backend.backdate_requests import shop_today
        return (shop_today() - timedelta(days=1)).isoformat()

    def _backdate(self, name, pid, qty, price):
        api = self._api(name)
        made = api.create_backdate_request({
            "business_date": self._yesterday(), "reason": "Power was out",
            "sales": [{"payment_method": "Cash", "amount_paid": qty * price, "customer_id": None,
                       "mpesa_ref": "", "notes": "book",
                       "lines": [{"product_id": pid, "quantity": qty, "unit_price": price, "discount": 0}]}],
        })
        self.assertNotIn("error", made, made)
        sent = api.submit_backdate_request(made["id"], made.get("version"))
        self.assertNotIn("error", sent, sent)
        return made["id"]

    def _seed(self):
        self.ok_backdate = self._backdate("plain", self.pid, 2, 100)
        self.bad_backdate = self._backdate("plain", self.scarce, 5, 50)
        sale = self._api("admin").create_sale({
            "items": [{"product_id": self.pid, "quantity": 1, "price": 100}],
            "payment_method": "Cash", "total": 100, "amount_paid": 100,
        })
        self.assertTrue(sale.get("success") or sale.get("sale_id") or sale.get("id"), sale)
        sale_id = sale.get("sale_id") or sale.get("id")
        void = self._api("plain").request_sale_void(int(sale_id), "Wrong item rung up")
        self.assertNotIn("error", void, void)
        stock = self._api("plain").request_stock_adjustment(self.pid, 9, "Stock Count Correction")
        self.assertNotIn("error", stock, stock)
        change = self._api("mgr").update_product(self.pid, {"name": "Maize Flour 2kg"})
        self.assertTrue(change.get("pending_approval"), change)

    def _preview(self, name, filters=None):
        return self._api(name).preview_bulk_approve({"filters": filters or {}})

    def test_cashier_refused(self):
        self._seed()
        res = self._api("plain").bulk_approve_requests({})
        self.assertEqual(res.get("status"), 403)
        self.assertEqual(self._scalar("SELECT COUNT(*) FROM backdate_requests WHERE status='approved'"), 0)

    def test_preview_breakdown_and_high_risk(self):
        self._seed()
        prev = self._preview("owner")
        kinds = {row["type"]: row["count"] for row in prev["by_type"]}
        self.assertEqual(kinds.get("backdated_sale"), 2)
        self.assertEqual(kinds.get("void"), 1)
        self.assertEqual(kinds.get("stock_adjustment"), 1)
        self.assertEqual(kinds.get("product_change"), 1)
        self.assertIn("Backdated sales", prev["high_risk"])
        self.assertIn("Sale voids", prev["high_risk"])
        filtered = self._preview("owner", {"type": "backdated_sale"})
        self.assertEqual(filtered["total"], 2)
        self.assertLess(filtered["total"], prev["total"])

    def test_manager_cannot_reach_superadmin_or_admin_only_items(self):
        self._seed()
        prev = self._preview("mgr")
        kinds = {row["type"] for row in prev["by_type"]}
        self.assertNotIn("stock_adjustment", kinds)
        self.assertNotIn("product_change", kinds)
        db = self.ac._db()
        stock_id = db.execute("SELECT id FROM stock_adjustment_requests LIMIT 1").fetchone()[0]
        db.close()
        res = self._api("mgr").bulk_approve_requests({"items": [{"source": "stock", "id": stock_id}]})
        self.assertEqual(res["approved_count"], 0)
        self.assertEqual(res["failed_count"], 1)
        self.assertEqual(self._scalar("SELECT status FROM stock_adjustment_requests WHERE id=?", (stock_id,)), "pending")

    def test_all_pending_partial_failure_and_audit(self):
        self._seed()
        res = self._api("owner").bulk_approve_requests({})
        self.assertTrue(res.get("success"), res)
        self.assertEqual(res["total"], 5)
        self.assertEqual(res["approved_count"] + res["failed_count"], 5)
        failed_ids = {(f["source"], f["id"]) for f in res["failed"]}
        self.assertIn(("backdate", self.bad_backdate), failed_ids)
        self.assertEqual(res["failed_count"], 1, res["failed"])
        self.assertEqual(self._scalar("SELECT status FROM backdate_requests WHERE id=?", (self.ok_backdate,)), "approved")
        self.assertEqual(self._scalar("SELECT status FROM backdate_requests WHERE id=?", (self.bad_backdate,)), "submitted")
        self.assertEqual(self._scalar("SELECT COUNT(*) FROM audit_log WHERE action='BULK_APPROVE_ITEM'"), res["approved_count"])
        self.assertEqual(self._scalar("SELECT COUNT(*) FROM audit_log WHERE action='BULK_APPROVE'"), 1)

    def test_filtered_only_touches_the_filter(self):
        self._seed()
        res = self._api("owner").bulk_approve_requests({"filters": {"type": "backdated_sale"}})
        self.assertEqual(res["scope"], "filtered")
        self.assertEqual(res["total"], 2)
        self.assertEqual(self._scalar("SELECT COUNT(*) FROM stock_adjustment_requests WHERE status='pending'"), 1)
        self.assertEqual(self._scalar("SELECT COUNT(*) FROM cc_approvals WHERE status='pending'"), 2)

    def test_explicit_items_not_pending_are_reported(self):
        self._seed()
        res = self._api("owner").bulk_approve_requests({"items": [{"source": "backdate", "id": 999999}]})
        self.assertEqual(res["failed_count"], 1)
        self.assertEqual(res["approved_count"], 0)

    def test_manager_void_needs_pin(self):
        self._seed()
        res = self._api("mgr").bulk_approve_requests({"filters": {"type": "void"}})
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["failed_count"], 1)
        res = self._api("mgr").bulk_approve_requests({"filters": {"type": "void"}, "pin": PIN, "pin_username": "owner"})
        self.assertEqual(res["approved_count"], 1, res)


class QtTests(BulkApproveTests):
    # Reuse the seed helpers only; the bulk tests themselves run once above.
    test_cashier_refused = None
    test_preview_breakdown_and_high_risk = None
    test_manager_cannot_reach_superadmin_or_admin_only_items = None
    test_all_pending_partial_failure_and_audit = None
    test_filtered_only_touches_the_filter = None
    test_explicit_items_not_pending_are_reported = None
    test_manager_void_needs_pin = None

    def test_admin_tab_dropdown_has_four_modes(self):
        _app()
        from desktop.tabs.admin_tab import _CapabilityDialog
        dialog = _CapabilityDialog(None, self._user("mgr"))
        combo = next(iter(dialog._modes.values()))
        self.assertEqual([combo.itemData(i) for i in range(combo.count())],
                         ["direct", "admin_pin", "request", "pin_or_request"])
        self.assertEqual(combo.itemText(3), "Admin PIN or Request")
        dialog.deleteLater()

    def test_requests_centre_bulk_buttons(self):
        _app()
        self._seed()
        from desktop.tabs.requests_centre_dialog import RequestsCentreDialog
        owner = self._api("owner")
        dialog = RequestsCentreDialog(owner, self._user("owner"))
        self.assertTrue(dialog.approve_all_btn.isVisibleTo(dialog))
        self.assertEqual(dialog.approve_all_btn.text(), "Approve all pending (5)")
        self.assertFalse(dialog.approve_filtered_btn.isVisibleTo(dialog))
        index = dialog.kind.findData("backdated_sale")
        dialog.kind.setCurrentIndex(index)
        self.assertTrue(dialog.approve_filtered_btn.isVisibleTo(dialog))
        self.assertEqual(dialog.approve_filtered_btn.text(), "Approve filtered (2)")
        prev = owner.preview_bulk_approve({})
        text = RequestsCentreDialog.bulk_confirm_text(prev, "all")
        self.assertIn("HIGH RISK", text)
        from PyQt5.QtWidgets import QMessageBox
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes), \
                patch.object(QMessageBox, "warning") as warned, \
                patch.object(QMessageBox, "information") as informed:
            dialog._bulk_approve("filtered")
        from PyQt5.QtTest import QTest
        for _ in range(80):
            QTest.qWait(50)
            if not getattr(dialog, "_busy", False):
                break
        shown = (warned.call_args or informed.call_args)
        if shown:
            self.assertIn("Approved 1 of 2", shown[0][2])
        else:
            from desktop.utils.ui_polish import ToastNotification
            texts = " ".join(
                label.text()
                for toast in list(ToastNotification._active)
                for label in toast.findChildren(__import__("PyQt5.QtWidgets", fromlist=["QLabel"]).QLabel)
            )
            self.assertTrue("Approved" in texts or dialog.approve_all_btn.text() == "Approve all pending (4)")
        self.assertEqual(dialog.approve_all_btn.text(), "Approve all pending (4)")
        dialog._timer.stop()
        dialog.deleteLater()

    def test_requests_centre_hides_bulk_for_cashier(self):
        _app()
        from desktop.tabs.requests_centre_dialog import RequestsCentreDialog
        dialog = RequestsCentreDialog(self._api("plain"), self._user("plain"))
        self.assertFalse(dialog.approve_all_btn.isVisibleTo(dialog))
        dialog._timer.stop()
        dialog.deleteLater()

    def test_pin_or_request_dialog(self):
        _app()
        from desktop.dialogs.pin_or_request_dialog import PinOrRequestDialog
        dialog = PinOrRequestDialog(None, "Enter a PIN or send it")
        dialog._queue()
        self.assertEqual(dialog.choice, {"queue": True})
        dialog = PinOrRequestDialog(None, "x")
        dialog._use_pin()
        self.assertIsNone(dialog.choice)
        dialog.pin.setText(PIN)
        dialog.username.setText("owner")
        dialog._use_pin()
        self.assertEqual(dialog.choice, {"pin": PIN, "pin_username": "owner"})


if __name__ == "__main__":
    unittest.main()
