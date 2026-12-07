"""Licence extension, renewal, and device-move rules.

Disposable records only. Nothing in this file talks to the live portal.
"""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

from backend.cloud.license_server import CloudLicenseServer


def _filters(query: str) -> list[tuple[str, str]]:
    found = []
    for part in str(query or '').split('&'):
        if '=' not in part or part.startswith(('select', 'order', 'limit')):
            continue
        key, value = part.split('=', 1)
        if value.startswith('eq.'):
            found.append((key, unquote(value[3:])))
    return found


def _matches(row: dict, query: str) -> bool:
    for key, want in _filters(query):
        got = row.get(key)
        if isinstance(got, bool):
            if str(got).lower() != want:
                return False
        elif str(got) != want:
            return False
    return True


class _MemoryLicenseServer(CloudLicenseServer):
    def __init__(self):
        super().__init__()
        self.licenses = [{
            'id': 'L1',
            'org_id': 'org-qa',
            'status': 'active',
            'plan': 'annual',
            'max_devices': 1,
            'expires_at': (datetime.now(timezone.utc) + timedelta(days=20)).isoformat(),
            'activated_devices': 1,
        }]
        self.activations = [{
            'id': 'A1',
            'license_id': 'L1',
            'device_id': 'OLD-PC',
            'org_id': 'org-qa',
            'is_active': True,
        }]
        self.history = []

    def _rows(self, table, query):
        if table == 'licenses':
            return [dict(row) for row in self.licenses if _matches(row, query)]
        if table == 'license_activations':
            return [dict(row) for row in self.activations if _matches(row, query)]
        if table == 'license_history':
            return [dict(row) for row in self.history if _matches(row, query)]
        return []

    def _update(self, table, query, patch):
        if table == 'licenses':
            for row in self.licenses:
                if _matches(row, query):
                    row.update(patch)
        if table == 'license_activations':
            for row in self.activations:
                if _matches(row, query):
                    row.update(patch)

    def _insert(self, table, row, **_kwargs):
        if table == 'license_activations':
            for existing in self.activations:
                if (
                    existing.get('license_id') == row.get('license_id')
                    and existing.get('device_id') == row.get('device_id')
                ):
                    existing.update(row)
                    return existing
            self.activations.append(dict(row))
            return row
        return row

    def _log_history(self, license_id, action, actor=None, details=None):
        self.history.append({
            'license_id': license_id,
            'action': action,
            'actor_user_id': actor,
            'details': details or {},
        })


