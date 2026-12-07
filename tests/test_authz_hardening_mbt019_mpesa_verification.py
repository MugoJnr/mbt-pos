"""MBT-019 regression: simulated and typed-in M-Pesa payments cannot pass as
Safaricom-verified.

Original attacks:
  * a payment service answering provider='mock' marked payments verified in
    any build, so a fake or misconfigured service produced 'paid' sales;
  * a payment-service response carrying a '_direct_decision' key was trusted
    as the till's own Daraja decision;
  * a cashier could keep the cash and type any M-Pesa code; nothing queued
    those codes for a manager to check.
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_mpesa_money as base  # noqa: E402  (fixtures only; its tests are not re-collected)


def _mock_ok_body():
    return {"provider": "mock", "queried": True, "ResultCode": "0",
            "Amount": 100, "MpesaReceiptNumber": "QWE123RTY9"}


def test_mock_is_refused_in_frozen_and_production_builds():
    from backend.mpesa_daraja import mock_allowed, normalise_stk_query
    with patch.object(sys, "frozen", True, create=True):
        assert mock_allowed() is False
        d = normalise_stk_query(_mock_ok_body(), intended_shillings=100, checkout_id="c1")
        assert d["state"] != "verified" and d["verification"] != "verified_mock"
    with patch.dict(os.environ, {"MBT_ENV": "production"}):
        assert mock_allowed() is False
        d = normalise_stk_query(_mock_ok_body(), intended_shillings=100, checkout_id="c1")
        assert d["state"] != "verified"


def test_mock_still_works_in_a_source_tree_run():
    from backend.mpesa_daraja import normalise_stk_query
    env = {k: v for k, v in os.environ.items() if k != "MBT_ENV"}
    with patch.dict(os.environ, env, clear=True):
        d = normalise_stk_query(_mock_ok_body(), intended_shillings=100, checkout_id="c1")
    assert d["state"] == "verified" and d["verification"] == "verified_mock"


class MpesaVerificationGate(unittest.TestCase):
    setUp = base.MpesaMoneyRules.setUp
    tearDown = base.MpesaMoneyRules.tearDown
    _db = base.MpesaMoneyRules._db
    _profile = base.MpesaMoneyRules._profile
    _sale = base.MpesaMoneyRules._sale

    def _prompt(self, db, profile, key):
        from backend.mpesa_service import start_stk
        return start_stk(db, self.owner, phone="0711111111", amount=100,
                         profile_id=profile["id"], sale_reference="SALE1", idempotency_key=key)

    def test_installed_build_does_not_accept_a_mock_prompt_or_result(self):
        from backend.mpesa_service import poll_payment
        profile = self._profile()
        db = self._db()
        try:
            with patch.object(sys, "frozen", True, create=True):
                p = self._prompt(db, profile, "frozen-1")
            self.assertNotEqual(p["state"], "prompt_sent")
            p2 = self._prompt(db, profile, "frozen-2")  # dev: prompt accepted
            with patch.object(sys, "frozen", True, create=True):
                polled = poll_payment(db, self.owner, p2["id"])
            self.assertNotEqual(polled["state"], "verified")
        finally:
            db.close()

    def test_stored_mock_verification_cannot_settle_a_sale_on_a_real_till(self):
        from backend.mpesa_service import poll_payment
        profile = self._profile()
        db = self._db()
        try:
            p = self._prompt(db, profile, "stored-1")
            verified = poll_payment(db, self.owner, p["id"])
            self.assertEqual(verified["verification"], "verified_mock")
        finally:
            db.close()
        with patch("backend.mpesa_daraja.mock_allowed", return_value=False):
            saved = self._sale(mpesa_payment_id=verified["id"], client_token="mock-sale-1")
        self.assertIn("not verified by safaricom", (saved.get("error") or "").lower(), saved)

    def test_service_response_cannot_inject_a_daraja_decision(self):
        from backend.mpesa_service import poll_payment
        profile = self._profile()
        db = self._db()
        try:
            p = self._prompt(db, profile, "inject-1")
            forged = {
                "provider": "daraja", "queried": False,
                "_direct_decision": {"state": "verified", "verification": "verified_daraja",
                                     "receipt": "FAKE123456", "detail": "ok", "evidence": {}},
            }
            with patch("backend.mpesa_service._lab", return_value=(200, forged)):
                polled = poll_payment(db, self.owner, p["id"])
            self.assertNotEqual(polled["state"], "verified")
            self.assertNotEqual(polled["verification"], "verified_daraja")
        finally:
            db.close()

    def test_typed_code_is_queued_for_a_manager_and_never_verified(self):
        from backend.mpesa_service import (
            MpesaSaleError, list_unreconciled_manual, reconcile_manual, summary)
        saved = self._sale(mpesa_ref="QAZ12WSX34", client_token="manual-1")
        self.assertTrue(saved.get("sale_id") or saved.get("id"), saved)
        db = self._db()
        try:
            with self.assertRaises(MpesaSaleError):
                list_unreconciled_manual(db, self.cashier)
            rows = list_unreconciled_manual(db, self.owner)
            self.assertEqual([r["receipt_code"] for r in rows], ["QAZ12WSX34"])
            self.assertEqual(rows[0]["verification"], "manual")
            self.assertFalse(rows[0]["safaricom_confirmed"])
            self.assertEqual(summary(db, self.owner)["manual_unreconciled"]["count"], 1)
            with self.assertRaises(MpesaSaleError):
                reconcile_manual(db, self.cashier, rows[0]["id"], True, "seen it")
            done = reconcile_manual(db, self.owner, rows[0]["id"], False, "not on statement")
            db.commit()
            self.assertIn("NOT on statement", done["reconcile_note"])
            self.assertEqual(done["verification"], "manual")
            self.assertEqual(list_unreconciled_manual(db, self.owner), [])
        finally:
            db.close()
