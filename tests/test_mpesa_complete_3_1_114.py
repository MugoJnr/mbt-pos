"""MBT POS 3.1.114: complete M-Pesa engine, 17 lifecycle scenarios, security and setup status.

Runs on a disposable QA shop (temporary data dir and database) against an in-process
Daraja simulator that answers real urllib requests with the documented Daraja JSON
bodies and HTTP errors (OAuth, STK push, STK query, C2B register). No Safaricom call,
no live shop database.
"""
from __future__ import annotations

import io
import json
import logging
import os
import sqlite3
import stat
import uuid
from unittest.mock import patch
from urllib import error as urlerror

from authz_support import AuthzBase

KEY = "QA-CONSUMER-KEY-7f3a91c2"
SECRET = "QA-CONSUMER-SECRET-b8e44d10"
PASSKEY = "bfb279f9aa9bdbcf158e97dd71a467cd2e0c893059b10f78e6b72ada1ed2c919"
BASE = "https://qa-pay.example.com"


class _Resp:
    def __init__(self, body):
        self._raw = json.dumps(body).encode()

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


class DarajaSim:
    """Answers urllib requests the way Daraja does. Scripts decide each query's answer."""

    def __init__(self):
        self.oauth_status = 200
        self.push_error = None          # (http_status, body) or "network"
        self.query_network_errors = 0
        self.pushes = []                # STK request bodies
        self.queries = 0
        self.script = {}                # phone -> list of query answers
        self.registered = []
        self.calls = []

    def __call__(self, request, timeout=20):
        url = request.full_url
        self.calls.append(url)
        headers = {k.lower(): v for k, v in request.header_items()}
        if "/oauth/v1/generate" in url:
            if self.oauth_status == "network":
                raise urlerror.URLError("network down")
            if self.oauth_status != 200:
                return self._http(url, self.oauth_status, {"errorCode": "401.002.01", "errorMessage": "Invalid credentials"}
                                  if self.oauth_status in (400, 401) else {})
            assert headers["authorization"].startswith("Basic ")
            return _Resp({"access_token": "SIM-ACCESS-TOKEN-" + uuid.uuid4().hex[:6], "expires_in": "3599"})
        assert headers.get("authorization", "").startswith("Bearer SIM-ACCESS-TOKEN-")
        body = json.loads(request.data.decode())
        if url.endswith("/mpesa/stkpush/v1/processrequest"):
            if self.push_error == "network":
                raise urlerror.URLError("timed out")
            if self.push_error:
                return self._http(url, *self.push_error)
            self.pushes.append(body)
            checkout = "ws_CO_SIM_" + uuid.uuid4().hex[:10]
            self.script.setdefault(checkout, list(self.script.get(body["PhoneNumber"], [("final", "0")])))
            return _Resp({"MerchantRequestID": "sim-" + checkout[-6:], "CheckoutRequestID": checkout,
                          "ResponseCode": "0", "ResponseDescription": "Success. Request accepted for processing",
                          "CustomerMessage": "Success. Request accepted for processing"})
        if url.endswith("/mpesa/stkpushquery/v1/query"):
            self.queries += 1
            if self.query_network_errors:
                self.query_network_errors -= 1
                raise urlerror.URLError("connection reset")
            checkout = body["CheckoutRequestID"]
            steps = self.script.get(checkout) or [("final", "0")]
            step = steps.pop(0) if len(steps) > 1 else steps[0]
            if step == "processing":
                return self._http(url, 500, {"requestId": "r", "errorCode": "500.001.1001",
                                             "errorMessage": "The transaction is being processed"})
            if step == "429":
                return self._http(url, 429, {"errorCode": "429", "errorMessage": "Too many requests"})
            code = step[1]
            if code == "4999":
                desc = "The transaction is still under processing"
            else:
                desc = {"0": "The service request is processed successfully.", "1032": "Request cancelled by user",
                        "1037": "DS timeout user cannot be reached", "1": "The balance is insufficient for the transaction",
                        "2001": "The initiator information is invalid."}.get(code, "failed")
            return _Resp({"ResponseCode": "0", "ResponseDescription": "The service request has been accepted successsfully",
                          "MerchantRequestID": "m", "CheckoutRequestID": checkout, "ResultCode": code, "ResultDesc": desc})
        if "/mpesa/c2b/" in url and url.endswith("registerurl"):
            self.registered.append(body)
            return _Resp({"OriginatorCoversationID": "sim-c2b", "ResponseCode": "0", "ResponseDescription": "Success"})
        return self._http(url, 404, {"errorMessage": "not found"})

    @staticmethod
    def _http(url, status, body):
        raise urlerror.HTTPError(url, status, "error", {}, io.BytesIO(json.dumps(body).encode()))


