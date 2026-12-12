"""Phone-prompt controls on the existing sale screen. Manual M-Pesa stays available.

3.1.114: Safaricom is never called on the Qt UI thread. Sending the prompt and
each status check run on a worker thread and hand their result back to the UI
thread. Polls wait as long as the server asks (next_poll_after_sec). The prompt
state is reset after every sale, cart clear and payment-method change so the
next customer never inherits the previous customer's payment.
"""
from __future__ import annotations

import threading
import uuid

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QComboBox, QLabel, QLineEdit, QPushButton

from desktop.utils.theme import C

PENDING = {"sending", "prompt_sent", "waiting", "preparing"}
IDLE_TEXT = "Manual M-Pesa is still available. A phone prompt is not payment until it is verified."
OFFLINE_TEXT = ("Could not reach the payment service ({}). Ask the customer to pay the Till/Paybill "
                "and type the M-Pesa code instead.")


def actor_from_user(user) -> dict:
    """The Main Till keeps the login as {'user': {...}, 'token': ...}; the M-Pesa service wants the inner user."""
    if isinstance(user, dict) and isinstance(user.get("user"), dict):
        return user["user"]
    return user if isinstance(user, dict) else {}


def validate_phone(text: str):
    """(True, '2547…') or (False, plain message). Same rules as the server."""
    from backend.mpesa_service import MpesaSaleError, normalize_phone
    try:
        return True, normalize_phone(text)
    except MpesaSaleError as exc:
        return False, str(exc)


def poll_delay_ms(payment: dict | None) -> int:
    try:
        sec = float((payment or {}).get("next_poll_after_sec") or 0)
    except (TypeError, ValueError):
        sec = 0
    if sec <= 0:
        return 2000
    return int(min(30.0, max(1.0, sec)) * 1000)


def _run_async(tab, work, done) -> None:
    """Run work() on a worker thread, then done(result, error) on the UI thread if the sale is unchanged."""
    gen = getattr(tab, "_mpesa_gen", 0)

    def _worker():
        result, error = None, None
        try:
            result = work()
        except Exception as exc:  # network, database, service errors: never crash the till
            error = exc

        def _deliver():
            if getattr(tab, "_mpesa_gen", 0) != gen:
                return  # the sale was reset while Safaricom was answering
            tab._mpesa_busy = False
            try:
                done(result, error)
            except RuntimeError:
                pass  # widget closed

        from desktop.utils.qt_dispatch import run_on_ui_thread
        if not run_on_ui_thread(_deliver):
            tab._mpesa_busy = False

    tab._mpesa_busy = True
    thread = threading.Thread(target=_worker, daemon=True, name="MBT-MpesaPrompt")
    tab._mpesa_thread = thread
    thread.start()


def wire_mpesa_prompt(tab) -> None:
    frame = getattr(tab, "_mpesa_frame", None)
    if frame is None or getattr(tab, "_mpesa_prompt_wired", False):
        return
    tab._mpesa_prompt_wired = True
    layout = frame.layout()
    tab._mpesa_profile = QComboBox()
    tab._mpesa_profile.setMinimumHeight(36)
    tab._mpesa_phone = QLineEdit()
    tab._mpesa_phone.setPlaceholderText("Customer phone for the prompt, 07…")
    tab._mpesa_phone.setMinimumHeight(40)
    tab._mpesa_prompt_status = QLabel(IDLE_TEXT)
    tab._mpesa_prompt_status.setWordWrap(True)
    tab._mpesa_prompt_status.setStyleSheet(
        f"color:{C['text2']}; font-size:12px; background:transparent;"
    )
    send = QPushButton("Send phone prompt")
    send.setMinimumHeight(40)
    send.clicked.connect(lambda: _send(tab))
    tab._mpesa_send_btn = send
    layout.addWidget(tab._mpesa_profile)
    layout.addWidget(tab._mpesa_phone)
    layout.addWidget(send)
    layout.addWidget(tab._mpesa_prompt_status)
    tab._mpesa_payment_id = ""
    tab._mpesa_prompt_state = ""
    tab._mpesa_idempotency = ""
    tab._mpesa_retry_of = ""
    tab._mpesa_busy = False
    tab._mpesa_gen = 0
    tab._mpesa_timer = QTimer(tab)
    tab._mpesa_timer.setSingleShot(True)
    tab._mpesa_timer.timeout.connect(lambda: _poll(tab))
    _load_profiles(tab)


def reset_mpesa_prompt(tab) -> None:
    """Forget the previous customer's prompt (after a sale, a cart clear or a method change)."""
    if not getattr(tab, "_mpesa_prompt_wired", False):
        return
    tab._mpesa_gen = getattr(tab, "_mpesa_gen", 0) + 1
    timer = getattr(tab, "_mpesa_timer", None)
    if timer is not None:
        timer.stop()
    tab._mpesa_payment_id = ""
    tab._mpesa_prompt_state = ""
    tab._mpesa_idempotency = ""
    tab._mpesa_retry_of = ""
    tab._mpesa_busy = False
    try:
        tab._mpesa_phone.clear()
        tab._mpesa_prompt_status.setText(IDLE_TEXT)
        tab._mpesa_send_btn.setEnabled(True)
        tab._mpesa_send_btn.setText("Send phone prompt")
    except (AttributeError, RuntimeError):
        pass


