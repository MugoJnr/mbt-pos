"""MBT-012 regression: password and PIN hashing.

Original weakness: new passwords were a single round of salted SHA-256, compared
with ==; the shop Super-Admin PIN used PBKDF2 with a static salt compiled into the
source, so one precomputed table covered every shop.
"""
from __future__ import annotations

import hashlib
import os
import unittest
from unittest.mock import patch

from authz_support import AuthzBase


def _legacy_pw(pw: str) -> str:
    salt = os.urandom(16).hex()
    return salt + ":" + hashlib.sha256((salt + pw).encode()).hexdigest()


def _legacy_pin(pin: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), b"MBT_POS_SUPERADMIN_SALT_2024", 200_000).hex()


class PasswordHashing(unittest.TestCase):
    def setUp(self):
        import desktop.utils.api_client as ac
        self.ac = ac

    def test_new_hashes_are_bcrypt_with_a_fresh_salt(self):
        a, b = self.ac._hash_pw("correct horse"), self.ac._hash_pw("correct horse")
        self.assertTrue(a.startswith("$2b$"), a[:6])
        self.assertNotEqual(a, b, "per-record salt: identical passwords must hash differently")
        self.assertTrue(self.ac._check_pw("correct horse", a))
        self.assertFalse(self.ac._check_pw("wrong", a))

    def test_production_cost_is_not_lowered_by_the_test_knob(self):
        with patch.dict(os.environ, {"MBT_TEST_BCRYPT_ROUNDS": "4"}), patch("sys.frozen", True, create=True):
            self.assertEqual(self.ac._bcrypt_rounds(), 12)
        with patch.dict(os.environ, {"MBT_TEST_BCRYPT_ROUNDS": "4", "MBT_ENV": "production"}):
            self.assertEqual(self.ac._bcrypt_rounds(), 12)
        env = {k: v for k, v in os.environ.items() if k != "MBT_TEST_BCRYPT_ROUNDS"}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(self.ac._bcrypt_rounds(), 12)

    def test_legacy_sha256_hash_still_verifies(self):
        legacy = _legacy_pw("old-pass")
        self.assertTrue(self.ac._check_pw("old-pass", legacy))
        self.assertFalse(self.ac._check_pw("nope", legacy))
        self.assertFalse(self.ac._check_pw("x", ""))
        self.assertFalse(self.ac._check_pw("x", "garbage"))

    def test_long_passwords_are_not_truncated(self):
        base = "a" * 80
        h = self.ac._hash_pw(base + "1")
        self.assertTrue(self.ac._check_pw(base + "1", h))
        self.assertFalse(self.ac._check_pw(base + "2", h))


class RehashOnLogin(AuthzBase):
    def _plant_legacy(self, name, pw):
        db = self.ac._db()
        db.execute("UPDATE users SET password_hash=? WHERE username=?", (_legacy_pw(pw), name))
        db.commit()
        db.close()

    def _stored(self, name):
        db = self.ac._db()
        try:
            return db.execute("SELECT password_hash FROM users WHERE username=?", (name,)).fetchone()[0]
        finally:
            db.close()

    def test_desktop_login_upgrades_legacy_hash(self):
        self._plant_legacy("cashier", "legacy-pass")
        self.assertNotIn("$2b$", self._stored("cashier"))
        res = self.ac.APIClient().login("cashier", "legacy-pass")
        self.assertTrue(res.get("success") or res.get("token"), res)
        self.assertTrue(self._stored("cashier").startswith("$2b$"))
        res = self.ac.APIClient().login("cashier", "legacy-pass")
        self.assertTrue(res.get("success") or res.get("token"), res)

    def test_failed_login_does_not_upgrade(self):
        self._plant_legacy("cashier", "legacy-pass")
        self.ac.APIClient().login("cashier", "wrong")
        self.assertNotIn("$2b$", self._stored("cashier"))

    def test_web_login_upgrades_legacy_hash(self):
        self._plant_legacy("manager", "legacy-pass")
        r = self.client.post("/api/auth/login", json={"username": "manager", "password": "legacy-pass"})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertTrue(self._stored("manager").startswith("$2b$"))


class PinHashing(unittest.TestCase):
    def test_pin_hash_is_per_record_salted(self):
        from desktop.utils.security import _pin_hash, _pin_verify
        a, b = _pin_hash("246810"), _pin_hash("246810")
        self.assertNotEqual(a, b, "no global salt: the same PIN must not produce the same hash")
        self.assertTrue(a.startswith("pbkdf2_sha256$"))
        self.assertNotIn("246810", a)
        self.assertTrue(_pin_verify("246810", a))
        self.assertFalse(_pin_verify("246811", a))
        self.assertFalse(_pin_verify("", a))
        self.assertFalse(_pin_verify("246810", ""))

    def test_pin_cost_is_not_lowered_in_production(self):
        from desktop.utils import security
        with patch.dict(os.environ, {"MBT_TEST_PIN_ITERATIONS": "1000", "MBT_ENV": "production"}):
            self.assertEqual(security._pin_iterations(), 600_000)
        with patch.dict(os.environ, {"MBT_TEST_PIN_ITERATIONS": "1000"}), patch("sys.frozen", True, create=True):
            self.assertEqual(security._pin_iterations(), 600_000)

    def test_legacy_static_salt_pin_still_verifies_and_is_flagged(self):
        from desktop.utils.security import _pin_is_legacy, _pin_verify
        legacy = _legacy_pin("135790")
        self.assertTrue(_pin_verify("135790", legacy))
        self.assertFalse(_pin_verify("000000", legacy))
        self.assertTrue(_pin_is_legacy(legacy))

    def test_legacy_pin_is_rehashed_by_the_recovery_path(self):
        import tempfile
        from unittest.mock import patch as p
        from desktop.utils.security import _pin_is_legacy
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        dbp = os.path.join(tmp.name, "pin.db")
        with p("mbt_paths.get_db_path", return_value=dbp), p("desktop.utils.api_client.get_db_path", return_value=dbp):
            import desktop.utils.api_client as ac
            ac._SCHEMA_READY = False
            db = ac._db()
            db.execute("INSERT INTO users (username, password_hash, role, full_name, is_active) VALUES ('boss', ?, 'superadmin', 'Boss', 1)",
                       (ac._hash_pw("pw"),))
            db.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('superadmin_pin_hash', ?)", (_legacy_pin("135790"),))
            db.commit()
            db.close()
            res = ac.APIClient().reset_forgotten_admin_password("135790", "boss", "Brand-new-pw-1")
            self.assertTrue(res.get("success"), res)
            db = ac._db()
            try:
                stored = db.execute("SELECT value FROM system_settings WHERE key='superadmin_pin_hash'").fetchone()[0]
                pw = db.execute("SELECT password_hash FROM users WHERE username='boss'").fetchone()[0]
            finally:
                db.close()
            self.assertFalse(_pin_is_legacy(stored), "PIN hash should have been upgraded")
            self.assertTrue(pw.startswith("$2b$"))
            ac._SCHEMA_READY = False
        tmp.cleanup()

    def test_per_user_pin_check_is_constant_time(self):
        import inspect
        from desktop.utils import superadmin_pin
        self.assertIn("compare_digest", inspect.getsource(superadmin_pin.verify_superadmin_user_pin))


if __name__ == "__main__":
    unittest.main()
