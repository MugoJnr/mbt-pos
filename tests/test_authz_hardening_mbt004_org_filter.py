"""MBT-004 regression: a user with no organisation gets NO rows.

Original attack: with no organisation the audit-log / reports / notifications
handlers ran an unfiltered service-role query and returned every tenant's rows.
"""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from authz_support import AuthzBase, _CloudLogin


class Mbt004OrglessUserGetsNoRows(AuthzBase):
    def _run(self, path, key):
        login = _CloudLogin(self, "lonely-uid")
        calls = []
        with patch("backend.cloud_authz.supabase_user_belongs_to_shop", return_value=True), \
             patch("backend.cloud.platform_service.list_organizations_for_user", return_value=[]), \
             patch("backend.cloud.platform_service.service_select",
                   side_effect=lambda *a, **k: calls.append(a) or [{"leak": "other-tenant-row"}]):
            r = self.client.get(path, headers=login.headers)
        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        self.assertEqual(body.get(key), [], body)
        self.assertEqual(calls, [], "no service-role query may run for a user with no organisation")

    def test_audit_logs(self):
        self._run("/api/cloud/security-events", "audit_logs")

    def test_reports(self):
        self._run("/api/cloud/reports", "reports")

    def test_notifications(self):
        self._run("/api/cloud/v1/notifications", "notifications")

    def test_platform_admin_can_still_see_vendor_wide_rows(self):
        login = _CloudLogin(self, "ops-uid", platform_role="platform_admin")
        with patch("backend.cloud.platform_service.list_organizations_for_user", return_value=[]), \
             patch("backend.cloud.platform_service.service_select",
                   return_value=[{"id": 1}]) as sel:
            r = self.client.get("/api/cloud/reports", headers=login.headers)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["reports"], [{"id": 1}])
        sel.assert_called()

    def test_empty_uid_cannot_resolve_an_org(self):
        from flask import g
        with self.appmod.app.test_request_context("/x"):
            g.auth_provider = "local"
            g.current_user = {"id": 1, "role": "cashier"}
            from web import web_routes as wr
            with self.assertRaises(PermissionError):
                wr._resolve_request_org_id("")


if __name__ == "__main__":
    unittest.main()
