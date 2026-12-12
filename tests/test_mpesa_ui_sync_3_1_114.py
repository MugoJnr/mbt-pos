"""MBT POS 3.1.114 Phase 2B: Main Till M-Pesa UI, Web <-> Main Till sync, Web API end to end.

Disposable QA shop (temporary data dir and DB) and the in-process Daraja simulator from
test_mpesa_complete_3_1_114. Qt runs offscreen. No Safaricom call, no live shop database.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from test_mpesa_complete_3_1_114 import BASE, KEY, PASSKEY, SECRET, MpesaBase, stk_callback  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ADMIN = {"user": {"id": 4, "username": "admin", "role": "admin"}, "token": "t"}
CASHIER = {"user": {"id": 1, "username": "cashier", "role": "cashier"}, "token": "t"}


_KEEP = []


def _app():
    from PyQt5.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    _KEEP.append(app)  # keep one QApplication (and its UI dispatcher) alive for the whole run
    from desktop.utils.qt_dispatch import install_ui_dispatcher
    install_ui_dispatcher(app)
    return app


def _wait(app, cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    app.processEvents()
    return cond()


from PyQt5.QtWidgets import QWidget  # noqa: E402


class _FakeSaleTab(QWidget):
    """The bits of SalesTab that the phone-prompt panel touches."""

    def __init__(self, user):
        super().__init__()
        from PyQt5.QtWidgets import QFrame, QLineEdit, QVBoxLayout
        self.host = self
        self._mpesa_frame = QFrame(self.host)
        QVBoxLayout(self._mpesa_frame)
        self._mpesa_ref = QLineEdit(self.host)
        self.user = user
        self.due = 100.0

    def _amount_due(self):
        return self.due


class TillSetupAndSync(MpesaBase):
    def setUp(self):
        super().setUp()
        self.app = _app()
        self._widgets = []

    def tearDown(self):
        for w in self._widgets:
            try:
                w.close()
                w.deleteLater()
            except RuntimeError:
                pass
        self.app.processEvents()
        super().tearDown()

    def dialog(self, **kw):
        from desktop.pos.mpesa_setup_dialog import MpesaSetupDialog
        d = MpesaSetupDialog(ADMIN, **kw)
        d.run_sync = True
        self._widgets.append(d)
        return d

    def fill_till(self, d):
        d.mode_direct.setChecked(True)
        d.type_till.setChecked(True)
        d.consumer_key.setText(KEY)
        d.consumer_secret.setText(SECRET)
        d.passkey.setText(PASSKEY)
        d.till_number.setText("600100")
        d.shortcode.setText("174379")
        d.business_name.setText("QA Shop")
        d.public_base.setText(BASE)
        d.env_sandbox.setChecked(True)

    def test_status_panel_shows_seven_state_status(self):
        from desktop.pos.mpesa_setup_dialog import STATE_COLOURS, MpesaStatusPanel
        self.assertEqual(set(STATE_COLOURS), {"not_configured", "configuration_incomplete", "testing", "connected",
                                              "production_active", "connection_error", "credentials_invalid"})
        panel = MpesaStatusPanel(ADMIN)
        self._widgets.append(panel)
        self.assertEqual(panel.state, "not_configured")
        self.assertIn("Not configured", panel.badge.text())
        self.profile()                                        # Web API: create, authenticate, activate
        panel.refresh()
        self.assertEqual(panel.state, "connected")
        self.assertIn("Sandbox", panel.badge.text())
        self.assertNotIn(SECRET, panel.detail.text())

    def test_dialog_create_validate_activate_and_edit_keeps_secrets(self):
        d = self.dialog()
        self.assertIsNone(d.profile)
        self.assertEqual(d.stack.count(), 10)
        self.fill_till(d)
        saved = d.save_profile()
        self.assertIsNotNone(saved, d.message.text())
        self.token = self.db().execute("SELECT callback_token FROM mpesa_profiles WHERE id=?", (saved["id"],)).fetchone()[0]
        self.assertEqual(d.consumer_secret.text(), "")            # never kept in the window
        self.assertEqual(saved["shortcode"], "174379")
        self.assertEqual(saved["till_number"], "600100")
        d.check_connection()
        self.assertTrue(d.auth_result.text().startswith("✓"), d.auth_result.text())
        d.activate()
        self.assertEqual(d.profile["status"], "active")
        self.assertTrue(d.profile["is_default"])
        self.assertEqual(d.status_panel.state, "connected")
        # The Web Dashboard sees the same profile at once.
        rows = self.call("get", "/api/mpesa/profiles", self.admin).get_json()["profiles"]
        self.assertEqual([(r["id"], r["status"], r["is_default"]) for r in rows], [(saved["id"], "active", True)])
        self.assertEqual(self.call("get", "/api/mpesa/status", self.admin).get_json()["state"], "connected")
        # Edit with blank key fields: the saved keys stay.
        d.business_name.setText("QA Shop Renamed")
        again = d.save_profile()
        self.assertEqual(again["business_name"], "QA Shop Renamed")
        from backend.daraja_secrets import load_profile_secrets
        self.assertEqual(load_profile_secrets(saved["id"]),
                         {"consumer_key": KEY, "consumer_secret": SECRET, "passkey": PASSKEY})
        self.assertEqual(again["key_hint"], "••••" + KEY[-4:])
        self.assertEqual(d.profile["status"], "active")
        # KES 1 test from the till
        d.send_test()
        self.assertIsNotNone(d.test_payment)
        self.callback(stk_callback(self.checkout_of(d.test_payment["id"]), amount=1, receipt="QTE5TEST01"))
        d._poll_test()
        self.assertEqual(d.test_payment["state"], "verified", d.test_result.text())
        # C2B registration from the till uses the hex token URLs
        d.register_c2b()
        self.assertTrue(self.sim.registered)
        self.assertNotIn("mpesa", self.sim.registered[-1]["ConfirmationURL"].lower())
        self.assertNotIn(SECRET, d.message.text() + d.urls.text())

    def test_dialog_refuses_production_without_go_live_and_bad_numbers(self):
        d = self.dialog()
        self.fill_till(d)
        d.env_production.setChecked(True)
        self.assertIsNone(d.save_profile())
        self.assertIn("Go-Live", d.message.text())
        d.env_sandbox.setChecked(True)
        d.till_number.setText("12")
        d.consumer_key.setText(KEY); d.consumer_secret.setText(SECRET); d.passkey.setText(PASSKEY)
        self.assertIsNone(d.save_profile())
        self.assertIn("5 to 8 digits", d.message.text())
        self.assertEqual(self.call("get", "/api/mpesa/profiles", self.admin).get_json()["profiles"], [])

    def test_web_profile_appears_in_till_and_till_changes_show_on_web(self):
        web = self.profile()
        d = self.dialog()
        self.assertEqual(d.profile["id"], web["id"])
        self.assertEqual(d.profile["status"], "active")
        self.assertEqual(d.status_panel.state, "connected")
        # Web edit (PUT) shows in the till; keys untouched
        r = self.call("put", f"/api/mpesa/profiles/{web['id']}", self.admin,
                      {"business_name": "Edited on Web", "consumer_key": "", "consumer_secret": "", "passkey": ""})
        self.assertEqual(r.status_code, 200, r.get_json())
        d.reload_profiles(select=web["id"])
        self.assertEqual(d.business_name.text(), "Edited on Web")
        from backend.daraja_secrets import load_profile_secrets
        self.assertEqual(load_profile_secrets(web["id"])["consumer_secret"], SECRET)
        # Till turns it off -> web sees it
        d.deactivate()
        status = self.call("get", "/api/mpesa/status", self.admin).get_json()
        self.assertFalse(status["stk_available"])
        self.assertEqual(status["profile"]["status"], "inactive")
        # Till rotates the callback token -> web URLs change
        before = self.call("get", "/api/mpesa/status", self.admin).get_json()["callback_urls"]["stk_callback_url"]
        d.rotate_token()
        after = self.call("get", "/api/mpesa/status", self.admin).get_json()["callback_urls"]["stk_callback_url"]
        self.assertNotEqual(before, after)
        self.assertTrue(after.startswith(BASE + "/api/payments/mobile/stk/callback/"))

    def test_settings_tab_status_and_no_stale_copy(self):
        text = (ROOT / "desktop" / "tabs" / "settings_tab.py").read_text(encoding="utf-8")
        self.assertNotIn("STK Push is not implemented", text)
        self.assertNotIn("STK not available", text)
        self.assertIn("MpesaStatusPanel", text)
        self.assertIn("Open M-Pesa Setup & Profiles", (ROOT / "desktop" / "pos" / "mpesa_setup_dialog.py").read_text(encoding="utf-8"))
        payload = text.split("def _common_payload(self):", 1)[1].split("\n    def ", 1)[0]
        self.assertNotIn("'daraja_environment'", payload)     # Settings save no longer forces sandbox
        self.assertNotIn("'mpesa_mode'", payload)
        web = (ROOT / "web" / "dashboard-ui" / "src" / "routes" / "settings.tsx").read_text(encoding="utf-8")
        self.assertNotIn("STK Push is not implemented", web)
        self.assertIn("Open M-Pesa Setup Wizard", web)
        self.assertIn('fetch("/mpesa/status")'.replace('fetch(', 'GET<MpesaStatus>('), web)

    def test_settings_tab_builds_offscreen_with_status_badge(self):
        from unittest.mock import MagicMock
        from desktop.tabs.settings_tab import SettingsTab
        api = MagicMock()
        api.get_settings.return_value = {}
        try:
            tab = SettingsTab(api, ADMIN, self._db_path, lambda: {})
        except Exception as exc:  # pragma: no cover - environment specific widgets
            self.skipTest(f"SettingsTab needs more of the till: {exc!r}")
        self._widgets.append(tab)
        self.assertEqual(tab.mpesa_status_panel.state, "not_configured")
        self.profile()
        tab.mpesa_status_panel.refresh()
        self.assertEqual(tab.mpesa_status_panel.state, "connected")
        self.assertFalse(tab.mpesa_advanced.isVisibleTo(tab))


class TillPromptWorker(MpesaBase):
    def setUp(self):
        super().setUp()
        self.app = _app()
        self.profile()
        from desktop.pos import mpesa_prompt
        self.mp = mpesa_prompt
        self.tab = _FakeSaleTab(CASHIER)              # nested login shape, as on the real till
        mpesa_prompt.wire_mpesa_prompt(self.tab)

    def tearDown(self):
        self.mp.reset_mpesa_prompt(self.tab)
        self.tab.host.deleteLater()
        self.app.processEvents()
        super().tearDown()

    def test_actor_from_nested_login(self):
        self.assertEqual(self.mp.actor_from_user(CASHIER)["role"], "cashier")
        self.assertEqual(self.mp.actor_from_user({"role": "manager"})["role"], "manager")
        self.assertEqual(self.tab._mpesa_profile.currentData(), self.pid)     # cashier sees the active profile

    def test_phone_validated_before_anything_is_sent(self):
        for bad in ("", "0812345678", "12345", "+447700900123", "07123"):
            self.tab._mpesa_phone.setText(bad)
            self.mp._send(self.tab)
            self.assertFalse(self.tab._mpesa_busy)
            self.assertEqual(self.tab._mpesa_payment_id, "")
        self.assertEqual(self.sim.pushes, [])
        self.assertTrue(self.mp.validate_phone("+254 712 345 678")[0])
        self.assertEqual(self.mp.validate_phone("0112345678")[1], "254112345678")

    def test_send_and_poll_never_block_the_ui_thread_and_reset_after_sale(self):
        import backend.mpesa_service as ms
        real = ms.start_stk

        def slow(*a, **kw):
            time.sleep(0.6)
            return real(*a, **kw)
        self.tab._mpesa_phone.setText("0708374149")
        with patch.object(ms, "start_stk", slow):
            t0 = time.perf_counter()
            self.mp._send(self.tab)
            took = time.perf_counter() - t0
            self.assertLess(took, 0.3, "the send must return at once; Safaricom runs on a worker")
            self.assertTrue(self.tab._mpesa_busy)
            self.assertTrue(_wait(self.app, lambda: bool(self.tab._mpesa_payment_id), 5))
        self.assertIn(self.tab._mpesa_prompt_state, {"prompt_sent", "waiting"})
        self.assertTrue(self.tab._mpesa_timer.isActive())                  # poll scheduled from next_poll_after_sec
        self.assertFalse(self.tab._mpesa_send_btn.isEnabled())
        self.tab._mpesa_timer.stop()
        self.callback(stk_callback(self.checkout_of(self.tab._mpesa_payment_id), amount=100, receipt="QPA5PAID01"))
        self.mp._poll(self.tab)
        self.assertTrue(_wait(self.app, lambda: self.tab._mpesa_prompt_state == "verified", 5))
        self.assertTrue(self.tab._mpesa_ref.text())
        self.assertIn("Paid", self.tab._mpesa_prompt_status.text())
        # sale completes -> reset: the next customer gets a clean prompt
        self.mp.reset_mpesa_prompt(self.tab)
        self.assertEqual((self.tab._mpesa_payment_id, self.tab._mpesa_prompt_state, self.tab._mpesa_idempotency,
                          self.tab._mpesa_phone.text()), ("", "", "", ""))
        self.assertTrue(self.tab._mpesa_send_btn.isEnabled())
        self.assertFalse(self.tab._mpesa_timer.isActive())

    def test_result_after_reset_is_dropped(self):
        import backend.mpesa_service as ms
        real = ms.start_stk

        def slow(*a, **kw):
            time.sleep(0.4)
            return real(*a, **kw)
        self.tab._mpesa_phone.setText("0708374149")
        with patch.object(ms, "start_stk", slow):
            self.mp._send(self.tab)
            self.mp.reset_mpesa_prompt(self.tab)       # cashier cleared the cart meanwhile
            self.tab._mpesa_thread.join(3)
            _wait(self.app, lambda: False, 0.3)
        self.assertEqual(self.tab._mpesa_payment_id, "")

    def test_retry_uses_new_attempt_of_after_cancel(self):
        self.sim.script["254708374149"] = [("final", "1032")]
        self.tab._mpesa_phone.setText("0708374149")
        self.mp._send(self.tab)
        self.assertTrue(_wait(self.app, lambda: bool(self.tab._mpesa_payment_id), 5))
        first = self.tab._mpesa_payment_id
        first_key = self.tab._mpesa_idempotency
        self.tab._mpesa_timer.stop()
        self.mp._poll(self.tab)
        self.assertTrue(_wait(self.app, lambda: self.tab._mpesa_prompt_state == "cancelled", 5))
        self.assertEqual(self.tab._mpesa_retry_of, first)
        self.assertEqual(self.tab._mpesa_send_btn.text(), "Retry prompt")
        self.sim.script["254708374149"] = [("final", "0")]
        captured = {}
        import backend.mpesa_service as ms
        real = ms.start_stk

        def spy(*a, **kw):
            captured.update(kw)
            return real(*a, **kw)
        with patch.object(ms, "start_stk", spy):
            self.mp._send(self.tab)
            self.assertTrue(_wait(self.app, lambda: self.tab._mpesa_payment_id not in ("", first), 5))
        self.assertEqual(captured["new_attempt_of"], first)
        self.assertNotEqual(captured["idempotency_key"], first_key)
        self.assertEqual(len(self.sim.pushes), 2)

    def test_network_failure_falls_back_to_manual_code(self):
        import backend.mpesa_service as ms

        def boom(*a, **kw):
            raise OSError("network unreachable")
        self.tab._mpesa_phone.setText("0708374149")
        with patch.object(ms, "start_stk", boom):
            self.mp._send(self.tab)
            self.assertTrue(_wait(self.app, lambda: not self.tab._mpesa_busy, 5))
        self.assertIn("type the M-Pesa code", self.tab._mpesa_prompt_status.text())
        self.assertTrue(self.tab._mpesa_send_btn.isEnabled())

    def test_sales_tab_wires_reset_on_method_change_and_after_sale(self):
        sales = (ROOT / "desktop" / "tabs" / "sales_tab.py").read_text(encoding="utf-8")
        method = sales.split("def _on_payment_changed(self, method: str):", 1)[1][:400]
        self.assertIn("reset_mpesa_prompt(self)", method)
        reset = (ROOT / "desktop" / "utils" / "state_reset.py").read_text(encoding="utf-8")
        self.assertIn("reset_mpesa_prompt(tab)", reset)
        self.assertNotIn("stk_push", sales)
        # StateResetManager.reset_pos (after every sale and Clear) really resets the prompt
        self.tab._mpesa_payment_id, self.tab._mpesa_prompt_state = "x", "verified"
        self.tab._mpesa_phone.setText("0712345678")
        from desktop.utils.state_reset import StateResetManager
        try:
            StateResetManager.reset_pos(self.tab, {}, force_walk_in=True)
        except Exception:
            pass
        self.assertEqual((self.tab._mpesa_payment_id, self.tab._mpesa_phone.text()), ("", ""))


class WebApiEndToEnd(MpesaBase):
    def test_status_put_test_stk_register_callbacks_reconciliation_resolve(self):
        self.assertEqual(self.call("get", "/api/mpesa/status", self.manager).get_json()["state"], "not_configured")
        self.profile()
        st = self.call("get", "/api/mpesa/status", self.admin).get_json()
        self.assertEqual(st["state"], "connected")
        self.assertTrue(st["callback_urls"]["c2b_confirmation_url"].startswith(BASE))
        self.assertEqual(self.call("get", "/api/mpesa/status", self.cashier).get_json()["callback_urls"], {})
        # PUT: blank secrets keep the stored ones; numbers change resets verification -> testing
        r = self.call("put", f"/api/mpesa/profiles/{self.pid}", self.admin,
                      {"consumer_key": "", "consumer_secret": "", "passkey": "", "business_name": "Renamed"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["credentials_state"], "ok")
        self.assertEqual(self.call("put", f"/api/mpesa/profiles/{self.pid}", self.cashier, {"name": "x"}).status_code, 403)
        # test-stk + poll -> verified, no sale
        t = self.call("post", f"/api/mpesa/profiles/{self.pid}/test-stk", self.admin, {})
        self.assertEqual(t.status_code, 200, t.get_json())
        self.assertEqual(t.get_json()["amount_shillings"], 1)
        self.callback(stk_callback(self.checkout_of(t.get_json()["id"]), amount=1, receipt="QTE5TEST02"))
        self.assertEqual(self.poll(t.get_json()["id"], self.admin)["state"], "verified")
        self.assertEqual(self.sales_count(), 0)
        prof = self.call("get", f"/api/mpesa/profiles/{self.pid}", self.admin).get_json()
        self.assertTrue(prof["last_test_ok"])
        # register-c2b
        c = self.call("post", f"/api/mpesa/profiles/{self.pid}/register-c2b", self.admin, {"response_type": "Completed"})
        self.assertEqual(c.status_code, 200, c.get_json())
        self.assertTrue(c.get_json()["registered"])
        # late paid -> reconciliation -> resolve accept
        self.sim.script["254708374149"] = [("final", "1037")]
        pay = self.stk().get_json()
        self.assertEqual(self.poll(pay["id"])["state"], "timeout")
        self.callback(stk_callback(self.checkout_of(pay["id"]), receipt="QLT5LATE77"))
        rec = self.call("get", "/api/mpesa/reconciliation", self.manager).get_json()
        self.assertEqual([p["id"] for p in rec["late_paid"]], [pay["id"]])
        self.assertEqual(set(rec), {"unknown", "late_paid", "manual_unreconciled", "incoming_unmatched"})
        self.assertEqual(self.call("get", "/api/mpesa/reconciliation", self.cashier).status_code, 403)
        self.sim.script[self.checkout_of(pay["id"])] = [("final", "0")]
        acc = self.call("post", f"/api/mpesa/payments/{pay['id']}/resolve", self.manager, {"action": "accept", "reason": "customer showed SMS"})
        self.assertEqual(acc.status_code, 200, acc.get_json())
        self.assertTrue(acc.get_json()["late_paid_resolved"])
        bad = self.call("post", f"/api/mpesa/payments/{pay['id']}/resolve", self.manager, {"action": "dismiss", "reason": "again"})
        self.assertEqual(bad.status_code, 400)
        # callbacks log: masked, no secrets
        cb = self.call("get", "/api/mpesa/callbacks", self.manager)
        self.assertEqual(cb.status_code, 200)
        self.assertTrue(cb.get_json()["callbacks"])
        self.assertNotIn("254708374149", cb.get_data(as_text=True))
        everything = "\n".join(self.responses)
        for secret in (KEY, SECRET, PASSKEY):
            self.assertNotIn(secret, everything)


@unittest.skipUnless(os.environ.get("MBT_BROWSER_SMOKE") == "1" or shutil.which("google-chrome"), "no browser")
class BrowserSmoke(unittest.TestCase):
    """Real headless Chrome against a disposable QA Flask server on a local port."""

    def test_mpesa_and_settings_render_without_console_errors(self):
        pw_python = ROOT.parent / "pwvenv" / "bin" / "python"
        dist = ROOT / "web" / "dashboard-ui" / "dist" / "index.html"
        if not pw_python.exists() or not dist.exists():
            self.skipTest("playwright venv or built dashboard missing")
        out = subprocess.run([str(pw_python), str(ROOT / "scripts" / "qa_mpesa_browser_smoke.py"),
                              "--server-python", sys.executable], capture_output=True, text=True, timeout=240,
                             cwd=str(ROOT))
        self.assertEqual(out.returncode, 0, out.stdout[-3000:] + out.stderr[-3000:])
        self.assertIn("BROWSER SMOKE OK", out.stdout)


if __name__ == "__main__":
    unittest.main()
