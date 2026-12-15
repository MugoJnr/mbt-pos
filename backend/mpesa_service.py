"""Shop M-Pesa ledger.

The till and the web dashboard both use this module. Daraja credentials stay
encrypted on this computer (backend/daraja_secrets.py), or on the legacy payment
service. A prompt acknowledgement is not a payment. A sale is marked verified
only after a status query and the Safaricom callback agree on the same amount.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlparse

from mbt_paths import get_data_dir, get_db_path


class MpesaSaleError(ValueError):
    """The sale must not be saved with this M-Pesa claim."""


OPEN_STATES = {"preparing", "sending", "prompt_sent", "waiting", "unknown"}
TERMINAL_STATES = {"verified", "failed", "cancelled", "timeout", "rejected"}
STK_CALLBACK_PATH = "/api/payments/mobile/stk/callback"
C2B_VALIDATE_PATH = "/api/payments/mobile/c2b/validate"
C2B_CONFIRM_PATH = "/api/payments/mobile/c2b/confirm"
SANDBOX_TEST_MSISDN = "254708374149"
_CODE = re.compile(r"^[A-Z0-9]{6,12}$")
_PHONE_DIGITS = re.compile(r"\D+")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


_LEGACY_PAYMENT_COLUMNS = (
    ("profile_id", "TEXT"),
    ("branch_id", "INTEGER"),
    ("kind", "TEXT"),
    ("state", "TEXT"),
    ("amount_shillings", "INTEGER"),
    ("amount_text", "TEXT"),
    ("phone", "TEXT"),
    ("sale_reference", "TEXT"),
    ("receipt_code", "TEXT"),
    ("verification", "TEXT DEFAULT 'unverified'"),
    ("provider", "TEXT"),
    ("result_code", "TEXT"),
    ("result_detail", "TEXT"),
    ("released", "INTEGER NOT NULL DEFAULT 0"),
    ("evidence_json", "TEXT"),
    ("reconciled_at", "TEXT"),
    ("reconciled_by", "TEXT"),
    ("reconcile_note", "TEXT"),
)


def _table_columns(db, table: str) -> dict:
    return {row[1]: row for row in db.execute(f"PRAGMA table_info({table})").fetchall()}


def _ensure_payment_columns(db) -> None:
    """Add the current payment columns to a shop database that already has the older table."""
    present = _table_columns(db, "mpesa_payments")
    if not present:
        return
    for name, declaration in _LEGACY_PAYMENT_COLUMNS:
        if name not in present:
            db.execute(f"ALTER TABLE mpesa_payments ADD COLUMN {name} {declaration}")


def _is_mpesa(name: str) -> bool:
    key = str(name or "").lower().replace("-", "").replace(" ", "")
    return "mpesa" in key


def sale_uses_mpesa(method: str, electronic_method: str = "", tenders=None) -> bool:
    """True only when this sale actually takes an M-Pesa amount."""
    rows = tenders if isinstance(tenders, list) else []
    return (
        _is_mpesa(method)
        or _is_mpesa(electronic_method)
        or any(_is_mpesa(str(row.get("method") or "")) for row in rows if isinstance(row, dict))
    )


def _role(actor) -> str:
    if isinstance(actor, dict):
        return str(actor.get("role") or "").lower()
    return str(actor or "").lower()


def _actor_name(actor) -> str:
    if isinstance(actor, dict):
        return str(actor.get("username") or actor.get("full_name") or "staff")
    return "staff"


def can_configure(actor) -> bool:
    return _role(actor) in {"admin", "superadmin"}


def can_view(actor) -> bool:
    return _role(actor) in {"manager", "admin", "superadmin"}


def can_operate(actor) -> bool:
    return _role(actor) in {"cashier", "manager", "admin", "superadmin"}


def can_override(actor) -> bool:
    return _role(actor) in {"manager", "admin", "superadmin"}


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(get_db_path(), timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


SCHEMA_VERSION = "3.1.114-1"
_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY: set = set()

_PROFILE_COLUMNS = (
    ("name", "TEXT"), ("merchant_type", "TEXT"), ("till_number", "TEXT"), ("paybill_number", "TEXT"),
    ("shortcode", "TEXT"), ("business_name", "TEXT"), ("account_reference_label", "TEXT"),
    ("callback_url", "TEXT"), ("branch_id", "INTEGER"), ("environment", "TEXT DEFAULT 'sandbox'"),
    ("status", "TEXT DEFAULT 'draft'"), ("is_default", "INTEGER NOT NULL DEFAULT 0"),
    ("credentials_stored", "INTEGER NOT NULL DEFAULT 0"), ("created_at", "TEXT"), ("updated_at", "TEXT"),
    ("mode", "TEXT"), ("public_base_url", "TEXT"), ("callback_token", "TEXT"), ("key_hint", "TEXT"),
    ("go_live_confirmed", "INTEGER NOT NULL DEFAULT 0"), ("go_live_confirmed_by", "TEXT"),
    ("go_live_confirmed_at", "TEXT"), ("c2b_registered", "INTEGER NOT NULL DEFAULT 0"),
    ("c2b_validation_url", "TEXT"), ("c2b_confirmation_url", "TEXT"), ("c2b_registered_at", "TEXT"),
    ("c2b_response", "TEXT"), ("last_auth_at", "TEXT"), ("last_auth_ok", "INTEGER"),
    ("last_tested_at", "TEXT"), ("last_test_ok", "INTEGER"), ("last_test_payment_id", "TEXT"),
    ("last_error", "TEXT"), ("last_error_code", "TEXT"), ("last_error_kind", "TEXT"), ("last_error_at", "TEXT"),
)
_EXTRA_PAYMENT_COLUMNS = (
    ("phone_masked", "TEXT"), ("checkout_request_id", "TEXT"), ("merchant_request_id", "TEXT"),
    ("sale_id", "INTEGER"), ("created_at", "TEXT"), ("updated_at", "TEXT"),
    ("late_paid_alert", "INTEGER NOT NULL DEFAULT 0"), ("next_poll_at", "TEXT"),
    ("poll_count", "INTEGER NOT NULL DEFAULT 0"), ("prompt_sent_at", "TEXT"), ("last_error", "TEXT"),
)
_INCOMING_COLUMNS = (
    ("provider_ref", "TEXT"), ("profile_id", "TEXT"), ("amount_shillings", "INTEGER"), ("phone_masked", "TEXT"),
    ("account_reference", "TEXT"), ("state", "TEXT DEFAULT 'unmatched'"), ("sale_id", "INTEGER"),
    ("detail", "TEXT"), ("created_at", "TEXT"), ("updated_at", "TEXT"), ("source", "TEXT"),
    ("trans_time", "TEXT"), ("first_name", "TEXT"), ("payment_id", "TEXT"),
)
_CALLBACK_COLUMNS = (
    ("checkout_request_id", "TEXT"), ("payload_hash", "TEXT"), ("matched", "INTEGER NOT NULL DEFAULT 0"),
    ("detail", "TEXT"), ("created_at", "TEXT"), ("kind", "TEXT"), ("profile_id", "TEXT"), ("result", "TEXT"),
)
_AUDIT_COLUMNS = (("payment_id", "TEXT"), ("actor", "TEXT"), ("action", "TEXT"), ("detail", "TEXT"), ("created_at", "TEXT"))


def _add_missing_columns(db, table: str, columns) -> None:
    present = _table_columns(db, table)
    if not present:
        return
    for name, declaration in columns:
        if name not in present:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")


def _db_identity(db):
    try:
        for row in db.execute("PRAGMA database_list").fetchall():
            if row[1] == "main" and row[2]:
                import os
                st = os.stat(row[2])
                return (os.path.abspath(row[2]), st.st_ino, st.st_dev)
    except (sqlite3.Error, OSError):
        return None
    return None


def _schema_current(db) -> bool:
    try:
        row = db.execute("SELECT value FROM mpesa_schema_meta WHERE key='version'").fetchone()
    except sqlite3.Error:
        return False
    return bool(row) and str(row[0]) == SCHEMA_VERSION


def _dedupe_unique(db, column: str) -> int:
    """Move duplicate receipt codes / references aside so the unique index can be built."""
    moved = 0
    dups = db.execute(
        f"SELECT {column} FROM mpesa_payments WHERE {column} IS NOT NULL AND {column} != '' "
        f"GROUP BY {column} HAVING COUNT(*) > 1"
    ).fetchall()
    cols = _table_columns(db, "mpesa_payments")
    order = []
    if "sale_id" in cols:
        order.append("(sale_id IS NULL)")
    if "state" in cols:
        order.append("(state != 'verified')")
    order.append("rowid")
    for (value,) in dups:
        rows = db.execute(
            f"SELECT rowid, * FROM mpesa_payments WHERE {column}=? ORDER BY {', '.join(order)}", (value,)
        ).fetchall()
        for extra in rows[1:]:
            db.execute(
                "INSERT INTO mpesa_payment_conflicts (payment_id, column_name, value, reason, created_at) "
                "VALUES (?,?,?,?,?)",
                (str(extra["id"] if "id" in extra.keys() else extra[0]), column, str(value),
                 "Duplicate value found during the 3.1.114 schema upgrade; kept on the first row.", _now()),
            )
            db.execute(f"UPDATE mpesa_payments SET {column}=NULL WHERE rowid=?", (extra[0],))
            moved += 1
    return moved


def migrate_mpesa_schema(db: sqlite3.Connection, force: bool = False) -> None:
    """Create and upgrade every M-Pesa table once per database. Reads stay read-only afterwards."""
    ident = _db_identity(db)
    if not force and ident is not None and ident in _SCHEMA_READY:
        return
    if not force and _schema_current(db):
        if ident is not None:
            _SCHEMA_READY.add(ident)
        return
    with _SCHEMA_LOCK:
        was_in_tx = db.in_transaction
        _create_and_upgrade(db)
        if not was_in_tx:
            db.commit()
            if ident is not None:
                _SCHEMA_READY.add(ident)


def reset_schema_cache() -> None:
    _SCHEMA_READY.clear()


def ensure_tables(db: sqlite3.Connection) -> None:
    """Kept for callers and tests: the cached, idempotent migration."""
    migrate_mpesa_schema(db)


def _create_and_upgrade(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS mpesa_profiles (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            merchant_type TEXT NOT NULL,
            till_number TEXT,
            paybill_number TEXT,
            shortcode TEXT,
            business_name TEXT,
            account_reference_label TEXT,
            callback_url TEXT,
            branch_id INTEGER,
            environment TEXT NOT NULL DEFAULT 'sandbox',
            status TEXT NOT NULL DEFAULT 'draft',
            is_default INTEGER NOT NULL DEFAULT 0,
            credentials_stored INTEGER NOT NULL DEFAULT 0,
            created_at TEXT,
            updated_at TEXT
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS mpesa_payments (
            id TEXT PRIMARY KEY,
            idempotency_key TEXT UNIQUE,
            profile_id TEXT,
            branch_id INTEGER,
            kind TEXT NOT NULL,
            state TEXT NOT NULL,
            amount_shillings INTEGER,
            amount_text TEXT,
            phone TEXT,
            phone_masked TEXT,
            sale_reference TEXT,
            checkout_request_id TEXT,
            merchant_request_id TEXT,
            receipt_code TEXT,
            verification TEXT NOT NULL DEFAULT 'unverified',
            provider TEXT,
            result_code TEXT,
            result_detail TEXT,
            sale_id INTEGER,
            released INTEGER NOT NULL DEFAULT 0,
            created_at TEXT,
            updated_at TEXT
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS mpesa_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            payment_id TEXT, actor TEXT, action TEXT, detail TEXT, created_at TEXT
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS mpesa_incoming (
            id TEXT PRIMARY KEY,
            provider_ref TEXT UNIQUE,
            profile_id TEXT,
            amount_shillings INTEGER,
            phone_masked TEXT,
            account_reference TEXT,
            state TEXT NOT NULL,
            sale_id INTEGER,
            detail TEXT,
            created_at TEXT,
            updated_at TEXT
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS mpesa_callbacks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            checkout_request_id TEXT, payload_hash TEXT, matched INTEGER NOT NULL DEFAULT 0,
            detail TEXT, created_at TEXT
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS mpesa_payment_conflicts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            payment_id TEXT, column_name TEXT, value TEXT, reason TEXT, created_at TEXT
        )"""
    )
    db.execute("CREATE TABLE IF NOT EXISTS mpesa_schema_meta (key TEXT PRIMARY KEY, value TEXT)")
    _add_missing_columns(db, "mpesa_profiles", _PROFILE_COLUMNS)
    _ensure_payment_columns(db)
    _add_missing_columns(db, "mpesa_payments", _EXTRA_PAYMENT_COLUMNS + (("evidence_json", "TEXT"),))
    _add_missing_columns(db, "mpesa_incoming", _INCOMING_COLUMNS)
    _add_missing_columns(db, "mpesa_callbacks", _CALLBACK_COLUMNS)
    _add_missing_columns(db, "mpesa_audit", _AUDIT_COLUMNS)
    db.execute("UPDATE mpesa_incoming SET state='unmatched' WHERE state IS NULL OR state=''")
    for column, index in (("receipt_code", "mpesa_receipt_code_unique"), ("sale_reference", "mpesa_sale_reference_unique")):
        _dedupe_unique(db, column)
        try:
            db.execute(
                f"""CREATE UNIQUE INDEX IF NOT EXISTS {index}
                    ON mpesa_payments({column})
                    WHERE {column} IS NOT NULL AND {column} != ''"""
            )
        except sqlite3.IntegrityError:  # pragma: no cover - dedupe above prevents it
            pass
    db.execute("CREATE INDEX IF NOT EXISTS mpesa_payments_checkout ON mpesa_payments(checkout_request_id)")
    sales_cols = _table_columns(db, "sales")
    if sales_cols:
        if "mpesa_verification" not in sales_cols:
            db.execute("ALTER TABLE sales ADD COLUMN mpesa_verification TEXT")
    db.execute(
        "INSERT INTO mpesa_schema_meta (key, value) VALUES ('version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (SCHEMA_VERSION,),
    )


