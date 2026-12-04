"""HTTP routes for the shop M-Pesa ledger. The browser never receives secrets."""
from __future__ import annotations

import os
import threading
import time

from flask import g, jsonify, request

from backend.num_input import strict_json_loads
from backend.request_ip import client_ip

from backend.mpesa_service import (
    MpesaSaleError,
    authenticate_profile,
    can_configure,
    can_operate,
    can_override,
    can_view,
    connect,
    create_profile,
    diagnostics,
    list_incoming,
    list_payments,
    list_unreconciled_manual,
    reconcile_manual,
    list_profiles,
    match_incoming,
    poll_payment,
    record_incoming,
    release_unknown,
    save_service_token,
    set_profile_status,
    start_stk,
    summary,
)


CALLBACK_MAX_BYTES = 16 * 1024  # a real STK callback is about 1-2 KB
_callback_hits: dict[str, list[float]] = {}
_callback_lock = threading.Lock()


def _callback_allowed_ips() -> set[str]:
    raw = os.environ.get("MBT_DARAJA_CALLBACK_ALLOWED_IPS", "")
    return {part.strip() for part in raw.split(",") if part.strip()}


def _callback_rate_limited(ip: str) -> bool:
    try:
        limit = max(1, int(os.environ.get("MBT_DARAJA_CALLBACKS_PER_MINUTE", "120")))
    except ValueError:
        limit = 120
    now = time.time()
    with _callback_lock:
        hits = [t for t in _callback_hits.get(ip, []) if now - t < 60]
        if len(hits) >= limit:
            _callback_hits[ip] = hits
            return True
        hits.append(now)
        _callback_hits[ip] = hits
        if len(_callback_hits) > 5000:  # keep memory bounded under a spray
            for key in list(_callback_hits)[:2500]:
                _callback_hits.pop(key, None)
        return False


