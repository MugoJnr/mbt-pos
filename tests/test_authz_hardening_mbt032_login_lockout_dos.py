"""MBT-032 regression: login lockout can no longer be used to shut the real user out.

Original attack (dynamic test on v3.1.94): anyone who knew a username could
type wrong passwords until the account locked, and then the CORRECT password
was refused too for the whole lock. Over the web, failures from many
addresses filled the account-wide bucket and locked the owner out from every
address, including the one they always use.

After the fix:
* web / cloud sign-in: an address that signed in to this account before is
  not blocked by the account-wide bucket alone; unknown addresses still are,
  and a known address still has its own (tighter) limit.
* till: progressive backoff (30s, 60s, ... up to 15 min); locks stay hard so
  guessing at the till is still bounded, and repeated locks flag a challenge.
"""
from __future__ import annotations

import os
import time
import unittest

from authz_support import AuthzBase


def _cf(ip):
    return {"CF-Connecting-IP": ip, "CF-Ray": "test-ray"}


class Mbt032WebLockoutDos(AuthzBase):
    def setUp(self):
        super().setUp()
        from backend import login_limiter
        login_limiter.reset_memory()
        os.environ["MBT_LOGIN_ACCOUNT_MAX_FAILURES"] = "5"

    def tearDown(self):
        os.environ.pop("MBT_LOGIN_ACCOUNT_MAX_FAILURES", None)
        super().tearDown()

    def _post(self, user, password, ip):
        return self.client.post("/api/auth/login", json={"username": user, "password": password},
                                headers=_cf(ip), environ_base={"REMOTE_ADDR": "127.0.0.1"})

    def _flood(self, user="boss"):
        for i in range(5):
            self.assertEqual(self._post(user, "wrong", f"198.51.100.{30 + i}").status_code, 401)

    def test_owner_from_usual_address_still_signs_in_during_account_lock(self):
        self.assertEqual(self._post("boss", "boss-pass", "203.0.113.20").status_code, 200)
        self._flood()
        # The attacker's addresses (and any new one) are blocked as before...
        self.assertEqual(self._post("boss", "wrong", "198.51.100.99").status_code, 429)
        self.assertEqual(self._post("boss", "boss-pass", "198.51.100.99").status_code, 429)
        # ...but the owner's known address is not locked out by them.
        self.assertEqual(self._post("boss", "boss-pass", "203.0.113.20").status_code, 200)

    def test_known_address_still_has_a_tight_limit_while_under_attack(self):
        self.assertEqual(self._post("boss", "boss-pass", "203.0.113.21").status_code, 200)
        self._flood()
        for _ in range(3):
            self.assertEqual(self._post("boss", "wrong", "203.0.113.21").status_code, 401)
        self.assertEqual(self._post("boss", "boss-pass", "203.0.113.21").status_code, 429)

    def test_unknown_address_gets_no_exemption(self):
        self._flood()
        self.assertEqual(self._post("boss", "boss-pass", "203.0.113.22").status_code, 429)

    def test_known_source_is_per_account(self):
        self.assertEqual(self._post("admin", "admin-pass", "203.0.113.23").status_code, 200)
        self._flood("boss")
        self.assertEqual(self._post("boss", "boss-pass", "203.0.113.23").status_code, 429)


class Mbt032TillBackoff(AuthzBase):
    def setUp(self):
        super().setUp()
        self.ac.clear_login_lockout_cache()
        self.api = self.ac.APIClient()

    def _lock(self, user="cashier"):
        res = None
        for _ in range(self.ac.LOGIN_MAX_FAILED_ATTEMPTS):
            res = self.api.login(user, "wrong")
        self.assertTrue(res.get("locked"), res)
        return res

    def _expire(self, user="cashier"):
        self.ac._LOGIN_ATTEMPTS[user]["locked_until"] = time.time() - 1

    def test_first_lock_is_short(self):
        res = self._lock()
        self.assertEqual(res["retry_after"], 30)
        self.assertFalse(res.get("challenge_recommended"))

    def test_locks_in_a_row_back_off_and_flag_a_challenge(self):
        self._lock()
        self._expire()
        res = self._lock()
        self.assertEqual(res["retry_after"], 60)
        self.assertTrue(res.get("challenge_recommended"))
        self.assertEqual(self.ac.login_lockout_seconds(99), 15 * 60)

    def test_correct_password_still_refused_while_locked_at_the_till(self):
        self._lock()
        res = self.api.login("cashier", "cashier-pass")
        self.assertTrue(res.get("locked"))
        self.assertNotIn("token", res)

    def test_good_sign_in_resets_the_ladder(self):
        self._lock()
        self._expire()
        self.assertIn("token", self.api.login("cashier", "cashier-pass"))
        res = self._lock()
        self.assertEqual(res["retry_after"], 30)


if __name__ == "__main__":
    unittest.main()
