"""MBT-022 regression: the public Daraja STK callback is capped and throttled.

Original attack: anyone on the internet could POST unlimited callbacks of any
size to /api/daraja/stk/callback; each unknown checkout id added rows to
mpesa_callbacks and mpesa_incoming (no sale was ever settled).
"""
from __future__ import annotations

import json
import os
from unittest.mock import patch

from authz_support import AuthzBase


def _callback(checkout, pad=0):
    body = {"Body": {"stkCallback": {
        "CheckoutRequestID": checkout, "ResultCode": 0,
        "ResultDesc": "The service request is processed successfully.",
        "CallbackMetadata": {"Item": [
            {"Name": "Amount", "Value": 10},
            {"Name": "MpesaReceiptNumber", "Value": "QAH8RCPT"},
        ]},
    }}}
    if pad:
        body["Body"]["stkCallback"]["ResultDesc"] += "x" * pad
    return body


class Mbt022StkCallback(AuthzBase):
    def setUp(self):
        super().setUp()
        p = patch("backend.mpesa_service.get_db_path", return_value=self._db_path)
        p.start()
        self.addCleanup(p.stop)
        import backend.mpesa_routes as mr
        mr._callback_hits.clear()
        self.addCleanup(mr._callback_hits.clear)
        for name in ("MBT_DARAJA_CALLBACKS_PER_MINUTE", "MBT_DARAJA_UNMATCHED_PER_HOUR",
                     "MBT_DARAJA_CALLBACK_ALLOWED_IPS"):
            self.addCleanup(os.environ.pop, name, None)
            os.environ.pop(name, None)

    def _post(self, body, ip="198.51.100.70"):
        return self.client.post("/api/daraja/stk/callback", data=json.dumps(body),
                                content_type="application/json",
                                headers={"CF-Connecting-IP": ip, "CF-Ray": "t"})

    def _count(self, table):
        db = self.ac._db()
        try:
            return db.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()["c"]
        except Exception:
            return 0
        finally:
            db.close()

    def test_oversized_callback_is_refused(self):
        r = self._post(_callback("ws_CO_big", pad=40 * 1024))
        self.assertEqual(r.status_code, 413)
        self.assertEqual(self._count("mpesa_callbacks"), 0)

    def test_flood_from_one_ip_is_throttled(self):
        os.environ["MBT_DARAJA_CALLBACKS_PER_MINUTE"] = "5"
        codes = [self._post(_callback(f"ws_CO_f{i}")).status_code for i in range(6)]
        self.assertEqual(codes[:5], [200] * 5)
        self.assertEqual(codes[5], 429)

    def test_unknown_checkout_rows_are_capped(self):
        os.environ["MBT_DARAJA_UNMATCHED_PER_HOUR"] = "3"
        for i in range(6):
            r = self._post(_callback(f"ws_CO_u{i}"), ip=f"198.51.100.{80 + i}")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["ResultCode"], 0)  # Safaricom still gets an ack
        self.assertEqual(self._count("mpesa_incoming"), 3)
        self.assertEqual(self._count("mpesa_callbacks"), 3)

    def test_optional_ip_allow_list(self):
        os.environ["MBT_DARAJA_CALLBACK_ALLOWED_IPS"] = "196.201.214.200, 196.201.214.206"
        self.assertEqual(self._post(_callback("ws_CO_a1"), ip="198.51.100.9").status_code, 403)
        self.assertEqual(self._post(_callback("ws_CO_a2"), ip="196.201.214.206").status_code, 200)

    def test_normal_callback_is_still_accepted_and_never_settles(self):
        r = self._post(_callback("ws_CO_ok"))
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(body["ResultCode"], 0)
        self.assertFalse(body["settled"])
        self.assertEqual(self._post({"not": "a callback"}).status_code, 400)