def stk_callback(checkout, code=0, amount=100, receipt="QAB1CDE2FG", phone=254708374149):
    cb = {"MerchantRequestID": "m", "CheckoutRequestID": checkout, "ResultCode": code,
          "ResultDesc": "The service request is processed successfully." if code == 0 else "Request cancelled by user"}
    if code == 0:
        cb["CallbackMetadata"] = {"Item": [
            {"Name": "Amount", "Value": amount}, {"Name": "MpesaReceiptNumber", "Value": receipt},
            {"Name": "TransactionDate", "Value": 20261212101010}, {"Name": "PhoneNumber", "Value": phone}]}
    return {"Body": {"stkCallback": cb}}


class MpesaBase(AuthzBase):
    def setUp(self):
        super().setUp()
        self.sim = DarajaSim()
        import backend.daraja_client as dc
        import backend.mpesa_routes as mr
        import backend.mpesa_service as ms
        ms.reset_schema_cache()
        dc.clear_token_cache()
        mr._callback_hits.clear()
        self.ms, self.dc = ms, dc
        env = {"MBT_MPESA_POLL_SCALE": "0", "MBT_MPESA_PROMPT_DEADLINE": "600", "MBT_TEST_INSTANCE": "1"}
        for name in ("MBT_DARAJA_CALLBACKS_PER_MINUTE", "MBT_DARAJA_UNMATCHED_PER_HOUR", "MBT_DARAJA_CALLBACK_ALLOWED_IPS",
                     "MBT_DARAJA_MASTER_KEY", "MBT_ENV"):
            os.environ.pop(name, None)
        for p in (
            patch("backend.mpesa_service.get_db_path", return_value=self._db_path),
            patch("backend.mpesa_service.get_data_dir", return_value=self._tmp.name),
            patch("backend.daraja_secrets.get_data_dir", return_value=self._tmp.name),
            patch.object(dc.urlrequest, "urlopen", self.sim),
            patch.dict(os.environ, env),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(mr._callback_hits.clear)
        self.addCleanup(dc.clear_token_cache)
        db = self.ac._db()
        db.execute("INSERT INTO products (name, sku, barcode, price, cost_price, stock, min_stock) VALUES (?,?,?,?,?,?,?)",
                   ("Soap", "MP-SOAP", "61610001", 100, 40, 20, 1))
        db.commit()
        db.close()
        self.admin = self.login("admin")
        self.cashier = self.login("cashier")
        self.manager = self.login("manager")
        self.responses = []

    # helpers ---------------------------------------------------------------
    def call(self, method, url, headers, body=None):
        r = getattr(self.client, method)(url, json=body, headers=headers) if body is not None else \
            getattr(self.client, method)(url, headers=headers)
        self.responses.append(r.get_data(as_text=True))
        return r

    def profile(self, **extra):
        body = {"name": "QA Till", "merchant_type": "till", "till_number": "600100", "shortcode": "174379",
                "business_name": "QA Shop", "consumer_key": KEY, "consumer_secret": SECRET, "passkey": PASSKEY,
                "public_base_url": BASE, "environment": "sandbox"}
        body.update(extra)
        r = self.call("post", "/api/mpesa/profiles", self.admin, body)
        self.assertEqual(r.status_code, 200, r.get_json())
        pid = r.get_json()["id"]
        self.assertEqual(self.call("post", f"/api/mpesa/profiles/{pid}/authenticate", self.admin, {}).status_code, 200)
        r = self.call("post", f"/api/mpesa/profiles/{pid}/activate", self.admin, {"make_default": True})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.pid = pid
        self.token = self.db().execute("SELECT callback_token FROM mpesa_profiles WHERE id=?", (pid,)).fetchone()[0]
        return r.get_json()

    def db(self):
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        return conn

    def stk(self, phone="0708374149", amount=100, key=None, headers=None, **extra):
        body = {"phone": phone, "amount": amount, "profile_id": self.pid, "idempotency_key": key or uuid.uuid4().hex}
        body.update(extra)
        return self.call("post", "/api/mpesa/stk", headers or self.cashier, body)

    def poll(self, pid, headers=None):
        r = self.call("post", f"/api/mpesa/payments/{pid}/poll", headers or self.cashier, {})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return r.get_json()

    def checkout_of(self, pid):
        return self.db().execute("SELECT checkout_request_id FROM mpesa_payments WHERE id=?", (pid,)).fetchone()[0]

    def callback(self, payload, token=None, ip="196.201.214.200"):
        url = f"/api/payments/mobile/stk/callback/{token or self.token}"
        r = self.client.post(url, data=json.dumps(payload), content_type="application/json",
                             headers={"CF-Connecting-IP": ip, "CF-Ray": "t"})
        self.responses.append(r.get_data(as_text=True))
        return r

    def sale(self, **extra):
        api = self.ac.APIClient()
        api._role, api._user_id, api._username = "superadmin", 1, "boss"
        payload = {"items": [{"product_id": 1, "quantity": 1, "unit_price": 100, "discount": 0}],
                   "subtotal": 100, "discount": 0, "tax": 0, "total": 100, "payment_method": "M-Pesa",
                   "amount_paid": 100, "change_amount": 0, "client_token": uuid.uuid4().hex[:12]}
        payload.update(extra)
        return api.create_sale(payload)

    def stock(self):
        return float(self.db().execute("SELECT stock FROM products WHERE id=1").fetchone()[0])

    def sales_count(self):
        return self.db().execute("SELECT COUNT(*) FROM sales").fetchone()[0]

    def assert_not_paid(self, payment_id):
        before_stock, before_sales = self.stock(), self.sales_count()
        refused = self.sale(mpesa_payment_id=payment_id)
        self.assertIn("error", refused)
        self.assertEqual(self.stock(), before_stock)
        self.assertEqual(self.sales_count(), before_sales)


class Lifecycle(MpesaBase):
    def test_01_successful_stk_push_settles_only_after_confirmation(self):
        self.profile()
        self.sim.script["254708374149"] = ["processing", ("final", "4999"), ("final", "0")]
        r = self.stk()
        self.assertEqual(r.status_code, 200, r.get_json())
        pay = r.get_json()
        self.assertEqual(pay["state"], "prompt_sent")
        self.assertFalse(pay["safaricom_confirmed"])
        sent = self.sim.pushes[0]
        self.assertEqual((sent["BusinessShortCode"], sent["PartyB"], sent["TransactionType"]),
                         ("174379", "600100", "CustomerBuyGoodsOnline"))
        self.assertTrue(sent["CallBackURL"].startswith(BASE + "/api/payments/mobile/stk/callback/"))
        self.assert_not_paid(pay["id"])                                   # submission is not payment
        self.assertEqual(self.poll(pay["id"])["state"], "waiting")        # 500.001.1001 = still processing
        self.assertEqual(self.callback(stk_callback(self.checkout_of(pay["id"]))).status_code, 200)
        self.assertEqual(self.poll(pay["id"])["state"], "waiting")        # 4999 = still processing
        done = self.poll(pay["id"])
        self.assertEqual((done["state"], done["verification"], done["receipt_code"]), ("verified", "verified_daraja", "QAB1CDE2FG"))
        self.assertIn("QAB1CDE2FG", done["customer_message"])
        saved = self.sale(mpesa_payment_id=pay["id"])
        sale_id = saved.get("sale_id") or saved.get("id")
        self.assertTrue(sale_id, saved)
        row = self.db().execute("SELECT mpesa_ref, mpesa_verification FROM sales WHERE id=?", (sale_id,)).fetchone()
        self.assertEqual((row[0], row[1]), ("QAB1CDE2FG", "verified_daraja"))
        self.assertEqual(self.stock(), 19)

    def _final(self, code, expected_state, words):
        self.profile()
        self.sim.script["254708374149"] = [("final", code)]
        pay = self.stk().get_json()
        out = self.poll(pay["id"])
        self.assertEqual(out["state"], expected_state)
        self.assertIn(words.lower(), out["customer_message"].lower())
        self.assertFalse(out["safaricom_confirmed"])
        self.assert_not_paid(pay["id"])
        self.assertEqual(self.stock(), 20)
        return out

    def test_02_cancelled_customer_request(self):
        out = self._final("1032", "cancelled", "cancelled")
        self.assertTrue(out["retry_allowed"])

    def test_03_customer_declining_payment(self):
        self.profile()
        self.sim.script["254708374149"] = [("final", "1032")]
        pay = self.stk().get_json()
        r = self.callback(stk_callback(self.checkout_of(pay["id"]), code=1032))
        self.assertFalse(r.get_json()["settled"])
        self.assertEqual(self.poll(pay["id"])["state"], "cancelled")
        self.assert_not_paid(pay["id"])

    def test_04_incorrect_pin(self):
        self._final("2001", "failed", "Wrong M-Pesa PIN")

    def test_05_invalid_phone_rejected_before_daraja(self):
        self.profile()
        for bad in ("0812345678", "07123", "071234567890", "+447700900123", "07ab345678", ""):
            r = self.stk(phone=bad)
            self.assertEqual(r.status_code, 400, bad)
            self.assertTrue(r.get_json()["error"])
        self.assertEqual(self.sim.pushes, [])
        for good, want in (("0712345678", "254712345678"), ("0112345678", "254112345678"),
                           ("254712345678", "254712345678"), ("+254112345678", "254112345678"),
                           ("0712 345-678", "254712345678")):
            self.assertEqual(self.ms.normalize_phone(good), want)

    def test_06_insufficient_funds(self):
        self._final("1", "failed", "enough M-Pesa balance")

    def test_07_customer_not_responding_then_retry(self):
        out = self._final("1037", "timeout", "did not respond")
        retry = self.stk(new_attempt_of=out["id"])
        self.assertEqual(retry.status_code, 200, retry.get_json())
        self.assertEqual(len(self.sim.pushes), 2)

    def test_08_delayed_callback_after_several_pending_polls(self):
        self.profile()
        self.sim.script["254708374149"] = ["processing", "processing", "429", ("final", "0")]
        pay = self.stk().get_json()
        for _ in range(3):
            self.assertEqual(self.poll(pay["id"])["state"], "waiting")
        self.callback(stk_callback(self.checkout_of(pay["id"]), receipt="QDL8LATE01"))
        self.assertEqual(self.poll(pay["id"])["state"], "verified")

    def test_09_duplicate_callbacks_are_idempotent(self):
        self.profile()
        pay = self.stk().get_json()
        checkout = self.checkout_of(pay["id"])
        results = [self.callback(stk_callback(checkout)).get_json() for _ in range(3)]
        self.assertEqual([r["duplicate"] for r in results], [False, True, True])
        db = self.db()
        self.assertEqual(db.execute("SELECT COUNT(*) FROM mpesa_callbacks WHERE checkout_request_id=?", (checkout,)).fetchone()[0], 1)
        self.assertEqual(self.poll(pay["id"])["state"], "verified")
        self.callback(stk_callback(checkout))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM mpesa_payments WHERE receipt_code='QAB1CDE2FG'").fetchone()[0], 1)

    def test_10_failed_api_requests_map_to_status(self):
        self.profile()
        self.dc.clear_token_cache()
        self.sim.oauth_status = 401
        r = self.call("post", f"/api/mpesa/profiles/{self.pid}/authenticate", self.admin, {})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Consumer Key or Secret", r.get_json()["error"])
        st = self.call("get", "/api/mpesa/status", self.admin).get_json()
        self.assertEqual(st["state"], "credentials_invalid")
        pay = self.stk().get_json()                     # Safaricom refused: clean failure, no prompt exists
        self.assertEqual(pay["state"], "failed")
        self.assertEqual(self.sim.pushes, [])
        self.dc.clear_token_cache()
        self.sim.oauth_status = 500
        self.call("post", f"/api/mpesa/profiles/{self.pid}/authenticate", self.admin, {})
        self.assertEqual(self.call("get", "/api/mpesa/status", self.admin).get_json()["state"], "connection_error")
        self.sim.oauth_status = 200
        self.assertEqual(self.call("post", f"/api/mpesa/profiles/{self.pid}/authenticate", self.admin, {}).status_code, 200)
        self.assertEqual(self.call("get", "/api/mpesa/status", self.admin).get_json()["state"], "connected")

    def test_11_network_interruptions_are_recoverable(self):
        self.profile()
        self.sim.push_error = "network"
        lost = self.stk(key="lost-1").get_json()
        self.assertEqual(lost["state"], "unknown")
        again = self.stk(key="lost-1").get_json()
        self.assertEqual(again["id"], lost["id"])                    # never a second prompt for the same key
        self.assertEqual(self.sim.pushes, [])
        self.assert_not_paid(lost["id"])
        self.sim.push_error = None
        pay = self.stk(phone="0711000111").get_json()
        self.sim.query_network_errors = 2
        self.assertEqual(self.poll(pay["id"])["state"], "waiting")   # network blip while checking: still waiting
        self.assertEqual(self.poll(pay["id"])["state"], "waiting")
        self.callback(stk_callback(self.checkout_of(pay["id"]), receipt="QNT1RECOV2"))
        self.assertEqual(self.poll(pay["id"])["state"], "verified")

    def test_12_callback_after_timeout_raises_late_alert_without_phantom_sale(self):
        self.profile()
        self.sim.script["254708374149"] = [("final", "1037")]
        pay = self.stk().get_json()
        self.assertEqual(self.poll(pay["id"])["state"], "timeout")
        r = self.callback(stk_callback(self.checkout_of(pay["id"]), receipt="QLT5LATE99")).get_json()
        self.assertTrue(r["late_paid"])
        self.assertFalse(r["settled"])
        row = self.call("get", f"/api/mpesa/payments/{pay['id']}", self.cashier).get_json()
        self.assertEqual(row["state"], "late_paid_review")
        self.assertTrue(row["late_paid_alert"])
        summary = self.call("get", "/api/mpesa/summary", self.manager).get_json()
        self.assertEqual(summary["late_paid"]["count"], 1)
        rec = self.call("get", "/api/mpesa/reconciliation", self.manager).get_json()
        self.assertEqual([p["id"] for p in rec["late_paid"]], [pay["id"]])
        late = self.call("get", "/api/mpesa/payments?late=1", self.manager).get_json()["payments"]
        self.assertEqual(len(late), 1)
        self.assertEqual(self.sales_count(), 0)
        self.assert_not_paid(pay["id"])
        retry = self.stk(new_attempt_of=pay["id"])
        self.assertEqual(retry.status_code, 400)                     # do not charge the customer twice
        done = self.call("post", f"/api/mpesa/payments/{pay['id']}/resolve", self.manager,
                         {"action": "dismiss", "reason": "refunded at counter"})
        self.assertEqual(done.status_code, 200, done.get_json())
        self.assertFalse(done.get_json()["late_paid_alert"])
        self.assertTrue(done.get_json()["late_paid_resolved"])
        self.assertEqual(self.call("get", "/api/mpesa/summary", self.manager).get_json()["late_paid"]["count"], 0)

    def test_13_status_query_reconciliation_codes(self):
        from backend.daraja_client import DarajaClient, reconcile_stk
        client = DarajaClient(environment="sandbox", consumer_key=KEY, consumer_secret=SECRET, shortcode="174379",
                              passkey=PASSKEY, merchant_type="till", party_b="600100", callback_url=BASE + "/x")
        for step in ("processing", "429", ("final", "4999")):
            self.sim.script["ws_X"] = [step, step]
            answer = client.stk_query("ws_X")
            self.assertTrue(answer.get("pending"), step)
            decision = reconcile_stk(query=answer, callback=None, intended_shillings=100, checkout_id="ws_X")
            self.assertEqual(decision["state"], "unresolved", step)
        self.sim.script["ws_X"] = [("final", "0"), ("final", "0")]
        final = client.stk_query("ws_X")
        ok = reconcile_stk(query=final, callback=stk_callback("ws_X"), intended_shillings=100, checkout_id="ws_X")
        self.assertEqual((ok["state"], ok["verification"]), ("verified", "verified_daraja"))
        wrong = reconcile_stk(query=final, callback=stk_callback("ws_X", amount=1), intended_shillings=100, checkout_id="ws_X")
        self.assertEqual(wrong["state"], "rejected")

    def test_14_duplicate_payment_prevention(self):
        self.profile()
        pay = self.stk().get_json()
        self.callback(stk_callback(self.checkout_of(pay["id"]), receipt="QDP1ONCE00"))
        self.assertEqual(self.poll(pay["id"])["state"], "verified")
        first = self.sale(mpesa_payment_id=pay["id"])
        self.assertTrue(first.get("sale_id") or first.get("id"), first)
        second = self.sale(mpesa_payment_id=pay["id"])
        self.assertIn("already attached", second.get("error", "").lower())
        self.assertEqual(self.stock(), 19)
        other = self.stk(phone="0722000333").get_json()              # a second prompt reusing the same receipt
        self.callback(stk_callback(self.checkout_of(other["id"]), receipt="QDP1ONCE00"))
        self.assertEqual(self.poll(other["id"])["state"], "rejected")
        dup = self.stk(phone="0733000444")
        self.assertEqual(dup.status_code, 200)
        self.assertEqual(self.stk(phone="0733000444").status_code, 400)   # same phone+amount while one is open
        typed = self.sale(mpesa_ref="QDP1ONCE00")
        self.assertIn("already recorded", typed.get("error", "").lower())

    def test_15_c2b_validation_confirmation_and_matching(self):
        self.profile()
        r = self.call("post", f"/api/mpesa/profiles/{self.pid}/register-c2b", self.admin, {})
        self.assertEqual(r.status_code, 200, r.get_json())
        reg = self.sim.registered[0]
        self.assertEqual(reg["ResponseType"], "Completed")
        for url in (reg["ConfirmationURL"], reg["ValidationURL"]):
            self.assertTrue(url.startswith("https://"))
            self.assertFalse(self.dc.forbidden_words_in(url), url)
            self.assertIn(self.token, url)
        hdr = {"CF-Connecting-IP": "196.201.214.200", "CF-Ray": "t"}
        def post(kind, body, token=None):
            return self.client.post(f"/api/payments/mobile/c2b/{kind}/{token or self.token}", data=json.dumps(body),
                                    content_type="application/json", headers=hdr)
        pay = {"TransactionType": "Buy Goods", "TransID": "QC2B0000A1", "TransTime": "20261212101010",
               "TransAmount": "100.00", "BusinessShortCode": "600100", "BillRefNumber": "", "MSISDN": "254708374149",
               "FirstName": "JOHN"}
        self.assertEqual(post("validate", pay).get_json(), {"ResultCode": "0", "ResultDesc": "Accepted"})
        self.assertEqual(post("validate", {**pay, "BusinessShortCode": "999999"}).get_json()["ResultCode"], "C2B00015")
        self.assertEqual(post("validate", pay, token="f" * 48).status_code, 403)
        for _ in range(2):
            self.assertEqual(post("confirm", pay).get_json()["ResultCode"], 0)
        rows = self.db().execute("SELECT * FROM mpesa_incoming WHERE provider_ref='QC2B0000A1'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertNotIn("254708374149", json.dumps([dict(x) for x in rows]))
        # A sale whose cashier typed the code gets confirmed by Safaricom's C2B notice.
        typed = self.sale(mpesa_ref="QC2B0000B2")
        sale_id = typed.get("sale_id") or typed.get("id")
        post("confirm", {**pay, "TransID": "QC2B0000B2"})
        self.assertEqual(self.db().execute("SELECT mpesa_verification FROM sales WHERE id=?", (sale_id,)).fetchone()[0], "c2b_confirmed")
        # Unmatched incoming payment is matched by a manager to an M-Pesa sale.
        other = self.sale(client_token="c2bmatch1")
        other_id = other.get("sale_id") or other.get("id")
        inc = rows[0]["id"]
        m = self.call("post", f"/api/mpesa/incoming/{inc}/match", self.manager, {"sale_id": other_id, "reason": "customer showed SMS"})
        self.assertEqual(m.status_code, 200, m.get_json())
        self.assertEqual(m.get_json()["state"], "matched")
        # Forbidden words in the public address are refused before Safaricom is called.
        self.call("put", f"/api/mpesa/profiles/{self.pid}", self.admin, {"public_base_url": "https://mpesa-shop.example.com"})
        bad = self.call("post", f"/api/mpesa/profiles/{self.pid}/register-c2b", self.admin, {})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("mpesa", bad.get_json()["error"].lower())
        self.assertEqual(len(self.sim.registered), 1)

    def test_16_receipt_and_persistence_across_restart(self):
        self.profile()
        pay = self.stk().get_json()
        pending = self.stk(phone="0799000555").get_json()
        self.callback(stk_callback(self.checkout_of(pay["id"]), receipt="QPR1KEEP01"))
        self.poll(pay["id"])
        sale = self.sale(mpesa_payment_id=pay["id"])
        sale_id = sale.get("sale_id") or sale.get("id")
        # Simulated restart: caches dropped, new connections, same files.
        self.ms.reset_schema_cache()
        self.dc.clear_token_cache()
        from backend.daraja_secrets import load_profile_secrets
        self.assertEqual(load_profile_secrets(self.pid)["consumer_secret"], SECRET)
        db = self.db()
        self.assertEqual(db.execute("SELECT state, sale_id FROM mpesa_payments WHERE id=?", (pay["id"],)).fetchone()[:],
                         ("verified", sale_id))
        self.assertEqual(db.execute("SELECT mpesa_ref FROM sales WHERE id=?", (sale_id,)).fetchone()[0], "QPR1KEEP01")
        self.callback(stk_callback(self.checkout_of(pending["id"]), receipt="QPR1KEEP02"))
        self.assertEqual(self.poll(pending["id"])["state"], "verified")      # resumes after restart
        st = self.call("get", "/api/mpesa/status", self.admin).get_json()
        self.assertEqual(st["state"], "connected")


class SecurityAndSetup(MpesaBase):
    def test_17_permissions_secrets_and_summary_never_500(self):
        handler_records = []

        class Grab(logging.Handler):
            def emit(self, record):
                handler_records.append(self.format(record))
        grab = Grab()
        logging.getLogger().addHandler(grab)
        self.addCleanup(logging.getLogger().removeHandler, grab)
        body = {"name": "x", "merchant_type": "till", "till_number": "600100", "shortcode": "174379",
                "consumer_key": KEY, "consumer_secret": SECRET, "passkey": PASSKEY, "public_base_url": BASE}
        self.assertEqual(self.call("post", "/api/mpesa/profiles", self.cashier, body).status_code, 403)
        self.assertEqual(self.call("post", "/api/mpesa/profiles", self.manager, body).status_code, 403)
        self.profile()
        self.assertEqual(self.call("put", f"/api/mpesa/profiles/{self.pid}", self.manager, {"name": "n"}).status_code, 403)
        self.assertEqual(self.call("post", f"/api/mpesa/profiles/{self.pid}/test-stk", self.cashier, {}).status_code, 403)
        self.assertEqual(self.call("get", "/api/mpesa/summary", self.cashier).status_code, 403)
        for url in ("/api/mpesa/summary", "/api/mpesa/reconciliation", "/api/mpesa/callbacks", "/api/mpesa/diagnostics"):
            self.assertEqual(self.call("get", url, self.manager).status_code, 200, url)
        boss = self.login("boss")
        upd = self.call("put", f"/api/mpesa/profiles/{self.pid}", boss, {"business_name": "Renamed"})
        self.assertEqual(upd.status_code, 200)
        cashier_status = self.call("get", "/api/mpesa/status", self.cashier).get_json()
        self.assertEqual(cashier_status["callback_urls"], {})          # tokens only for admins
        self.assertNotIn(self.token, json.dumps(self.call("get", "/api/mpesa/profiles", self.cashier).get_json()))
        self.call("get", "/api/mpesa/profiles", self.admin)
        self.call("get", f"/api/mpesa/profiles/{self.pid}", self.admin)
        pay = self.stk().get_json()
        self.poll(pay["id"])
        blob = "\n".join(self.responses + handler_records)
        for secret in (SECRET, PASSKEY, KEY, "SIM-ACCESS-TOKEN"):
            self.assertNotIn(secret, blob, secret)
        dump = "\n".join(sqlite3.connect(self._db_path).iterdump())
        for secret in (SECRET, PASSKEY, KEY):
            self.assertNotIn(secret, dump)
        raw = open(os.path.join(self._tmp.name, "daraja_credentials.bin"), "rb").read()
        self.assertTrue(raw.startswith(b"MBTS1"))
        self.assertNotIn(SECRET.encode(), raw)
        key_path = os.path.join(self._tmp.name, ".mpesa_master.key")
        self.assertEqual(stat.S_IMODE(os.stat(key_path).st_mode), 0o600)

    def test_17b_summary_survives_legacy_schema_duplicates_and_db_errors(self):
        db = sqlite3.connect(self._db_path)
        db.executescript("""
            CREATE TABLE mpesa_incoming (id TEXT PRIMARY KEY, provider_ref TEXT UNIQUE, amount_shillings INTEGER);
            CREATE TABLE mpesa_payments (id TEXT PRIMARY KEY, idempotency_key TEXT, kind TEXT, state TEXT,
                amount_shillings INTEGER, receipt_code TEXT, sale_reference TEXT, created_at TEXT);
            INSERT INTO mpesa_payments VALUES ('a','ka','manual','recorded',100,'QDUP000001','R1','t1');
            INSERT INTO mpesa_payments VALUES ('b','kb','manual','recorded',100,'QDUP000001','R1','t2');
            INSERT INTO mpesa_incoming VALUES ('i1','QOLD000001',50);
        """)
        db.commit()
        db.close()
        self.ms.reset_schema_cache()
        r = self.call("get", "/api/mpesa/summary", self.manager)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(r.get_json()["incoming"], {"unmatched": 1})
        conflicts = self.db().execute("SELECT COUNT(*) FROM mpesa_payment_conflicts").fetchone()[0]
        self.assertEqual(conflicts, 2)    # receipt_code and sale_reference duplicates moved aside
        with patch("backend.mpesa_routes.summary", side_effect=sqlite3.OperationalError("database is locked")):
            locked = self.call("get", "/api/mpesa/summary", self.manager)
        self.assertEqual(locked.status_code, 503)
        self.assertEqual(locked.get_json()["code"], "mpesa_db")
        # A read after migration runs no DDL.
        statements = []
        conn = self.ms.connect()
        conn.set_trace_callback(statements.append)
        self.ms.summary(conn, {"role": "manager"})
        conn.close()
        self.assertFalse([s for s in statements if s.strip().upper().startswith(("CREATE", "ALTER", "DROP"))])

    def test_setup_status_states_and_paybill_mapping_and_test_payment(self):
        st = self.call("get", "/api/mpesa/status", self.admin).get_json()
        self.assertEqual(st["state"], "not_configured")
        r = self.call("post", "/api/mpesa/profiles", self.admin, {
            "merchant_type": "till", "shortcode": "174379", "consumer_key": KEY, "consumer_secret": SECRET,
            "passkey": PASSKEY, "public_base_url": BASE})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Till number", r.get_json()["error"])            # no silent Till = shortcode
        r = self.call("post", "/api/mpesa/profiles", self.admin, {
            "name": "Paybill", "merchant_type": "paybill", "paybill_number": "600000",
            "consumer_key": KEY, "consumer_secret": SECRET, "passkey": PASSKEY})
        self.assertEqual(r.status_code, 200, r.get_json())
        pid = r.get_json()["id"]
        self.pid = pid
        st = self.call("get", "/api/mpesa/status", self.admin).get_json()
        self.assertEqual(st["state"], "configuration_incomplete")
        self.assertIn("callback_url", st["missing"])
        self.assertEqual(self.call("post", f"/api/mpesa/profiles/{pid}/activate", self.admin, {}).status_code, 400)
        upd = self.call("put", f"/api/mpesa/profiles/{pid}", self.admin, {"public_base_url": BASE, "consumer_secret": "ROTATED-SECRET-123"})
        self.assertEqual(upd.status_code, 200, upd.get_json())
        from backend.daraja_secrets import load_profile_secrets
        kept = load_profile_secrets(pid)
        self.assertEqual((kept["consumer_key"], kept["consumer_secret"], kept["passkey"]), (KEY, "ROTATED-SECRET-123", PASSKEY))
        self.assertEqual(self.call("get", "/api/mpesa/status", self.admin).get_json()["state"], "testing")
        t = self.call("post", f"/api/mpesa/profiles/{pid}/test-stk", self.admin, {})
        self.assertEqual(t.status_code, 200, t.get_json())
        test_pay = t.get_json()
        sent = self.sim.pushes[-1]
        self.assertEqual((sent["Amount"], sent["PhoneNumber"], sent["BusinessShortCode"], sent["PartyB"], sent["TransactionType"]),
                         (1, "254708374149", "600000", "600000", "CustomerPayBillOnline"))
        self.token = self.db().execute("SELECT callback_token FROM mpesa_profiles WHERE id=?", (pid,)).fetchone()[0]
        self.callback(stk_callback(self.checkout_of(test_pay["id"]), amount=1, receipt="QTS1TEST01"))
        self.assertEqual(self.poll(test_pay["id"], headers=self.admin)["state"], "verified")
        self.assert_not_paid(test_pay["id"])                              # a test payment never settles a sale
        self.assertEqual(self.call("post", f"/api/mpesa/profiles/{pid}/activate", self.admin, {"make_default": True}).status_code, 200)
        st = self.call("get", "/api/mpesa/status", self.admin).get_json()
        self.assertEqual(st["state"], "connected")
        self.assertTrue(st["callback_urls"]["stk_callback_url"].startswith(BASE + "/api/payments/mobile/stk/callback/"))
        # Production: locked without go-live; with it, environment is kept on activate (no reset to sandbox).
        self.assertEqual(self.call("put", f"/api/mpesa/profiles/{pid}", self.admin, {"environment": "production"}).status_code, 400)
        ok = self.call("put", f"/api/mpesa/profiles/{pid}", self.admin, {"environment": "production", "go_live_confirmed": True})
        self.assertEqual(ok.status_code, 200, ok.get_json())
        self.call("post", f"/api/mpesa/profiles/{pid}/activate", self.admin, {"make_default": True})
        db = self.db()
        self.assertEqual(db.execute("SELECT environment FROM mpesa_profiles WHERE id=?", (pid,)).fetchone()[0], "production")
        self.assertEqual(db.execute("SELECT value FROM system_settings WHERE key='daraja_environment'").fetchone()[0], "production")
        self.assertEqual(self.call("get", "/api/mpesa/status", self.admin).get_json()["state"], "testing")  # needs re-verify
        cb = self.call("get", "/api/mpesa/callbacks", self.manager).get_json()
        self.assertTrue(cb["callbacks"])

    def test_secrets_tamper_and_config_audit(self):
        from backend import daraja_secrets as ds
        path = os.path.join(self._tmp.name, "sec", "daraja_credentials.bin")
        ds.store_profile_secrets("p1", "k1", "s1", "pk1", path=path)
        ds.store_profile_secrets("p1", consumer_secret="s2", path=path)
        self.assertEqual(ds.load_profile_secrets("p1", path=path), {"consumer_key": "k1", "consumer_secret": "s2", "passkey": "pk1"})
        self.assertTrue(ds.has_credentials("p1", path=path))
        raw = bytearray(open(path, "rb").read())
        raw[-1] ^= 1
        open(path, "wb").write(bytes(raw))
        self.assertEqual(ds.secrets_state("p1", path=path), "unreadable")
        self.assertIsNone(ds.load_profile_secrets("p1", path=path))
        from desktop.utils.ai.ops.config_audit import mpesa_warnings
        self.assertEqual(mpesa_warnings({"mpesa_till": "", "mpesa_paybill": "", "daraja_gateway_url": ""})[0][0], "low")
        db = self.db()
        db.execute("INSERT INTO system_settings (key, value) VALUES ('mpesa_till','123456') "
                   "ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        db.commit()
        self.assertEqual(mpesa_warnings({}), [])     # manual till only, empty paybill/gateway: no false alarm
