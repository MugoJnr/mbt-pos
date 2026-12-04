"""MBT-001 residual regression: paid cloud writes check entitlement server-side.

Before: only /api/cloud/sync/batch asked the Portal's own licence rows. An org
whose licence was revoked, suspended or expired could still approve new tills,
push price/stock commands to them, move seats around and upload cloud reports,
because those routes only checked org membership.
Now they share _cloud_entitlement_denied. Commands that only reduce access
(revoke, suspend, disable user, ...) stay allowed so a lapsed shop can still
lock its own tills. Supabase is mocked.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from authz_support import ORG, OWNER_UID, AuthzBase, _CloudLogin
from test_authz_hardening_mbt001_licence_issuer import FakeLicenceServer

LAPSED = (
    dict(status='revoked'),
    dict(status='suspended'),
    dict(expires_days=-1),
)


class Mbt001EntitlementGate(AuthzBase):
    def _call(self, fake, path, body, platform_role=None, broken=False):
        h = _CloudLogin(self, 'vendor-uid' if platform_role else OWNER_UID, platform_role).headers
        server = MagicMock(side_effect=RuntimeError('supabase down')) if broken else MagicMock(return_value=fake.srv)
        spies = {
            'approve': MagicMock(return_value={'id': 'dev-1', 'approved': True}),
            'transfer': MagicMock(return_value={'ok': True}),
            'command': MagicMock(),
            'insert': MagicMock(return_value={'id': 'rep-1'}),
        }
        spies['command'].return_value.issue_command.return_value = {'id': 'cmd-1'}
        with patch('backend.cloud.platform_service.require_org_access', return_value={'role': 'owner'}), \
                patch('backend.cloud.platform_service.has_service_role', return_value=True), \
                patch('backend.cloud.platform_service.license_org_id', return_value=ORG), \
                patch('backend.cloud.license_server.get_license_server', server), \
                patch('backend.cloud.platform_service.set_device_approval', spies['approve']), \
                patch('backend.cloud.platform_service.admin_transfer_license', spies['transfer']), \
                patch('backend.cloud.command_center.get_command_center', spies['command']), \
                patch('backend.cloud.platform_service.service_select', return_value=[]), \
                patch('backend.cloud.platform_service.service_insert', spies['insert']), \
                patch('backend.cloud.platform_service.service_update', return_value=None):
            r = self.client.post(path, headers=h, json=body)
        return r, spies

    WRITES = (
        ('/api/cloud/devices/MBT-PC-NEW1/approve', {'org_id': ORG}, 'approve'),
        ('/api/cloud/licenses/lic-1/transfer',
         {'old_device_id': 'MBT-PC-QA01', 'new_device_id': 'MBT-PC-NEW1'}, 'transfer'),
        ('/api/cloud/commands',
         {'org_id': ORG, 'device_id': 'MBT-PC-QA01', 'command': 'update_product_price',
          'params': {'product_id': 1, 'price': 1}}, 'command'),
        ('/api/cloud/reports', {'org_id': ORG, 'report': {'type': 'daily', 'summary': {}}}, 'insert'),
    )

    def test_lapsed_org_is_refused_on_paid_writes(self):
        for kw in LAPSED:
            for path, body, spy in self.WRITES:
                r, spies = self._call(FakeLicenceServer(**kw), path, body)
                self.assertEqual(r.status_code, 403, (kw, path, r.get_json()))
                self.assertEqual(r.get_json().get('code'), 'not_entitled', (kw, path))
                if spy == 'command':
                    spies['command'].return_value.issue_command.assert_not_called()
                else:
                    spies[spy].assert_not_called()

    def test_entitled_org_still_writes(self):
        for path, body, spy in self.WRITES:
            r, spies = self._call(FakeLicenceServer(), path, body)
            self.assertNotEqual(r.status_code, 403, (path, r.get_json()))
            self.assertNotEqual((r.get_json() or {}).get('code'), 'not_entitled', path)
            self.assertLess(r.status_code, 300, (path, r.get_json()))

    def test_lapsed_org_can_still_lock_its_own_tills(self):
        for cmd in ('revoke_license', 'suspend_license', 'disable_user'):
            r, spies = self._call(FakeLicenceServer(status='revoked'), '/api/cloud/commands',
                                  {'org_id': ORG, 'device_id': 'MBT-PC-QA01', 'command': cmd})
            self.assertEqual(r.status_code, 201, (cmd, r.get_json()))
            spies['command'].return_value.issue_command.assert_called_once()

    def test_vendor_support_is_not_blocked(self):
        r, spies = self._call(FakeLicenceServer(status='revoked'),
                              '/api/cloud/devices/MBT-PC-NEW1/approve', {'org_id': ORG},
                              platform_role='platform_admin')
        self.assertNotEqual(r.status_code, 403, r.get_json())

    def test_check_failure_refuses_instead_of_allowing(self):
        r, spies = self._call(FakeLicenceServer(), '/api/cloud/devices/MBT-PC-NEW1/approve',
                              {'org_id': ORG}, broken=True)
        self.assertEqual(r.status_code, 503, r.get_json())
        spies['approve'].assert_not_called()

    def test_reads_are_not_gated(self):
        import web.web_routes as wr
        import inspect
        src = inspect.getsource(wr.cloud_license_history)
        self.assertNotIn('_cloud_entitlement_denied', src)
