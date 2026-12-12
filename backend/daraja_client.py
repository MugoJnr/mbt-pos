"""Safaricom Daraja: OAuth, M-Pesa Express (STK Push + Query) and C2B URL registration.

Checked against the Daraja contract (developer.safaricom.co.ke, cross-checked 2026-12-12):
sandbox https://sandbox.safaricom.co.ke, production https://api.safaricom.co.ke
OAuth   GET  /oauth/v1/generate?grant_type=client_credentials
STK     POST /mpesa/stkpush/v1/processrequest
Query   POST /mpesa/stkpushquery/v1/query
C2B     POST /mpesa/c2b/v2/registerurl (v1 fallback), POST /mpesa/c2b/v1/simulate (sandbox only)

ResponseCode 0 means Safaricom accepted the prompt request. It is not payment.
A status query answering HTTP 500 errorCode 500.001.1001 "The transaction is being
processed", ResultCode 4999, or HTTP 429 means "still pending", not failed.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import re
import time
from datetime import datetime
from typing import Callable
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from backend.mpesa_daraja import callback_metadata, normalise_stk_query

NAIROBI = ZoneInfo("Africa/Nairobi")
SANDBOX_BASE = "https://sandbox.safaricom.co.ke"
PRODUCTION_BASE = "https://api.safaricom.co.ke"
_TOKEN_CACHE: dict[str, tuple[str, float]] = {}

# Safaricom refuses C2B URLs containing these words (and variants).
FORBIDDEN_URL_WORDS = ("m-pesa", "mpesa", "safaricom", "exe", "exec", "cmd", "sql", "query")


class DarajaError(ValueError):
    """Safaricom was not treated as paid.

    kind: credentials_invalid | connection_error | pending | rate_limited |
          request_invalid | busy | already_registered | unknown
    """

    def __init__(self, message: str, *, kind: str = "unknown", code: str = "", http_status: int | None = None,
                 retryable: bool = False, safaricom_message: str = ""):
        super().__init__(message)
        self.kind = kind
        self.code = code
        self.http_status = http_status
        self.retryable = retryable
        self.safaricom_message = safaricom_message[:300]


def base_url(environment: str) -> str:
    name = (environment or "").strip().lower()
    if name == "sandbox":
        return SANDBOX_BASE
    if name == "production":
        return PRODUCTION_BASE
    raise DarajaError("Choose sandbox or production.", kind="request_invalid")


def stk_timestamp(moment: datetime | None = None) -> str:
    current = moment or datetime.now(NAIROBI)
    if current.tzinfo is None:
        current = current.replace(tzinfo=NAIROBI)
    return current.astimezone(NAIROBI).strftime("%Y%m%d%H%M%S")


def stk_password(shortcode: str, passkey: str, stamp: str) -> str:
    raw = f"{shortcode}{passkey}{stamp}".encode()
    return base64.b64encode(raw).decode("ascii")


def transaction_type(merchant_type: str) -> str:
    kind = (merchant_type or "").strip().lower()
    if kind == "till":
        return "CustomerBuyGoodsOnline"
    if kind == "paybill":
        return "CustomerPayBillOnline"
    raise DarajaError("Choose Buy Goods Till or Paybill.", kind="request_invalid")


def forbidden_words_in(url: str) -> list[str]:
    low = (url or "").lower()
    return [word for word in FORBIDDEN_URL_WORDS if word in low]


def url_problems(url: str, *, environment: str = "sandbox", for_c2b: bool = False) -> list[str]:
    """Plain-English problems with a callback URL. Empty list means usable."""
    text = (url or "").strip()
    if not text:
        return ["Enter the public web address (https://…) Safaricom will call."]
    parsed = urlparse(text)
    problems = []
    if parsed.scheme != "https":
        problems.append("The address must start with https:// .")
    host = (parsed.hostname or "").lower()
    if not host:
        problems.append("The address has no host name.")
    elif host in {"localhost"} or host.endswith(".local") or host.endswith(".localhost"):
        problems.append("Safaricom cannot reach this computer's local address. Use the shop's public remote-access address.")
    else:
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local:
                problems.append("Safaricom cannot reach a private network address. Use the shop's public remote-access address.")
        except ValueError:
            pass
    if any(bad in host for bad in ("ngrok", "mockbin", "requestbin")):
        problems.append("Safaricom blocks ngrok, mockbin and requestbin addresses.")
    if for_c2b:
        words = forbidden_words_in(text)
        if words:
            problems.append("Safaricom refuses addresses containing: " + ", ".join(words) + ".")
    return problems


def _cache_key(environment: str, consumer_key: str, consumer_secret: str) -> str:
    material = f"{environment}:{consumer_key}:{consumer_secret}".encode()
    return hashlib.sha256(material).hexdigest()


def reconcile_stk(*, query: dict, callback: dict | None, intended_shillings: int, checkout_id: str) -> dict:
    """Query plus callback. Disagreement is reconciliation, not a sale."""
    query = query if isinstance(query, dict) else {}
    if query.get("pending"):
        return {
            "state": "unresolved", "verification": "unverified", "receipt": "",
            "detail": "Waiting for the customer to enter their M-Pesa PIN…",
            "evidence": {"query_result_code": "", "pending": True, "query_error_code": query.get("errorCode") or ""},
        }
    qcode = "" if query.get("ResultCode") is None else str(query.get("ResultCode"))
    if callback:
        meta = callback_metadata(callback)
        ccode = str(meta.get("_result_code") or "")
        success = {"0", "00"}
        if qcode and qcode != "4999" and ccode and ((qcode in success) != (ccode in success)):
            return {
                "state": "unknown",
                "verification": "unverified",
                "receipt": "",
                "detail": "The callback and the status query do not agree. The sale was not completed.",
                "evidence": {"query_result_code": qcode, "callback_result_code": ccode},
            }
    body = {
        "queried": True,
        "provider": "daraja",
        "ResultCode": qcode,
        "ResultDesc": query.get("ResultDesc") or query.get("ResponseDescription") or "",
        "CheckoutRequestID": query.get("CheckoutRequestID") or checkout_id,
    }
    if callback:
        body["callback_payload"] = callback
    return normalise_stk_query(
        body, intended_shillings=int(intended_shillings), checkout_id=checkout_id,
    )


class DarajaClient:
    """One short code. The access token is cached in this process only."""

    def __init__(
        self,
        *,
        environment: str,
        consumer_key: str,
        consumer_secret: str,
        shortcode: str,
        passkey: str,
        merchant_type: str,
        party_b: str,
        callback_url: str,
        opener: Callable | None = None,
        timeout: int = 20,
    ):
        self.environment = (environment or "").strip().lower()
        self.base = base_url(self.environment)
        self.consumer_key = consumer_key
        self.consumer_secret = consumer_secret
        self.shortcode = re_digits(shortcode)
        self.passkey = passkey
        self.merchant_type = (merchant_type or "").strip().lower()
        self.party_b = re_digits(party_b or shortcode)
        self.callback_url = (callback_url or "").strip()
        self.timeout = timeout
        self._open = opener or urlrequest.urlopen

    def _redact(self, text: str) -> str:
        return redact(text, (self.consumer_key, self.consumer_secret, self.passkey))

    def access_token(self) -> str:
        key = _cache_key(self.environment, self.consumer_key, self.consumer_secret)
        cached = _TOKEN_CACHE.get(key)
        now = time.time()
        if cached and cached[1] > now + 30:
            return cached[0]
        basic = base64.b64encode(f"{self.consumer_key}:{self.consumer_secret}".encode()).decode("ascii")
        url = self.base + "/oauth/v1/generate?grant_type=client_credentials"
        request = urlrequest.Request(url, headers={"Authorization": "Basic " + basic})
        body = _read_json(self._open, request, self.timeout, context="oauth", redactor=self._redact)
        token = str(body.get("access_token") or "")
        if not token:
            raise DarajaError("Safaricom did not return an access token. Check the Consumer Key and Secret. No prompt was sent.",
                              kind="credentials_invalid")
        try:
            expires = int(body.get("expires_in") or 3600)
        except (TypeError, ValueError):
            expires = 3600
        _TOKEN_CACHE[key] = (token, now + max(60, expires))
        return token

    def stk_push(self, *, phone: str, amount: int, account_reference: str, description: str) -> dict:
        if not self.callback_url.lower().startswith("https://"):
            raise DarajaError("Safaricom needs a public HTTPS callback. No prompt was sent.", kind="request_invalid")
        stamp = stk_timestamp()
        payload = {
            "BusinessShortCode": self.shortcode,
            "Password": stk_password(self.shortcode, self.passkey, stamp),
            "Timestamp": stamp,
            "TransactionType": transaction_type(self.merchant_type),
            "Amount": int(amount),
            "PartyA": phone,
            "PartyB": self.party_b,
            "PhoneNumber": phone,
            "CallBackURL": self.callback_url,
            "AccountReference": (account_reference or "MBT")[:12],
            "TransactionDesc": (description or "Payment")[:13],
        }
        body = self._post("/mpesa/stkpush/v1/processrequest", payload, context="stk")
        return {
            "merchant_request_id": str(body.get("MerchantRequestID") or ""),
            "checkout_request_id": str(body.get("CheckoutRequestID") or ""),
            "response_code": str(body.get("ResponseCode") or ""),
            "response_description": str(body.get("ResponseDescription") or ""),
            "customer_message": str(body.get("CustomerMessage") or ""),
            "provider": "daraja",
        }

    def stk_query(self, checkout_request_id: str) -> dict:
        """The query body, or {'pending': True, ...} while Safaricom is still processing."""
        stamp = stk_timestamp()
        payload = {
            "BusinessShortCode": self.shortcode,
            "Password": stk_password(self.shortcode, self.passkey, stamp),
            "Timestamp": stamp,
            "CheckoutRequestID": checkout_request_id,
        }
        try:
            body = self._post("/mpesa/stkpushquery/v1/query", payload, context="query")
        except DarajaError as exc:
            if exc.kind in {"pending", "rate_limited"}:
                return {
                    "pending": True, "provider": "daraja", "errorCode": exc.code,
                    "errorMessage": exc.safaricom_message, "rate_limited": exc.kind == "rate_limited",
                    "CheckoutRequestID": checkout_request_id,
                }
            raise
        if str(body.get("ResultCode") or "") == "4999":
            body["pending"] = True
        body["provider"] = "daraja"
        return body

    def register_c2b_urls(self, *, confirmation_url: str, validation_url: str, response_type: str = "Completed",
                          shortcode: str | None = None) -> dict:
        for url in (confirmation_url, validation_url):
            problems = url_problems(url, environment=self.environment, for_c2b=True)
            if problems:
                raise DarajaError(" ".join(problems), kind="request_invalid")
        if response_type not in {"Completed", "Cancelled"}:
            raise DarajaError("ResponseType must be Completed or Cancelled.", kind="request_invalid")
        payload = {
            "ShortCode": re_digits(shortcode or self.shortcode),
            "ResponseType": response_type,
            "ConfirmationURL": confirmation_url,
            "ValidationURL": validation_url,
        }
        try:
            body = self._post("/mpesa/c2b/v2/registerurl", payload, context="c2b")
        except DarajaError as exc:
            if exc.http_status != 404:
                raise
            body = self._post("/mpesa/c2b/v1/registerurl", payload, context="c2b")
        return {
            "response_code": str(body.get("ResponseCode") or body.get("ResponseCode".lower()) or ""),
            "response_description": str(body.get("ResponseDescription") or ""),
            "originator_conversation_id": str(body.get("OriginatorCoversationID") or body.get("OriginatorConversationID") or ""),
        }

    def c2b_simulate(self, *, amount: int, msisdn: str = "254708374149", bill_ref: str = "MBTTEST") -> dict:
        if self.environment != "sandbox":
            raise DarajaError("C2B simulate exists only in the Safaricom sandbox.", kind="request_invalid")
        payload = {
            "ShortCode": self.shortcode,
            "CommandID": "CustomerPayBillOnline" if self.merchant_type == "paybill" else "CustomerBuyGoodsOnline",
            "Amount": int(amount),
            "Msisdn": msisdn,
            "BillRefNumber": bill_ref[:12],
        }
        return self._post("/mpesa/c2b/v1/simulate", payload, context="c2b")

    def _post(self, path: str, payload: dict, context: str = "") -> dict:
        token = self.access_token()
        data = json.dumps(payload).encode()
        request = urlrequest.Request(
            self.base + path,
            data=data,
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        return _read_json(self._open, request, self.timeout, context=context, redactor=self._redact)


def re_digits(value: str) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


_BEARER = re.compile(r"(Bearer|Basic)\s+[A-Za-z0-9+/=._-]+", re.I)


def redact(text: str, secrets: tuple = ()) -> str:
    """Remove secrets, tokens and auth headers from text bound for logs or the browser."""
    out = _BEARER.sub(r"\1 [hidden]", str(text or ""))
    for value in secrets:
        value = str(value or "")
        if len(value) >= 4:
            out = out.replace(value, "[hidden]")
    return out


def classify_error(http_status: int | None, body: dict, context: str) -> DarajaError:
    """Turn a Safaricom error body into a plain, actionable DarajaError."""
    code = str(body.get("errorCode") or body.get("ResponseCode") or body.get("ResultCode") or "")
    message = str(body.get("errorMessage") or body.get("ResponseDescription") or body.get("ResultDesc") or "")
    low = message.lower()
    kw = dict(code=code, http_status=http_status, safaricom_message=message)
    if context == "oauth" and http_status in {400, 401, 403}:
        return DarajaError(
            "Safaricom rejected the Consumer Key or Secret. Check them, and make sure they are for "
            "the environment you chose (sandbox keys do not work in production).",
            kind="credentials_invalid", **kw)
    if http_status == 429 or code in {"500.003.02", "500.003.03"}:
        return DarajaError("Safaricom is busy (too many requests). Wait a few seconds and try again.",
                           kind="rate_limited", retryable=True, **kw)
    if code in {"404.001.03", "400.003.01"} or "invalid access token" in low:
        _TOKEN_CACHE.clear()
        return DarajaError("Safaricom refused the access token. Check the keys and try again.",
                           kind="credentials_invalid", **kw)
    if code == "500.001.1001" or "being processed" in low or "under processing" in low:
        if context == "query" and ("process" in low or not low):
            return DarajaError("The customer has not finished yet.", kind="pending", retryable=True, **kw)
        if "wrong credentials" in low or "merchant does not exist" in low or "invalid shortcode" in low:
            return DarajaError(
                "Safaricom says the shortcode or passkey is wrong (" + (message or code) + "). "
                "For a Buy Goods Till use the Store / Head Office number as the shortcode and its passkey.",
                kind="credentials_invalid", **kw)
        if "unable to lock subscriber" in low or "in progress" in low:
            return DarajaError("The customer's phone already has an M-Pesa request open. Wait a minute and try again.",
                               kind="busy", retryable=True, **kw)
        if context == "query":
            return DarajaError("The customer has not finished yet.", kind="pending", retryable=True, **kw)
    if code == "500.003.1001" or "already registered" in low:
        return DarajaError(
            "These C2B addresses are already registered with Safaricom. In production, delete them in the "
            "Daraja portal (Self Service > URL Management) before registering new ones.",
            kind="already_registered", **kw)
    if code.startswith("400.002") or http_status == 400:
        return DarajaError("Safaricom refused the request (" + (message or code or "bad request") + "). Check the profile details.",
                           kind="request_invalid", **kw)
    if http_status and http_status >= 500:
        return DarajaError(f"Safaricom had a problem (HTTP {http_status}). Try again shortly. No payment was recorded.",
                           kind="connection_error", retryable=True, **kw)
    return DarajaError(f"Safaricom returned HTTP {http_status}. No payment was recorded.", kind="unknown", **kw)


def _read_json(opener, request, timeout: int, context: str = "", redactor=None) -> dict:
    clean = redactor or (lambda t: redact(t))
    try:
        with opener(request, timeout=timeout) as response:
            raw = response.read().decode() or "{}"
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise DarajaError("Safaricom returned an unexpected response. No payment was recorded.")
            return parsed
    except DarajaError:
        raise
    except urlerror.HTTPError as exc:
        try:
            text = exc.read().decode("utf-8", "replace")[:2000]
            body = json.loads(text) if text.strip() else {}
            if not isinstance(body, dict):
                body = {}
        except Exception:
            body = {}
        err = classify_error(exc.code, body, context)
        err.safaricom_message = clean(err.safaricom_message)
        err.args = (clean(str(err)),)
        raise err from exc
    except (urlerror.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise DarajaError("Safaricom did not answer (no internet or network problem). No second prompt was sent.",
                          kind="connection_error", retryable=True) from exc


def clear_token_cache() -> None:
    _TOKEN_CACHE.clear()