def normalize_phone(raw: str) -> str:
    """Strict Kenyan mobile number: 07XXXXXXXX, 01XXXXXXXX, 2547/2541XXXXXXXX, +2547/+2541XXXXXXXX."""
    text = str(raw or "").strip()
    if not text:
        raise MpesaSaleError("Enter the customer's M-Pesa phone number, for example 0712 345 678.")
    compact = re.sub(r"[\s\-().]", "", text)
    if not re.fullmatch(r"\+?\d+", compact):
        raise MpesaSaleError("The phone number can only contain digits (and a leading +). Example: 0712 345 678.")
    digits = compact.lstrip("+")
    if compact.startswith("+") and not digits.startswith("254"):
        raise MpesaSaleError("Only Kenyan (+254) M-Pesa numbers can receive a phone prompt.")
    if digits.startswith("254"):
        local = digits[3:]
    elif digits.startswith("0"):
        local = digits[1:]
    elif len(digits) == 9:
        local = digits
    else:
        raise MpesaSaleError("Enter the phone as 07XXXXXXXX, 01XXXXXXXX or +2547XXXXXXXX.")
    if len(local) < 9:
        raise MpesaSaleError("That phone number is too short. A Kenyan mobile number has 10 digits, like 0712 345 678.")
    if len(local) > 9:
        raise MpesaSaleError("That phone number is too long. A Kenyan mobile number has 10 digits, like 0712 345 678.")
    if local[0] not in "17":
        raise MpesaSaleError("That is not a Kenyan mobile number. It must start with 07 or 01 (or 2547 / 2541).")
    return "254" + local


def mask_phone(phone: str) -> str:
    if len(phone) < 7:
        return "hidden"
    return phone[:4] + "***" + phone[-3:]


def normalize_code(raw: str) -> str:
    code = re.sub(r"[^A-Za-z0-9]", "", (raw or "")).upper()
    if not code:
        return ""
    if not _CODE.fullmatch(code):
        raise MpesaSaleError("The M-Pesa code must be 6 to 12 letters or numbers.")
    return code


def whole_shillings(amount) -> int:
    try:
        number = round(float(amount), 2)
    except (TypeError, ValueError):
        raise MpesaSaleError("Enter the amount to request.")
    if number <= 0:
        raise MpesaSaleError("The M-Pesa amount must be more than zero.")
    if abs(number - round(number)) > 0.001:
        raise MpesaSaleError(
            "A phone prompt can request whole shillings only. Record the cents as a manual payment."
        )
    return int(round(number))


def _setting(db, key: str, default: str = "") -> str:
    try:
        row = db.execute("SELECT value FROM system_settings WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return default
    if not row or row[0] is None:
        return default
    return str(row[0])


def _set_setting(db, key: str, value: str) -> None:
    db.execute(
        "INSERT INTO system_settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def shop_tenant(db) -> str:
    current = _setting(db, "mpesa_tenant_id")
    if current:
        return current
    tenant = "shop-" + uuid.uuid4().hex
    _set_setting(db, "mpesa_tenant_id", tenant)
    return tenant


def _gateway_file() -> str:
    import os
    return os.path.join(get_data_dir(), "mpesa_service.json")


def gateway_config(db) -> dict:
    url = _setting(db, "daraja_gateway_url").strip().rstrip("/")
    token = ""
    try:
        with open(_gateway_file(), encoding="utf-8") as handle:
            loaded = json.load(handle)
        token = str(loaded.get("service_token") or "")
    except (OSError, json.JSONDecodeError):
        token = ""
    return {"url": url, "token_configured": bool(token), "_token": token}


def save_service_token(token: str) -> None:
    import os
    path = _gateway_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"service_token": token.strip()}, handle)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _audit(db, payment_id: str, actor, action: str, detail: str) -> None:
    db.execute(
        "INSERT INTO mpesa_audit (payment_id, actor, action, detail, created_at) VALUES (?,?,?,?,?)",
        (payment_id, _actor_name(actor), action, detail[:300], _now()),
    )


def _public_payment(row) -> dict:
    data = dict(row)
    data.pop("phone", None)
    data.pop("idempotency_key", None)
    data["simulated"] = data.get("provider") == "mock"
    data["safaricom_confirmed"] = data.get("verification") == "verified_daraja"
    flag = int(data.get("late_paid_alert") or 0)
    data["late_paid_alert"] = flag == 1
    data["late_paid_resolved"] = flag == 2
    state = data.get("state")
    if state == "verified" and data.get("simulated"):
        data["customer_message"] = "Simulated sandbox result. Safaricom was not contacted."
    elif state == "verified":
        code = data.get("receipt_code") or ""
        data["customer_message"] = f"Paid. M-Pesa receipt {code}." if code else "Payment verified by a status query."
    elif state == "unknown":
        data["customer_message"] = data.get("result_detail") or "The result is unknown. Another prompt will not be sent."
        if "Another prompt" not in data["customer_message"]:
            data["customer_message"] += " Another prompt will not be sent until a manager releases it."
    elif state == "prompt_sent":
        data["customer_message"] = "Prompt sent. Waiting for the customer to enter their PIN. This is not payment."
    elif state == "waiting":
        data["customer_message"] = data.get("result_detail") or "Waiting for the amount and receipt. This is not payment."
    elif state == "late_paid_review":
        data["customer_message"] = data.get("result_detail") or "Customer paid after the prompt ended. A manager must review."
    else:
        data["customer_message"] = data.get("result_detail") or state or ""
    data["pending"] = state in {"sending", "prompt_sent", "waiting"}
    data["final"] = state in TERMINAL_STATES or state == "late_paid_review"
    data["retry_allowed"] = state in {"failed", "cancelled", "timeout", "rejected"} or (
        state == "unknown" and bool(data.get("released")))
    nxt = data.get("next_poll_at")
    data["next_poll_after_sec"] = 0
    if nxt and data["pending"]:
        try:
            delta = (datetime.fromisoformat(nxt) - datetime.now(timezone.utc)).total_seconds()
            data["next_poll_after_sec"] = max(0, int(round(delta)))
        except (TypeError, ValueError):
            pass
    return data


def _public_base(url: str) -> str:
    parsed = urlparse((url or "").strip())
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def profile_urls(row) -> dict:
    """The callback URLs for one profile. They contain the profile's secret token."""
    data = dict(row)
    base = (data.get("public_base_url") or "").rstrip("/")
    token = data.get("callback_token") or ""
    if base and token:
        return {
            "stk_callback_url": f"{base}{STK_CALLBACK_PATH}/{token}",
            "c2b_validation_url": f"{base}{C2B_VALIDATE_PATH}/{token}",
            "c2b_confirmation_url": f"{base}{C2B_CONFIRM_PATH}/{token}",
        }
    return {"stk_callback_url": data.get("callback_url") or "", "c2b_validation_url": "", "c2b_confirmation_url": ""}


def _stk_callback_url(row) -> str:
    return profile_urls(row)["stk_callback_url"]


def _profile_mode(db, row) -> str:
    mode = (row["mode"] if "mode" in row.keys() else "") or ""
    if mode in {"direct", "gateway"}:
        return mode
    from backend.daraja_secrets import secrets_state
    if secrets_state(row["id"]) != "missing":
        return "direct"
    return "gateway" if gateway_config(db)["url"] else "direct"


def _public_profile(row, include_urls: bool = False) -> dict:
    data = dict(row)
    token = data.pop("callback_token", None)
    data.pop("c2b_response", None)
    data["credentials_stored"] = bool(data.get("credentials_stored"))
    data["is_default"] = bool(data.get("is_default"))
    data["go_live_confirmed"] = bool(data.get("go_live_confirmed"))
    data["c2b_registered"] = bool(data.get("c2b_registered"))
    for key in ("last_auth_ok", "last_test_ok"):
        if data.get(key) is not None:
            data[key] = bool(data[key])
    data["secrets_visible"] = False
    data["callback_token_set"] = bool(token)
    try:
        from backend.daraja_secrets import secrets_state
        data["credentials_state"] = secrets_state(data["id"]) if data.get("mode") != "gateway" else (
            "ok" if data["credentials_stored"] else "missing")
    except Exception:
        data["credentials_state"] = "unreadable"
    data["key_hint"] = ("••••" + data["key_hint"]) if data.get("key_hint") else ""
    if include_urls:
        urls = profile_urls({**dict(row)})
        data.update(urls)
    else:
        data.pop("c2b_validation_url", None)
        data.pop("c2b_confirmation_url", None)
        if token and data.get("public_base_url"):
            data["callback_url"] = (data.get("public_base_url") or "").rstrip("/") + STK_CALLBACK_PATH + "/••••"
    return data


def current_branch_id(db):
    try:
        row = db.execute("SELECT id FROM cc_branches WHERE is_current=1 LIMIT 1").fetchone()
    except sqlite3.Error:
        return None
    return int(row[0]) if row else None


def list_profiles(db, actor) -> list:
    if not can_operate(actor):
        raise MpesaSaleError("You cannot view M-Pesa profiles.")
    ensure_tables(db)
    rows = db.execute("SELECT * FROM mpesa_profiles ORDER BY is_default DESC, name").fetchall()
    branch = current_branch_id(db)
    visible = []
    for row in rows:
        if _role(actor) in {"cashier", "manager"} and row["branch_id"] and branch and int(row["branch_id"]) != branch:
            continue
        if _role(actor) == "cashier" and row["status"] != "active":
            continue
        visible.append(_public_profile(row, include_urls=can_configure(actor)))
    return visible


def get_profile(db, actor, profile_id: str) -> dict:
    if not can_view(actor):
        raise MpesaSaleError("You cannot view this merchant profile.")
    ensure_tables(db)
    row = db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (profile_id,)).fetchone()
    if not row:
        raise MpesaSaleError("That merchant profile is not on this shop.")
    out = _public_profile(row, include_urls=can_configure(actor))
    out["status_detail"] = connection_status(db, actor, profile_id=profile_id)
    return out


def _lab(db, method: str, path: str, body: dict | None = None, timeout: int = 20):
    cfg = gateway_config(db)
    if not cfg["url"]:
        raise MpesaSaleError("Set the payment service address in M-Pesa settings. Checkout was not sent.")
    url = cfg["url"] + path
    payload = None if body is None else json.dumps(body).encode()
    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": shop_tenant(db),
        "Accept": "application/json",
    }
    if cfg["_token"]:
        headers["Authorization"] = "Bearer " + cfg["_token"]
    req = urlrequest.Request(url, data=payload, headers=headers, method=method)
    try:
        with urlrequest.urlopen(req, timeout=timeout) as response:
            raw = response.read().decode() or "{}"
            parsed = json.loads(raw)
            return response.status, parsed if isinstance(parsed, dict) else {"raw": parsed}
    except urlerror.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:240]
        try:
            parsed = json.loads(detail)
            detail = str(parsed.get("detail") or parsed.get("error") or detail)
        except json.JSONDecodeError:
            pass
        raise MpesaSaleError(f"Payment service returned HTTP {exc.code}. {detail}") from exc
    except (urlerror.URLError, TimeoutError, OSError) as exc:
        raise MpesaSaleError("Payment service did not answer. No second prompt was sent.") from exc


def _direct_client(profile, secrets: dict):
    from backend.daraja_client import DarajaClient
    if profile["merchant_type"] == "till":
        party_b = profile["till_number"] or ""
        if not party_b:
            raise MpesaSaleError("Enter the Buy Goods Till number on this profile. No prompt was sent.")
    else:
        party_b = profile["paybill_number"] or profile["shortcode"] or ""
    return DarajaClient(
        environment=profile["environment"] or "sandbox",
        consumer_key=secrets["consumer_key"],
        consumer_secret=secrets["consumer_secret"],
        shortcode=profile["shortcode"] or "",
        passkey=secrets["passkey"],
        merchant_type=profile["merchant_type"] or "",
        party_b=party_b,
        callback_url=_stk_callback_url(profile),
    )


def _truthy(value) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"} or value is True


def _digits_field(value, label: str, required: bool) -> str:
    text = re.sub(r"\s+", "", str(value or ""))
    if not text:
        if required:
            raise MpesaSaleError(f"Enter the {label}.")
        return ""
    if not re.fullmatch(r"\d{5,8}", text):
        raise MpesaSaleError(f"The {label} must be 5 to 8 digits.")
    return text


