"""MBT-023 regression: the developer test sign-in cannot be reached on a shop.

Original weakness: with MBT_TEST_INSTANCE=1, MBT_RECOVERY_TEST_AUTH=1 and a
token set, any request whose remote_addr was loopback became platform_admin.
Behind the Cloudflare tunnel every internet visitor is loopback, and
MBT_ENV=production did not switch the path off.
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

TOKEN = "t" * 40
ENV = {"MBT_TEST_INSTANCE": "1", "MBT_RECOVERY_TEST_AUTH": "1", "MBT_RECOVERY_TEST_TOKEN": TOKEN}


class Mbt023DeveloperAuth(unittest.TestCase):
    def setUp(self):
        import backend.app as app_mod
        self.app_mod = app_mod
        self._env = patch.dict(os.environ, ENV)
        self._env.start()
        os.environ.pop("MBT_ENV", None)
        self.addCleanup(self._env.stop)

    def _ctx(self, headers=None, remote="127.0.0.1"):
        h = {"Authorization": "Bearer " + TOKEN}
        h.update(headers or {})
        return self.app_mod.app.test_request_context("/api/health", headers=h,
                                                     environ_base={"REMOTE_ADDR": remote})

    def test_tunnelled_request_is_not_a_developer(self):
        with self._ctx({"CF-Connecting-IP": "203.0.113.9", "CF-Ray": "abc"}):
            self.assertIsNone(self.app_mod._test_developer_user())
        with self._ctx({"X-Forwarded-For": "203.0.113.9"}):
            self.assertIsNone(self.app_mod._test_developer_user())

    def test_tunnelled_request_is_not_a_recovery_developer(self):
        import web.web_routes as wr
        with self._ctx({"CF-Connecting-IP": "203.0.113.9"}):
            self.assertFalse(wr._recovery_test_developer())

    def test_production_mode_disables_it(self):
        with patch.dict(os.environ, {"MBT_ENV": "production"}):
            with self._ctx():
                self.assertIsNone(self.app_mod._test_developer_user())
            from backend.emergency_recovery import developer_recovery_decision
            self.assertFalse(developer_recovery_decision("platform_admin", "test-developer")["allowed"])

    def test_frozen_build_disables_it(self):
        with patch.object(sys, "frozen", True, create=True):
            with self._ctx():
                self.assertIsNone(self.app_mod._test_developer_user())
            from backend.emergency_recovery import developer_recovery_decision
            self.assertFalse(developer_recovery_decision("platform_admin", "test-developer")["allowed"])

    def test_wrong_or_short_token_is_refused(self):
        with self._ctx({"Authorization": "Bearer " + "x" * 40}):
            self.assertIsNone(self.app_mod._test_developer_user())
        with patch.dict(os.environ, {"MBT_RECOVERY_TEST_TOKEN": "short"}):
            with self._ctx({"Authorization": "Bearer short"}):
                self.assertIsNone(self.app_mod._test_developer_user())

    def test_direct_local_qa_run_still_works(self):
        with self._ctx():
            self.assertEqual(self.app_mod._test_developer_user()["role"], "platform_admin")
        from backend.emergency_recovery import developer_recovery_decision
        self.assertTrue(developer_recovery_decision("platform_admin", "test-developer")["allowed"])


if __name__ == "__main__":
    unittest.main()
