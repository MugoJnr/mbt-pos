"""MBT-015 regression: public licence activation is not an oracle and is throttled.

Original attack: POST /api/public/licenses/activate answered 404 "License key
not found" for a wrong key and 403 "reserved for <email>" for a real one,
had no throttling, and keys carried 48 random bits.
"""
from __future__ import annotations

import os
import re
import unittest
from unittest.mock import patch

from authz_support import AuthzBase

REAL_KEY = "MBT-MON-AAAA-BBBB-CCCC"
OWNER_EMAIL = "owner@shop.example"


def _select(table, query):
    if "license_key=eq." + REAL_KEY in query:
        return [{"id": "lic-1", "org_id": "org-1", "assigned_email": OWNER_EMAIL,
                 "status": "active", "reserved_device_id": "", "product_id": "mbt-pos"}]
    return []


class Mbt015PublicActivation(AuthzBase):
    def setUp(self):
        super().setUp()
        for name in ("MBT_LICACT_IP_KEY_MAX_FAILURES", "MBT_LICACT_IP_MAX_FAILURES",
                     "MBT_LICACT_KEY_MAX_FAILURES"):
            os.environ.pop(name, None)
        self.activate_calls = []

        def _activate(key, device, org, **kw):
            self.activate_calls.append((key, device, org, kw))
            return {"ok": True, "message": "Activated"}

        for p in (
            patch("backend.cloud.platform_service.has_service_role", return_value=True),
            patch("backend.cloud.platform_service.service_select", side_effect=_select),
            patch("backend.cloud.platform_service.activate_license_on_device", side_effect=_activate),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _post(self, key, email="", ip="198.51.100.50", device="MBT-PC-TEST01"):
        return self.client.post(
            "/api/public/licenses/activate",
            json={"license_key": key, "device_id": device, "email": email},
            headers={"CF-Connecting-IP": ip, "CF-Ray": "t"},
        )

    def test_unknown_key_and_wrong_email_look_the_same(self):
        missing = self._post("MBT-MON-0000-0000-0000", ip="198.51.100.1")
        wrong_email = self._post(REAL_KEY, email="attacker@evil.example", ip="198.51.100.2")
        self.assertEqual(missing.status_code, wrong_email.status_code)
        self.assertEqual(missing.get_json(), wrong_email.get_json())
        self.assertNotIn(OWNER_EMAIL, wrong_email.get_data(as_text=True))
        self.assertEqual(self.activate_calls, [])

    def test_guessing_from_one_ip_is_throttled(self):
        codes = [self._post(f"MBT-MON-0000-0000-{i:04d}", ip="198.51.100.60").status_code for i in range(11)]
        self.assertEqual(codes[:10], [403] * 10)
        self.assertEqual(codes[10], 429)

    def test_hammering_one_key_from_many_ips_is_throttled(self):
        for i in range(10):
            self._post(REAL_KEY, email="x@evil.example", ip=f"198.51.100.{100 + i}")
        r = self._post(REAL_KEY, email="y@evil.example", ip="203.0.113.77")
        self.assertEqual(r.status_code, 429)

    def test_owner_with_the_right_email_still_activates(self):
        r = self._post(REAL_KEY, email="Owner@Shop.Example")
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertTrue(r.get_json().get("ok"))
        self.assertEqual(len(self.activate_calls), 1)

    def test_activation_error_naming_an_email_is_not_passed_through(self):
        from backend.cloud_backup.supabase_client import SupabaseError
        with patch("backend.cloud.platform_service.activate_license_on_device",
                   side_effect=SupabaseError("This key is reserved for owner@shop.example, not x", 403)):
            r = self._post(REAL_KEY, email=OWNER_EMAIL)
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("@", r.get_json()["error"])


class Mbt015KeyEntropy(unittest.TestCase):
    def test_new_keys_carry_80_random_bits(self):
        from backend.cloud.license_server import generate_license_key
        keys = {generate_license_key("monthly") for _ in range(50)}
        self.assertEqual(len(keys), 50)
        for key in keys:
            self.assertRegex(key, r"^MBT-MON(-[0-9A-F]{4}){5}$")
            self.assertEqual(len(re.sub(r"[^0-9A-F]", "", key.split("-", 2)[2])), 20)


if __name__ == "__main__":
    unittest.main()