def _resolve_numbers(merchant_type: str, fields: dict, current: dict | None = None) -> dict:
    """Buy Goods Till: BusinessShortCode = Store / Head Office number, PartyB = Till number.
    Paybill: BusinessShortCode = PartyB = Paybill number."""
    cur = current or {}
    pick = lambda key: fields[key] if key in fields else cur.get(key)  # noqa: E731
    if merchant_type == "till":
        till = _digits_field(pick("till_number"), "Till number (on the green Lipa na M-Pesa sticker)", False)
        store = _digits_field(pick("shortcode") or pick("store_number"), "Store / Head Office number (the Go Live shortcode)", False)
        if _truthy(fields.get("till_same_as_shortcode")):
            till = till or store
            store = store or till
        if not till:
            raise MpesaSaleError(
                "Enter the Till number (on the green Lipa na M-Pesa sticker). If your Till number is also "
                "your Go Live shortcode, tick 'My Till number is also my shortcode'.")
        if not store:
            raise MpesaSaleError(
                "Enter the Store / Head Office number Safaricom used at Go Live (sandbox: 174379). If it is the "
                "same as the Till number, tick 'My Till number is also my shortcode'.")
        return {"shortcode": store, "till_number": till, "paybill_number": ""}
    if merchant_type == "paybill":
        paybill = _digits_field(pick("paybill_number") or pick("shortcode"), "Paybill number", True)
        return {"shortcode": paybill, "paybill_number": paybill, "till_number": ""}
    raise MpesaSaleError("Choose Buy Goods Till or Paybill. (Pochi la Biashara cannot take phone prompts; use manual M-Pesa.)")


def _base_from_fields(db, fields: dict, environment: str) -> tuple[str, str]:
    """(public_base_url, custom_callback_url). A known MBT callback path becomes just its base."""
    from backend.daraja_client import url_problems
    base = str(fields.get("public_base_url") or "").strip().rstrip("/")
    custom = ""
    callback = str(fields.get("callback_url") or "").strip()
    if not base and callback:
        parsed = urlparse(callback)
        path = parsed.path.rstrip("/")
        if path in ("", "/api/daraja/stk/callback") or path.startswith(STK_CALLBACK_PATH):
            base = _public_base(callback)
        else:
            base = _public_base(callback)
            custom = callback
    if not base and not callback:
        base = _setting(db, "mpesa_public_base_url").strip().rstrip("/")
    if base:
        problems = url_problems(base + STK_CALLBACK_PATH, environment=environment)
        if problems:
            raise MpesaSaleError(
                "Enter the public HTTPS callback URL Safaricom will call. "
                "This till's localhost address cannot receive it. " + " ".join(problems))
    if custom:
        problems = url_problems(custom, environment=environment)
        if problems:
            raise MpesaSaleError("Enter the public HTTPS callback URL Safaricom will call. " + " ".join(problems))
    return base, custom


def _new_token() -> str:
    # hex only: never contains a word Safaricom forbids in C2B URLs
    return secrets.token_hex(24)


def _create_direct_profile(db, actor, fields: dict) -> dict:
    """Save a Daraja profile on this till. Secrets are not sent to another service."""
    from backend.daraja_secrets import store_profile_secrets
    environment = str(fields.get("environment") or "sandbox").lower()
    if environment not in {"sandbox", "production"}:
        raise MpesaSaleError("Choose sandbox or production.")
    merchant_type = str(fields.get("merchant_type") or "").lower()
    numbers = _resolve_numbers(merchant_type, fields)
    name = (str(fields.get("name") or "").strip() or str(fields.get("business_name") or "").strip()
            or ("Buy Goods Till " + numbers["till_number"] if merchant_type == "till" else "Paybill " + numbers["paybill_number"]))[:80]
    confirmed = _truthy(fields.get("go_live_confirmed"))
    if environment == "production" and not confirmed:
        raise MpesaSaleError(
            "Production stays locked until go-live is confirmed. "
            "Sandbox can be saved without that. No prompt was sent."
        )
    base, custom = _base_from_fields(db, fields, environment)
    key = str(fields.get("consumer_key") or "").strip()
    secret = str(fields.get("consumer_secret") or "").strip()
    passkey = str(fields.get("passkey") or "").strip()
    if not key or not secret or not passkey:
        raise MpesaSaleError("Enter the consumer key, consumer secret, and passkey once. They are not shown again.")
    profile_id = str(uuid.uuid4())
    try:
        store_profile_secrets(profile_id, key, secret, passkey)
    except OSError as exc:
        raise MpesaSaleError("The Daraja secrets could not be stored. Nothing was saved.") from exc
    now = _now()
    branch = fields.get("branch_id")
    token = _new_token()
    db.execute(
        """INSERT INTO mpesa_profiles
           (id, name, merchant_type, till_number, paybill_number, shortcode, business_name,
            account_reference_label, callback_url, branch_id, environment, status,
            is_default, credentials_stored, created_at, updated_at, mode, public_base_url,
            callback_token, key_hint, go_live_confirmed, go_live_confirmed_by, go_live_confirmed_at)
           VALUES (?,?,?,?,?,?,?,?,?,?, ?, 'draft', 0, 1, ?, ?, 'direct', ?, ?, ?, ?, ?, ?)""",
        (
            profile_id, name, merchant_type, numbers["till_number"], numbers["paybill_number"], numbers["shortcode"],
            str(fields.get("business_name") or name)[:120],
            str(fields.get("account_reference_label") or "Invoice")[:40],
            custom, int(branch) if branch else None, environment, now, now, base, token, key[-4:],
            1 if confirmed else 0, _actor_name(actor) if confirmed else None, now if confirmed else None,
        ),
    )
    _audit(db, profile_id, actor, "profile_created", f"Direct Daraja {environment}. Secrets are not in the database.")
    row = db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (profile_id,)).fetchone()
    return _public_profile(row, include_urls=True)


def create_profile(db, actor, fields: dict) -> dict:
    if not can_configure(actor):
        raise MpesaSaleError("Only an admin can save a merchant profile.")
    ensure_tables(db)
    use_gateway = bool(gateway_config(db)["url"]) and str(fields.get("mode") or "").lower() != "direct"
    if not use_gateway:
        return _create_direct_profile(db, actor, fields)
    environment = str(fields.get("environment") or "sandbox").lower()
    if environment != "sandbox":
        raise MpesaSaleError("Production is not enabled.")
    merchant_type = str(fields.get("merchant_type") or "").lower()
    if merchant_type not in {"till", "paybill"}:
        raise MpesaSaleError("Choose Buy Goods Till or Paybill.")
    name = str(fields.get("name") or "").strip()[:80]
    shortcode = re.sub(r"\s+", "", str(fields.get("shortcode") or ""))
    till_number = re.sub(r"\s+", "", str(fields.get("till_number") or ""))
    paybill_number = re.sub(r"\s+", "", str(fields.get("paybill_number") or ""))
    if not name or not shortcode:
        raise MpesaSaleError("Enter a profile name and the business shortcode.")
    if merchant_type == "till" and not till_number:
        till_number = shortcode
    if merchant_type == "paybill" and not paybill_number:
        paybill_number = shortcode
    callback = str(fields.get("callback_url") or "").strip()
    if not callback:
        callback = gateway_config(db)["url"] + "/api/v1/webhooks/stk-callback"
    key = str(fields.get("consumer_key") or "")
    secret = str(fields.get("consumer_secret") or "")
    passkey = str(fields.get("passkey") or "")
    if not key or not secret or not passkey:
        raise MpesaSaleError("Enter the consumer key, consumer secret, and passkey once. They are not shown again.")
    body = {
        "name": name,
        "display_name": str(fields.get("business_name") or name)[:120],
        "merchant_type": merchant_type,
        "shortcode": shortcode,
        "paybill_number": paybill_number or None,
        "callback_url": callback,
        "business_name": str(fields.get("business_name") or name)[:120],
        "account_reference_label": str(fields.get("account_reference_label") or "Invoice")[:40],
        "consumer_key": key,
        "consumer_secret": secret,
        "passkey": passkey,
        "environment": "sandbox",
    }
    _status, created = _lab(db, "POST", "/api/v1/profiles", body)
    profile_id = str(created.get("id") or "")
    if not profile_id:
        raise MpesaSaleError("The payment service did not save the profile. Nothing was stored on this till.")
    now = _now()
    branch = fields.get("branch_id")
    db.execute(
        """INSERT INTO mpesa_profiles
           (id, name, merchant_type, till_number, paybill_number, shortcode, business_name,
            account_reference_label, callback_url, branch_id, environment, status,
            is_default, credentials_stored, created_at, updated_at, mode, key_hint)
           VALUES (?,?,?,?,?,?,?,?,?,?, 'sandbox', 'draft', 0, 1, ?, ?, 'gateway', ?)""",
        (
            profile_id, name, merchant_type, till_number, paybill_number, shortcode,
            body["business_name"], body["account_reference_label"], body["callback_url"],
            int(branch) if branch else None, now, now, key[-4:],
        ),
    )
    _audit(db, profile_id, actor, "profile_created", "Credentials stored on the payment service only.")
    row = db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (profile_id,)).fetchone()
    return _public_profile(row)


_EDITABLE_TEXT = {"name": 80, "business_name": 120, "account_reference_label": 40}


def update_profile(db, actor, profile_id: str, fields: dict) -> dict:
    """Edit settings, rotate secrets or reconnect. Fields not sent stay as they are."""
    if not can_configure(actor):
        raise MpesaSaleError("Only an admin can change a merchant profile.")
    ensure_tables(db)
    row = db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (profile_id,)).fetchone()
    if not row:
        raise MpesaSaleError("That merchant profile is not on this shop.")
    current = dict(row)
    changes: dict = {}
    reverify = False
    for key, limit in _EDITABLE_TEXT.items():
        if key in fields and fields[key] is not None:
            value = str(fields[key]).strip()[:limit]
            if key == "name" and not value:
                raise MpesaSaleError("The profile needs a name.")
            changes[key] = value
    merchant_type = str(fields.get("merchant_type") or current["merchant_type"] or "").lower()
    if any(k in fields for k in ("merchant_type", "shortcode", "till_number", "paybill_number", "store_number",
                                 "till_same_as_shortcode")):
        numbers = _resolve_numbers(merchant_type, fields, current)
        changes.update(numbers)
        changes["merchant_type"] = merchant_type
        reverify = reverify or any(str(current.get(k) or "") != v for k, v in numbers.items()) or (
            merchant_type != current["merchant_type"])
    environment = str(fields.get("environment") or current["environment"] or "sandbox").lower()
    if environment not in {"sandbox", "production"}:
        raise MpesaSaleError("Choose sandbox or production.")
    confirmed = bool(current.get("go_live_confirmed"))
    if "go_live_confirmed" in fields:
        confirmed = _truthy(fields.get("go_live_confirmed"))
        changes["go_live_confirmed"] = 1 if confirmed else 0
        if confirmed and not current.get("go_live_confirmed"):
            changes["go_live_confirmed_by"] = _actor_name(actor)
            changes["go_live_confirmed_at"] = _now()
    if environment == "production" and not confirmed:
        raise MpesaSaleError(
            "Production stays locked until go-live is confirmed: tick 'Safaricom approved my Go Live and emailed "
            "the production keys and passkey'.")
    if environment != current["environment"]:
        changes["environment"] = environment
        reverify = True
    if "public_base_url" in fields or "callback_url" in fields:
        base, custom = _base_from_fields(db, fields, environment)
        if base != (current.get("public_base_url") or "") or custom != (current.get("callback_url") or ""):
            changes["public_base_url"] = base
            changes["callback_url"] = custom
            reverify = True
    if "branch_id" in fields:
        changes["branch_id"] = int(fields["branch_id"]) if fields.get("branch_id") else None
    if _truthy(fields.get("rotate_callback_token")) or not current.get("callback_token"):
        changes["callback_token"] = _new_token()
        if current.get("c2b_registered"):
            changes["c2b_registered"] = 0
    secret_updates = {k: str(fields.get(k) or "").strip() for k in ("consumer_key", "consumer_secret", "passkey")}
    if any(secret_updates.values()):
        if _profile_mode(db, row) == "gateway":
            raise MpesaSaleError("This profile keeps its keys on the separate payment service. Re-create it as a direct profile to change keys here.")
        from backend.daraja_secrets import store_profile_secrets
        try:
            present = store_profile_secrets(profile_id, **secret_updates)
        except OSError as exc:
            raise MpesaSaleError("The Daraja secrets could not be stored. Nothing was changed.") from exc
        changes["credentials_stored"] = 1 if all(present.values()) else 0
        if secret_updates["consumer_key"]:
            changes["key_hint"] = secret_updates["consumer_key"][-4:]
        reverify = True
        from backend.daraja_client import clear_token_cache
        clear_token_cache()
    if reverify:
        changes.update({"last_auth_ok": None, "last_test_ok": None, "last_error": None,
                        "last_error_code": None, "last_error_kind": None, "last_error_at": None})
    if changes:
        changes["updated_at"] = _now()
        sets = ", ".join(f"{k}=?" for k in changes)
        db.execute(f"UPDATE mpesa_profiles SET {sets} WHERE id=?", [*changes.values(), profile_id])
        safe = sorted(k for k in changes if k not in {"callback_token"})
        _audit(db, profile_id, actor, "profile_updated", "Changed: " + ", ".join(safe)[:250])
        if row["is_default"] and row["status"] == "active":
            _sync_default_settings(db, db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (profile_id,)).fetchone())
    fresh = db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (profile_id,)).fetchone()
    return _public_profile(fresh, include_urls=True)


def _sync_default_settings(db, row) -> None:
    _set_setting(db, "mpesa_till", row["till_number"] or "")
    _set_setting(db, "mpesa_paybill", row["paybill_number"] or "")
    _set_setting(db, "mpesa_business_name", row["business_name"] or "")
    _set_setting(db, "daraja_environment", row["environment"] or "sandbox")


