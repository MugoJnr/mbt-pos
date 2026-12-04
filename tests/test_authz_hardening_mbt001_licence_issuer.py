"""MBT-001 regression + Portal side of MBT-033.

Original attack: any customer who owns an org (sign-up is open) could
POST /api/cloud/licenses {"plan":"lifetime"}, POST .../renew {"days":36500},
unsuspend a licence the vendor suspended, or "transfer" a seat that never
existed to mint an extra one, all with their own JWT.
Now: create/renew/unsuspend need a server-validated platform_admin on the
Portal host; the Portal alone signs device leases from its own rows; gated
cloud endpoints check entitlement server-side. Supabase is mocked.
"""
from __future__ import annotations

import os
import time
import unittest
from unittest.mock import MagicMock, patch

from authz_support import ORG, OWNER_UID, AuthzBase, _CloudLogin
from lease_support import LeaseKeyMixin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = 'MBT-ANN-AAAA-BBBB-CCCC-DDDD-EEEE'
SEAT = 'MBT-PC-QA01'


class FakeLicenceServer:
    """CloudLicenseServer with an in-memory licences/activations table."""

    def __init__(self, status='active', seat_active=True, expires_days=200, seat=True):
        from backend.cloud.license_server import CloudLicenseServer
        self.srv = CloudLicenseServer.__new__(CloudLicenseServer)
        self.srv._client = None
        exp = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(time.time() + expires_days * 86400))
        self.lic = {'id': 'lic-1', 'org_id': ORG, 'license_key': KEY, 'plan': 'annual',
                    'status': status, 'max_devices': 2, 'expires_at': exp}
        self.acts = ([{'id': 'act-1', 'license_id': 'lic-1', 'org_id': ORG, 'device_id': SEAT,
                       'is_active': seat_active}] if seat else [])
        self.updates, self.inserts = [], []
        self.srv._rows = self._rows
        self.srv._update = lambda t, q, p: self.updates.append((t, q, p))
        self.srv._insert = lambda t, row, upsert=False, on_conflict='': self.inserts.append((t, row))
        self.srv._log_history = lambda *a, **k: None

    def _rows(self, table, query):
        if table == 'licenses':
            if 'license_key=eq.' in query and KEY.replace('-', '') not in query.replace('-', ''):
                return []
            return [dict(self.lic)]
        if table == 'license_activations':
            out = []
            for a in self.acts:
                if 'device_id=eq.' in query and f"device_id=eq.{a['device_id']}" not in query:
                    continue
                if 'is_active=eq.true' in query and not a['is_active']:
                    continue
                out.append(dict(a))
            return out
        return []


class Mbt001OrgOwnerCannotSelfIssue(AuthzBase):
    def _spies(self):
        lic = MagicMock()
        lic.create_license.return_value = {'id': 'lic-new'}
        lic.renew.return_value = True
        lic.unsuspend.return_value = True
        for p in (
            patch('backend.cloud.platform_service.require_org_access', return_value={'role': 'owner'}),
            patch('backend.cloud.platform_service.license_org_id', return_value=ORG),
            patch('backend.cloud.license_server.get_license_server', return_value=lic),
            patch('backend.cloud.platform_service.get_license_server', return_value=lic),
            patch('backend.cloud.platform_service.push_license_command', return_value={'ok': True}),
            patch('backend.cloud.platform_service.service_select', return_value=[{'org_id': ORG}]),
            patch('backend.cloud.platform_service.service_update', return_value=None),
            patch('backend.cloud.platform_service.has_service_role', return_value=True),
        ):
            p.start()
            self.addCleanup(p.stop)
        return lic

    def test_org_owner_cannot_create_renew_or_unsuspend(self):
        lic = self._spies()
        h = _CloudLogin(self, OWNER_UID).headers   # org owner, no platform role
        r = self.client.post('/api/cloud/licenses', headers=h, json={'org_id': ORG, 'plan': 'lifetime'})
        self.assertEqual(r.status_code, 403, r.get_json())
        r = self.client.post('/api/cloud/licenses/lic-1/renew', headers=h, json={'days': 36500})
        self.assertEqual(r.status_code, 403, r.get_json())
        r = self.client.post('/api/cloud/licenses/lic-1/unsuspend', headers=h, json={})
        self.assertEqual(r.status_code, 403, r.get_json())
        lic.create_license.assert_not_called()
        lic.renew.assert_not_called()
        lic.unsuspend.assert_not_called()

    def test_platform_admin_on_portal_can_issue_and_renew_is_bounded(self):
        lic = self._spies()
        h = _CloudLogin(self, 'vendor-uid', platform_role='platform_admin').headers
        r = self.client.post('/api/cloud/licenses', headers=h, json={'org_id': ORG, 'plan': 'annual'})
        self.assertEqual(r.status_code, 201, r.get_json())
        r = self.client.post('/api/cloud/licenses/lic-1/renew', headers=h, json={'days': 36500})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(lic.renew.call_args.kwargs['days'], 3650)

    def test_platform_admin_on_a_shop_host_cannot_issue(self):
        lic = self._spies()
        with patch('backend.cloud.platform_service.has_service_role', return_value=False):
            h = _CloudLogin(self, 'vendor-uid', platform_role='platform_admin').headers
            r = self.client.post('/api/cloud/licenses', headers=h, json={'org_id': ORG, 'plan': 'annual'})
        self.assertEqual(r.status_code, 403)
        lic.create_license.assert_not_called()

    def test_org_owner_can_still_revoke_own_licence(self):
        """Reducing entitlement stays self-service."""
        self._spies()
        with patch('backend.cloud.platform_service.admin_revoke_license', return_value={'ok': True}) as rv:
            h = _CloudLogin(self, OWNER_UID).headers
            r = self.client.post('/api/cloud/licenses/lic-1/revoke', headers=h, json={})
        self.assertEqual(r.status_code, 200, r.get_json())
        rv.assert_called_once()


