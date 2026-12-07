"""MBT-013 regression: sign-in limits use the real visitor IP and survive restarts.

Original attack: behind the Cloudflare tunnel every request has remote_addr
127.0.0.1, so one visitor's 10 bad passwords locked the owner out for
everyone, a spray across usernames was never limited, and a restart wiped
the counts.
"""
from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from authz_support import AuthzBase


def _cf(ip):
    return {"CF-Connecting-IP": ip, "CF-Ray": "test-ray"}


class Mbt013LoginLimits(AuthzBase):
    def setUp(self):
        super().setUp()
        self.appmod._login_attempts.clear()
        for name in ("MBT_LOGIN_MAX_ATTEMPTS", "MBT_LOGIN_IP_MAX_FAILURES",
                     "MBT_LOGIN_ACCOUNT_MAX_FAILURES", "MBT_LOGIN_WINDOW_SECONDS"):
            os.environ.pop(name, None)

    def _post(self, user, password, headers=None, remote="127.0.0.1"):
        return self.client.post("/api/auth/login", json={"username": user, "password": password},
                                headers=headers or {}, environ_base={"REMOTE_ADDR": remote})

    def test_one_visitor_cannot_lock_the_owner_out_for_everyone(self):
        for _ in range(10):
            self.assertEqual(self._post("boss", "wrong", _cf("198.51.100.7")).status_code, 401)
        self.assertEqual(self._post("boss", "wrong", _cf("198.51.100.7")).status_code, 429)
        # The real owner, from another address through the same tunnel, still signs in.
        self.assertEqual(self._post("boss", "boss-pass", _cf("203.0.113.20")).status_code, 200)

    def test_counts_survive_a_restart(self):
        for _ in range(10):
            self._post("boss", "wrong", _cf("198.51.100.8"))
        self.appmod._login_attempts.clear()  # what a process restart used to do
        self.assertEqual(self._post("boss", "boss-pass", _cf("198.51.100.8")).status_code, 429)

    def test_spray_across_usernames_from_one_ip_is_limited(self):
        for i in range(30):
            self._post(f"user{i}", "wrong", _cf("198.51.100.9"))
        self.assertEqual(self._post("someone-else", "wrong", _cf("198.51.100.9")).status_code, 429)

    def test_distributed_guessing_on_one_account_is_limited(self):
        os.environ["MBT_LOGIN_ACCOUNT_MAX_FAILURES"] = "5"
        try:
            for i in range(5):
                self._post("boss", "wrong", _cf(f"198.51.100.{20 + i}"))
            self.assertEqual(self._post("boss", "wrong", _cf("198.51.100.99")).status_code, 429)
        finally:
            os.environ.pop("MBT_LOGIN_ACCOUNT_MAX_FAILURES", None)

    def test_forged_cf_header_from_a_non_loopback_peer_is_ignored(self):
        for i in range(10):
            self._post("boss", "wrong", _cf(f"192.0.2.{i}"), remote="10.0.0.5")
        self.assertEqual(self._post("boss", "wrong", _cf("192.0.2.200"), remote="10.0.0.5").status_code, 429)

    def test_lockout_recovers_after_the_window(self):
        from backend import login_limiter
        for _ in range(10):
            self._post("boss", "wrong", _cf("198.51.100.10"))
        self.assertEqual(self._post("boss", "boss-pass", _cf("198.51.100.10")).status_code, 429)
        import time as real_time
        later = real_time.time() + 301
        with patch.object(login_limiter, "time", SimpleNamespace(time=lambda: later)):
            self.assertEqual(self._post("boss", "boss-pass", _cf("198.51.100.10")).status_code, 200)

    def test_session_records_the_visitor_ip(self):
        self.assertEqual(self._post("boss", "boss-pass", _cf("203.0.113.44")).status_code, 200)
        db = self.ac._db()
        try:
            ip = db.execute("SELECT ip FROM web_sessions ORDER BY created_at DESC LIMIT 1").fetchone()["ip"]
        finally:
            db.close()
        self.assertEqual(ip, "203.0.113.44")

    def test_successful_login_from_local_till_still_works(self):
        self.assertEqual(self._post("boss", "boss-pass").status_code, 200)

    def test_cloud_login_is_limited_per_visitor(self):
        from backend.cloud_backup.supabase_client import SupabaseError
        with patch("backend.cloud_backup.paths.is_cloud_configured", return_value=True), \
                patch("backend.cloud.platform_service.cloud_sign_in",
                      side_effect=SupabaseError("Invalid login credentials", 400)):
            body = {"email": "owner@example.test", "password": "wrong"}
            for _ in range(10):
                r = self.client.post("/api/cloud/auth/login", json=body, headers=_cf("198.51.100.30"))
                self.assertEqual(r.status_code, 401)
            r = self.client.post("/api/cloud/auth/login", json=body, headers=_cf("198.51.100.30"))
            self.assertEqual(r.status_code, 429)
            r = self.client.post("/api/cloud/auth/login", json=body, headers=_cf("203.0.113.31"))
            self.assertEqual(r.status_code, 401)


class Mbt013ClientIp(unittest.TestCase):
    def _req(self, remote, headers):
        return SimpleNamespace(remote_addr=remote, headers=headers)

    def test_client_ip_rules(self):
        from backend.request_ip import client_ip, is_direct_local
        self.assertEqual(client_ip(self._req("127.0.0.1", {"CF-Connecting-IP": "203.0.113.5"})), "203.0.113.5")
        self.assertEqual(client_ip(self._req("10.0.0.9", {"CF-Connecting-IP": "203.0.113.5"})), "10.0.0.9")
        self.assertEqual(client_ip(self._req("127.0.0.1", {"CF-Connecting-IP": "not-an-ip"})), "forwarded-unknown")
        self.assertEqual(client_ip(self._req("127.0.0.1", {})), "127.0.0.1")
        self.assertTrue(is_direct_local(self._req("127.0.0.1", {})))
        self.assertFalse(is_direct_local(self._req("127.0.0.1", {"X-Forwarded-For": "1.2.3.4"})))
        self.assertFalse(is_direct_local(self._req("10.0.0.9", {})))


if __name__ == "__main__":
    unittest.main()