def profile_missing_fields(db, row) -> list:
    missing = []
    if _profile_mode(db, row) == "gateway":
        return missing
    if not row["shortcode"]:
        missing.append("shortcode")
    if row["merchant_type"] == "till" and not row["till_number"]:
        missing.append("till_number")
    if row["merchant_type"] == "paybill" and not (row["paybill_number"] or row["shortcode"]):
        missing.append("paybill_number")
    from backend.daraja_secrets import secrets_state
    state = secrets_state(row["id"])
    if state == "unreadable":
        missing.append("credentials_unreadable")
    elif state != "ok":
        missing.append("credentials")
    if not _stk_callback_url(row):
        missing.append("callback_url")
    if row["environment"] == "production" and not row["go_live_confirmed"]:
        missing.append("go_live_confirmed")
    return missing


def set_profile_status(db, actor, profile_id: str, active: bool, make_default: bool = False) -> dict:
    if not can_configure(actor):
        raise MpesaSaleError("Only an admin can change a merchant profile.")
    ensure_tables(db)
    row = db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (profile_id,)).fetchone()
    if not row:
        raise MpesaSaleError("That merchant profile is not on this shop.")
    action = "activate" if active else "deactivate"
    if _profile_mode(db, row) == "gateway":
        _lab(db, "POST", f"/api/v1/profiles/{profile_id}/{action}", {})
    elif active:
        missing = profile_missing_fields(db, row)
        if missing:
            raise MpesaSaleError(
                "This profile cannot be turned on yet. Missing: " + ", ".join(_MISSING_LABELS.get(m, m) for m in missing) + ".")
    status = "active" if active else "inactive"
    if make_default and active:
        db.execute("UPDATE mpesa_profiles SET is_default=0")
    db.execute(
        "UPDATE mpesa_profiles SET status=?, is_default=?, updated_at=? WHERE id=?",
        (status, 1 if make_default and active else (row["is_default"] if active else 0), _now(), profile_id),
    )
    if make_default and active:
        _sync_default_settings(db, row)
    _audit(db, profile_id, actor, "profile_" + action, "Default receipt numbers updated." if make_default else "")
    fresh = db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (profile_id,)).fetchone()
    return _public_profile(fresh, include_urls=True)


def _record_profile_result(db, profile_id: str, *, ok: bool, kind: str = "", code: str = "", message: str = "",
                           auth: bool = False) -> None:
    now = _now()
    if ok:
        db.execute(
            "UPDATE mpesa_profiles SET last_auth_at=?, last_auth_ok=1, last_error=NULL, last_error_code=NULL, "
            "last_error_kind=NULL, last_error_at=NULL WHERE id=?", (now, profile_id))
    else:
        sets = "last_error=?, last_error_code=?, last_error_kind=?, last_error_at=?"
        args = [message[:300], code[:40], kind[:40], now]
        if auth or kind == "credentials_invalid":
            sets += ", last_auth_at=?, last_auth_ok=0"
            args.append(now)
        db.execute(f"UPDATE mpesa_profiles SET {sets} WHERE id=?", [*args, profile_id])


def authenticate_profile(db, actor, profile_id: str) -> dict:
    if not can_view(actor):
        raise MpesaSaleError("You cannot test this profile.")
    ensure_tables(db)
    profile = db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (profile_id,)).fetchone()
    if not profile:
        raise MpesaSaleError("That merchant profile is not on this shop.")
    if _profile_mode(db, profile) == "direct":
        from backend.daraja_client import DarajaError
        from backend.daraja_secrets import load_profile_secrets, secrets_state
        secrets_ = load_profile_secrets(profile_id)
        if not secrets_:
            state = secrets_state(profile_id)
            raise MpesaSaleError(
                "The Daraja keys cannot be read on this computer. Re-enter the Consumer Key, Consumer Secret and Passkey."
                if state == "unreadable" else
                "Credentials missing on this computer. Enter the Consumer Key, Consumer Secret and Passkey.")
        try:
            _direct_client(profile, secrets_).access_token()
        except DarajaError as exc:
            _record_profile_result(db, profile_id, ok=False, kind=exc.kind, code=exc.code, message=str(exc), auth=True)
            _audit(db, profile_id, actor, "auth_error", f"{exc.kind} {exc.code}")
            db.commit()
            raise MpesaSaleError(str(exc)) from exc
        _record_profile_result(db, profile_id, ok=True, auth=True)
        _audit(db, profile_id, actor, "auth_ok", profile["environment"] or "")
        db.commit()
        return {
            "success": True,
            "message": "Safaricom accepted the " + (profile["environment"] or "sandbox") + " keys. This is not a payment.",
            "provider": "daraja",
            "environment": profile["environment"],
            "payment_created": False,
            "sale_created": False,
            "token_returned": False,
        }
    _status, body = _lab(db, "POST", f"/api/v1/profiles/{profile_id}/authenticate", {})
    return {
        "success": bool(body.get("success")),
        "message": body.get("message") or "Authentication finished.",
        "provider": body.get("provider") or "",
        "payment_created": False,
        "sale_created": False,
    }


_MISSING_LABELS = {
    "shortcode": "the shortcode (Store / Head Office or Paybill number)",
    "till_number": "the Till number",
    "paybill_number": "the Paybill number",
    "credentials": "the Consumer Key, Consumer Secret and Passkey",
    "credentials_unreadable": "the Daraja keys (they cannot be read on this computer; re-enter them)",
    "callback_url": "the public HTTPS address (remote access) Safaricom calls back",
    "go_live_confirmed": "confirmation that Safaricom approved Go Live",
}

STATUS_LABELS = {
    "not_configured": "Not configured",
    "configuration_incomplete": "Configuration incomplete",
    "testing": "Testing",
    "connected": "Connected (sandbox)",
    "production_active": "Production active",
    "connection_error": "Connection error",
    "credentials_invalid": "Credentials invalid or expired",
}


def _recent(stamp, minutes: int) -> bool:
    if not stamp:
        return False
    try:
        moment = datetime.fromisoformat(str(stamp))
    except ValueError:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - moment).total_seconds() <= minutes * 60


def _pick_profile(db, profile_id: str = ""):
    if profile_id:
        return db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (profile_id,)).fetchone()
    return db.execute(
        "SELECT * FROM mpesa_profiles ORDER BY (status='active' AND is_default=1) DESC, (status='active') DESC, "
        "COALESCE(updated_at, created_at) DESC LIMIT 1"
    ).fetchone()


def _go_live_checklist(db, row) -> list:
    items = []
    def add(key, label, done, note=""):
        items.append({"key": key, "label": label, "done": bool(done), "note": note})
    missing = profile_missing_fields(db, row) if row else ["profile"]
    add("profile", "M-Pesa profile saved (Till or Paybill)", row is not None)
    add("credentials", "Consumer Key, Consumer Secret and Passkey saved on this computer",
        row is not None and not ({"credentials", "credentials_unreadable"} & set(missing)))
    urls = profile_urls(row) if row else {}
    add("callback", "Public HTTPS callback address set (remote access)",
        bool(urls.get("stk_callback_url", "").startswith("https://")))
    add("auth", "Safaricom accepted the keys (Check connection)", bool(row and row["last_auth_ok"]))
    add("test_payment", "KES 1 test payment confirmed", bool(row and row["last_test_ok"]))
    add("go_live", "Safaricom approved Go Live and emailed production keys and passkey",
        bool(row and row["go_live_confirmed"]), "Production only.")
    add("production", "Profile set to Production", bool(row and row["environment"] == "production"))
    add("active", "Profile turned on and set as default", bool(row and row["status"] == "active" and row["is_default"]))
    add("c2b", "Till/Paybill C2B addresses registered (optional, for customers who pay without a prompt)",
        bool(row and row["c2b_registered"]), "Optional.")
    return items


def connection_status(db, actor=None, profile_id: str = "") -> dict:
    """One shared M-Pesa connection status for the Web Dashboard and Main Till. Never contains secrets."""
    ensure_tables(db)
    row = _pick_profile(db, profile_id)
    reveal = can_configure(actor) if actor is not None else False
    out = {
        "state": "not_configured",
        "label": STATUS_LABELS["not_configured"],
        "message": "", "next_steps": [], "missing": [],
        "profile": None, "environment": None, "callback_urls": {},
        "manual_checkout": True,
        "stk_available": False,
    }
    if row is None:
        out["message"] = ("M-Pesa phone prompts are not set up. Customers can still pay to your Till or Paybill and "
                          "the cashier types the M-Pesa code.")
        out["next_steps"] = ["Open M-Pesa setup and choose Buy Goods Till or Paybill.",
                             "Create a Daraja account at developer.safaricom.co.ke and an app with M-Pesa Express."]
        out["go_live_checklist"] = _go_live_checklist(db, None)
        return out
    out["profile"] = _public_profile(row, include_urls=False)
    out["environment"] = row["environment"]
    if reveal:
        out["callback_urls"] = profile_urls(row)
    missing = profile_missing_fields(db, row)
    out["missing"] = missing
    out["go_live_checklist"] = _go_live_checklist(db, row)
    last_error = row["last_error"] or ""
    def done(state, message, steps):
        out.update(state=state, label=STATUS_LABELS[state], message=message, next_steps=steps)
        out["stk_available"] = state in {"connected", "production_active", "testing"} and row["status"] == "active" and not missing
        return out
    if missing:
        return done("configuration_incomplete",
                    "M-Pesa setup is not finished. Missing: " + ", ".join(_MISSING_LABELS.get(m, m) for m in missing) + ".",
                    ["Open M-Pesa setup and fill in: " + ", ".join(_MISSING_LABELS.get(m, m) for m in missing) + "."])
    if row["last_error_kind"] == "credentials_invalid":
        return done("credentials_invalid",
                    "Safaricom rejected the keys: " + last_error,
                    ["Copy the Consumer Key and Secret again from your Daraja app (the right environment).",
                     "For a Till, check the Store / Head Office shortcode and its passkey.",
                     "Then press Check connection."])
    if row["last_error_kind"] in {"connection_error", "rate_limited"} and _recent(row["last_error_at"], 15):
        return done("connection_error",
                    "The till could not reach Safaricom recently: " + last_error,
                    ["Check the internet connection on this computer.", "Press Check connection to try again.",
                     "Customers can still pay to the Till or Paybill and the cashier types the code."])
    active = row["status"] == "active"
    if row["environment"] == "production":
        if active and row["go_live_confirmed"] and row["last_auth_ok"] and row["last_test_ok"]:
            return done("production_active", "M-Pesa phone prompts are live. Real money is being taken.", [])
        steps = []
        if not row["last_auth_ok"]:
            steps.append("Press Check connection to confirm Safaricom accepts the production keys.")
        if not row["last_test_ok"]:
            steps.append("Send the KES 1 test payment to your own phone and complete it.")
        if not active:
            steps.append("Turn the profile on.")
        return done("testing", "Production profile saved but not fully verified yet.", steps)
    if active and (row["last_auth_ok"] or row["last_test_ok"]):
        return done("connected", "Sandbox connected. No real money moves in the sandbox.",
                    [] if row["last_test_ok"] else ["Optional: send the KES 1 sandbox test payment (254708374149)."])
    steps = []
    if not row["last_auth_ok"]:
        steps.append("Press Check connection.")
    if not row["last_test_ok"]:
        steps.append("Send the KES 1 test payment.")
    if not active:
        steps.append("Turn the profile on.")
    return done("testing", "M-Pesa profile saved. Finish the checks to connect.", steps)



def get_connection_status(db, actor=None, profile_id: str = "") -> dict:
    """Main Till name for connection_status(): the same 7-state status the Web Dashboard shows."""
    return connection_status(db, actor, profile_id=profile_id)


def diagnostics(db, actor) -> dict:
    if not can_view(actor) and not can_operate(actor):
        raise MpesaSaleError("You cannot view M-Pesa diagnostics.")
    ensure_tables(db)
    cfg = gateway_config(db)
    reachable = False
    health_status = ""
    if cfg["url"]:
        try:
            status, body = _lab(db, "GET", "/api/v1/health", None, timeout=5)
            reachable = status == 200
            health_status = str(body.get("status") or status)
        except MpesaSaleError as exc:
            health_status = str(exc)
    active = db.execute(
        "SELECT COUNT(*) FROM mpesa_profiles WHERE status='active'"
    ).fetchone()[0]
    status = connection_status(db, actor)
    prof = _pick_profile(db)
    callback_seen = db.execute(
        "SELECT COUNT(*) FROM mpesa_callbacks WHERE matched=1"
    ).fetchone()[0]
    return {
        "service_address_set": bool(cfg["url"]),
        "service_reachable": reachable,
        "service_health": health_status,
        "service_authentication": "configured" if cfg["token_configured"] else "not configured",
        "active_profiles": int(active),
        "production_authorized": status["state"] == "production_active",
        "callback_verified": bool(callback_seen) or bool(prof and prof["last_test_ok"]),
        "stk_available": bool(status["stk_available"] or (reachable and active)),
        "manual_checkout": True,
        "payment_confirmed": False,
        "status": status,
        "schema_version": SCHEMA_VERSION,
        "message": status["message"] or (
            "Manual M-Pesa is available. A phone prompt is not payment. A health check does not take a payment."),
    }