class Mbt001TransferCannotMintSeats(unittest.TestCase):
    def test_transfer_from_a_device_without_a_seat_is_refused(self):
        fake = FakeLicenceServer(seat=False)
        ok, msg, revoke = fake.srv.transfer_device('lic-1', 'MBT-PC-NOPE', 'MBT-PC-NEW1')
        self.assertFalse(ok)
        self.assertFalse(revoke)
        self.assertEqual(fake.inserts, [])

    def test_transfer_of_a_real_seat_still_works(self):
        fake = FakeLicenceServer()
        fake.srv._sync_activated_devices = lambda _lid: 1
        ok, msg, revoke = fake.srv.transfer_device('lic-1', SEAT, 'MBT-PC-NEW1')
        self.assertTrue(ok, msg)
        self.assertTrue(revoke)
        self.assertEqual(fake.inserts[0][1]['device_id'], 'MBT-PC-NEW1')

    def test_repeat_move_does_not_mint_a_seat_or_ask_for_another_revoke(self):
        fake = FakeLicenceServer()
        fake.acts = [{'id': 'act-1', 'license_id': 'lic-1', 'org_id': ORG,
                      'device_id': 'MBT-PC-NEW1', 'is_active': True}]
        ok, msg, revoke = fake.srv.transfer_device('lic-1', SEAT, 'MBT-PC-NEW1')
        self.assertTrue(ok, msg)
        self.assertFalse(revoke)
        self.assertEqual(fake.inserts, [])


