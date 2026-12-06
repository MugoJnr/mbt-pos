"""Regression: a route crash must never look like "Invalid token" (Portal on Fly, 6 Dec 2026).

Live symptom: a signed-in Portal platform admin got 401 {"error":"Invalid token"}
from /api/users, /api/audit and /api/settings and was thrown back to /login,
while /api/cloud/* and /api/health/detail (403) accepted the same token.

Cause: token_required called the route INSIDE the try/except that guards the
Supabase token check. On the cloud image the shop-local routes raise
ModuleNotFoundError ('desktop' is not copied into deploy/Dockerfile; get_db and
_shop_can import desktop.utils.*). The except swallowed it and answered 401.
"""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from authz_support import AuthzBase, _CloudLogin


class TokenRequiredDoesNotMaskRouteErrors(AuthzBase):
    def test_route_crash_after_valid_supabase_login_is_500_not_401(self):
        login = _CloudLogin(self, "platform-admin-uid", platform_role="platform_admin")
        with patch("backend.app._shop_can", side_effect=ModuleNotFoundError("No module named 'desktop'")):
            self.appmod.app.config["PROPAGATE_EXCEPTIONS"] = False
            r = self.client.get("/api/users", headers=login.headers)
        self.assertEqual(r.status_code, 500, r.get_data(as_text=True))
        body = r.get_json() or {}
        self.assertNotEqual(body.get("error"), "Invalid token")
        self.assertIn("request_id", body)

    def test_working_route_answers_with_its_own_status_not_401(self):
        # platform_admin is not a shop role, so the shop-local list says 403
        # Forbidden (the Portal shows an error, it does not log the admin out).
        login = _CloudLogin(self, "platform-admin-uid", platform_role="platform_admin")
        r = self.client.get("/api/users", headers=login.headers)
        self.assertEqual(r.status_code, 403, r.get_json())
        self.assertEqual(r.get_json().get("error"), "Forbidden")

    def test_bad_token_is_still_401(self):
        login = _CloudLogin(self, "x")
        bad = MagicMock(status_code=401)
        with patch("backend.cloud_backup.supabase_client.SupabaseClient") as fake:
            fake.return_value._session.get.return_value = bad
            r = self.client.get("/api/users", headers=login.headers)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.get_json().get("error"), "Invalid token")

    def test_token_check_exception_is_still_401(self):
        login = _CloudLogin(self, "x")
        with patch("backend.cloud_backup.supabase_client.SupabaseClient") as fake:
            fake.return_value._session.get.side_effect = RuntimeError("network")
            r = self.client.get("/api/users", headers=login.headers)
        self.assertEqual(r.status_code, 401)


class PortalAdminUsersEndpoint(AuthzBase):
    SAMPLE = [
        {"id": "u1", "email": "owner@example.test", "platform_role": "platform_admin"},
        {"id": "u2", "email": "second@example.test", "platform_role": "member"},
    ]

    def test_platform_admin_gets_portal_accounts_with_roles(self):
        login = _CloudLogin(self, "platform-admin-uid", platform_role="platform_admin")
        with patch("backend.cloud.platform_service.list_platform_users", return_value=self.SAMPLE):
            r = self.client.get("/api/cloud/admin/users", headers=login.headers)
        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        self.assertEqual(body["platform_admin_count"], 1)
        self.assertEqual([u["email"] for u in body["users"]], ["owner@example.test", "second@example.test"])

    def test_non_platform_admin_is_refused(self):
        login = _CloudLogin(self, "member-uid")
        with patch("backend.cloud.platform_service.list_platform_users", return_value=self.SAMPLE) as lister:
            r = self.client.get("/api/cloud/admin/users", headers=login.headers)
        self.assertEqual(r.status_code, 403)
        lister.assert_not_called()

    def test_local_shop_admin_is_refused(self):
        h = self.login("boss")
        with patch("backend.cloud.platform_service.list_platform_users", return_value=self.SAMPLE) as lister:
            r = self.client.get("/api/cloud/admin/users", headers=h)
        self.assertEqual(r.status_code, 403)
        lister.assert_not_called()


class ListPlatformUsersShape(unittest.TestCase):
    def test_maps_only_display_fields_and_sorts_admins_first(self):
        from backend.cloud import platform_service as ps
        page = MagicMock(status_code=200, content=b"x")
        page.json.return_value = {"users": [
            {"id": "b", "email": "B@x.test", "app_metadata": {}, "user_metadata": {"full_name": "Bee"},
             "email_confirmed_at": "2026-11-01", "identities": [{"secret": "nope"}]},
            {"id": "a", "email": "a@x.test", "app_metadata": {"platform_role": "platform_admin"},
             "user_metadata": {}, "last_sign_in_at": "2026-12-06T10:00:00Z"},
        ]}
        client = MagicMock()
        client._session.get.return_value = page
        with patch.object(ps, "_svc", return_value=client), \
             patch.object(ps, "has_service_role", return_value=True), \
             patch.object(ps, "_service_headers", return_value={}):
            rows = ps.list_platform_users()
        self.assertEqual([r["id"] for r in rows], ["a", "b"])
        self.assertEqual(rows[0]["platform_role"], "platform_admin")
        self.assertEqual(rows[1]["platform_role"], "member")
        self.assertEqual(rows[1]["email"], "b@x.test")
        self.assertNotIn("identities", rows[1])

    def test_no_service_role_fails_loudly(self):
        from backend.cloud import platform_service as ps
        from backend.cloud_backup.supabase_client import SupabaseError
        with patch.object(ps, "has_service_role", return_value=False), patch.object(ps, "_svc"):
            with self.assertRaises(SupabaseError):
                ps.list_platform_users()


if __name__ == "__main__":
    unittest.main()
