"""MBT-002 regression: a local session never borrows the stored owner's cloud identity.

Original attack: any local session (even a cashier) was treated as the shop OWNER
and could create/renew licences, approve devices, issue remote commands, push
sync batches and read finance analytics. Cloud calls are mocked.
"""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from authz_support import ORG, OWNER_UID, AuthzBase


class Mbt002LocalSessionNeverBorrowsOwner(AuthzBase):
    """Org-admin operations must need an explicit local permission."""

    def _spies(self):
        lic = MagicMock()
        lic.create_license.return_value = {"id": "lic-1"}
        lic.renew.return_value = True
        cc = MagicMock()
        cc.issue_command.return_value = {"id": "cmd-1"}
        stack = [
            patch("backend.cloud.platform_service.require_org_access", return_value={"role": "owner"}),
            patch("backend.cloud.license_server.get_license_server", return_value=lic),
            patch("backend.cloud.command_center.get_command_center", return_value=cc),
            patch("backend.cloud.platform_service.set_device_approval", return_value={"id": "dev-1"}),
            patch("backend.cloud.platform_service.ingest_sync_batch", return_value={"ok": True}),
        ]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)
        return lic, cc

    def test_identity_is_per_session_not_the_stored_owner(self):
        from types import SimpleNamespace
        from backend.cloud_authz import cloud_identity_for_session
        cashier = SimpleNamespace(auth_provider="local", current_user={"id": 1, "role": "cashier"})
        viewer = SimpleNamespace(auth_provider="local", current_user={"id": 2, "role": "viewer"})
        manager = SimpleNamespace(auth_provider="local", current_user={"id": 3, "role": "manager"})
        cloud = SimpleNamespace(auth_provider="supabase", current_user={"id": "u-9", "role": "member"})
        self.assertEqual(cloud_identity_for_session(cashier), "", "cashier must not become the owner")
        self.assertEqual(cloud_identity_for_session(viewer), "")
        self.assertEqual(cloud_identity_for_session(manager), OWNER_UID)
        self.assertEqual(cloud_identity_for_session(cloud), "u-9", "a cloud session is itself")

    def test_local_role_string_cannot_claim_platform_admin(self):
        from types import SimpleNamespace
        from backend.cloud_authz import trusted_platform_role
        fake = SimpleNamespace(auth_provider="local", current_user={"id": 1, "role": "platform_admin"})
        self.assertEqual(trusted_platform_role(fake), "")

    def test_cashier_and_manager_cannot_create_or_renew_licences(self):
        lic, _ = self._spies()
        for who in ("cashier", "viewer", "manager", "admin"):
            h = self.login(who)
            r = self.client.post("/api/cloud/licenses", headers=h, json={"org_id": ORG, "plan": "yearly"})
            self.assertEqual(r.status_code, 403, (who, r.get_json()))
            r = self.client.post("/api/cloud/licenses/lic-1/renew", headers=h, json={"days": 3650})
            self.assertEqual(r.status_code, 403, (who, r.get_json()))
        lic.create_license.assert_not_called()
        lic.renew.assert_not_called()

    def test_superadmin_passes_local_gate_but_cannot_self_issue(self):
        # MBT-002 local gate lets the shop superadmin through; MBT-001 then
        # refuses: only a platform_admin on the Portal host can mint licences
        # (see test_authz_hardening_mbt001_licence_issuer.py for the positive case).
        lic, _ = self._spies()
        with patch("backend.cloud_authz.cloud_identity_for_session", return_value=OWNER_UID):
            r = self.client.post("/api/cloud/licenses", headers=self.login("boss"),
                                 json={"org_id": ORG, "plan": "yearly"})
        self.assertEqual(r.status_code, 403, r.get_json())
        self.assertIn("Only MugoByte", r.get_json()["error"])
        lic.create_license.assert_not_called()

    def test_cashier_cannot_approve_deactivate_devices_or_issue_commands(self):
        _, cc = self._spies()
        for who in ("cashier", "viewer", "manager"):
            h = self.login(who)
            for path, body in (
                ("/api/cloud/devices/dev-1/approve", {"org_id": ORG}),
                ("/api/cloud/devices/dev-1/deactivate", {"org_id": ORG}),
                ("/api/cloud/commands", {"org_id": ORG, "device_id": "dev-1", "command": "lock"}),
            ):
                r = self.client.post(path, headers=h, json=body)
                self.assertEqual(r.status_code, 403, (who, path, r.get_json()))
        cc.issue_command.assert_not_called()

    def test_admin_may_approve_devices(self):
        self._spies()
        r = self.client.post("/api/cloud/devices/dev-1/approve", headers=self.login("admin"),
                             json={"org_id": ORG})
        self.assertEqual(r.status_code, 200, r.get_json())

    def test_local_session_cannot_push_sync_batches(self):
        self._spies()
        with patch("backend.cloud.platform_service.ingest_sync_batch") as ingest:
            for who in ("cashier", "admin", "boss"):
                r = self.client.post("/api/cloud/sync/batch", headers=self.login(who), json={
                    "org_id": ORG, "device_id": "dev-1", "idempotency_key": "k" * 12,
                    "entities": [{"type": "sale", "id": 1}]})
                self.assertEqual(r.status_code, 403, (who, r.get_json()))
            ingest.assert_not_called()

    def test_finance_analytics_needs_a_permitted_local_role(self):
        with patch("backend.cloud.platform_service.require_org_access",
                   return_value={"role": "owner"}) as roa, \
             patch("backend.cloud.platform_service.analytics_finance", return_value={"rows": [1]}) as fin:
            for who in ("cashier", "viewer"):
                r = self.client.get(f"/api/cloud/analytics/finance?org_id={ORG}", headers=self.login(who))
                self.assertIn(r.status_code, (401, 403), (who, r.get_json()))
            fin.assert_not_called()

    def test_local_admin_cannot_publish_fleet_updates(self):
        with patch("backend.cloud.update_center.get_update_center") as center:
            for who in ("admin", "boss", "manager"):
                r = self.client.post("/api/cloud/updates", headers=self.login(who), json={
                    "version": "9.9.9", "download_url": "https://evil.example/x.exe"})
                self.assertEqual(r.status_code, 403, (who, r.get_json()))
            center.return_value.publish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