class RenewalTests(unittest.TestCase):
    def test_active_licence_extends_from_its_own_expiry_not_from_now(self):
        server = _MemoryLicenseServer()
        original = datetime.now(timezone.utc) + timedelta(hours=2)
        server.licenses[0]['expires_at'] = original.isoformat()
        ok, _message = server.renew('L1', days=30, actor='qa-admin')
        self.assertTrue(ok)
        updated = datetime.fromisoformat(server.licenses[0]['expires_at'])
        delta = updated - original
        self.assertGreaterEqual(delta, timedelta(days=30) - timedelta(minutes=1))
        self.assertLessEqual(delta, timedelta(days=30) + timedelta(minutes=1))
        self.assertEqual(server.licenses[0]['status'], 'active')

    def test_expired_licence_extends_from_now(self):
        server = _MemoryLicenseServer()
        server.licenses[0]['expires_at'] = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
        before = datetime.now(timezone.utc)
        ok, _message = server.renew('L1', days=7, actor='qa-admin')
        self.assertTrue(ok)
        updated = datetime.fromisoformat(server.licenses[0]['expires_at'])
        self.assertGreaterEqual(updated - before, timedelta(days=7) - timedelta(minutes=1))
        self.assertLess(updated - before, timedelta(days=8))

    def test_month_end_and_leap_day_keep_the_calendar_day(self):
        server = _MemoryLicenseServer()
        server.licenses[0]['expires_at'] = '2026-12-31T21:00:00+00:00'
        ok, _message = server.renew('L1', days=1, actor='qa-admin')
        self.assertTrue(ok)
        self.assertTrue(server.licenses[0]['expires_at'].startswith('2027-01-01'))

        server.history.clear()
        server.licenses[0]['expires_at'] = '2028-02-28T21:00:00+00:00'
        ok, _message = server.renew('L1', days=1, idempotency_key='leap', actor='qa-admin')
        self.assertTrue(ok)
        self.assertTrue(server.licenses[0]['expires_at'].startswith('2028-02-29'))

    def test_same_extension_key_does_not_add_the_days_twice(self):
        server = _MemoryLicenseServer()
        original = server.licenses[0]['expires_at']
        ok, first = server.renew('L1', days=30, idempotency_key='click-1', actor='qa-admin')
        self.assertTrue(ok)
        once = server.licenses[0]['expires_at']
        self.assertNotEqual(once, original)
        ok, second = server.renew('L1', days=30, idempotency_key='click-1', actor='qa-admin')
        self.assertTrue(ok)
        self.assertEqual(second, 'Already applied')
        self.assertEqual(server.licenses[0]['expires_at'], once)
        self.assertEqual(len(server.history), 1)

    def test_revoked_and_suspended_licences_are_not_extended(self):
        server = _MemoryLicenseServer()
        original = server.licenses[0]['expires_at']
        server.licenses[0]['status'] = 'revoked'
        ok, message = server.renew('L1', days=30, actor='qa-admin')
        self.assertFalse(ok)
        self.assertIn('revoked', message.lower())
        self.assertEqual(server.licenses[0]['status'], 'revoked')
        self.assertEqual(server.licenses[0]['expires_at'], original)

        server.licenses[0]['status'] = 'suspended'
        ok, message = server.renew('L1', days=30, actor='qa-admin')
        self.assertFalse(ok)
        self.assertIn('suspended', message.lower())
        self.assertEqual(server.licenses[0]['expires_at'], original)

    def test_invalid_duration_is_rejected(self):
        server = _MemoryLicenseServer()
        original = server.licenses[0]['expires_at']
        for days in (0, -5, 4000, 'thirty'):
            ok, message = server.renew('L1', days=days, actor='qa-admin')
            self.assertFalse(ok, days)
            self.assertIn('duration', message.lower())
        self.assertEqual(server.licenses[0]['expires_at'], original)


class DeviceTransferTests(unittest.TestCase):
    def test_a_real_seat_can_move_without_adding_a_computer(self):
        server = _MemoryLicenseServer()
        ok, message = server.transfer_device('L1', 'OLD-PC', 'NEW-PC', 'qa-admin')
        self.assertTrue(ok, message)
        active = [row['device_id'] for row in server.activations if row.get('is_active')]
        self.assertEqual(active, ['NEW-PC'])
        self.assertEqual(server.licenses[0]['activated_devices'], 1)
        self.assertEqual(server.history[-1]['action'], 'transferred')

    def test_an_unknown_old_computer_cannot_open_another_seat(self):
        server = _MemoryLicenseServer()
        ok, message = server.transfer_device('L1', 'NOT-A-SEAT', 'COPIED-PC', 'qa-admin')
        self.assertFalse(ok)
        self.assertIn('not an active seat', message.lower())
        active = [row['device_id'] for row in server.activations if row.get('is_active')]
        self.assertEqual(active, ['OLD-PC'])

    def test_old_computer_cannot_reactivate_a_full_one_seat_licence(self):
        server = _MemoryLicenseServer()
        server.licenses[0]['license_key'] = 'MBT-QA-ONE-SEAT'
        ok, message = server.transfer_device('L1', 'OLD-PC', 'NEW-PC', 'qa-admin')
        self.assertTrue(ok, message)
        ok, message, _payload = server.activate(
            'MBT-QA-ONE-SEAT', 'OLD-PC', 'org-qa', actor_email='shop@qa.local',
        )
        self.assertFalse(ok)
        self.assertIn('device limit', message.lower())
        active = [row['device_id'] for row in server.activations if row.get('is_active')]
        self.assertEqual(active, ['NEW-PC'])
        self.assertEqual(server.licenses[0]['activated_devices'], 1)

    def test_revoked_licence_cannot_be_moved(self):
        server = _MemoryLicenseServer()
        server.licenses[0]['status'] = 'revoked'
        ok, message = server.transfer_device('L1', 'OLD-PC', 'NEW-PC', 'qa-admin')
        self.assertFalse(ok)
        self.assertIn('revoked', message.lower())
        active = [row['device_id'] for row in server.activations if row.get('is_active')]
        self.assertEqual(active, ['OLD-PC'])


if __name__ == '__main__':
    unittest.main()
