"""MBT-007 regression: the backend licence write gate must fail CLOSED.

Original attack: with no licence token (or an engine error, or an environment
variable) shop writes were allowed. Disposable fixtures only.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


class _Store(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._dev = "e" * 40
        import licensing.license_engine as le
        self.le = le
        le._MASTER_SECRET_CACHE = None
        le._LEGACY_SECRET_CANDIDATES = None
        self._patches = [
            patch.object(le, "_hidden_db_path", return_value=os.path.join(self._tmp.name, "lc.db")),
            patch.object(le, "resolve_device_id", return_value=self._dev),
            patch.object(le, "_get_device_fingerprint", return_value=self._dev),
            patch.object(le, "_get_legacy_wmic_fingerprint", return_value=""),
            patch.object(le, "_cheap_device_id_candidates", return_value=[self._dev]),
            patch.object(le, "_sync_cloud_identity_fingerprint"),
            patch("mbt_paths.get_project_root", return_value=self._tmp.name),
            patch("mbt_paths.get_init_flag_path", return_value=os.path.join(self._tmp.name, ".init")),
        ]
        for p in self._patches:
            p.start()
        # Start from a production-like environment: no harness bypass at all.
        self._env = patch.dict(os.environ, {}, clear=False)
        self._env.start()
        for name in ("MBT_TEST_INSTANCE", "MBT_TEST_ALLOW_UNACTIVATED_WRITES"):
            os.environ.pop(name, None)

    def tearDown(self):
        self._env.stop()
        for p in self._patches:
            p.stop()
        self.le._MASTER_SECRET_CACHE = None
        self.le._LEGACY_SECRET_CANDIDATES = None
        self._tmp.cleanup()

    def _plant_valid(self):
        now = int(time.time())
        lic = {"device_id": self._dev, "plan": "trial", "issued_at": now - 86400,
               "expires_at": now + 30 * 86400, "duration_days": 31, "activated_at": now - 86400,
               "issued_by": "unit-test", "source": "mbt_cloud", "version": 2}
        store = self.le.LicenseStore(self._dev)
        store.set("license_token", self.le.encrypt_payload(lic, self._dev))
        store.set("highest_ts_seen", now)
        store.set("last_checked_ts", now)
        store.set("tampered", False)
        store.set("revoked", False)


class WriteGateFailsClosed(_Store):
    def test_unactivated_no_token_blocks_writes(self):
        reason = self.le.protected_write_block_reason()
        self.assertTrue(reason, "unactivated install must not be allowed to write")
        self.assertIn("not activated", reason)

    def test_test_instance_flag_alone_does_not_disable_gate(self):
        os.environ["MBT_TEST_INSTANCE"] = "1"
        self.assertTrue(self.le.protected_write_block_reason())

    def test_frozen_release_build_ignores_every_test_variable(self):
        os.environ["MBT_TEST_INSTANCE"] = "1"
        os.environ["MBT_TEST_ALLOW_UNACTIVATED_WRITES"] = "1"
        with patch.object(sys, "frozen", True, create=True):
            self.assertFalse(self.le._test_harness_bypass_active())
            self.assertTrue(self.le.protected_write_block_reason())

    def test_production_mode_ignores_test_variables(self):
        os.environ["MBT_TEST_INSTANCE"] = "1"
        os.environ["MBT_TEST_ALLOW_UNACTIVATED_WRITES"] = "1"
        os.environ["MBT_ENV"] = "production"
        self.assertTrue(self.le.protected_write_block_reason())

    def test_engine_error_fails_closed(self):
        class Boom:
            @property
            def is_valid(self):
                raise RuntimeError("store unreadable")
        reason = self.le.protected_write_block_reason(engine=Boom())
        self.assertIn("could not be verified", reason)

    def test_harness_opt_in_still_works_for_source_tests(self):
        os.environ["MBT_TEST_INSTANCE"] = "1"
        os.environ["MBT_TEST_ALLOW_UNACTIVATED_WRITES"] = "1"
        self.assertEqual(self.le.protected_write_block_reason(), "")

    def test_valid_licence_still_allows_writes(self):
        self._plant_valid()
        self.assertEqual(self.le.protected_write_block_reason(), "")

    def test_gate_error_in_before_request_fails_closed(self):
        import backend.app as app_mod
        client = app_mod.app.test_client()
        with patch.object(sys, "frozen", True, create=True), \
             patch("licensing.license_engine.protected_write_block_reason", side_effect=RuntimeError("x")):
            os.environ["MBT_TEST_INSTANCE"] = "1"
            os.environ["MBT_TEST_ALLOW_UNACTIVATED_WRITES"] = "1"
            resp = client.post("/api/sales", json={})
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(resp.get_json().get("license_block"))

    def test_http_write_blocked_without_licence_but_login_open(self):
        import backend.app as app_mod
        client = app_mod.app.test_client()
        resp = client.post("/api/customers", json={"name": "x"})
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(resp.get_json().get("license_block"))
        login = client.post("/api/auth/login", json={"username": "nobody", "password": "x"})
        self.assertFalse((login.get_json() or {}).get("license_block"), "login must stay reachable")

    def test_developer_test_auth_is_dead_in_frozen_build(self):
        import backend.app as app_mod
        os.environ.update({"MBT_TEST_INSTANCE": "1", "MBT_RECOVERY_TEST_AUTH": "1",
                           "MBT_RECOVERY_TEST_TOKEN": "t" * 40})
        with app_mod.app.test_request_context(
                "/api/health", headers={"Authorization": "Bearer " + "t" * 40},
                environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            self.assertIsNotNone(app_mod._test_developer_user())
            with patch.object(sys, "frozen", True, create=True):
                self.assertIsNone(app_mod._test_developer_user())


if __name__ == "__main__":
    unittest.main()