def register(app, token_required):
    def _db():
        return connect()

    def _actor():
        return g.current_user or {}

    def _run(func, *args, commit=False):
        db = _db()
        try:
            result = func(db, _actor(), *args)
            if commit:
                db.commit()
            return jsonify(result)
        except MpesaSaleError as exc:
            db.rollback()
            return jsonify({"error": str(exc)}), 400
        finally:
            db.close()

    @app.route("/api/daraja/stk/callback", methods=["POST"])
    def daraja_stk_callback():
        # MBT-022: public endpoint. Cap the body, throttle per visitor IP and
        # honour an optional Safaricom IP allow-list. A callback never
        # settles a sale, so these limits only protect storage and logs.
        rejected = jsonify({"ResultCode": 1, "ResultDesc": "Rejected"})
        ip = client_ip(request)
        allowed = _callback_allowed_ips()
        if allowed and ip not in allowed:
            return rejected, 403
        if _callback_rate_limited(ip):
            return jsonify({"ResultCode": 1, "ResultDesc": "Too many requests"}), 429
        if (request.content_length or 0) > CALLBACK_MAX_BYTES:
            return rejected, 413
        raw = request.stream.read(CALLBACK_MAX_BYTES + 1)
        if len(raw) > CALLBACK_MAX_BYTES:
            return rejected, 413
        try:
            payload = strict_json_loads(raw.decode("utf-8") or "null")
        except (UnicodeDecodeError, ValueError):
            payload = None
        if not isinstance(payload, dict):
            return rejected, 400
        db = _db()
        try:
            from backend.mpesa_service import apply_stk_callback
            result = apply_stk_callback(db, payload)
            db.commit()
        except MpesaSaleError:
            db.rollback()
            return jsonify({"ResultCode": 1, "ResultDesc": "Rejected"}), 400
        finally:
            db.close()
        result["ResultCode"] = 0
        result["ResultDesc"] = "Accepted"
        return jsonify(result)

    @app.route("/api/mpesa/diagnostics", methods=["GET"])
    @token_required
    def mpesa_diagnostics():
        if not (can_view(_actor()) or can_operate(_actor())):
            return jsonify({"error": "You cannot view M-Pesa diagnostics."}), 403
        return _run(diagnostics, commit=True)

    @app.route("/api/mpesa/summary", methods=["GET"])
    @token_required
    def mpesa_summary():
        if not can_view(_actor()):
            return jsonify({"error": "You cannot view M-Pesa totals."}), 403
        return _run(summary)

    @app.route("/api/mpesa/profiles", methods=["GET"])
    @token_required
    def mpesa_profiles():
        if not can_operate(_actor()):
            return jsonify({"error": "You cannot view M-Pesa profiles."}), 403
        return _run(lambda db, actor: {"profiles": list_profiles(db, actor)})

    @app.route("/api/mpesa/profiles", methods=["POST"])
    @token_required
    def mpesa_create_profile():
        if not can_configure(_actor()):
            return jsonify({"error": "Only an admin can save a merchant profile."}), 403
        body = request.json or {}
        return _run(lambda db, actor: create_profile(db, actor, body), commit=True)

    @app.route("/api/mpesa/profiles/<profile_id>/activate", methods=["POST"])
    @token_required
    def mpesa_activate(profile_id):
        if not can_configure(_actor()):
            return jsonify({"error": "Only an admin can change a merchant profile."}), 403
        body = request.json or {}
        return _run(
            lambda db, actor: set_profile_status(
                db, actor, profile_id, True, bool(body.get("make_default"))
            ),
            commit=True,
        )

    @app.route("/api/mpesa/profiles/<profile_id>/deactivate", methods=["POST"])
    @token_required
    def mpesa_deactivate(profile_id):
        if not can_configure(_actor()):
            return jsonify({"error": "Only an admin can change a merchant profile."}), 403
        return _run(lambda db, actor: set_profile_status(db, actor, profile_id, False), commit=True)

    @app.route("/api/mpesa/profiles/<profile_id>/authenticate", methods=["POST"])
    @token_required
    def mpesa_authenticate(profile_id):
        if not can_view(_actor()):
            return jsonify({"error": "You cannot test this profile."}), 403
        return _run(lambda db, actor: authenticate_profile(db, actor, profile_id))

    @app.route("/api/mpesa/service-token", methods=["PUT"])
    @token_required
    def mpesa_service_token():
        if not can_configure(_actor()):
            return jsonify({"error": "Only an admin can save the service token."}), 403
        token = str((request.json or {}).get("service_token") or "")
        if len(token.strip()) < 8:
            return jsonify({"error": "Enter the payment service token."}), 400
        save_service_token(token)
        return jsonify({"success": True, "token_configured": True, "token_returned": False})

    @app.route("/api/mpesa/stk", methods=["POST"])
    @token_required
    def mpesa_stk():
        if not can_operate(_actor()):
            return jsonify({"error": "You cannot send a phone prompt."}), 403
        body = request.json or {}
        return _run(lambda db, actor: start_stk(
            db, actor,
            phone=str(body.get("phone") or ""),
            amount=body.get("amount"),
            profile_id=str(body.get("profile_id") or ""),
            sale_reference=str(body.get("sale_reference") or "SALE"),
            idempotency_key=str(body.get("idempotency_key") or ""),
            new_attempt_of=str(body.get("new_attempt_of") or ""),
        ))

    @app.route("/api/mpesa/payments/<payment_id>/poll", methods=["POST"])
    @token_required
    def mpesa_poll(payment_id):
        if not can_operate(_actor()):
            return jsonify({"error": "You cannot check this payment."}), 403
        return _run(lambda db, actor: poll_payment(db, actor, payment_id))

    @app.route("/api/mpesa/payments/<payment_id>/release", methods=["POST"])
    @token_required
    def mpesa_release(payment_id):
        if not can_override(_actor()):
            return jsonify({"error": "A manager must release an unknown payment."}), 403
        reason = str((request.json or {}).get("reason") or "")
        return _run(lambda db, actor: release_unknown(db, actor, payment_id, reason))

    @app.route("/api/mpesa/manual/unreconciled", methods=["GET"])
    @token_required
    def mpesa_manual_unreconciled():
        if not can_override(_actor()):
            return jsonify({"error": "A manager reviews typed-in M-Pesa codes."}), 403
        return _run(lambda db, actor: {"payments": list_unreconciled_manual(db, actor)})

    @app.route("/api/mpesa/payments/<payment_id>/reconcile", methods=["POST"])
    @token_required
    def mpesa_manual_reconcile(payment_id):
        if not can_override(_actor()):
            return jsonify({"error": "A manager reviews typed-in M-Pesa codes."}), 403
        body = request.json or {}
        return _run(lambda db, actor: reconcile_manual(
            db, actor, payment_id, bool(body.get("found_on_statement")),
            str(body.get("note") or "")), commit=True)

    @app.route("/api/mpesa/payments", methods=["GET"])
    @token_required
    def mpesa_payments():
        if not can_operate(_actor()):
            return jsonify({"error": "You cannot view M-Pesa payments."}), 403
        filters = {
            "state": request.args.get("state") or "",
            "verification": request.args.get("verification") or "",
            "profile_id": request.args.get("profile_id") or "",
            "kind": request.args.get("kind") or "",
        }
        return _run(lambda db, actor: {"payments": list_payments(db, actor, **filters)})

    @app.route("/api/mpesa/incoming", methods=["GET"])
    @token_required
    def mpesa_incoming_list():
        if not can_view(_actor()):
            return jsonify({"error": "You cannot view incoming payments."}), 403
        return _run(lambda db, actor: {"incoming": list_incoming(db, actor)})

    @app.route("/api/mpesa/incoming", methods=["POST"])
    @token_required
    def mpesa_incoming_create():
        if not can_override(_actor()):
            return jsonify({"error": "A manager records an incoming payment."}), 403
        return _run(lambda db, actor: record_incoming(db, actor, request.json or {}), commit=True)

    @app.route("/api/mpesa/incoming/<incoming_id>/match", methods=["POST"])
    @token_required
    def mpesa_incoming_match(incoming_id):
        if not can_override(_actor()):
            return jsonify({"error": "A manager matches an incoming payment."}), 403
        body = request.json or {}
        try:
            sale_id = int(body.get("sale_id"))
        except (TypeError, ValueError):
            return jsonify({"error": "Choose the sale to match."}), 400
        return _run(
            lambda db, actor: match_incoming(db, actor, incoming_id, sale_id, str(body.get("reason") or "")),
            commit=True,
        )
