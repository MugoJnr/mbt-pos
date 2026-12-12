"""Main Till M-Pesa setup, status and profiles (3.1.114).

The same 10 guided steps as the Web Dashboard /mpesa page, backed by the same
backend.mpesa_service tables, so a profile saved here shows on the Web
Dashboard straight away and the other way round. Secrets are write-only: the
key fields are always blank and a blank field keeps the saved key. Calls that
reach Safaricom (check connection, KES 1 test, C2B registration) run on a
worker thread so the till never freezes.
"""
from __future__ import annotations

import threading
import uuid

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel,
                             QLineEdit, QListWidget, QMessageBox, QPushButton, QRadioButton, QStackedWidget,
                             QVBoxLayout, QWidget)

from desktop.pos.mpesa_prompt import actor_from_user, poll_delay_ms, validate_phone

STEPS = (
    "Integration mode", "Payment arrangement", "What you need from Safaricom", "Daraja keys",
    "Till / Paybill numbers", "Callback address", "Sandbox or Production", "Check connection",
    "KES 1 test payment", "Turn on",
)

STATE_COLOURS = {
    "not_configured": "#8a8f98",
    "configuration_incomplete": "#d4a017",
    "testing": "#3b82f6",
    "connected": "#16a34a",
    "production_active": "#c9a227",
    "connection_error": "#dc2626",
    "credentials_invalid": "#dc2626",
}

GO_LIVE_ITEMS = (
    ("approved", "Safaricom approved my Go Live (business administrator accepted it on the M-Pesa Org Portal)."),
    ("emailed", "Safaricom emailed the production Consumer Key, Consumer Secret and passkey."),
    ("https", "My public HTTPS callback address is reachable from the internet."),
    ("limits", "I understand the limits: KES 250,000 per transaction, KES 500,000 per day."),
)

HELP_TEXT = (
    "1. Create a free Daraja account at developer.safaricom.co.ke.\n"
    "2. Under My Apps, create an app with M-Pesa Express (Lipa na M-Pesa Online) and C2B.\n"
    "3. Copy the Consumer Key and Consumer Secret from the app page.\n"
    "4. Sandbox: shortcode 174379; the passkey is on the Test Credentials page.\n"
    "5. Real money: choose Go Live on the portal, confirm with the OTP sent to the M-Pesa business\n"
    "   administrator, then Safaricom emails the production keys and the Lipa na M-Pesa Online passkey.\n"
    "6. Buy Goods Till: you need the Till number (green sticker) AND the Store / Head Office number\n"
    "   (the shortcode used at Go Live). Paybill: just the Paybill number.\n"
    "7. The shop needs a public HTTPS address (Settings → Remote access) so Safaricom can call back."
)


def current_status(user=None, profile_id: str = "") -> dict:
    from backend.mpesa_service import connect, get_connection_status
    db = connect()
    try:
        return get_connection_status(db, actor_from_user(user) if user else None, profile_id=profile_id)
    finally:
        db.close()


def status_text(status: dict) -> str:
    lines = [status.get("message") or ""]
    from backend.mpesa_service import _MISSING_LABELS
    for key in status.get("missing") or []:
        lines.append("• Missing: " + _MISSING_LABELS.get(key, key))
    for step in status.get("next_steps") or []:
        lines.append("→ " + step)
    return "\n".join(x for x in lines if x)


class MpesaStatusPanel(QFrame):
    """The 7-state M-Pesa badge used in Main Till Settings."""

    def __init__(self, user, parent=None, on_open=None):
        super().__init__(parent)
        self.user = user
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 4)
        row = QHBoxLayout()
        self.badge = QLabel("Checking…")
        self.badge.setObjectName("mpesaStatusBadge")
        row.addWidget(self.badge)
        row.addStretch(1)
        self.open_btn = QPushButton("Open M-Pesa Setup & Profiles")
        self.open_btn.setMinimumHeight(36)
        if on_open:
            self.open_btn.clicked.connect(on_open)
        row.addWidget(self.open_btn)
        lay.addLayout(row)
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        lay.addWidget(self.detail)
        self.state = ""
        self.refresh()

    def refresh(self) -> dict:
        try:
            status = current_status(self.user)
        except Exception as exc:  # database busy: never break Settings
            status = {"state": "connection_error", "label": "Status unavailable",
                      "message": f"Could not read the M-Pesa status ({exc.__class__.__name__})."}
        self.state = status.get("state") or "not_configured"
        colour = STATE_COLOURS.get(self.state, "#8a8f98")
        env = status.get("environment")
        label = status.get("label") or self.state
        if env:
            label += " · " + ("Production" if env == "production" else "Sandbox")
        self.badge.setText(label)
        self.badge.setStyleSheet(
            f"color:white; background:{colour}; border-radius:6px; padding:3px 10px; font-weight:600;")
        self.detail.setText(status_text(status))
        self.status = status
        return status


