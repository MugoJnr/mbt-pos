"""Shared fixtures for the authorization-hardening regression tests (MBT-002/003/004)."""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

OWNER_UID = "owner-uid-0000"
ORG = "org-aaaa"


class _Resp:
    def __init__(self, uid, platform_role=None):
        self.status_code = 200
        self._body = {"id": uid, "email": f"{uid}@example.test",
                      "app_metadata": ({"platform_role": platform_role} if platform_role else {}),
                      "user_metadata": {}}

    def json(self):
        return self._body


class AuthzBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db_path = os.path.join(self._tmp.name, "authz.db")
        os.environ["MBT_DATA_ROOT"] = self._tmp.name
        self._patches = [
            patch("mbt_paths.get_db_path", return_value=self._db_path),
            patch("desktop.utils.api_client.get_db_path", return_value=self._db_path),
            patch("backend.cloud_authz.shop_owner_user_id", return_value=OWNER_UID),
            patch("backend.cloud_authz.shop_org_ids", return_value={ORG}),
        ]
        for p in self._patches:
            p.start()
        import desktop.utils.api_client as ac
        ac._SCHEMA_READY = False
        self.ac = ac
        db = ac._db()
        for name, role in (("cashier", "cashier"), ("viewer", "viewer"), ("manager", "manager"),
                           ("admin", "admin"), ("boss", "superadmin")):
            db.execute(
                "INSERT INTO users (username, password_hash, role, full_name, is_active) VALUES (?,?,?,?,1)",
                (name, ac._hash_pw(f"{name}-pass"), role, name.title()))
        db.execute("INSERT INTO customers (name, phone, credit_limit, is_active) VALUES ('Existing', '0700', 100, 1)")
        db.commit()
        self.cust_id = db.execute("SELECT id FROM customers").fetchone()["id"]
        self.cashier_id = db.execute("SELECT id FROM users WHERE username='cashier'").fetchone()["id"]
        self.manager_id = db.execute("SELECT id FROM users WHERE username='manager'").fetchone()["id"]
        db.close()
        import backend.app as appmod
        appmod.DB_PATH = self._db_path
        self.appmod = appmod
        self.client = appmod.app.test_client()
        try:
            from backend.cloud_authz import clear_membership_cache
            clear_membership_cache()
        except Exception:
            pass
        # A patched SupabaseClient can stay bound on platform_service after the
        # patch ends (the module imported it while the patch was active). That
        # makes has_service_role() look true and the entitlement gate 503.
        import backend.cloud.platform_service as ps
        from backend.cloud_backup.supabase_client import SupabaseClient
        if ps.SupabaseClient is not SupabaseClient:
            ps.SupabaseClient = SupabaseClient
        ps._SVC_CLIENT = None
        ps._SVC_CONFIG_KEY = ()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()
        self.ac._SCHEMA_READY = False

    def login(self, name):
        r = self.client.post("/api/auth/login", json={"username": name, "password": f"{name}-pass"})
        self.assertEqual(r.status_code, 200, r.get_json())
        return {"Authorization": f"Bearer {r.get_json()['token']}"}


class _CloudLogin:
    """Mock Supabase /auth/v1/user for a bearer token."""

    def __init__(self, testcase, uid, platform_role=None):
        self.patches = [
            patch("backend.cloud_backup.paths.is_cloud_configured", return_value=True),
            patch("backend.cloud_backup.paths.load_cloud_config",
                  return_value={"supabase_url": "https://example.supabase.test", "anon_key": "anon"}),
            patch("backend.cloud.net_gate.network_up", return_value=True),
        ]
        session = MagicMock()
        session.get.return_value = _Resp(uid, platform_role)
        fake_client = MagicMock()
        fake_client.return_value._session = session
        self.patches.append(patch("backend.cloud_backup.supabase_client.SupabaseClient", fake_client))
        for p in self.patches:
            p.start()
            testcase.addCleanup(p.stop)
        self.headers = {"Authorization": "Bearer not-a-local-jwt"}