def _load_profiles(tab) -> None:
    from backend.mpesa_service import MpesaSaleError, connect, list_profiles
    combo = tab._mpesa_profile
    combo.clear()
    combo.addItem("Manual only", "")
    try:
        db = connect()
    except Exception:
        return
    try:
        rows = list_profiles(db, actor_from_user(getattr(tab, "user", {}) or {}))
    except (MpesaSaleError, Exception):
        rows = []
    finally:
        db.close()
    for row in rows:
        if row.get("status") != "active":
            continue
        label = row.get("name") or "Profile"
        if row.get("till_number"):
            label += f" · Till {row['till_number']}"
        if row.get("paybill_number"):
            label += f" · Paybill {row['paybill_number']}"
        combo.addItem(label, row.get("id"))
        if row.get("is_default"):
            combo.setCurrentIndex(combo.count() - 1)


def _amount(tab) -> float:
    if hasattr(tab, "_tender_lines") and hasattr(tab, "_using_tender_lines") and tab._using_tender_lines():
        from backend.mpesa_service import _is_mpesa
        return round(sum(
            float(row.get("amount") or 0)
            for row in tab._tender_lines.rows()
            if _is_mpesa(str(row.get("method") or ""))
        ), 2)
    method = tab._pay.currentText() if hasattr(tab, "_pay") else "M-Pesa"
    if method == "M-Pesa" and hasattr(tab, "_amount_due"):
        return float(tab._amount_due() or 0)
    if hasattr(tab, "_elec_portion"):
        return float(tab._elec_portion() or 0)
    return float(tab._paid.value() or 0) if hasattr(tab, "_paid") else 0


def _apply(tab, payment: dict) -> None:
    tab._mpesa_payment_id = payment.get("id") or ""
    state = payment.get("state") or ""
    tab._mpesa_prompt_state = state
    text = payment.get("customer_message") or state
    pending = payment.get("pending") if "pending" in payment else state in PENDING
    tab._mpesa_retry_of = tab._mpesa_payment_id if payment.get("retry_allowed") else ""
    if state == "verified" and payment.get("receipt_code"):
        tab._mpesa_ref.setText(payment["receipt_code"])
        text = "Paid ✓ " + text
    tab._mpesa_prompt_status.setText(text)
    btn = getattr(tab, "_mpesa_send_btn", None)
    if btn is not None:
        btn.setEnabled(not pending and state != "verified")
        btn.setText("Retry prompt" if tab._mpesa_retry_of else ("Waiting…" if pending else "Send phone prompt"))
    if pending:
        tab._mpesa_timer.start(poll_delay_ms(payment))
    else:
        tab._mpesa_timer.stop()


def _send(tab) -> None:
    if getattr(tab, "_mpesa_busy", False):
        return
    profile_id = tab._mpesa_profile.currentData() or ""
    if not profile_id:
        tab._mpesa_prompt_status.setText("Choose an active merchant profile, or record the code manually.")
        return
    ok, phone = validate_phone(tab._mpesa_phone.text())
    if not ok:
        tab._mpesa_prompt_status.setText(phone)
        return
    retry_of = getattr(tab, "_mpesa_retry_of", "") or ""
    if retry_of or not tab._mpesa_idempotency:
        tab._mpesa_idempotency = str(uuid.uuid4())
    actor = actor_from_user(getattr(tab, "user", {}) or {})
    amount = _amount(tab)
    key = tab._mpesa_idempotency
    tab._mpesa_prompt_status.setText("Sending the prompt to the customer's phone…")
    tab._mpesa_send_btn.setEnabled(False)

    def work():
        from backend.mpesa_service import connect, start_stk
        db = connect()
        try:
            return start_stk(db, actor, phone=phone, amount=amount, profile_id=str(profile_id),
                             sale_reference="", idempotency_key=key, new_attempt_of=retry_of)
        finally:
            db.close()

    def done(payment, error):
        if error is not None:
            _show_error(tab, error)
            return
        _apply(tab, payment)

    _run_async(tab, work, done)


def _show_error(tab, error) -> None:
    from backend.mpesa_service import MpesaSaleError
    if isinstance(error, MpesaSaleError):
        text = str(error)
    else:
        text = OFFLINE_TEXT.format(error.__class__.__name__)
    tab._mpesa_prompt_status.setText(text)
    btn = getattr(tab, "_mpesa_send_btn", None)
    if btn is not None:
        btn.setEnabled(True)


def _poll(tab) -> None:
    if not tab._mpesa_payment_id:
        return
    if getattr(tab, "_mpesa_busy", False):
        tab._mpesa_timer.start(1000)
        return
    actor = actor_from_user(getattr(tab, "user", {}) or {})
    payment_id = tab._mpesa_payment_id

    def work():
        from backend.mpesa_service import connect, poll_payment
        db = connect()
        try:
            return poll_payment(db, actor, payment_id)
        finally:
            db.close()

    def done(payment, error):
        if error is not None:
            from backend.mpesa_service import MpesaSaleError
            if isinstance(error, MpesaSaleError):
                _show_error(tab, error)
                return
            # A network blip: keep waiting, try again shortly.
            tab._mpesa_prompt_status.setText(OFFLINE_TEXT.format(error.__class__.__name__) + " Still checking…")
            tab._mpesa_timer.start(5000)
            return
        _apply(tab, payment)

    _run_async(tab, work, done)
