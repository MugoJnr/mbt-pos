"""Isolated QA licence store. These tests must not contact production."""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from backend.cloud.qa_license_store import (
    observed_unix_now,
    qa_clock_utc,
    qa_db_path,
    qa_forced_offline,
    qa_insert,
    seed_tenant,
)


class QaStoreGuardTests(unittest.TestCase):
    def tearDown(self):
        for name in (
            'MBT_LICENSE_QA_DB', 'MBT_QA_ROOT', 'MBT_TEST_INSTANCE', 'MBT_API_PORT',
        ):
            os.environ.pop(name, None)

    def test_unset_is_production_path(self):
        os.environ.pop('MBT_LICENSE_QA_DB', None)
        self.assertIsNone(qa_db_path())
        self.assertIsNone(qa_clock_utc())
        self.assertFalse(qa_forced_offline())

    def test_path_outside_root_is_refused(self):
        root = tempfile.mkdtemp(prefix='mbt-qa-root-')
        outside = tempfile.mkdtemp(prefix='mbt-qa-out-')
        os.environ['MBT_QA_ROOT'] = root
        os.environ['MBT_LICENSE_QA_DB'] = os.path.join(outside, 'lic.db')
        with self.assertRaises(RuntimeError):
            qa_db_path()

    def test_programdata_is_refused(self):
        os.environ['MBT_QA_ROOT'] = r'C:\ProgramData\MugoByte'
        os.environ['MBT_LICENSE_QA_DB'] = r'C:\ProgramData\MugoByte\MBT POS\license\lc.db'
        with self.assertRaises(RuntimeError):
            qa_db_path()


class QaLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='mbt-qa-lic-')
        self.db = os.path.join(self.root, 'licences.db')
        os.environ['MBT_QA_ROOT'] = self.root
        os.environ['MBT_LICENSE_QA_DB'] = self.db
        os.environ['MBT_TEST_INSTANCE'] = '1'
        seed_tenant(self.db, '1')

    def tearDown(self):
        for name in ('MBT_LICENSE_QA_DB', 'MBT_QA_ROOT', 'MBT_TEST_INSTANCE', 'MBT_API_PORT'):
            os.environ.pop(name, None)

    def test_select_never_opens_production(self):
        from backend.cloud.platform_service import service_select
        with patch('backend.cloud.platform_service._svc', side_effect=AssertionError('production')):
            rows = service_select('organizations', 'select=*')
        self.assertEqual(len(rows), 2)

    def test_missing_key_does_not_call_the_portal(self):
        from backend.cloud.platform_service import activate_license_on_device
        from backend.cloud_backup.supabase_client import SupabaseError
        with patch('requests.post', side_effect=AssertionError('production portal')):
            with self.assertRaises(SupabaseError):
                activate_license_on_device('MBT-TRIAL-NO-SUCH-KEY', 'a' * 40)

    def test_extension_idempotency_revocation_and_transfer(self):
        from backend.cloud.license_server import get_license_server
        from backend.cloud.platform_service import service_select
        server = get_license_server()
        created = server.create_license('org-qa-a', plan='monthly', notes='qa')
        license_id = created['id']
        original = datetime.fromisoformat(created['expires_at'])
        if original.tzinfo is None:
            original = original.replace(tzinfo=timezone.utc)
        ok, new_expiry = server.renew(license_id, days=30, idempotency_key='same-key')
        self.assertTrue(ok)
        extended = datetime.fromisoformat(new_expiry)
        if extended.tzinfo is None:
            extended = extended.replace(tzinfo=timezone.utc)
        self.assertGreater(extended, original + timedelta(days=29))
        again, message = server.renew(license_id, days=30, idempotency_key='same-key')
        self.assertTrue(again)
        self.assertEqual(message, 'Already applied')
        rows = service_select('licenses', f'id=eq.{license_id}&select=expires_at')
        self.assertEqual(rows[0]['expires_at'], new_expiry)

        server.revoke(license_id, '1', reason='QA closure')
        refused, why = server.renew(license_id, days=30, idempotency_key='after-revoke')
        self.assertFalse(refused)
        self.assertIn('revoked', why.lower())
        history = service_select(
            'license_history',
            f'license_id=eq.{license_id}&action=eq.revoked&select=details',
        )
        self.assertEqual(history[0]['details']['reason'], 'QA closure')

        movable = server.create_license('org-qa-a', plan='basic', notes='one-seat')
        qa_insert(self.db, 'license_activations', {
            'license_id': movable['id'],
            'device_id': 'device-a',
            'org_id': 'org-qa-a',
            'is_active': True,
        })
        moved, text = server.transfer_device(movable['id'], 'device-a', 'device-b', '1')
        self.assertTrue(moved, text)
        seats = service_select(
            'license_activations',
            f'license_id=eq.{movable["id"]}&is_active=eq.true&select=device_id',
        )
        self.assertEqual([row['device_id'] for row in seats], ['device-b'])
        rejected, reason = server.transfer_device(movable['id'], 'not-a-seat', 'device-c', '1')
        self.assertFalse(rejected)
        seats = service_select(
            'license_activations',
            f'license_id=eq.{movable["id"]}&is_active=eq.true&select=device_id',
        )
        self.assertEqual([row['device_id'] for row in seats], ['device-b'])

    def test_revoke_response_shows_the_new_status(self):
        from backend.cloud.license_server import get_license_server
        from backend.cloud.platform_service import admin_revoke_license
        created = get_license_server().create_license('org-qa-a', plan='basic', notes='revoke-status')
        result = admin_revoke_license(created['id'], '1', reason='status check')
        self.assertEqual((result.get('license') or {}).get('status'), 'revoked')

    def test_expired_extension_uses_the_qa_clock(self):
        from backend.cloud.license_server import get_license_server
        server = get_license_server()
        created = server.create_license('org-qa-b', plan='monthly', notes='expire-me')
        offset = os.path.join(self.root, 'clock-offset.txt')
        with open(offset, 'w', encoding='utf-8') as handle:
            handle.write(str(40 * 86400))
        before = qa_clock_utc()
        ok, new_expiry = server.renew(created['id'], days=10, idempotency_key='expired-once')
        self.assertTrue(ok)
        extended = datetime.fromisoformat(new_expiry)
        if extended.tzinfo is None:
            extended = extended.replace(tzinfo=timezone.utc)
        self.assertGreater(extended, before + timedelta(days=9))
        self.assertLess(extended, before + timedelta(days=11))

    def test_offline_flag_is_offline_only_for_qa(self):
        self.assertFalse(qa_forced_offline())
        flag = os.path.join(self.root, 'offline.flag')
        with open(flag, 'w', encoding='utf-8') as handle:
            handle.write('1')
        self.assertTrue(qa_forced_offline())
        from backend.cloud.net_gate import network_up
        self.assertFalse(network_up())

    def test_clock_file_does_nothing_without_qa_mode(self):
        with open(os.path.join(self.root, 'clock-offset.txt'), 'w', encoding='utf-8') as handle:
            handle.write(str(10 * 86400))
        os.environ.pop('MBT_LICENSE_QA_DB', None)
        os.environ.pop('MBT_QA_ROOT', None)
        self.assertLess(abs(observed_unix_now() - int(datetime.now().timestamp())), 5)

    def test_embedded_dashboard_uses_the_qa_port(self):
        os.environ['MBT_API_PORT'] = '5091'
        from backend.web_service import WebDashboardService
        service = WebDashboardService()
        self.assertEqual(service.port, 5091)


if __name__ == '__main__':
    unittest.main()