def _insert_payment(db, **fields) -> str:
    payment_id = fields.pop("id", None) or str(uuid.uuid4())
    now = _now()
    fields.setdefault("created_at", now)
    fields.setdefault("updated_at", now)
    fields["id"] = payment_id
    info = _table_columns(db, "mpesa_payments")
    if "shop_id" in info and "shop_id" not in fields:
        fields["shop_id"] = "local"
    if "amount_expected" in info and "amount_expected" not in fields:
        raw = fields.get("amount_shillings")
        if raw is None:
            try:
                raw = float(fields.get("amount_text") or 0)
            except (TypeError, ValueError):
                raw = 0
        fields["amount_expected"] = float(raw or 0)
    for stamp in ("created_at", "updated_at"):
        column = info.get(stamp)
        if not column or stamp not in fields:
            continue
        if str(column[2] or "").upper() == "REAL" and not isinstance(fields[stamp], (int, float)):
            fields[stamp] = datetime.now(timezone.utc).timestamp()
    columns = list(fields)
    db.execute(
        f"INSERT INTO mpesa_payments ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
        [fields[column] for column in columns],
    )
    return payment_id


def _payment(db, payment_id: str):
    return db.execute("SELECT * FROM mpesa_payments WHERE id=?", (payment_id,)).fetchone()


def _new_reference(db) -> str:
    for _ in range(5):
        reference = "MP" + uuid.uuid4().hex[:10].upper()
        taken = db.execute(
            "SELECT 1 FROM mpesa_payments WHERE sale_reference=?", (reference,)
        ).fetchone()
        if not taken:
            return reference
    raise MpesaSaleError("A payment reference could not be reserved.")


def _env_float(name: str, default: float) -> float:
    import os
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


_POLL_SCHEDULE = (5, 5, 10, 10, 15)


def _poll_delay(poll_count: int) -> float:
    base = _POLL_SCHEDULE[min(poll_count, len(_POLL_SCHEDULE) - 1)]
    return base * _env_float("MBT_MPESA_POLL_SCALE", 1.0)


def _iso_in(seconds: float) -> str:
    from datetime import timedelta
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def _seconds_since(stamp) -> float | None:
    if not stamp:
        return None
    try:
        moment = datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - moment).total_seconds()


def start_stk(db, actor, *, phone: str, amount, profile_id: str, sale_reference: str,
              idempotency_key: str, new_attempt_of: str = "", kind: str = "stk",
              allow_inactive: bool = False) -> dict:
    if not can_operate(actor):
        raise MpesaSaleError("You cannot send a phone prompt.")
    ensure_tables(db)
    profile = db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (profile_id,)).fetchone()
    if not profile or (profile["status"] != "active" and not allow_inactive):
        raise MpesaSaleError("Choose an active merchant profile.")
    branch = current_branch_id(db)
    if _role(actor) == "cashier" and profile["branch_id"] and branch and int(profile["branch_id"]) != branch:
        raise MpesaSaleError("This profile is for another branch.")
    normalized = normalize_phone(phone)
    shillings = whole_shillings(amount)
    if shillings > 250000:
        raise MpesaSaleError("M-Pesa allows at most KES 250,000 per transaction. Split the payment.")
    key = (idempotency_key or "").strip()
    if not key:
        raise MpesaSaleError("The prompt needs an idempotency key.")
    existing = db.execute(
        "SELECT * FROM mpesa_payments WHERE idempotency_key=?", (key,)
    ).fetchone()
    if existing:
        return _public_payment(existing)
    if new_attempt_of:
        prior = _payment(db, new_attempt_of)
        if not prior:
            raise MpesaSaleError("The earlier payment was not found.")
        if prior["state"] == "late_paid_review" or prior["state"] == "verified":
            raise MpesaSaleError("The customer already paid for the earlier prompt. Do not charge again; ask a manager.")
        if prior["state"] in OPEN_STATES and not (prior["state"] == "unknown" and prior["released"]):
            raise MpesaSaleError("A manager must release the unknown payment before a new prompt.")
    from datetime import timedelta
    window = (datetime.now(timezone.utc) - timedelta(seconds=120)).replace(microsecond=0).isoformat()
    busy = db.execute(
        "SELECT id FROM mpesa_payments WHERE phone=? AND amount_shillings=? AND kind=? "
        "AND state IN ('sending','prompt_sent','waiting') AND created_at>=? AND id!=?",
        (normalized, shillings, kind, window, new_attempt_of or ""),
    ).fetchone()
    if busy:
        raise MpesaSaleError(
            "A prompt for this phone and amount is already waiting. Wait for it to finish (about 1 minute) "
            "before sending another.")
    reference = _new_reference(db)
    payment_id = _insert_payment(
        db,
        idempotency_key=key,
        profile_id=profile_id,
        branch_id=branch,
        kind=kind,
        state="sending",
        amount_shillings=shillings,
        amount_text=f"{shillings:.2f}",
        phone=normalized,
        phone_masked=mask_phone(normalized),
        sale_reference=reference,
        verification="unverified",
        provider="",
        result_detail="Sending request. Not a payment.",
    )
    _audit(db, payment_id, actor, "stk_send", f"amount={shillings} kind={kind}")
    db.commit()
    error_kind = ""
    try:
        if _profile_mode(db, profile) == "gateway":
            _status, body = _lab(db, "POST", "/api/v1/transactions/stk-push", {
                "phone": normalized,
                "amount": shillings,
                "account_reference": reference,
                "transaction_desc": "Payment",
                "idempotency_key": key,
                "profile_id": profile_id,
                "callback_url": profile["callback_url"],
            })
        else:
            from backend.daraja_client import DarajaError
            from backend.daraja_secrets import load_profile_secrets
            secrets_ = load_profile_secrets(profile_id)
            if not secrets_:
                raise MpesaSaleError("Credentials missing on this computer. Re-enter the Daraja Consumer Key, Secret and Passkey. No prompt was sent.")
            try:
                sent = _direct_client(profile, secrets_).stk_push(
                    phone=normalized,
                    amount=shillings,
                    account_reference=reference,
                    description="Payment",
                )
            except DarajaError as exc:
                error_kind = exc.kind
                _record_profile_result(db, profile_id, ok=False, kind=exc.kind, code=exc.code, message=str(exc))
                if exc.kind in {"credentials_invalid", "request_invalid", "busy", "rate_limited"} and exc.http_status:
                    # Safaricom answered and refused: no prompt exists, so this is a clean failure.
                    db.execute(
                        "UPDATE mpesa_payments SET state='failed', provider='daraja', result_code=?, result_detail=?, "
                        "last_error=?, updated_at=? WHERE id=? AND state='sending'",
                        (exc.code, str(exc), (exc.safaricom_message or "")[:300], _now(), payment_id))
                    _audit(db, payment_id, actor, "stk_refused", f"{exc.kind} {exc.code}")
                    db.commit()
                    return _public_payment(_payment(db, payment_id))
                raise MpesaSaleError(str(exc)) from exc
            _record_profile_result(db, profile_id, ok=True)
            body = {
                "checkout_request_id": sent["checkout_request_id"],
                "merchant_request_id": sent["merchant_request_id"],
                "response_code": sent["response_code"],
                "provider": "daraja",
            }
    except MpesaSaleError as exc:
        db.execute(
            """UPDATE mpesa_payments
               SET state='unknown', result_detail=?, last_error=?, updated_at=?
               WHERE id=? AND state='sending'""",
            (str(exc) + " The prompt may or may not have reached the phone; a second one was not sent.",
             error_kind, _now(), payment_id),
        )
        _audit(db, payment_id, actor, "stk_unknown", "No checkout id. Prompt was not repeated.")
        db.commit()
        return _public_payment(_payment(db, payment_id))
    checkout = str(body.get("checkout_request_id") or "")
    provider = "mock" if body.get("provider") == "mock" else "daraja"
    from backend.mpesa_daraja import mock_allowed
    if provider == "mock" and not mock_allowed():
        # A simulated gateway on a real till: never let it look like a prompt.
        checkout = ""
    if not checkout or str(body.get("response_code") or "") not in {"0", "00"}:
        db.execute(
            """UPDATE mpesa_payments
               SET state='unknown', provider=?, result_code=?, result_detail=?, updated_at=?
               WHERE id=?""",
            (provider, str(body.get("response_code") or ""), "Request was not accepted. Not a payment.", _now(), payment_id),
        )
    else:
        first = _poll_delay(0) if _profile_mode(db, profile) == "direct" else 0
        db.execute(
            """UPDATE mpesa_payments
               SET state='prompt_sent', provider=?, checkout_request_id=?, merchant_request_id=?,
                   result_code=?, result_detail=?, verification='unverified', updated_at=?,
                   prompt_sent_at=?, next_poll_at=?, poll_count=0
               WHERE id=?""",
            (
                provider, checkout, str(body.get("merchant_request_id") or ""),
                str(body.get("response_code") or ""),
                "Prompt sent. Waiting for the customer to enter their PIN. Not a payment.",
                _now(), _now(), _iso_in(first), payment_id,
            ),
        )
        if kind == "test":
            db.execute("UPDATE mpesa_profiles SET last_tested_at=?, last_test_payment_id=?, last_test_ok=NULL WHERE id=?",
                       (_now(), payment_id, profile_id))
    _audit(db, payment_id, actor, "stk_accepted" if checkout else "stk_not_accepted", checkout or "no checkout id")
    db.commit()
    return _public_payment(_payment(db, payment_id))


def send_test_payment(db, actor, profile_id: str, phone: str = "", idempotency_key: str = "") -> dict:
    """KES 1 STK push that proves keys, shortcode, passkey and callback. Never creates a sale or moves stock."""
    if not can_configure(actor):
        raise MpesaSaleError("Only an admin can send a test payment.")
    ensure_tables(db)
    profile = db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (profile_id,)).fetchone()
    if not profile:
        raise MpesaSaleError("That merchant profile is not on this shop.")
    missing = profile_missing_fields(db, profile)
    if missing:
        raise MpesaSaleError("Finish setup first. Missing: " + ", ".join(_MISSING_LABELS.get(m, m) for m in missing) + ".")
    target = (phone or "").strip()
    if not target:
        if profile["environment"] != "sandbox":
            raise MpesaSaleError("Enter your own phone number for the KES 1 production test.")
        target = SANDBOX_TEST_MSISDN
    result = start_stk(
        db, actor, phone=target, amount=1, profile_id=profile_id, sale_reference="TEST",
        idempotency_key=idempotency_key or ("test-" + uuid.uuid4().hex), kind="test", allow_inactive=True,
    )
    result["test_payment"] = True
    result["sale_created"] = False
    return result


def _query_decision(db, row, profile):
    """Ask Safaricom directly. Returns (decision, error) where error is a DarajaError or None."""
    from backend.daraja_client import DarajaError, reconcile_stk
    from backend.daraja_secrets import load_profile_secrets
    secrets_ = load_profile_secrets(row["profile_id"] or "")
    if not profile or not secrets_:
        return None, DarajaError("Credentials missing on this computer, so the result cannot be checked.",
                                 kind="credentials_invalid")
    try:
        queried = _direct_client(profile, secrets_).stk_query(row["checkout_request_id"])
    except DarajaError as exc:
        return None, exc
    except MpesaSaleError as exc:
        return None, DarajaError(str(exc), kind="request_invalid")
    try:
        stored = json.loads(row["evidence_json"] or "{}")
    except json.JSONDecodeError:
        stored = {}
    decision = reconcile_stk(
        query=queried,
        callback=(stored or {}).get("callback"),
        intended_shillings=int(row["amount_shillings"]),
        checkout_id=row["checkout_request_id"] or "",
    )
    if queried.get("rate_limited"):
        decision.setdefault("evidence", {})["rate_limited"] = True
    return decision, None


def _finish_test(db, row, state: str, detail: str) -> None:
    if row["kind"] != "test" or not row["profile_id"]:
        return
    if state == "verified":
        db.execute("UPDATE mpesa_profiles SET last_test_ok=1, last_auth_ok=1, last_auth_at=?, last_tested_at=?, "
                   "last_error=NULL, last_error_kind=NULL, last_error_code=NULL WHERE id=?",
                   (_now(), _now(), row["profile_id"]))
    elif state in {"failed", "cancelled", "timeout", "rejected"}:
        db.execute("UPDATE mpesa_profiles SET last_test_ok=0, last_tested_at=? WHERE id=?", (_now(), row["profile_id"]))


def poll_payment(db, actor, payment_id: str, force: bool = False) -> dict:
    if not can_operate(actor):
        raise MpesaSaleError("You cannot check this payment.")
    ensure_tables(db)
    row = _payment(db, payment_id)
    if not row:
        raise MpesaSaleError("Payment not found.")
    if row["state"] in TERMINAL_STATES or row["state"] == "late_paid_review" or row["kind"] not in {"stk", "test"}:
        return _public_payment(row)
    if not row["checkout_request_id"]:
        if row["state"] != "unknown":
            db.execute(
                "UPDATE mpesa_payments SET state='unknown', updated_at=? WHERE id=?",
                (_now(), payment_id),
            )
            db.commit()
        return _public_payment(_payment(db, payment_id))
    profile = db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (row["profile_id"],)).fetchone()
    if profile is None or _profile_mode(db, profile) == "gateway":
        return _poll_gateway(db, actor, row)
    # Direct Daraja: back off so two clients polling never make Safaricom answer 429.
    if not force and row["state"] in {"prompt_sent", "waiting"} and row["next_poll_at"]:
        wait = -(_seconds_since(row["next_poll_at"]) or 0)
        if wait > 0.5:
            return _public_payment(row)
    deadline = _env_float("MBT_MPESA_PROMPT_DEADLINE", 150.0)
    age = _seconds_since(row["prompt_sent_at"] or row["created_at"])
    past_deadline = age is not None and age > deadline
    count = int(row["poll_count"] or 0) + 1
    decision, error = _query_decision(db, row, profile)
    if error is not None:
        _record_profile_result(db, row["profile_id"], ok=False, kind=error.kind, code=error.code, message=str(error))
        if past_deadline:
            state, detail = "unknown", ("Could not confirm the result with Safaricom (" + str(error) + "). "
                                        "Ask the customer to check their M-Pesa SMS; a manager can confirm or release.")
        else:
            state, detail = "waiting", ("Could not reach Safaricom to check yet (" + str(error) + "). Still waiting. Not a payment.")
        db.execute(
            "UPDATE mpesa_payments SET state=?, result_detail=?, last_error=?, poll_count=?, next_poll_at=?, updated_at=? "
            "WHERE id=? AND state NOT IN ('verified')",
            (state, detail, f"{error.kind} {error.code}".strip()[:200], count, _iso_in(_poll_delay(count)), _now(), payment_id))
        _audit(db, payment_id, actor, "query_" + ("unknown" if state == "unknown" else "retry"), f"{error.kind} {error.code}")
        db.commit()
        return _public_payment(_payment(db, payment_id))
    state = decision["state"]
    if state == "unresolved":
        if past_deadline:
            state = "unknown"
            decision["detail"] = ("No final answer from Safaricom after " + str(int(deadline)) + " seconds. Ask the customer to "
                                  "check their M-Pesa SMS; a manager can confirm or release. Another prompt was not sent.")
        else:
            state = "waiting"
    return _apply_decision(db, actor, row, decision, state, count)