class MpesaSetupDialog(QDialog):
    run_sync = False  # tests set True to run worker jobs inline

    def __init__(self, user, parent=None, profile_id: str = ""):
        super().__init__(parent)
        self.user = user
        self.actor = actor_from_user(user)
        self.profile = None
        self.test_payment = None
        self.setWindowTitle("M-Pesa setup")
        self.resize(760, 620)
        root = QVBoxLayout(self)
        self.status_panel = MpesaStatusPanel(user, self)
        self.status_panel.open_btn.hide()
        root.addWidget(self.status_panel)
        top = QHBoxLayout()
        self.profile_list = QListWidget()
        self.profile_list.setMaximumHeight(90)
        self.profile_list.currentRowChanged.connect(self._pick_profile)
        top.addWidget(self.profile_list, 1)
        new_btn = QPushButton("New profile")
        new_btn.clicked.connect(lambda: self.load_profile(None))
        top.addWidget(new_btn)
        root.addLayout(top)
        self.step_label = QLabel("")
        self.step_label.setStyleSheet("font-weight:600;")
        root.addWidget(self.step_label)
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self._build_steps()
        self.message = QLabel("")
        self.message.setWordWrap(True)
        root.addWidget(self.message)
        nav = QHBoxLayout()
        self.back_btn = QPushButton("Back")
        self.back_btn.clicked.connect(lambda: self.go(self.stack.currentIndex() - 1))
        self.next_btn = QPushButton("Next")
        self.next_btn.clicked.connect(self._next)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        nav.addWidget(self.back_btn)
        nav.addStretch(1)
        nav.addWidget(close)
        nav.addWidget(self.next_btn)
        root.addLayout(nav)
        self._poll_timer = QTimer(self)
        self._poll_timer.setSingleShot(True)
        self._poll_timer.timeout.connect(self._poll_test)
        self.reload_profiles(select=profile_id)
        self.go(0)

    # ── building ───────────────────────────────────────────────────────────
    def _page(self, title_text: str):
        w = QWidget()
        lay = QVBoxLayout(w)
        if title_text:
            t = QLabel(title_text)
            t.setWordWrap(True)
            lay.addWidget(t)
        self.stack.addWidget(w)
        return lay

    def _build_steps(self):
        lay = self._page("How do you want to take M-Pesa?")
        self.mode_manual = QRadioButton("Manual M-Pesa code only (customer pays the Till/Paybill; cashier types the code)")
        self.mode_direct = QRadioButton("Phone prompt: Safaricom Daraja STK Push & C2B (recommended)")
        self.mode_direct.setChecked(True)
        g = QButtonGroup(self); g.addButton(self.mode_manual); g.addButton(self.mode_direct)
        lay.addWidget(self.mode_manual); lay.addWidget(self.mode_direct)
        adv = QLabel("Advanced: the legacy gateway URL is only for shops already on the separate payment gateway "
                     "(Settings → M-Pesa → Advanced).")
        adv.setWordWrap(True)
        lay.addWidget(adv); lay.addStretch(1)

        lay = self._page("Which M-Pesa business number do you have?")
        self.type_till = QRadioButton("Buy Goods Till (green Lipa na M-Pesa sticker; most shops)")
        self.type_paybill = QRadioButton("Paybill (customers enter a business number and an account)")
        self.type_till.setChecked(True)
        g2 = QButtonGroup(self); g2.addButton(self.type_till); g2.addButton(self.type_paybill)
        lay.addWidget(self.type_till); lay.addWidget(self.type_paybill)
        lay.addWidget(QLabel("Pochi la Biashara or a personal number cannot receive prompts: use Manual M-Pesa."))
        lay.addStretch(1)

        lay = self._page("What you need from Safaricom")
        h = QLabel(HELP_TEXT); h.setWordWrap(True); h.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(h); lay.addStretch(1)

        lay = self._page("Enter the Daraja keys. They are stored encrypted on this computer and never shown again.")
        self.consumer_key = QLineEdit(); self.consumer_secret = QLineEdit(); self.passkey = QLineEdit()
        for w, ph in ((self.consumer_key, "Consumer Key"), (self.consumer_secret, "Consumer Secret"),
                      (self.passkey, "Lipa na M-Pesa Online Passkey")):
            w.setEchoMode(QLineEdit.Password)
            w.setPlaceholderText(ph)
            w.setMinimumHeight(34)
            lay.addWidget(w)
        self.key_hint = QLabel("")
        lay.addWidget(self.key_hint); lay.addStretch(1)

        lay = self._page("Till / Paybill numbers")
        self.till_number = QLineEdit(); self.till_number.setPlaceholderText("Till number (green sticker)")
        self.shortcode = QLineEdit(); self.shortcode.setPlaceholderText("Store / Head Office number (Go Live shortcode; sandbox 174379)")
        self.till_same = QCheckBox("My Till number is also my shortcode")
        self.till_same.toggled.connect(lambda on: self.shortcode.setEnabled(not on))
        self.paybill_number = QLineEdit(); self.paybill_number.setPlaceholderText("Paybill number")
        self.account_label = QLineEdit(); self.account_label.setPlaceholderText("Account reference label (Paybill), e.g. Invoice")
        self.business_name = QLineEdit(); self.business_name.setPlaceholderText("Receipt name")
        self.profile_name = QLineEdit(); self.profile_name.setPlaceholderText("Profile name (optional)")
        for w in (self.till_number, self.shortcode, self.till_same, self.paybill_number, self.account_label,
                  self.business_name, self.profile_name):
            lay.addWidget(w)
        self.type_till.toggled.connect(self._sync_type)
        lay.addStretch(1)

        lay = self._page("Callback address: the shop's public HTTPS address (Settings → Remote access).")
        self.public_base = QLineEdit(); self.public_base.setPlaceholderText("https://shop.example.com")
        self.public_base.textChanged.connect(lambda _t: self._show_urls())
        lay.addWidget(self.public_base)
        self.urls = QLabel(""); self.urls.setWordWrap(True); self.urls.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.urls)
        row = QHBoxLayout()
        self.c2b_btn = QPushButton("Register C2B URLs"); self.c2b_btn.clicked.connect(self.register_c2b)
        self.rotate_btn = QPushButton("Rotate callback token"); self.rotate_btn.clicked.connect(self.rotate_token)
        row.addWidget(self.c2b_btn); row.addWidget(self.rotate_btn); row.addStretch(1)
        lay.addLayout(row); lay.addStretch(1)

        lay = self._page("Sandbox or Production")
        self.env_sandbox = QRadioButton("Sandbox (test money, shortcode 174379)")
        self.env_production = QRadioButton("Production (real customers, real money)")
        self.env_sandbox.setChecked(True)
        g3 = QButtonGroup(self); g3.addButton(self.env_sandbox); g3.addButton(self.env_production)
        lay.addWidget(self.env_sandbox); lay.addWidget(self.env_production)
        self.go_live = {}
        for key, text in GO_LIVE_ITEMS:
            box = QCheckBox(text)
            self.go_live[key] = box
            lay.addWidget(box)
        self.save_btn = QPushButton("Save profile")
        self.save_btn.clicked.connect(self.save_profile)
        lay.addWidget(self.save_btn); lay.addStretch(1)

        lay = self._page("Ask Safaricom to sign in with these keys. No money moves.")
        self.auth_btn = QPushButton("Check connection"); self.auth_btn.clicked.connect(self.check_connection)
        self.auth_result = QLabel(""); self.auth_result.setWordWrap(True)
        lay.addWidget(self.auth_btn); lay.addWidget(self.auth_result); lay.addStretch(1)

        lay = self._page("Send a KES 1 test prompt and complete it on the phone. It never creates a sale.")
        self.test_phone = QLineEdit(); self.test_phone.setPlaceholderText("Phone (blank in sandbox = 254708374149)")
        self.test_btn = QPushButton("Send KES 1 test payment"); self.test_btn.clicked.connect(self.send_test)
        self.test_result = QLabel(""); self.test_result.setWordWrap(True)
        lay.addWidget(self.test_phone); lay.addWidget(self.test_btn); lay.addWidget(self.test_result); lay.addStretch(1)

        lay = self._page("Turn the profile on and make it this shop's default (receipt Till/Paybill update to match).")
        self.activate_btn = QPushButton("Activate integration"); self.activate_btn.clicked.connect(self.activate)
        self.deactivate_btn = QPushButton("Turn off"); self.deactivate_btn.clicked.connect(self.deactivate)
        lay.addWidget(self.activate_btn); lay.addWidget(self.deactivate_btn); lay.addStretch(1)
        self._sync_type()

    # ── helpers ────────────────────────────────────────────────────────────
    def _sync_type(self):
        till = self.type_till.isChecked()
        for w in (self.till_number, self.shortcode, self.till_same):
            w.setVisible(till)
        for w in (self.paybill_number, self.account_label):
            w.setVisible(not till)

    def _show_urls(self):
        p = self.profile or {}
        if p.get("stk_callback_url"):
            urls = (p.get("stk_callback_url"), p.get("c2b_validation_url"), p.get("c2b_confirmation_url"))
        else:
            from backend.mpesa_service import C2B_CONFIRM_PATH, C2B_VALIDATE_PATH, STK_CALLBACK_PATH
            base = (self.public_base.text().strip() or "https://your-shop-address").rstrip("/")
            urls = tuple(base + path + "/<token>" for path in (STK_CALLBACK_PATH, C2B_VALIDATE_PATH, C2B_CONFIRM_PATH))
        warn = ""
        from backend.daraja_client import forbidden_words_in
        words = forbidden_words_in(self.public_base.text())
        if words:
            warn = "\n⚠ Safaricom refuses C2B addresses containing: " + ", ".join(words)
        self.urls.setText(f"STK callback: {urls[0]}\nC2B validation: {urls[1]}\nC2B confirmation: {urls[2]}{warn}")

    def _say(self, text: str, ok: bool = True):
        self.message.setText(text)
        self.message.setStyleSheet("color:%s;" % ("#16a34a" if ok else "#dc2626"))

    def go(self, index: int):
        index = max(0, min(len(STEPS) - 1, index))
        self.stack.setCurrentIndex(index)
        self.step_label.setText(f"Step {index + 1} of {len(STEPS)}: {STEPS[index]}")
        self.back_btn.setEnabled(index > 0)
        self.next_btn.setText("Next" if index < len(STEPS) - 1 else "Done")

    def _next(self):
        i = self.stack.currentIndex()
        if i == 0 and self.mode_manual.isChecked():
            self._say("Manual M-Pesa needs no Safaricom keys. Set the receipt Till/Paybill in Settings → M-Pesa.")
            return
        if i >= len(STEPS) - 1:
            self.accept()
            return
        self.go(i + 1)

    def _async(self, work, done):
        if self.run_sync:
            try:
                done(work(), None)
            except Exception as exc:  # pragma: no cover - mirrors the threaded path
                done(None, exc)
            return

        def worker():
            result, error = None, None
            try:
                result = work()
            except Exception as exc:
                error = exc
            from desktop.utils.qt_dispatch import run_on_ui_thread
            run_on_ui_thread(lambda: done(result, error))
        threading.Thread(target=worker, daemon=True, name="MBT-MpesaSetup").start()

    def _db_call(self, fn, *args, commit=False, **kwargs):
        from backend.mpesa_service import connect
        db = connect()
        try:
            out = fn(db, self.actor, *args, **kwargs)
            if commit:
                db.commit()
            return out
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _error_text(self, error) -> str:
        from backend.mpesa_service import MpesaSaleError
        return str(error) if isinstance(error, MpesaSaleError) else (
            f"Could not finish ({error.__class__.__name__}). Check the internet connection and try again.")

    # ── profiles ───────────────────────────────────────────────────────────
    def reload_profiles(self, select: str = ""):
        from backend.mpesa_service import list_profiles
        try:
            rows = self._db_call(list_profiles)
        except Exception:
            rows = []
        self._rows = rows
        self.profile_list.blockSignals(True)
        self.profile_list.clear()
        pick = -1
        for i, row in enumerate(rows):
            num = row.get("till_number") or row.get("paybill_number") or row.get("shortcode") or ""
            self.profile_list.addItem(f"{row.get('name')} · {row.get('merchant_type')} {num} · "
                                      f"{row.get('status')} · {row.get('environment')}"
                                      + (" · default" if row.get("is_default") else ""))
            if (select and row.get("id") == select) or (not select and pick < 0 and row.get("is_default")):
                pick = i
        self.profile_list.blockSignals(False)
        if pick < 0 and rows and not select:
            pick = 0
        if pick >= 0:
            self.profile_list.setCurrentRow(pick)
            self.load_profile(rows[pick])
        else:
            self.load_profile(None)
        self.status_panel.refresh()

    def _pick_profile(self, row: int):
        if 0 <= row < len(getattr(self, "_rows", [])):
            self.load_profile(self._rows[row])

    def load_profile(self, profile):
        self.profile = profile
        p = profile or {}
        (self.type_paybill if p.get("merchant_type") == "paybill" else self.type_till).setChecked(True)
        self.till_number.setText(p.get("till_number") or "")
        self.shortcode.setText(p.get("shortcode") or "" if p.get("merchant_type") != "paybill" else "")
        self.till_same.setChecked(bool(p) and p.get("merchant_type") == "till"
                                  and bool(p.get("till_number")) and p.get("till_number") == p.get("shortcode"))
        self.paybill_number.setText(p.get("paybill_number") or "")
        self.account_label.setText(p.get("account_reference_label") or "")
        self.business_name.setText(p.get("business_name") or "")
        self.profile_name.setText(p.get("name") or "")
        self.public_base.setText(p.get("public_base_url") or "")
        (self.env_production if p.get("environment") == "production" else self.env_sandbox).setChecked(True)
        for box in self.go_live.values():
            box.setChecked(bool(p.get("go_live_confirmed")))
        for w in (self.consumer_key, self.consumer_secret, self.passkey):
            w.clear()
            w.setPlaceholderText(w.placeholderText().split(" (")[0] + (" (blank keeps the saved one)" if p else ""))
        self.key_hint.setText(f"Saved key {p.get('key_hint')}. Leave the fields blank to keep the saved keys."
                              if p.get("key_hint") else "")
        self.save_btn.setText("Save changes" if p else "Save profile")
        for b in (self.c2b_btn, self.rotate_btn, self.auth_btn, self.test_btn, self.activate_btn, self.deactivate_btn):
            b.setEnabled(bool(p))
        self._show_urls()

    def form_fields(self) -> dict:
        till = self.type_till.isChecked()
        env = "production" if self.env_production.isChecked() else "sandbox"
        fields = {"mode": "direct", "merchant_type": "till" if till else "paybill", "environment": env}
        for key, w in (("name", self.profile_name), ("business_name", self.business_name)):
            if w.text().strip():
                fields[key] = w.text().strip()
        if till:
            fields["till_number"] = self.till_number.text().strip()
            fields["shortcode"] = self.till_number.text().strip() if self.till_same.isChecked() else self.shortcode.text().strip()
            fields["till_same_as_shortcode"] = self.till_same.isChecked()
        else:
            fields["paybill_number"] = self.paybill_number.text().strip()
            if self.account_label.text().strip():
                fields["account_reference_label"] = self.account_label.text().strip()
        if self.public_base.text().strip():
            fields["public_base_url"] = self.public_base.text().strip()
        if env == "production":
            fields["go_live_confirmed"] = all(b.isChecked() for b in self.go_live.values())
        for key, w in (("consumer_key", self.consumer_key), ("consumer_secret", self.consumer_secret),
                       ("passkey", self.passkey)):
            if w.text().strip():
                fields[key] = w.text().strip()
        return fields

    def save_profile(self) -> dict | None:
        from backend.mpesa_service import create_profile, update_profile
        fields = self.form_fields()
        if fields["environment"] == "production" and not fields.get("go_live_confirmed"):
            self._say("Tick every Go-Live item before choosing Production.", ok=False)
            return None
        try:
            if self.profile:
                saved = self._db_call(update_profile, self.profile["id"], fields, commit=True)
            else:
                saved = self._db_call(create_profile, fields, commit=True)
        except Exception as exc:
            self._say(self._error_text(exc), ok=False)
            return None
        finally:
            for w in (self.consumer_key, self.consumer_secret, self.passkey):
                w.clear()  # never keep a secret in the window
        self._say("Saved. The keys are encrypted on this computer and are not shown again.")
        self.reload_profiles(select=saved["id"])
        self.go(7)
        return saved

    def _after(self, ok_text: str, refresh=True):
        def done(result, error):
            if error is not None:
                self._say(self._error_text(error), ok=False)
            else:
                self._say(ok_text if not isinstance(result, dict) or not result.get("message") else result["message"])
            if refresh and self.profile:
                self.reload_profiles(select=self.profile["id"])
            else:
                self.status_panel.refresh()
        return done

    def check_connection(self):
        if not self.profile:
            return
        from backend.mpesa_service import authenticate_profile
        pid = self.profile["id"]

        def done(result, error):
            self.auth_result.setText(("✗ " + self._error_text(error)) if error is not None
                                     else ("✓ " + (result or {}).get("message", "Safaricom accepted the keys.")))
            self._after("Safaricom accepted the keys.")(result, error)
        self._async(lambda: self._db_call(authenticate_profile, pid), done)

    def send_test(self):
        if not self.profile:
            return
        from backend.mpesa_service import send_test_payment
        phone = self.test_phone.text().strip()
        if phone:
            ok, phone = validate_phone(phone)
            if not ok:
                self.test_result.setText(phone)
                return
        pid = self.profile["id"]
        key = "test-" + uuid.uuid4().hex

        def done(result, error):
            if error is not None:
                self.test_result.setText(self._error_text(error))
                return
            self._show_test(result)
        self._async(lambda: self._db_call(send_test_payment, pid, phone, key), done)

    def _show_test(self, payment: dict):
        self.test_payment = payment
        self.test_result.setText(f"{payment.get('state')}: {payment.get('customer_message') or ''}")
        if payment.get("pending"):
            self._poll_timer.start(poll_delay_ms(payment))
        else:
            self.status_panel.refresh()

    def _poll_test(self):
        if not self.test_payment:
            return
        from backend.mpesa_service import poll_payment
        pid = self.test_payment["id"]

        def done(result, error):
            if error is not None:
                self.test_result.setText(self._error_text(error) + " Still checking…")
                self._poll_timer.start(5000)
                return
            self._show_test(result)
        self._async(lambda: self._db_call(poll_payment, pid), done)

    def activate(self):
        if not self.profile:
            return
        from backend.mpesa_service import set_profile_status
        pid = self.profile["id"]
        try:
            self._db_call(set_profile_status, pid, True, True, commit=True)
        except Exception as exc:
            self._say(self._error_text(exc), ok=False)
            return
        self._say("M-Pesa phone prompts are on for this shop.")
        self.reload_profiles(select=pid)

    def deactivate(self):
        if not self.profile:
            return
        from backend.mpesa_service import set_profile_status
        pid = self.profile["id"]
        try:
            self._db_call(set_profile_status, pid, False, commit=True)
        except Exception as exc:
            self._say(self._error_text(exc), ok=False)
            return
        self._say("Turned off. Manual M-Pesa still works.")
        self.reload_profiles(select=pid)

    def register_c2b(self, force: bool = False):
        if not self.profile:
            return
        from backend.mpesa_service import register_c2b
        pid = self.profile["id"]
        if self.profile.get("environment") == "production" and self.profile.get("c2b_registered") and not self.run_sync:
            answer = QMessageBox.question(self, "Register C2B again?",
                                          "Production C2B URLs can be registered once. Continue only if you deleted "
                                          "them in the Daraja portal first.")
            force = answer == QMessageBox.Yes
        self._async(lambda: self._db_call(register_c2b, pid, "Completed", force),
                    self._after("C2B addresses registered with Safaricom."))

    def rotate_token(self):
        if not self.profile:
            return
        from backend.mpesa_service import update_profile
        pid = self.profile["id"]
        try:
            self._db_call(update_profile, pid, {"rotate_callback_token": True}, commit=True)
        except Exception as exc:
            self._say(self._error_text(exc), ok=False)
            return
        self._say("New callback address made. Register C2B again.")
        self.reload_profiles(select=pid)
