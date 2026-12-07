"""Portal product sections: real ownership, and admin routes stay gated."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from authz_support import AuthzBase, _CloudLogin
from backend.cloud.portal_products import (
    attach_local_shop,
    build_account_products,
    portal_health_snapshot,
)


ORG = {'id': 'org-1', 'name': 'Edmus Shop', 'role': 'owner'}


def _lic(product, status='active', lid='lic-1'):
    return {'id': lid, 'product_id': product, 'status': status, 'license_key': 'SECRET-KEY'}


class BuildAccountProducts(unittest.TestCase):
    def _ids(self, payload):
        return {p['id']: p for p in payload['products']}

    def test_org_without_a_licence_is_pos_only(self):
        products = self._ids(build_account_products(
            organizations=[ORG], licenses=[], cloud_configured=True,
        ))
        self.assertTrue(products['mbt-pos']['entitled'])
        self.assertEqual(products['mbt-pos']['sources'], ['organization'])
        self.assertFalse(products['pulse']['entitled'])
        self.assertFalse(products['exam-hub']['entitled'])
        self.assertFalse(products['trading']['entitled'])
        self.assertEqual(products['trading']['site_url'], 'https://trading.mugobyte.com')
        self.assertFalse(products['exam-hub']['product_api'])
        self.assertFalse(products['pulse']['release_feed'])
        self.assertTrue(products['mbt-pos']['release_feed'])

    def test_blank_product_id_counts_as_pos_and_aliases_map(self):
        products = self._ids(build_account_products(
            organizations=[],
            licenses=[
                _lic('', 'active', 'a'),
                _lic('examhub', 'trial', 'b'),
                _lic('mbt-pulse', 'suspended', 'c'),
            ],
            cloud_configured=True,
        ))
        self.assertTrue(products['mbt-pos']['entitled'])
        self.assertEqual(products['mbt-pos']['sources'], ['license'])
        self.assertTrue(products['exam-hub']['entitled'])
        self.assertTrue(products['pulse']['entitled'])
        self.assertNotIn('license_key', json.dumps(products['mbt-pos']))

    def test_revoked_and_expired_do_not_keep_the_product(self):
        products = self._ids(build_account_products(
            organizations=[],
            licenses=[
                _lic('pulse', 'revoked', 'a'),
                _lic('trading', 'expired', 'b'),
                _lic('exam-hub', 'active', 'c'),
            ],
            cloud_configured=True,
        ))
        self.assertFalse(products['pulse']['entitled'])
        self.assertEqual(products['pulse']['license_total'], 1)
        self.assertEqual(products['pulse']['license_count'], 0)
        self.assertFalse(products['trading']['entitled'])
        self.assertTrue(products['exam-hub']['entitled'])
        self.assertFalse(products['mbt-pos']['entitled'])

    def test_several_products_and_empty_account(self):
        several = self._ids(build_account_products(
            organizations=[ORG],
            licenses=[_lic('mbt-pos', 'active', 'a'), _lic('pulse', 'active', 'b'),
                      _lic('exam-hub', 'active', 'c')],
            cloud_configured=True,
        ))
        self.assertTrue(several['mbt-pos']['entitled'])
        self.assertTrue(several['pulse']['entitled'])
        self.assertTrue(several['exam-hub']['entitled'])
        self.assertFalse(several['trading']['entitled'])
        none = self._ids(build_account_products(
            organizations=[], licenses=[], cloud_configured=True,
        ))
        self.assertTrue(all(not p['entitled'] for p in none.values()))

    def test_local_shop_does_not_invent_a_name(self):
        payload = build_account_products(organizations=[], licenses=[], cloud_configured=False)
        payload = attach_local_shop(payload, {'id': 'local-primary', 'name': '  ', 'role': 'owner'})
        self.assertFalse(self._ids(payload)['mbt-pos']['entitled'])
        payload = attach_local_shop(payload, {'id': 'local-primary', 'name': 'Edmus', 'role': 'owner'})
        pos = self._ids(payload)['mbt-pos']
        self.assertTrue(pos['entitled'])
        self.assertEqual(pos['sources'], ['local_shop'])
        self.assertEqual(pos['organizations'][0]['name'], 'Edmus')

    def test_health_snapshot_has_no_secrets(self):
        body = portal_health_snapshot(
            cloud_configured=False,
            service_role=True,
            version={'version': '3.1.93', 'signing_key': 'must-not-leak'},
        )
        raw = json.dumps(body)
        self.assertNotIn('signing_key', raw)
        self.assertNotIn('must-not-leak', raw)
        self.assertEqual(body['overall'], 'warn')
        self.assertEqual(body['scope'], 'portal')
        self.assertEqual(body['version'], {'version': '3.1.93'})


class PortalEntitlementRoutes(AuthzBase):
    def _patch_account(self, orgs, licenses, seen):
        def orgs_for(uid, email=None, *, allow_create=True):
            seen['uid'] = uid
            seen['allow_create'] = allow_create
            return orgs

        def lics(org_id):
            seen['org'] = org_id
            return [row for row in licenses if row.get('org_id', org_id) == org_id or 'org_id' not in row]

        return [
            patch('backend.cloud.platform_service.list_organizations_for_user', side_effect=orgs_for),
            patch('backend.cloud.platform_service.list_licenses_for_org', side_effect=lics),
            patch('backend.cloud.platform_service.licenses_assigned_to_email', return_value=[]),
        ]

    def test_requires_a_token(self):
        r = self.client.get('/api/platform/entitlements')
        self.assertEqual(r.status_code, 401)

    def test_member_sees_only_their_products_and_query_user_is_ignored(self):
        login = _CloudLogin(self, 'member-uid')
        seen = {}
        licenses = [
            {'id': 'p', 'org_id': 'org-1', 'product_id': 'mbt-pos', 'status': 'active', 'license_key': 'SECRET'},
            {'id': 'u', 'org_id': 'org-1', 'product_id': 'pulse', 'status': 'active'},
        ]
        patches = self._patch_account([ORG], licenses, seen)
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        r = self.client.get(
            '/api/platform/entitlements?user_id=someone-else',
            headers=login.headers,
        )
        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        by_id = {p['id']: p for p in body['products']}
        self.assertEqual(seen['uid'], 'member-uid')
        self.assertFalse(seen['allow_create'])
        self.assertTrue(by_id['mbt-pos']['entitled'])
        self.assertTrue(by_id['pulse']['entitled'])
        self.assertFalse(by_id['trading']['entitled'])
        self.assertNotIn('SECRET', json.dumps(body))

    def test_empty_account_is_honest(self):
        login = _CloudLogin(self, 'empty-uid')
        seen = {}
        patches = self._patch_account([], [], seen)
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        r = self.client.get('/api/platform/entitlements', headers=login.headers)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertTrue(all(not p['entitled'] for p in r.get_json()['products']))

    def test_marketplace_does_not_pretend_pulse_is_installed(self):
        login = _CloudLogin(self, 'member-uid')
        seen = {}
        patches = self._patch_account([], [], seen)
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        r = self.client.get('/api/platform/marketplace', headers=login.headers)
        self.assertEqual(r.status_code, 200, r.get_json())
        installed = {row['id'] for row in r.get_json()['marketplace'] if row.get('installed')}
        self.assertEqual(installed, set())

    def test_local_shop_admin_is_not_a_platform_admin(self):
        headers = self.login('boss')
        with patch('backend.cloud.platform_service.list_platform_organizations') as lister:
            r = self.client.get('/api/cloud/admin/organizations', headers=headers)
        self.assertEqual(r.status_code, 403)
        lister.assert_not_called()


class PortalAdminGates(AuthzBase):
    def test_member_cannot_open_admin_lists(self):
        login = _CloudLogin(self, 'member-uid')
        with patch('backend.cloud.platform_service.list_platform_organizations') as org_lister, \
             patch('backend.cloud.platform_service.list_platform_devices') as dev_lister:
            refused = self.client.get('/api/cloud/admin/organizations', headers=login.headers)
            self.assertEqual(refused.status_code, 403)
            org_lister.assert_not_called()
            refused_dev = self.client.get('/api/cloud/admin/devices', headers=login.headers)
            self.assertEqual(refused_dev.status_code, 403)
            dev_lister.assert_not_called()
            health = self.client.get('/api/cloud/admin/health', headers=login.headers)
            self.assertEqual(health.status_code, 403)

    def test_platform_admin_lists_are_scoped_and_secret_free(self):
        login = _CloudLogin(self, 'platform-admin-uid', platform_role='platform_admin')
        orgs = [{'id': 'org-1', 'name': 'Edmus Shop', 'plan': 'annual', 'status': 'active'}]
        devices = [{'id': 'd1', 'org_id': 'org-1', 'device_id': 'MBT-PC-1', 'computer_name': 'Till'}]
        with patch('backend.cloud.platform_service.list_platform_organizations', return_value=orgs), \
             patch('backend.cloud.platform_service.list_platform_devices', return_value=devices):
            ok = self.client.get('/api/cloud/admin/organizations', headers=login.headers)
            self.assertEqual(ok.status_code, 200, ok.get_json())
            self.assertEqual(ok.get_json()['organizations'][0]['name'], 'Edmus Shop')
            listed = self.client.get('/api/cloud/admin/devices', headers=login.headers)
            self.assertEqual(listed.status_code, 200, listed.get_json())
            self.assertEqual(listed.get_json()['scope'], 'all')
            self.assertNotIn('hardware_fingerprint', json.dumps(listed.get_json()))
            health = self.client.get('/api/cloud/admin/health', headers=login.headers)
        self.assertEqual(health.status_code, 200, health.get_json())
        self.assertEqual(health.get_json()['scope'], 'portal')
        self.assertIn('checks', health.get_json())
        raw = json.dumps(health.get_json())
        self.assertNotIn('anon_key', raw)
        self.assertNotIn('service_role_key', raw)

    def test_non_pos_updates_do_not_reuse_the_pos_feed(self):
        login = _CloudLogin(self, 'member-uid')
        with patch('backend.cloud.update_center.get_update_center') as center:
            r = self.client.get('/api/cloud/updates?product_id=pulse', headers=login.headers)
        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        self.assertEqual(body['updates'], [])
        self.assertFalse(body['release_feed'])
        self.assertEqual(body['product_id'], 'pulse')
        center.assert_not_called()

    def test_pos_publish_stays_platform_admin_only(self):
        login = _CloudLogin(self, 'member-uid')
        r = self.client.post(
            '/api/cloud/updates',
            headers=login.headers,
            json={'version': '9.9.9', 'download_url': 'https://example.test/setup.exe', 'product_id': 'pulse'},
        )
        self.assertEqual(r.status_code, 403)


if __name__ == '__main__':
    unittest.main()