def _apply_decision(db, actor, row, decision: dict, state: str, count: int) -> dict:
    payment_id = row["id"]
    verification = decision["verification"]
    receipt = decision["receipt"]
    detail = decision["detail"]
    code = str((decision.get("evidence") or {}).get("query_result_code") or "")
    evidence_obj = dict(decision.get("evidence") or {})
    try:
        previous = json.loads(row["evidence_json"] or "{}")
    except json.JSONDecodeError:
        previous = {}
    if isinstance(previous, dict) and previous.get("callback"):
        evidence_obj["callback"] = previous["callback"]
    evidence = json.dumps(evidence_obj, default=str)[:8000]
    delay = _poll_delay(count) * (2 if evidence_obj.get("rate_limited") else 1)
    try:
        db.execute(
            """UPDATE mpesa_payments
               SET state=?, provider=COALESCE(NULLIF(provider,''),'daraja'), receipt_code=?, verification=?, result_code=?,
                   result_detail=?, evidence_json=?, updated_at=?, poll_count=?, next_poll_at=?
               WHERE id=? AND state NOT IN ('verified')""",
            (state, receipt or None, verification, code, detail, evidence, _now(), count,
             _iso_in(delay) if state == "waiting" else None, payment_id),
        )
    except sqlite3.IntegrityError as exc:
        db.rollback()
        db.execute(
            "UPDATE mpesa_payments SET state='rejected', result_detail=?, updated_at=? WHERE id=? AND state!='verified'",
            ("This M-Pesa receipt is already recorded on another payment. It cannot settle two sales.", _now(), payment_id))
        _audit(db, payment_id, actor, "query_duplicate_receipt", receipt or "")
        db.commit()
        return _public_payment(_payment(db, payment_id))
    _finish_test(db, row, state, detail)
    _audit(db, payment_id, actor, "query_" + state, detail)
    db.commit()
    return _public_payment(_payment(db, payment_id))


def _poll_gateway(db, actor, row) -> dict:
    payment_id = row["id"]
    try:
        _status, body = _lab(db, "POST", "/api/v1/transactions/stk-query", {
            "checkout_request_id": row["checkout_request_id"],
            "profile_id": row["profile_id"],
        })
    except MpesaSaleError as exc:
        db.execute(
            """UPDATE mpesa_payments
               SET state='unknown', result_detail=?, updated_at=? WHERE id=?""",
            (str(exc), _now(), payment_id),
        )
        _audit(db, payment_id, actor, "query_unknown", "Status query did not answer.")
        db.commit()
        return _public_payment(_payment(db, payment_id))
    from backend.mpesa_daraja import normalise_stk_query
    # A "_direct_decision" key inside a payment-service response is ignored (MBT-019).
    decision = normalise_stk_query(
        body if isinstance(body, dict) else {},
        intended_shillings=int(row["amount_shillings"]),
        checkout_id=row["checkout_request_id"] or "",
    )
    if body.get("provider") == "mock":
        db.execute("UPDATE mpesa_payments SET provider='mock' WHERE id=?", (payment_id,))
    state = "waiting" if decision["state"] == "unresolved" else decision["state"]
    return _apply_decision(db, actor, row, decision, state, int(row["poll_count"] or 0) + 1)


def release_unknown(db, actor, payment_id: str, reason: str) -> dict:
    if not can_override(actor):
        raise MpesaSaleError("A manager must release an unknown payment.")
    if len((reason or "").strip()) < 3:
        raise MpesaSaleError("Enter a reason.")
    ensure_tables(db)
    row = _payment(db, payment_id)
    if not row:
        raise MpesaSaleError("Payment not found.")
    if row["state"] != "unknown":
        raise MpesaSaleError("Only an unknown payment can be released for a new prompt.")
    if row["sale_id"]:
        raise MpesaSaleError("This payment is already attached to a sale.")
    db.execute(
        "UPDATE mpesa_payments SET released=1, updated_at=? WHERE id=?",
        (_now(), payment_id),
    )
    _audit(db, payment_id, actor, "release_unknown", reason.strip())
    db.commit()
    return _public_payment(_payment(db, payment_id))


def resolve_late_payment(db, actor, payment_id: str, action: str, reason: str) -> dict:
    """A manager handles a payment that arrived after its prompt ended.

    accept: Safaricom is asked again; only a fresh confirmed query with the same amount makes it
            'verified', so it can be attached to ONE new sale (never automatically).
    dismiss: the customer was refunded or served another way; the alert is closed.
    """
    if not can_override(actor):
        raise MpesaSaleError("A manager reviews late payments.")
    if len((reason or "").strip()) < 3:
        raise MpesaSaleError("Enter a reason.")
    ensure_tables(db)
    row = _payment(db, payment_id)
    if not row or row["state"] != "late_paid_review":
        raise MpesaSaleError("Only a late payment waiting for review can be resolved.")
    if action == "dismiss":
        db.execute("UPDATE mpesa_payments SET late_paid_alert=2, reconciled_at=?, reconciled_by=?, reconcile_note=?, "
                   "updated_at=? WHERE id=?", (_now(), _actor_name(actor), ("Dismissed: " + reason.strip())[:500], _now(), payment_id))
        _audit(db, payment_id, actor, "late_dismissed", reason.strip())
        db.commit()
        return _public_payment(_payment(db, payment_id))
    if action != "accept":
        raise MpesaSaleError("Choose accept or dismiss.")
    profile = db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (row["profile_id"],)).fetchone()
    decision, error = _query_decision(db, row, profile)
    if error is not None or decision["state"] != "verified":
        raise MpesaSaleError("Safaricom has not confirmed this payment with a matching amount. It stays under review.")
    db.execute("UPDATE mpesa_payments SET state='verified', verification=?, late_paid_alert=2, reconciled_at=?, "
               "reconciled_by=?, reconcile_note=?, result_detail=?, updated_at=? WHERE id=? AND sale_id IS NULL",
               (decision["verification"], _now(), _actor_name(actor), ("Accepted: " + reason.strip())[:500],
                "Late payment confirmed by Safaricom. It can settle one new sale.", _now(), payment_id))
    _audit(db, payment_id, actor, "late_accepted", reason.strip())
    db.commit()
    return _public_payment(_payment(db, payment_id))


def _code_taken(db, code: str) -> bool:
    if not code:
        return False
    row = db.execute(
        "SELECT id FROM mpesa_payments WHERE receipt_code=?", (code,)
    ).fetchone()
    if row:
        return True
    try:
        sale = db.execute(
            "SELECT id FROM sales WHERE upper(trim(mpesa_ref))=?", (code,)
        ).fetchone()
    except sqlite3.Error:
        sale = None
    return sale is not None


def prepare_sale_mpesa(db, data: dict, method: str, electronic_paid: float) -> dict:
    """Reserve a manual code, or require a verified payment. Does not commit."""
    method_name = (method or "").lower()
    electronic_method = str(data.get("electronic_method") or "")
    tenders = data.get("payment_tenders") or []
    mpesa_tenders = [row for row in tenders if _is_mpesa(str(row.get("method") or ""))]
    # Cash, card, and credit must ignore a code left over from the previous tender.
    if not sale_uses_mpesa(method_name, electronic_method, tenders):
        return {}
    ensure_tables(db)
    if mpesa_tenders:
        component = round(sum(float(row.get("amount") or 0) for row in mpesa_tenders), 2)
    elif _is_mpesa(electronic_method):
        component = round(float(electronic_paid or 0), 2)
    elif _is_mpesa(method_name):
        component = round(float(data.get("amount_paid") or data.get("total") or 0), 2)
    else:
        component = 0.0
    payment_id = str(data.get("mpesa_payment_id") or "").strip()
    if payment_id:
        row = _payment(db, payment_id)
        if not row or row["state"] != "verified":
            raise MpesaSaleError("This M-Pesa payment is not verified. The sale was not completed.")
        if (row["kind"] or "") != "stk":
            raise MpesaSaleError("A setup test payment cannot settle a sale.")
        from backend.mpesa_daraja import mock_allowed
        if (row["verification"] or "") != "verified_daraja" and not (
            row["verification"] == "verified_mock" and mock_allowed()
        ):
            raise MpesaSaleError(
                "This M-Pesa payment was not verified by Safaricom. The sale was not completed.")
        if row["sale_id"]:
            raise MpesaSaleError("This M-Pesa payment is already attached to a sale.")
        if abs(float(row["amount_shillings"]) - component) > 0.001:
            raise MpesaSaleError("The verified amount does not match the M-Pesa portion of this sale.")
        note = row["result_detail"] or "Verified by status query."
        return {
            "payment_id": payment_id,
            "mpesa_ref": row["receipt_code"] or "",
            "verification": row["verification"],
            "note": note,
        }
    codes = []
    header = str(data.get("mpesa_ref") or "").strip()
    if header:
        codes.append(normalize_code(header))
    for row in mpesa_tenders:
        raw = str(row.get("reference") or "").strip()
        if raw:
            codes.append(normalize_code(raw))
    seen = []
    for item in codes:
        if item and item not in seen:
            seen.append(item)
    code = seen[0] if seen else ""
    for item in seen:
        if _code_taken(db, item):
            raise MpesaSaleError("That M-Pesa code is already recorded.")
    for item in seen:
        amount_text = f"{component:.2f}"
        for row in mpesa_tenders:
            raw = str(row.get("reference") or "").strip()
            if raw and normalize_code(raw) == item:
                amount_text = f"{float(row.get('amount') or component):.2f}"
                break
        _insert_payment(
            db,
            kind="manual",
            state="recorded",
            amount_shillings=None,
            amount_text=amount_text,
            receipt_code=item,
            verification="manual",
            provider="manual",
            result_detail="Manually recorded. Not verified with Safaricom.",
            sale_reference=(data.get("client_token") or "")[:12],
        )
    note = "Manually recorded. Not verified with Safaricom."
    no_code_id = ""
    if not code and (_is_mpesa(method_name) or mpesa_tenders or _is_mpesa(electronic_method)):
        note = "Manually recorded. No transaction code. Not verified with Safaricom."
        # 3.1.116: a sale paid by M-Pesa with no code used to leave no M-Pesa row
        # at all, so no manager ever saw it. The sale still goes through (manual
        # M-Pesa stays available), and the payment joins the typed-code review
        # list so it is checked against the statement like any typed code.
        if component > 0.009:
            no_code_id = _insert_payment(
                db,
                kind="manual",
                state="recorded",
                amount_shillings=None,
                amount_text=f"{component:.2f}",
                receipt_code=None,
                verification="manual",
                provider="manual",
                result_detail="No transaction code typed. Check this payment on the M-Pesa statement.",
                sale_reference=None,
            )
    return {"payment_id": no_code_id, "mpesa_ref": code, "verification": "manual", "note": note}


def attach_sale_mpesa(db, sale_id: int, prepared: dict) -> None:
    if not prepared:
        return
    verification = prepared.get("verification") or ""
    if verification:
        db.execute(
            "UPDATE sales SET mpesa_verification=? WHERE id=?",
            (verification, sale_id),
        )
    payment_id = prepared.get("payment_id") or ""
    if payment_id:
        db.execute(
            "UPDATE mpesa_payments SET sale_id=?, updated_at=? WHERE id=? AND sale_id IS NULL",
            (sale_id, _now(), payment_id),
        )
    elif prepared.get("mpesa_ref"):
        db.execute(
            """UPDATE mpesa_payments SET sale_id=?, updated_at=?
               WHERE receipt_code=? AND sale_id IS NULL""",
            (sale_id, _now(), prepared["mpesa_ref"]),
        )


def _mask_callback(payload: dict) -> dict:
    def walk(value):
        if isinstance(value, list):
            return [walk(item) for item in value]
        if isinstance(value, dict):
            masked = {}
            name = str(value.get("Name") or value.get("name") or "")
            if name == "PhoneNumber" and ("Value" in value or "value" in value):
                masked.update(value)
                raw = str(value.get("Value", value.get("value")) or "")
                digits = re.sub(r"\D+", "", raw)
                hidden = digits[:4] + "***" + digits[-3:] if len(digits) >= 7 else "hidden"
                if "Value" in value:
                    masked["Value"] = hidden
                else:
                    masked["value"] = hidden
                return masked
            return {key: walk(item) for key, item in value.items()}
        return value
    walked = walk(payload)
    return walked if isinstance(walked, dict) else {}


