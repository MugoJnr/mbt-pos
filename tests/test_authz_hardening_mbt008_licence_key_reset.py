"""MBT-008 regression: the licence key is not a password-reset credential.

Original attack: anyone who had seen the shop's licence key (invoices,
screenshots, the licence screen, GET /api/license/status for a manager with
license.manage) could reset any admin's password and the Super-Admin PIN from
the login screen ("License / Portal Key" mode).
Now the path is gone (audited refusal), the status API only returns a masked
key, and the Super-Admin PIN and developer recovery code paths are unchanged.
"""
from __future__ import annotations

import os
import tempfile
from unittest.mock import patch

from authz_support import AuthzBase

KEY = 'MBT-PRO-AAAA-BBBB-CCCC-DDDD-9Z9Z'


class Mbt008LicenceKeyReset(AuthzBase):
    def setUp(self):
        super().setUp()
        self._lic_tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._lic_tmp.cleanup)
        import licensing.license_engine as le
        self.le = le
        dev = 'd' * 40
        for p in (
            patch.object(le, '_hidden_db_path', return_value=os.path.join(self._lic_tmp.name, 'lc.db')),
            patch.object(le, 'resolve_device_id', return_value=dev),
            patch.object(le, '_get_device_fingerprint', return_value=dev),
            patch.object(le, '_cloud_identity_device_ids', return_value=[]),
            patch.object(le, '_sync_cloud_identity_fingerprint', lambda *a, **k: None),
            patch('backend.cloud_backup.device_manager.get_or_create_device_id', return_value=dev),
        ):
            p.start()
            self.addCleanup(p.stop)
        le._MASTER_SECRET_CACHE = None
        le._LEGACY_SECRET_CANDIDATES = None
        ok, msg = le.LicenseEngine().activate_from_cloud(
            plan='pro', duration_days=300, license_key=KEY)
        self.assertTrue(ok, msg)

    def _admin_hash(self):
        db = self.ac._db()
        try:
            return db.execute("SELECT password_hash FROM users WHERE username='boss'").fetchone()[0]
        finally:
            db.close()

    def test_correct_licence_key_no_longer_resets_admin_password(self):
        before = self._admin_hash()
        api = self.ac.APIClient.__new__(self.ac.APIClient)
        res = api.reset_admin_via_license_key(KEY, 'boss', 'attacker-pass-1', '9999')
        self.assertNotIn('success', res)
        self.assertIn('error', res)
        self.assertEqual(self._admin_hash(), before, 'password unchanged')
        r = self.client.post('/api/auth/login', json={'username': 'boss', 'password': 'attacker-pass-1'})
        self.assertNotEqual(r.status_code, 200)
        db = self.ac._db()
        try:
            row = db.execute(
                "SELECT COUNT(*) FROM audit_log WHERE action='LICENSE_KEY_RESET_REFUSED'").fetchone()
        finally:
            db.close()
        self.assertGreaterEqual(row[0], 1, 'attempt is audited')

    def test_status_api_never_returns_the_full_key(self):
        r = self.client.get('/api/license/status', headers=self.login('boss'))
        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_data(as_text=True)
        self.assertNotIn(KEY, body)
        self.assertNotIn('AAAA-BBBB-CCCC', body)
        self.assertTrue(r.get_json()['license_key'].endswith('9Z9Z'))
        self.assertNotIn(KEY, str(self.le.LicenseEngine().get_status_dict()))

    def test_security_events_history_masks_the_key(self):
        from authz_support import _CloudLogin
        login = _CloudLogin(self, "owner-uid")

        def fake_select(table, q, *a, **k):
            if table == 'licenses':
                return [{'id': 'lic-1', 'license_key': KEY}]
            if table == 'license_history':
                return [{'id': 'h1', 'action': 'renewed'}]
            return []
        with patch("backend.cloud_authz.supabase_user_belongs_to_shop", return_value=True), \
             patch("web.web_routes._resolve_request_org_id", return_value="org-1"), \
             patch("backend.cloud.platform_service.service_select", side_effect=fake_select):
            r = self.client.get("/api/cloud/security-events?org_id=org-1", headers=login.headers)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertNotIn(KEY, r.get_data(as_text=True))
        self.assertTrue(r.get_json()['license_history'][0]['license_key'].endswith('9Z9Z'))

    def test_super_admin_pin_reset_still_works(self):
        from desktop.utils.security import _pin_hash
        db = self.ac._db()
        db.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('superadmin_pin_hash', ?)",
                   (_pin_hash('2468'),))
        db.commit()
        db.close()
        api = self.ac.APIClient.__new__(self.ac.APIClient)
        res = api.reset_forgotten_admin_password('2468', 'boss', 'new-boss-pass')
        self.assertTrue(res.get('success'), res)

    def test_login_screen_hides_the_licence_key_mode(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        src = open(os.path.join(root, 'desktop', 'main.py'), encoding='utf-8').read()
        self.assertIn('btn_key_mode.hide()', src)
        self.assertNotIn("or your device's Activation License Key", src)
