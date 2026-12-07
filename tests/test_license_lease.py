"""Signed-lease regressions for MBT-033, MBT-034, and MBT-035.

Disposable store only. The signing key exists in this process and is not
the shop key. No live licence database and no portal credentials.
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def _pem_pair():
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode('utf-8')
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode('utf-8')
    return private, private_pem, public_pem


class SignedLeaseTests(unittest.TestCase):
    def setUp(self):
        self._private, self._private_pem, self._public_pem = _pem_pair()
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db_path = os.path.join(self._tmpdir.name, 'license.db')
        self._device = 'd' * 40
        self._flag = os.path.join(self._tmpdir.name, 'data', '.initialized')
        os.makedirs(os.path.dirname(self._flag), exist_ok=True)
        import licensing.license_engine as le

        self.le = le
        self.le._MASTER_SECRET_CACHE = None
        self.le._LEGACY_SECRET_CANDIDATES = None
        self.le._TRUSTED_TIME_CACHE['ts'] = None
        self.le._TRUSTED_TIME_CACHE['fetched_at'] = 0.0
        self.le._TRUSTED_TIME_CACHE['fail_until'] = 0.0
        self._env = {
            'MBT_TEST_INSTANCE': os.environ.get('MBT_TEST_INSTANCE'),
            'MBT_LEASE_PUBLIC_KEY': os.environ.get('MBT_LEASE_PUBLIC_KEY'),
            'MBT_LEASE_PRIVATE_KEY': os.environ.get('MBT_LEASE_PRIVATE_KEY'),
            'MBT_DATA_ROOT': os.environ.get('MBT_DATA_ROOT'),
        }
        os.environ['MBT_TEST_INSTANCE'] = '1'
        os.environ['MBT_LEASE_PUBLIC_KEY'] = self._public_pem
        os.environ.pop('MBT_LEASE_PRIVATE_KEY', None)
        os.environ.pop('MBT_DATA_ROOT', None)
        self._patches = [
            patch.object(le, '_hidden_db_path', return_value=self._db_path),
            patch.object(le, 'resolve_device_id', return_value=self._device),
            patch.object(le, '_get_device_fingerprint', return_value=self._device),
            patch.object(le, '_get_legacy_wmic_fingerprint', return_value=''),
            patch.object(le, '_cheap_device_id_candidates', return_value=[self._device]),
            patch.object(le, '_sync_cloud_identity_fingerprint'),
            patch('backend.cloud_backup.device_manager.get_or_create_device_id', return_value=self._device),
            patch('mbt_paths.get_project_root', return_value=self._tmpdir.name),
            patch('mbt_paths.get_init_flag_path', return_value=self._flag),
        ]
        for item in self._patches:
            item.start()
        self.engine = le.LicenseEngine()

    def tearDown(self):
        for item in self._patches:
            item.stop()
        self.le._MASTER_SECRET_CACHE = None
        self.le._LEGACY_SECRET_CANDIDATES = None
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        from backend.cloud import entitlement_gate
        entitlement_gate._BREAKER.record_success()
        self._tmpdir.cleanup()

    def _lease(self, **claims):
        from backend.cloud.lease_signer import issue_lease

        body = {
            'device_id': self._device,
            'org_id': 'org-qa',
            'plan': 'trial',
            'status': 'active',
            'entitlements': ['pos'],
        }
        issued_at = claims.pop('issued_at', None)
        body.update(claims)
        return issue_lease(body, private_key=self._private, issued_at=issued_at)

    def _plant(self, engine, **overrides):
        now = int(time.time())
        lic = {
            'device_id': self._device,
            'plan': 'lifetime',
            'issued_at': now - 86400,
            'expires_at': now + 3650 * 86400,
            'duration_days': 3650,
            'activated_at': now - 86400,
            'issued_by': 'unit-test',
            'source': 'mbt_cloud',
            'version': 2,
        }
        lic.update(overrides)
        engine.store.set('license_token', self.le.encrypt_payload(lic, self._device))
        engine.store.set('highest_ts_seen', now)
        engine.store.set('last_checked_ts', now)
        engine.store.set('tampered', False)
        engine.store.set('revoked', False)
        return lic

    def _reload(self):
        self.le._MASTER_SECRET_CACHE = None
        self.le._LEGACY_SECRET_CANDIDATES = None
        return self.le.LicenseEngine()

    def test_forged_cache_cannot_extend_or_clear_a_lease(self):
        lease = self._lease(plan='trial', ttl_days=14)
        self._plant(self.engine, plan='lifetime', expires_at=int(time.time()) + 3650 * 86400)
        self.engine.store.set('signed_lease', lease)
        self.engine.store.set('revoked', False)
        engine = self._reload()
        self.assertTrue(engine.is_valid)
        self.assertEqual(engine.plan, 'trial')
        self.assertLess(engine.days_remaining, 20)
        self.assertEqual(engine.get_status_dict()['entitlement_source'], 'signed_lease')

        revoked = self._lease(plan='lifetime', status='revoked', ttl_days=14)
        engine.store.set('signed_lease', revoked)
        engine.store.set('revoked', False)
        locked = self._reload()
        self.assertFalse(locked.is_valid)
        self.assertEqual(locked.state, 'inactive')
        self.assertTrue(locked.get_status_dict()['revoked'])
        self.assertFalse(locked.store.get('revoked'))
        reason = self.le.protected_write_block_reason(locked)
        self.assertIn('revoked', reason.lower())
        self.assertIn('unchanged', reason.lower())

    def test_damaged_lease_is_not_replaced_by_a_longer_cache(self):
        lease = self._lease(plan='trial', ttl_days=14)
        self._plant(self.engine)
        self.engine.store.set('signed_lease', lease)
        db = sqlite3.connect(self._db_path)
        db.execute("UPDATE license_data SET value=? WHERE key='signed_lease'", ('not-a-lease',))
        db.commit()
        db.close()
        engine = self._reload()
        self.assertFalse(engine.is_valid)
        self.assertEqual(engine.days_remaining, 0)
        self.assertEqual(self.le.protected_write_block_reason(engine)[:1], 'T')

    def test_clock_and_high_water_rewind_cannot_pass_the_signed_end(self):
        from licensing.lease import verify_lease

        real_now = int(time.time())
        lease = self._lease(plan='basic', ttl_days=7, issued_at=real_now - 86400)
        claims = verify_lease(lease)
        self._plant(self.engine, expires_at=real_now + 400 * 86400)
        self.engine.store.set('signed_lease', lease)
        self.engine.store.set('highest_ts_seen', 0)
        inside = claims['issued_at'] + 3600
        with patch('licensing.license_engine.time.time', return_value=inside):
            engine = self._reload()
            self.assertTrue(engine.is_valid)
            self.assertLess(engine.days_remaining, 10)
            self.assertEqual(engine.get_status_dict()['lease_not_after'], claims['not_after'])
        self.engine.store.set('highest_ts_seen', 0)
        with patch('licensing.license_engine.time.time', return_value=real_now - 10 * 86400):
            rewound = self._reload()
            self.assertFalse(rewound.is_valid)
            self.assertEqual(rewound.days_remaining, 0)
            self.assertEqual(rewound._lease_block, 'clock')
            reason = self.le.protected_write_block_reason(rewound)
            self.assertIn('clock', reason.lower())
            self.assertIn('unchanged', reason.lower())

        self.engine.store.set('highest_ts_seen', claims['not_after'] + 10 * 86400)
        forward = self._reload()
        self.assertFalse(forward.is_valid)
        self.assertEqual(forward.days_remaining, 0)

    def test_recovered_local_secret_cannot_mint_a_lease(self):
        import hashlib
        import hmac
        import json
        import base64
        from backend.cloud.lease_signer import issue_lease
        from licensing.lease import verify_lease

        secret = 'ab' * 32
        with patch.object(self.le, '_machine_guid_recovery_secret', return_value=secret):
            self.le._MASTER_SECRET_CACHE = None
            self.le._LEGACY_SECRET_CANDIDATES = None
            secret_path = self.le._license_crypto_secret_path()
            if os.path.exists(secret_path):
                os.remove(secret_path)
            if os.path.exists(self._db_path):
                os.remove(self._db_path)
            first = self.le.LicenseEngine()
            lease = self._lease(plan='pro', ttl_days=14)
            self._plant(first, plan='basic')
            self.assertTrue(first.remember_signed_lease(lease))
            first.revalidate()
            self.assertTrue(first.is_valid)
            os.remove(secret_path)
            self.le._MASTER_SECRET_CACHE = None
            self.le._LEGACY_SECRET_CANDIDATES = None
            restored = self.le.LicenseEngine()
            self.assertTrue(restored.is_valid)
            self.assertEqual(restored.plan, 'pro')
            self.assertEqual(restored.get_status_dict()['entitlement_source'], 'signed_lease')

        body = json.dumps(
            {'device_id': self._device, 'plan': 'lifetime', 'not_after': int(time.time()) + 86400 * 365},
            sort_keys=True,
            separators=(',', ':'),
        ).encode('utf-8')
        mac = hmac.new(secret.encode('utf-8'), body, hashlib.sha256).digest()

        def _b64(raw: bytes) -> str:
            return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')

        self.assertIsNone(verify_lease(_b64(body) + '.' + _b64(mac)))
        os.environ['MBT_LEASE_PRIVATE_KEY'] = secret
        try:
            self.assertIsNone(issue_lease({'device_id': self._device, 'plan': 'lifetime', 'ttl_days': 365}))
        finally:
            os.environ.pop('MBT_LEASE_PRIVATE_KEY', None)
        self.assertIsNone(issue_lease({'device_id': self._device}))

    def test_legacy_activation_still_works_and_a_lease_upgrades_one_device(self):
        ok, _message = self.engine.activate_from_cloud(
            plan='trial', duration_days=30, license_key='MBT-TRI-TEST-VALID',
        )
        self.assertTrue(ok)
        self.assertTrue(self.engine.is_valid)
        self.assertGreater(self.engine.days_remaining, 20)
        self.assertEqual(self.engine.get_status_dict()['entitlement_source'], 'legacy')
        self.assertEqual(self.le.protected_write_block_reason(self.engine), '')

        paid = self._lease(plan='pro', ttl_days=14)
        self.assertTrue(self.engine.activate_from_cloud(
            plan='lifetime', duration_days=3650, license_key='MBT-PRO-TEST-PAID',
            signed_lease=paid,
        )[0])
        self.assertTrue(self.engine.is_valid)
        self.assertEqual(self.engine.plan, 'pro')
        self.assertLess(self.engine.days_remaining, 20)
        relaunch = self._reload()
        self.assertTrue(relaunch.is_valid)
        self.assertEqual(relaunch.plan, 'pro')

    def test_offline_start_does_not_touch_the_network(self):
        lease = self._lease(plan='basic', ttl_days=14)
        self._plant(self.engine, plan='trial')
        self.engine.store.set('signed_lease', lease)
        calls = {'n': 0}

        def _hang(*_args, **_kwargs):
            calls['n'] += 1
            time.sleep(3)
            return False

        started = time.perf_counter()
        with patch('backend.cloud.net_gate.network_up', side_effect=_hang), \
                patch('requests.get', side_effect=_hang):
            engine = self._reload()
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 1.0, f'offline start took {elapsed:.3f}s')
        self.assertEqual(calls['n'], 0)
        self.assertTrue(engine.is_valid)

    def test_expired_lease_blocks_without_a_silent_grant_when_the_server_is_down(self):
        real_now = int(time.time())
        lease = self._lease(plan='basic', ttl_days=7, issued_at=real_now - 20 * 86400)
        self._plant(self.engine, expires_at=real_now + 3650 * 86400)
        self.engine.store.set('signed_lease', lease)
        calls = {'n': 0}

        def _hang(*_args, **_kwargs):
            calls['n'] += 1
            time.sleep(3)
            return False

        with patch('backend.cloud.net_gate.network_up', side_effect=_hang), \
                patch('requests.get', side_effect=_hang):
            engine = self._reload()
        self.assertEqual(calls['n'], 0)
        self.assertFalse(engine.is_valid)
        self.assertEqual(engine.state, 'expired')
        status = engine.get_status_dict()
        self.assertEqual(status['grace_countdown_seconds'], 0)
        self.assertIn('Reconnect', status['grace_message'])
        reason = self.le.protected_write_block_reason(engine)
        self.assertIn('expired', reason.lower())
        self.assertIn('unchanged', reason.lower())

        renewed = self._lease(plan='basic', ttl_days=14)
        self.assertTrue(engine.remember_signed_lease(renewed))
        engine.revalidate()
        self.assertTrue(engine.is_valid)
        self.assertGreater(engine.days_remaining, 5)

    def test_server_rejects_a_client_plan_when_the_org_is_not_entitled(self):
        from backend.cloud.entitlement_gate import entitlement_block

        def _inactive(_org, _device):
            return None

        denied = entitlement_block('org-qa', 'device-1', 'lifetime', lookup=_inactive)
        self.assertEqual(denied['status'], 403)
        self.assertIn('active licence', denied['error'])

        def _active(org, device):
            self.assertEqual(org, 'org-qa')
            return {
                'status': 'active',
                'plan': 'trial',
                'device_id': device,
                'expires_at': int(time.time()) + 86400,
            }

        self.assertIsNone(entitlement_block('org-qa', 'device-1', 'revoked', lookup=_active))

        def _other_device(_org, _device):
            return {'status': 'active', 'device_id': 'someone-else', 'plan': 'lifetime'}

        self.assertEqual(
            entitlement_block('org-qa', 'device-1', 'lifetime', lookup=_other_device)['status'],
            403,
        )

        def _ended(_org, device):
            return {'status': 'active', 'device_id': device, 'expires_at': int(time.time()) - 10}

        self.assertEqual(entitlement_block('org-qa', 'device-1', 'lifetime', lookup=_ended)['status'], 403)

        def _boom(_org, _device):
            raise TimeoutError('down')

        self.assertEqual(entitlement_block('org-qa', 'device-1', 'lifetime', lookup=_boom)['status'], 503)

    def test_slow_entitlement_lookup_is_cut_off_and_does_not_grant(self):
        from backend.cloud.entitlement_gate import entitlement_block, lookup_org_device_license

        def _slow(_org, _device):
            time.sleep(8)
            return {'status': 'active', 'plan': 'lifetime', 'device_id': 'device-1'}

        started = time.perf_counter()
        with patch('backend.cloud.entitlement_gate.lookup_org_device_license', side_effect=_slow):
            denied = entitlement_block('org-qa', 'device-1', 'lifetime')
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 6.0, f'entitlement lookup waited {elapsed:.3f}s')
        self.assertEqual(denied['status'], 503)
        self.assertIs(lookup_org_device_license.__name__, 'lookup_org_device_license')

    def test_cloud_writes_check_entitlement_before_they_save(self):
        import inspect
        from web.web_routes import cloud_reports_upload, cloud_sync_batch

        sync = inspect.getsource(cloud_sync_batch)
        reports = inspect.getsource(cloud_reports_upload)
        self.assertLess(sync.index('entitlement_block'), sync.index('ingest_sync_batch'))
        self.assertLess(reports.index('entitlement_block'), reports.index('service_insert'))

    def test_extension_cannot_shorten_or_restore_a_revoked_licence(self):
        from datetime import datetime, timedelta, timezone

        self._plant(self.engine, expires_at=int(time.time()) + 40 * 86400)
        engine = self._reload()
        shorter = (datetime.now(timezone.utc) + timedelta(days=10)).isoformat()
        ok, message = engine.extend_from_cloud(0, expires_at=shorter)
        self.assertFalse(ok)
        self.assertIn('earlier', message.lower())
        self.assertGreater(engine.days_remaining, 20)

        engine.revoke_from_cloud('qa revoke')
        later = (datetime.now(timezone.utc) + timedelta(days=60)).isoformat()
        ok, message = engine.extend_from_cloud(30, expires_at=later)
        self.assertFalse(ok)
        self.assertIn('revoked', message.lower())
        self.assertFalse(engine.is_valid)
        self.assertTrue(engine.store.get('revoked'))

    def test_suspension_blocks_shop_changes_and_a_valid_check_can_restore_it(self):
        from datetime import datetime, timedelta, timezone

        self._plant(self.engine)
        engine = self._reload()
        engine.suspend_from_cloud('qa suspend')
        self.assertFalse(engine.is_valid)
        reason = self.le.protected_write_block_reason(engine)
        self.assertIn('suspended', reason.lower())
        self.assertNotIn('revoked', reason.lower())
        self.assertIn('unchanged', reason.lower())
        ok, _message = engine.extend_from_cloud(30)
        self.assertFalse(ok)

        later = (datetime.now(timezone.utc) + timedelta(days=40)).isoformat()
        restored, _msg = engine.apply_cloud_validation(True, {'expires_at': later}, 'Valid')
        self.assertTrue(restored)
        self.assertTrue(engine.is_valid)
        self.assertFalse(engine.store.get('suspended'))
        self.assertEqual(self.le.protected_write_block_reason(engine), '')

    def test_lease_window_is_capped_and_the_public_file_has_no_private_key(self):
        from backend.cloud.lease_signer import issue_lease
        from licensing.lease import verify_lease

        token = issue_lease(
            {'device_id': self._device, 'plan': 'lifetime', 'ttl_days': 365},
            private_key=self._private,
        )
        claims = verify_lease(token)
        self.assertIsNotNone(claims)
        self.assertLessEqual(claims['not_after'] - claims['issued_at'], 30 * 86400)
        public = Path('licensing/lease_public.pem').read_text(encoding='utf-8')
        self.assertNotIn('PRIVATE', public)
        self.assertFalse(Path('licensing/lease_private.pem').exists())
        for path in Path('backend/keys').glob('*'):
            if path.is_file():
                self.assertNotIn('PRIVATE KEY', path.read_text(encoding='utf-8', errors='ignore'))


if __name__ == '__main__':
    unittest.main()