class LeaseEndpointTests(LeaseKeyMixin, AuthzBase):
    def setUp(self):
        super().setUp()
        self._lease_keys_up()
        p = patch('backend.cloud.platform_service.has_service_role', return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def _post(self, fake, **body):
        data = {'license_key': KEY, 'device_id': SEAT, 'client_nonce': 'n-123'}
        data.update(body)
        with patch('backend.cloud.license_server.get_license_server', return_value=fake.srv):
            return self.client.post('/api/public/licenses/lease', json=data)

    def _decide(self, token, device=SEAT):
        import licensing.lease as L
        p = L.verify_lease(token)
        return p, L.decide(p, device_ids=[device], now=int(time.time()))

    def test_active_seat_gets_a_verifiable_lease_from_server_rows_only(self):
        fake = FakeLicenceServer()
        r = self._post(fake, plan='lifetime', entitlements={'max_users': 999}, expires_at='2099-01-01')
        self.assertEqual(r.status_code, 200, r.get_json())
        p, d = self._decide(r.get_json()['lease'])
        self.assertEqual(d.decision, 'valid')
        self.assertEqual(p['plan'], 'annual', 'client-sent plan ignored')
        self.assertEqual(p['client_nonce'], 'n-123')
        self.assertLessEqual(p['not_after'] - p['issued_at'], 14 * 86400)
        self.assertNotEqual(p['entitlements'].get('max_users'), 999)

    def test_no_seat_or_unknown_key_is_refused_without_a_lease(self):
        r = self._post(FakeLicenceServer(seat=False))
        self.assertEqual(r.status_code, 403)
        self.assertNotIn('lease', r.get_json())
        r = self._post(FakeLicenceServer(), license_key='MBT-ANN-0000-0000-0000')
        self.assertEqual(r.status_code, 403)

    def test_revoked_or_suspended_licence_gets_a_signed_lock(self):
        for status in ('revoked', 'suspended'):
            r = self._post(FakeLicenceServer(status=status, seat_active=False))
            self.assertEqual(r.status_code, 200, r.get_json())
            self.assertFalse(r.get_json()['ok'])
            _p, d = self._decide(r.get_json()['lease'])
            self.assertEqual(d.decision, 'revoked', status)

    def test_moved_seat_gets_a_signed_lock(self):
        r = self._post(FakeLicenceServer(seat_active=False))
        _p, d = self._decide(r.get_json()['lease'])
        self.assertEqual(d.decision, 'revoked')

    def test_expired_licence_lease_says_expired(self):
        r = self._post(FakeLicenceServer(expires_days=-2))
        _p, d = self._decide(r.get_json()['lease'])
        self.assertEqual(d.decision, 'expired')

    def test_host_without_signing_key_refuses(self):
        with patch.dict(os.environ, {'MBT_LICENSE_SIGNING_KEY': ''}):
            r = self._post(FakeLicenceServer())
        self.assertEqual(r.status_code, 503)

    def test_shop_host_does_not_serve_leases(self):
        with patch('backend.cloud.platform_service.has_service_role', return_value=False):
            r = self._post(FakeLicenceServer())
        self.assertEqual(r.status_code, 503)


class GatedCloudEndpointEntitlement(AuthzBase):
    def _sync(self, fake, body_extra=None):
        body = {'org_id': ORG, 'device_id': SEAT, 'idempotency_key': 'idem-0001',
                'entities': [{'entity': 'sale', 'id': 1}], 'plan': 'lifetime', 'entitled': True}
        body.update(body_extra or {})
        h = _CloudLogin(self, OWNER_UID).headers
        with patch('backend.cloud.platform_service.require_org_access', return_value={'role': 'owner'}), \
                patch('backend.cloud.platform_service.has_service_role', return_value=True), \
                patch('backend.cloud.license_server.get_license_server', return_value=fake.srv), \
                patch('backend.cloud.platform_service.ingest_sync_batch', return_value={'ok': True}) as ing:
            r = self.client.post('/api/cloud/sync/batch', headers=h, json=body)
        return r, ing

    def test_org_without_active_licence_is_refused_whatever_the_client_claims(self):
        for fake in (FakeLicenceServer(status='revoked'), FakeLicenceServer(expires_days=-1),
                     FakeLicenceServer(status='suspended')):
            r, ing = self._sync(fake)
            self.assertEqual(r.status_code, 403, r.get_json())
            self.assertEqual(r.get_json().get('code'), 'not_entitled')
            ing.assert_not_called()

    def test_revoked_seat_cannot_sync_even_if_org_is_licensed(self):
        r, ing = self._sync(FakeLicenceServer(seat_active=False))
        self.assertEqual(r.status_code, 403)
        ing.assert_not_called()

    def test_entitled_org_and_seat_still_sync(self):
        r, ing = self._sync(FakeLicenceServer())
        self.assertEqual(r.status_code, 200, r.get_json())
        ing.assert_called_once()


class ActivationPathTests(LeaseKeyMixin, unittest.TestCase):
    def setUp(self):
        self._lease_keys_up()

    def test_shop_host_never_writes_licence_rows_itself(self):
        import backend.cloud.platform_service as ps
        srv = MagicMock()
        with patch.object(ps, 'has_service_role', return_value=False), \
                patch.object(ps, 'service_select', return_value=[{'id': 'lic-1', 'org_id': ORG,
                                                                  'license_key': KEY, 'status': 'active'}]), \
                patch.object(ps, 'get_license_server', return_value=srv), \
                patch.object(ps, '_activate_license_via_portal', return_value={'ok': True, 'via': 'portal'}) as portal:
            out = ps.activate_license_on_device(KEY, SEAT, ORG, actor_email='o@example.test')
        self.assertEqual(out.get('via'), 'portal')
        portal.assert_called_once()
        srv.activate.assert_not_called()

    def test_portal_activation_reply_carries_a_lease(self):
        import backend.cloud.platform_service as ps
        fake = FakeLicenceServer()
        fake.srv.activate = MagicMock(return_value=(True, 'Activated', {'plan': 'annual'}))
        with patch.object(ps, 'has_service_role', return_value=True), \
                patch.object(ps, 'service_select', return_value=[dict(fake.lic)]), \
                patch.object(ps, 'get_license_server', return_value=fake.srv):
            out = ps.activate_license_on_device(KEY, SEAT, ORG)
        import licensing.lease as L
        self.assertEqual(L.verify_lease(out['lease'])['device_id'], SEAT)


class MigrationShapeTests(unittest.TestCase):
    def test_tenant_write_policies_are_dropped(self):
        path = os.path.join(ROOT, 'supabase', 'migrations', '20261204120000_licence_vendor_only_writes.sql')
        sql = '\n'.join(l for l in open(path, encoding='utf-8').read().lower().splitlines()
                        if not l.strip().startswith('--'))
        self.assertIn('drop policy if exists licenses_admin on public.licenses', sql)
        self.assertIn('drop policy if exists license_act_admin on public.license_activations', sql)
        self.assertNotIn('for all', sql)
        self.assertIn('revoke insert, update, delete, truncate on public.licenses from anon, authenticated', sql)


if __name__ == '__main__':
    unittest.main()