def _unmatched_callback_cap() -> int:
    import os
    try:
        return max(1, int(os.environ.get("MBT_DARAJA_UNMATCHED_PER_HOUR", "30")))
    except ValueError:
        return 30


def _unmatched_callbacks_last_hour(db) -> int:
    from datetime import timedelta
    since = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0).isoformat()
    row = db.execute(
        "SELECT COUNT(*) FROM mpesa_callbacks WHERE matched=0 AND created_at>=?",
        (since,),
    ).fetchone()
    return int(row[0] or 0)


def apply_stk_callback(db, payload: dict, profile_id: str | None = None) -> dict:
    """Store Safaricom's callback. Do not settle the sale from the callback alone."""
    ensure_tables(db)
    if not isinstance(payload, dict):
        raise MpesaSaleError("The callback was not a JSON object.")
    from backend.mpesa_daraja import callback_metadata
    meta = callback_metadata(payload)
    checkout = str(meta.get("_checkout_request_id") or "")
    if not checkout:
        raise MpesaSaleError("The callback has no checkout request.")
    masked = _mask_callback(payload)
    digest = hashlib.sha256(
        json.dumps(masked, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    row = db.execute(
        "SELECT * FROM mpesa_payments WHERE checkout_request_id=?",
        (checkout,),
    ).fetchone()
    if row is not None and profile_id and row["profile_id"] and row["profile_id"] != profile_id:
        row = None  # a token for another profile never touches this payment
    prior = db.execute(
        "SELECT id FROM mpesa_callbacks WHERE checkout_request_id=? AND payload_hash=?",
        (checkout, digest),
    ).fetchone()
    if prior:
        return {"accepted": True, "duplicate": True, "matched": bool(row), "settled": False}
    if not row and _unmatched_callbacks_last_hour(db) >= _unmatched_callback_cap():
        # Flood guard (MBT-022): a callback for no known prompt is never a
        # payment, so past the hourly cap it is acknowledged but not stored.
        return {"accepted": True, "duplicate": False, "matched": False, "settled": False, "stored": False}
    result_code = str(meta.get("_result_code") or "")
    db.execute(
        """INSERT INTO mpesa_callbacks
           (checkout_request_id, payload_hash, matched, detail, created_at, kind, profile_id, result)
           VALUES (?,?,?,?,?,?,?,?)""",
        (checkout, digest, 1 if row else 0, f"STK callback ResultCode {result_code}. Not a payment by itself.",
         _now(), "stk", profile_id or (row["profile_id"] if row else None), "matched" if row else "unmatched"),
    )
    if not row:
        db.execute(
            """INSERT INTO mpesa_incoming
               (id, provider_ref, amount_shillings, phone_masked, account_reference,
                state, detail, created_at, updated_at, source, profile_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                str(uuid.uuid4()), checkout + ":" + digest[:12], None, "", checkout,
                "unmatched", "Callback did not match a prompt.", _now(), _now(), "stk_callback", profile_id,
            ),
        )
        return {"accepted": True, "duplicate": False, "matched": False, "settled": False}
    if row["state"] == "verified":
        _audit(db, row["id"], {"username": "callback"}, "callback_duplicate_verified", checkout)
        return {"accepted": True, "duplicate": False, "matched": True, "settled": False}
    try:
        previous = json.loads(row["evidence_json"] or "{}")
    except json.JSONDecodeError:
        previous = {}
    if not isinstance(previous, dict):
        previous = {}
    previous["callback"] = masked
    paid = result_code in {"0", "00"} and meta.get("Amount") is not None and meta.get("MpesaReceiptNumber")
    if paid and row["state"] in {"failed", "cancelled", "timeout", "rejected"}:
        # Late payment: the customer paid after the prompt had ended. Record it and raise an alert.
        # It never settles the cancelled sale, and no sale is created.
        from backend.mpesa_daraja import _receipt
        receipt = _receipt(meta.get("MpesaReceiptNumber"))
        detail = (f"Customer paid KES {meta.get('Amount')} (receipt {receipt}) after the prompt had ended. "
                  "A manager must review it. It is not attached to any sale.")
        try:
            db.execute(
                "UPDATE mpesa_payments SET state='late_paid_review', late_paid_alert=1, receipt_code=?, evidence_json=?, "
                "result_detail=?, updated_at=? WHERE id=?",
                (receipt or None, json.dumps(previous, default=str)[:8000], detail, _now(), row["id"]))
        except sqlite3.IntegrityError:
            db.execute(
                "UPDATE mpesa_payments SET state='late_paid_review', late_paid_alert=1, evidence_json=?, "
                "result_detail=?, updated_at=? WHERE id=?",
                (json.dumps(previous, default=str)[:8000], detail + " The receipt is already on another record.", _now(), row["id"]))
        _audit(db, row["id"], {"username": "callback"}, "late_paid_alert", checkout)
        return {"accepted": True, "duplicate": False, "matched": True, "settled": False, "late_paid": True}
    db.execute(
        """UPDATE mpesa_payments
           SET evidence_json=?, result_detail=?, updated_at=?, next_poll_at=?
           WHERE id=? AND state NOT IN ('verified')""",
        (
            json.dumps(previous, default=str)[:8000],
            "Safaricom sent its answer. Confirming with a status query. Not a payment yet.",
            _now(), _now(), row["id"],
        ),
    )
    _audit(db, row["id"], {"username": "callback"}, "callback_stored", checkout)
    return {"accepted": True, "duplicate": False, "matched": True, "settled": False}


def profile_for_token(db, token: str):
    """The profile whose secret callback token matches, compared in constant time."""
    ensure_tables(db)
    supplied = str(token or "")
    if len(supplied) < 16:
        return None
    found = None
    for row in db.execute("SELECT * FROM mpesa_profiles WHERE callback_token IS NOT NULL AND callback_token != ''").fetchall():
        if hmac.compare_digest(str(row["callback_token"]), supplied):
            found = row
    return found


def log_callback(db, kind: str, profile_id, ref: str, result: str, detail: str, payload=None) -> None:
    digest = hashlib.sha256(json.dumps(payload or {}, sort_keys=True, default=str).encode()).hexdigest()
    db.execute(
        "INSERT INTO mpesa_callbacks (checkout_request_id, payload_hash, matched, detail, created_at, kind, profile_id, result) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (ref[:64], digest, 1 if result in {"accepted", "recorded", "matched", "duplicate"} else 0, detail[:300], _now(),
         kind, profile_id, result),
    )


def _c2b_amount(payload: dict):
    try:
        number = float(str(payload.get("TransAmount") or "").replace(",", ""))
    except ValueError:
        return None
    return number if number > 0 else None


def apply_c2b_validation(db, profile, payload: dict) -> dict:
    """Safaricom asks whether to accept a Till/Paybill payment. Reply fast; default accept."""
    if not isinstance(payload, dict):
        return {"ResultCode": "C2B00016", "ResultDesc": "Rejected"}
    amount = _c2b_amount(payload)
    shortcode = re.sub(r"\D", "", str(payload.get("BusinessShortCode") or ""))
    numbers = {profile["shortcode"] or "", profile["till_number"] or "", profile["paybill_number"] or ""} - {""}
    ref = str(payload.get("TransID") or "")
    if amount is None or amount < 1:
        log_callback(db, "c2b_validate", profile["id"], ref, "rejected", "Invalid amount.", {"TransID": ref})
        return {"ResultCode": "C2B00013", "ResultDesc": "Rejected"}
    if shortcode and numbers and shortcode not in numbers:
        log_callback(db, "c2b_validate", profile["id"], ref, "rejected", "Shortcode does not belong to this profile.", {"TransID": ref})
        return {"ResultCode": "C2B00015", "ResultDesc": "Rejected"}
    log_callback(db, "c2b_validate", profile["id"], ref, "accepted", f"KES {amount:g} accepted.", {"TransID": ref})
    return {"ResultCode": "0", "ResultDesc": "Accepted"}


def apply_c2b_confirmation(db, profile, payload: dict) -> dict:
    """Record a customer's direct Till/Paybill payment once (idempotent on TransID). Never creates a sale."""
    if not isinstance(payload, dict):
        raise MpesaSaleError("The confirmation was not a JSON object.")
    trans_id = re.sub(r"[^A-Za-z0-9]", "", str(payload.get("TransID") or "")).upper()
    if not _CODE.fullmatch(trans_id or ""):
        raise MpesaSaleError("The confirmation has no valid TransID.")
    amount = _c2b_amount(payload)
    if amount is None:
        raise MpesaSaleError("The confirmation has no valid amount.")
    shillings = int(round(amount))
    existing = db.execute("SELECT * FROM mpesa_incoming WHERE provider_ref=?", (trans_id,)).fetchone()
    if existing:
        log_callback(db, "c2b_confirm", profile["id"], trans_id, "duplicate", "Repeat confirmation ignored.", {"TransID": trans_id})
        return {"recorded": False, "duplicate": True, "incoming_id": existing["id"], "state": existing["state"]}
    raw_phone = re.sub(r"\D", "", str(payload.get("MSISDN") or ""))
    phone = mask_phone(raw_phone) if len(raw_phone) >= 9 else ("hidden" if payload.get("MSISDN") else "")
    first = str(payload.get("FirstName") or "").strip()[:40]
    bill_ref = str(payload.get("BillRefNumber") or "").strip()[:20]
    state, sale_id, detail, payment_id = "unmatched", None, "Paid to the Till/Paybill. Not attached to a sale yet.", None
    typed = db.execute("SELECT * FROM mpesa_payments WHERE receipt_code=?", (trans_id,)).fetchone()
    if typed is not None:
        payment_id = typed["id"]
        if typed["kind"] == "manual":
            try:
                typed_amount = float(typed["amount_text"] or 0)
            except (TypeError, ValueError):
                typed_amount = -1
            if abs(typed_amount - amount) <= 0.001:
                state, sale_id = "matched", typed["sale_id"]
                detail = "Safaricom confirmed the code the cashier typed."
                db.execute("UPDATE mpesa_payments SET verification='c2b_confirmed', reconciled_at=?, reconciled_by='c2b', "
                           "reconcile_note=?, updated_at=? WHERE id=?",
                           (_now(), "Confirmed by Safaricom C2B confirmation.", _now(), typed["id"]))
                if typed["sale_id"]:
                    db.execute("UPDATE sales SET mpesa_verification='c2b_confirmed' WHERE id=?", (typed["sale_id"],))
            else:
                state, detail = "mismatch", "A cashier typed this code for a different amount. A manager must check it."
        else:
            state, sale_id, detail = "duplicate", typed["sale_id"], "Already recorded by a phone prompt."
    incoming_id = str(uuid.uuid4())
    db.execute(
        """INSERT INTO mpesa_incoming
           (id, provider_ref, profile_id, amount_shillings, phone_masked, account_reference, state, sale_id,
            detail, created_at, updated_at, source, trans_time, first_name, payment_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (incoming_id, trans_id, profile["id"], shillings, phone, bill_ref, state, sale_id, detail, _now(), _now(),
         "c2b", str(payload.get("TransTime") or "")[:20], first, payment_id),
    )
    log_callback(db, "c2b_confirm", profile["id"], trans_id, "recorded", f"KES {shillings} {state}.", {"TransID": trans_id})
    _audit(db, incoming_id, {"username": "c2b"}, "c2b_" + state, trans_id)
    return {"recorded": True, "duplicate": False, "incoming_id": incoming_id, "state": state}


def register_c2b(db, actor, profile_id: str, response_type: str = "Completed", force: bool = False) -> dict:
    if not can_configure(actor):
        raise MpesaSaleError("Only an admin can register C2B addresses.")
    ensure_tables(db)
    row = db.execute("SELECT * FROM mpesa_profiles WHERE id=?", (profile_id,)).fetchone()
    if not row:
        raise MpesaSaleError("That merchant profile is not on this shop.")
    if _profile_mode(db, row) != "direct":
        raise MpesaSaleError("C2B registration needs a direct Daraja profile.")
    urls = profile_urls(row)
    from backend.daraja_client import DarajaError, url_problems
    for url in (urls["c2b_confirmation_url"], urls["c2b_validation_url"]):
        problems = url_problems(url, environment=row["environment"], for_c2b=True)
        if problems:
            raise MpesaSaleError("C2B addresses are not usable: " + " ".join(problems))
    if row["environment"] == "production" and row["c2b_registered"] and not force:
        raise MpesaSaleError(
            "C2B addresses are already registered in production. Safaricom allows this once; to change them, delete "
            "them in the Daraja portal (Self Service > URL Management) first, then register again with force.")
    from backend.daraja_secrets import load_profile_secrets
    secrets_ = load_profile_secrets(profile_id)
    if not secrets_:
        raise MpesaSaleError("Credentials missing on this computer. Re-enter the Daraja keys.")
    client = _direct_client(row, secrets_)
    shortcode = row["paybill_number"] if row["merchant_type"] == "paybill" else (row["till_number"] or row["shortcode"])
    try:
        answer = client.register_c2b_urls(confirmation_url=urls["c2b_confirmation_url"],
                                          validation_url=urls["c2b_validation_url"],
                                          response_type=response_type, shortcode=shortcode)
    except DarajaError as exc:
        _record_profile_result(db, profile_id, ok=False, kind=exc.kind, code=exc.code, message=str(exc))
        _audit(db, profile_id, actor, "c2b_register_error", f"{exc.kind} {exc.code}")
        db.commit()
        raise MpesaSaleError(str(exc)) from exc
    db.execute(
        "UPDATE mpesa_profiles SET c2b_registered=1, c2b_validation_url=?, c2b_confirmation_url=?, c2b_registered_at=?, "
        "c2b_response=?, updated_at=? WHERE id=?",
        ("set", "set", _now(), json.dumps(answer)[:500], _now(), profile_id))
    _audit(db, profile_id, actor, "c2b_registered", answer.get("response_description", "")[:200])
    db.commit()
    return {"registered": True, "response": answer, "response_type": response_type,
            "note": "Safaricom calls the Validation address only if external validation is enabled for your shortcode "
                    "(email apisupport@safaricom.co.ke)."}


def list_callbacks(db, actor, limit: int = 100) -> dict:
    if not can_view(actor):
        raise MpesaSaleError("You cannot view the M-Pesa callback log.")
    ensure_tables(db)
    limit = max(1, min(int(limit or 100), 500))
    rows = db.execute(
        "SELECT id, checkout_request_id AS reference, matched, detail, created_at, kind, profile_id, result "
        "FROM mpesa_callbacks ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    errors = db.execute(
        "SELECT payment_id AS ref, actor, action, detail, created_at FROM mpesa_audit "
        "WHERE action LIKE '%error%' OR action LIKE '%unknown%' OR action LIKE '%refused%' OR action LIKE 'late_%' "
        "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    profiles = db.execute(
        "SELECT id, name, last_error, last_error_code, last_error_kind, last_error_at FROM mpesa_profiles "
        "WHERE last_error IS NOT NULL AND last_error != ''").fetchall()
    from backend.daraja_client import redact
    return {
        "callbacks": [dict(r) for r in rows],
        "errors": [{**dict(r), "detail": redact(r["detail"] or "")} for r in errors],
        "profile_errors": [dict(r) for r in profiles],
    }


def reconciliation(db, actor) -> dict:
    if not can_override(actor):
        raise MpesaSaleError("A manager reconciles M-Pesa payments.")
    ensure_tables(db)
    unknown = db.execute("SELECT * FROM mpesa_payments WHERE state='unknown' AND released=0 ORDER BY created_at DESC LIMIT 200").fetchall()
    late = db.execute("SELECT * FROM mpesa_payments WHERE late_paid_alert=1 ORDER BY updated_at DESC LIMIT 200").fetchall()
    incoming = db.execute("SELECT * FROM mpesa_incoming WHERE state IN ('unmatched','mismatch') ORDER BY created_at DESC LIMIT 200").fetchall()
    return {
        "unknown": [_public_payment(r) for r in unknown],
        "late_paid": [_public_payment(r) for r in late],
        "manual_unreconciled": list_unreconciled_manual(db, actor),
        "incoming_unmatched": [dict(r) for r in incoming],
    }


def config_audit_warnings(db) -> list:
    """(severity, message) pairs for the ops config auditor, from the real M-Pesa status."""
    status = connection_status(db, None)
    state = status["state"]
    if state == "not_configured":
        till = _setting(db, "mpesa_till").strip() or _setting(db, "mpesa_paybill").strip()
        return [] if till else [("low", "M-Pesa not configured (OK if unused). Manual M-Pesa codes still work.")]
    if state == "configuration_incomplete":
        return [("medium", status["message"])]
    if state in {"credentials_invalid", "connection_error"}:
        return [("high", status["label"] + ": " + status["message"])]
    out = []
    profile = _pick_profile(db)
    if profile is not None and profile["environment"] == "production" and not profile["last_test_ok"]:
        out.append(("medium", "Production M-Pesa profile has no confirmed KES 1 test payment yet."))
    late = db.execute("SELECT COUNT(*) FROM mpesa_payments WHERE late_paid_alert=1").fetchone()[0]
    if late:
        out.append(("high", f"{late} M-Pesa payment(s) arrived after their prompt ended and need a manager."))
    return out


def list_payments(db, actor, **filters) -> list:
    if not can_operate(actor):
        raise MpesaSaleError("You cannot view M-Pesa payments.")
    ensure_tables(db)
    sql = "SELECT * FROM mpesa_payments WHERE 1=1"
    args = []
    for column in ("state", "verification", "profile_id", "kind"):
        value = filters.get(column)
        if value:
            sql += f" AND {column}=?"
            args.append(value)
    if filters.get("late"):
        sql += " AND late_paid_alert=1"
    if _role(actor) == "cashier":
        branch = current_branch_id(db)
        if branch:
            sql += " AND (branch_id IS NULL OR branch_id=?)"
            args.append(branch)
    sql += " ORDER BY created_at DESC LIMIT 200"
    return [_public_payment(row) for row in db.execute(sql, args).fetchall()]


def summary(db, actor) -> dict:
    if not can_view(actor):
        raise MpesaSaleError("You cannot view M-Pesa totals.")
    ensure_tables(db)
    def _sum(where: str) -> dict:
        row = db.execute(
            f"SELECT COUNT(*), COALESCE(SUM(amount_shillings),0) FROM mpesa_payments WHERE {where}"
        ).fetchone()
        return {"count": int(row[0]), "shillings": int(row[1] or 0)}
    incoming = db.execute(
        "SELECT state, COUNT(*) FROM mpesa_incoming GROUP BY state"
    ).fetchall()
    return {
        "verified_daraja": _sum("verification='verified_daraja'"),
        "simulated": _sum("verification='verified_mock'"),
        "manual": _sum("verification='manual'"),
        "manual_unreconciled": _manual_unreconciled_totals(db),
        "pending": _sum("state IN ('prompt_sent','waiting','sending','preparing')"),
        "unknown": _sum("state='unknown' AND released=0"),
        "failed": _sum("state IN ('failed','timeout','cancelled','rejected')"),
        "late_paid": _sum("late_paid_alert=1"),
        "tests": _sum("kind='test'"),
        "incoming": {str(row[0] or "unmatched"): int(row[1]) for row in incoming},
    }


def _manual_unreconciled_totals(db) -> dict:
    row = db.execute(
        "SELECT COUNT(*), COALESCE(SUM(CAST(amount_text AS REAL)),0) FROM mpesa_payments "
        "WHERE verification='manual' AND kind='manual' AND reconciled_at IS NULL"
    ).fetchone()
    return {"count": int(row[0]), "amount": round(float(row[1] or 0), 2)}


def list_unreconciled_manual(db, actor) -> list:
    """Typed-in M-Pesa codes nobody has checked against the statement yet.

    A typed code is never verified: a cashier could keep the cash and type
    any code. These rows stay on this list until a manager has checked each
    one against the M-Pesa statement (MBT-019).
    """
    if not can_override(actor):
        raise MpesaSaleError("A manager reviews typed-in M-Pesa codes.")
    ensure_tables(db)
    rows = db.execute(
        """SELECT p.*, s.receipt_number AS sale_receipt, s.cashier_name AS sale_cashier
           FROM mpesa_payments p LEFT JOIN sales s ON s.id = p.sale_id
           WHERE p.verification='manual' AND p.kind='manual' AND p.reconciled_at IS NULL
           ORDER BY p.created_at DESC LIMIT 500"""
    ).fetchall()
    out = []
    for row in rows:
        item = _public_payment(row)
        item["sale_receipt"] = row["sale_receipt"]
        item["sale_cashier"] = row["sale_cashier"]
        out.append(item)
    return out


def reconcile_manual(db, actor, payment_id: str, found_on_statement: bool, note: str) -> dict:
    """Manager marks a typed code as found (or not found) on the statement."""
    if not can_override(actor):
        raise MpesaSaleError("A manager reviews typed-in M-Pesa codes.")
    if len((note or "").strip()) < 3:
        raise MpesaSaleError("Enter a note.")
    ensure_tables(db)
    row = _payment(db, payment_id)
    if not row or row["kind"] != "manual":
        raise MpesaSaleError("Typed-in payment not found.")
    if row["reconciled_at"]:
        raise MpesaSaleError("This code was already reviewed.")
    result = "found on statement" if found_on_statement else "NOT on statement"
    who = str((actor or {}).get("username") or "")
    db.execute(
        "UPDATE mpesa_payments SET reconciled_at=?, reconciled_by=?, reconcile_note=?, "
        "updated_at=? WHERE id=?",
        (_now(), who, f"{result}: {note.strip()}"[:500], _now(), payment_id),
    )
    _audit(db, payment_id, actor,
           "manual_reconciled" if found_on_statement else "manual_not_on_statement",
           note.strip())
    return _public_payment(_payment(db, payment_id))


def record_incoming(db, actor, fields: dict) -> dict:
    if not can_override(actor):
        raise MpesaSaleError("A manager records an incoming payment.")
    ensure_tables(db)
    provider_ref = normalize_code(str(fields.get("provider_ref") or ""))
    if not provider_ref:
        raise MpesaSaleError("Enter the M-Pesa code.")
    if _code_taken(db, provider_ref):
        state = "duplicate"
    else:
        state = "unmatched"
    shillings = whole_shillings(fields.get("amount"))
    phone = ""
    if fields.get("phone"):
        phone = mask_phone(normalize_phone(str(fields.get("phone"))))
    incoming_id = str(uuid.uuid4())
    try:
        db.execute(
            """INSERT INTO mpesa_incoming
               (id, provider_ref, profile_id, amount_shillings, phone_masked, account_reference,
                state, detail, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                incoming_id, provider_ref, fields.get("profile_id") or None, shillings, phone,
                str(fields.get("account_reference") or "")[:20], state,
                "Incoming payment stored. Not attached to a sale.", _now(), _now(),
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise MpesaSaleError("That incoming code is already in the inbox.") from exc
    _audit(db, incoming_id, actor, "incoming_" + state, provider_ref)
    row = db.execute("SELECT * FROM mpesa_incoming WHERE id=?", (incoming_id,)).fetchone()
    return dict(row)


def list_incoming(db, actor) -> list:
    if not can_view(actor):
        raise MpesaSaleError("You cannot view incoming payments.")
    ensure_tables(db)
    return [dict(row) for row in db.execute(
        "SELECT * FROM mpesa_incoming ORDER BY created_at DESC LIMIT 200"
    ).fetchall()]


def sale_mpesa_due(sale) -> float | None:
    """Outstanding M-Pesa amount on a sale. None when the sale has no M-Pesa component."""
    raw = sale["payment_tenders"] if "payment_tenders" in sale.keys() else None
    tenders = []
    if raw:
        try:
            tenders = json.loads(raw) if isinstance(raw, str) else list(raw)
        except (TypeError, json.JSONDecodeError):
            tenders = []
    mpesa_lines = [row for row in tenders if _is_mpesa(str(row.get("method") or ""))]
    if mpesa_lines:
        return round(sum(float(row.get("amount") or 0) for row in mpesa_lines), 2)
    method = str(sale["payment_method"] if "payment_method" in sale.keys() else "")
    electronic = str(sale["electronic_method"] if "electronic_method" in sale.keys() else "")
    if _is_mpesa(electronic):
        paid = sale["electronic_paid"] if "electronic_paid" in sale.keys() else 0
        return round(float(paid or 0), 2)
    if _is_mpesa(method):
        paid = sale["amount_paid"] if "amount_paid" in sale.keys() else sale["total"]
        return round(float(paid or 0), 2)
    return None


def match_incoming(db, actor, incoming_id: str, sale_id: int, reason: str) -> dict:
    if not can_override(actor):
        raise MpesaSaleError("A manager matches an incoming payment.")
    if len((reason or "").strip()) < 3:
        raise MpesaSaleError("Enter a reason.")
    ensure_tables(db)
    row = db.execute("SELECT * FROM mpesa_incoming WHERE id=?", (incoming_id,)).fetchone()
    if not row:
        raise MpesaSaleError("Incoming payment not found.")
    if row["state"] == "matched":
        raise MpesaSaleError("This payment is already matched.")
    if row["state"] == "duplicate":
        raise MpesaSaleError("This code is a duplicate and cannot be matched.")
    sale = db.execute("SELECT * FROM sales WHERE id=?", (sale_id,)).fetchone()
    if not sale:
        raise MpesaSaleError("Sale not found.")
    due = sale_mpesa_due(sale)
    if due is None:
        raise MpesaSaleError("That sale has no M-Pesa amount to match.")
    if abs(float(due) - float(row["amount_shillings"])) > 0.001:
        db.execute(
            "UPDATE mpesa_incoming SET state='mismatch', updated_at=? WHERE id=?",
            (_now(), incoming_id),
        )
        _audit(db, incoming_id, actor, "incoming_mismatch", reason.strip())
        raise MpesaSaleError("The incoming amount does not match that sale. It was marked as a mismatch.")
    if sale["mpesa_ref"] and normalize_code(sale["mpesa_ref"]) != row["provider_ref"]:
        raise MpesaSaleError("That sale already has a different M-Pesa code.")
    db.execute(
        "UPDATE mpesa_incoming SET state='matched', sale_id=?, updated_at=? WHERE id=?",
        (sale_id, _now(), incoming_id),
    )
    if not sale["mpesa_ref"]:
        db.execute(
            """UPDATE sales SET mpesa_ref=?, mpesa_verification='manual',
               notes=TRIM(COALESCE(notes,'') || ' | Incoming payment matched. Not a phone-prompt verification.')
               WHERE id=?""",
            (row["provider_ref"], sale_id),
        )
    _audit(db, incoming_id, actor, "incoming_matched", f"sale={sale_id}. {reason.strip()}")
    fresh = db.execute("SELECT * FROM mpesa_incoming WHERE id=?", (incoming_id,)).fetchone()
    return dict(fresh)
