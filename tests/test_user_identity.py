"""Individual accounts stay identifiable after names, roles, and sessions change."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class UserIdentityTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db_path = os.path.join(self._tmpdir.name, "identity.db")
        os.environ["MBT_DATA_ROOT"] = self._tmpdir.name
        os.environ["MBT_TEST_INSTANCE"] = "1"
        os.environ.pop("MBT_BOOTSTRAP_ADMIN_PASSWORD", None)
        self._patches = [
            patch("mbt_paths.get_db_path", return_value=self._db_path),
            patch("desktop.utils.api_client.get_db_path", return_value=self._db_path),
        ]
        for item in self._patches:
            item.start()
        import desktop.utils.api_client as ac
        ac._SCHEMA_READY = False
        self.ac = ac
        db = ac._db()
        db.execute(
            "INSERT INTO users (username, password_hash, role, full_name, is_active) VALUES (?,?,?,?,1)",
            ("owner", ac._hash_pw("owner-pass"), "superadmin", "Shop Owner"),
        )
        db.execute(
            "INSERT INTO users (username, password_hash, role, full_name, is_active) VALUES (?,?,?,?,1)",
            ("shop-admin", ac._hash_pw("admin-pass"), "admin", "Administrator 1"),
        )
        db.commit()
        self.owner_id = db.execute("SELECT id FROM users WHERE username='owner'").fetchone()["id"]
        db.close()
        import backend.app as appmod
        appmod.DB_PATH = self._db_path
        self.appmod = appmod
        self.client = appmod.app.test_client()

    def tearDown(self):
        for item in self._patches:
            item.stop()
        self._tmpdir.cleanup()
        self.ac._SCHEMA_READY = False

    def _login(self, username, password):
        response = self.client.post("/api/auth/login", json={"username": username, "password": password})
        self.assertEqual(response.status_code, 200, response.get_json())
        body = response.get_json()
        return {"Authorization": f"Bearer {body['token']}"}, body["user"]

    def test_existing_accounts_stay_incomplete_until_named(self):
        headers, user = self._login("owner", "owner-pass")
        self.assertIn("Incomplete identity", user["full_name"])
        self.assertNotIn("Shop Owner", user["full_name"])
        listed = self.client.get("/api/users", headers=headers).get_json()
        owner = next(row for row in listed if row["username"] == "owner")
        self.assertEqual(owner["identity_status"], "incomplete")
        self.assertEqual(owner["id"], self.owner_id)
        self.assertIn("Incomplete identity", owner["public_name"])

    def test_two_superadmins_keep_separate_identity_and_history(self):
        headers, _user = self._login("owner", "owner-pass")
        created = self.client.post("/api/users", headers=headers, json={
            "username": "mary.w",
            "password": "mary-pass",
            "role": "superadmin",
            "first_name": "Mary",
            "surname": "Wanjiku",
            "current_password": "owner-pass",
        })
        self.assertEqual(created.status_code, 200, created.get_json())
        self.assertEqual(created.get_json()["display_name"], "Mary Wanjiku")
        second = self.client.post("/api/users", headers=headers, json={
            "username": "peter.o",
            "password": "peter-pass",
            "role": "superadmin",
            "first_name": "Peter",
            "middle_name": "Otieno",
            "surname": "Kamau",
            "name_format": "given_middle_surname",
            "current_password": "owner-pass",
        })
        self.assertEqual(second.status_code, 200, second.get_json())
        self.assertEqual(second.get_json()["display_name"], "Peter Otieno Kamau")
        mary_headers, mary = self._login("mary.w", "mary-pass")
        peter_headers, peter = self._login("peter.o", "peter-pass")
        self.assertNotEqual(mary["id"], peter["id"])
        self.assertEqual(mary["full_name"], "Mary Wanjiku")
        self.assertEqual(peter["role"], "superadmin")
        renamed = self.client.put(
            f"/api/users/{mary['id']}",
            headers=headers,
            json={"first_name": "Mary", "middle_name": "Achieng", "surname": "Wanjiku",
                  "name_format": "given_middle_surname"},
        )
        self.assertEqual(renamed.status_code, 200, renamed.get_json())
        db = self.ac._db()
        try:
            row = db.execute("SELECT id, display_name FROM users WHERE username='mary.w'").fetchone()
            self.assertEqual(int(row["id"]), int(mary["id"]))
            self.assertEqual(row["display_name"], "Mary Achieng Wanjiku")
            old = db.execute(
                "SELECT actor_display_name, role_at_event, user_id FROM audit_log "
                "WHERE action='CREATE_USER' AND details LIKE '%mary.w%' ORDER BY id"
            ).fetchone()
            self.assertEqual(old["actor_display_name"], "Incomplete identity · owner")
            self.assertEqual(old["role_at_event"], "superadmin")
            self.assertEqual(int(old["user_id"]), int(self.owner_id))
        finally:
            db.close()
        forged = self.client.put(
            f"/api/users/{peter['id']}",
            headers=mary_headers,
            json={"display_name": "Mary Wanjiku", "first_name": "Peter", "middle_name": "", "surname": "Kamau"},
        )
        self.assertEqual(forged.status_code, 200, forged.get_json())
        db = self.ac._db()
        try:
            shown = db.execute("SELECT display_name FROM users WHERE id=?", (peter["id"],)).fetchone()["display_name"]
        finally:
            db.close()
        self.assertEqual(shown, "Peter Kamau")
        self.assertNotEqual(mary_headers["Authorization"], peter_headers["Authorization"])

    def test_missing_names_duplicate_username_and_self_promotion_are_refused(self):
        headers, _user = self._login("owner", "owner-pass")
        missing = self.client.post("/api/users", headers=headers, json={
            "username": "no.name", "password": "secret-1", "role": "cashier",
            "first_name": "Amina",
        })
        self.assertEqual(missing.status_code, 400, missing.get_json())
        generic = self.client.post("/api/users", headers=headers, json={
            "username": "cashier2", "password": "secret-1", "role": "cashier",
            "first_name": "Cashier", "surname": "2",
        })
        self.assertEqual(generic.status_code, 400, generic.get_json())
        first = self.client.post("/api/users", headers=headers, json={
            "username": "amina.k", "password": "secret-1", "role": "cashier",
            "first_name": "Amina", "surname": "Kimani",
        })
        self.assertEqual(first.status_code, 200, first.get_json())
        duplicate = self.client.post("/api/users", headers=headers, json={
            "username": "Amina.K", "password": "secret-1", "role": "manager",
            "first_name": "Amina", "surname": "Other",
        })
        self.assertEqual(duplicate.status_code, 400, duplicate.get_json())
        admin_headers, admin = self._login("shop-admin", "admin-pass")
        takeover = self.client.put(
            f"/api/users/{admin['id']}",
            headers=admin_headers,
            json={"role": "superadmin", "current_password": "admin-pass"},
        )
        self.assertEqual(takeover.status_code, 403, takeover.get_json())

    def test_last_superadmin_session_and_recovery(self):
        headers, owner = self._login("owner", "owner-pass")
        created = self.client.post("/api/users", headers=headers, json={
            "username": "jane.w", "password": "jane-pass", "role": "cashier",
            "first_name": "Jane", "surname": "Wanjiku",
        })
        jane_id = created.get_json()["id"]
        jane_headers, _jane = self._login("jane.w", "jane-pass")
        blocked = self.client.put(
            f"/api/users/{owner['id']}",
            headers=headers,
            json={"is_active": 0, "current_password": "owner-pass"},
        )
        self.assertEqual(blocked.status_code, 400, blocked.get_json())
        self.assertIn("one active Super Admin", blocked.get_json()["error"])
        promoted = self.client.put(
            f"/api/users/{jane_id}",
            headers=headers,
            json={"role": "superadmin", "current_password": "owner-pass"},
        )
        self.assertEqual(promoted.status_code, 200, promoted.get_json())
        ended = self.client.get("/api/auth/me", headers=jane_headers)
        self.assertEqual(ended.status_code, 401, ended.get_json())
        jane_headers, _jane = self._login("jane.w", "jane-pass")
        demoted = self.client.put(
            f"/api/users/{owner['id']}",
            headers=jane_headers,
            json={"role": "admin", "current_password": "jane-pass"},
        )
        self.assertEqual(demoted.status_code, 200, demoted.get_json())
        still = self.client.put(
            f"/api/users/{jane_id}",
            headers=jane_headers,
            json={"role": "cashier", "current_password": "jane-pass"},
        )
        self.assertEqual(still.status_code, 400, still.get_json())
        self.assertIn("one active Super Admin", still.get_json()["error"])
        db = self.ac._db()
        db.execute("UPDATE users SET is_active=0 WHERE role='superadmin'")
        db.commit()
        db.close()
        remote = self.client.post("/api/auth/recover-superadmin", json={
            "username": "recovery.person", "password": "recover-pass",
            "first_name": "Recovery", "surname": "Owner",
        }, environ_overrides={"REMOTE_ADDR": "10.1.1.1"})
        self.assertEqual(remote.status_code, 403, remote.get_json())
        local = self.client.post("/api/auth/recover-superadmin", json={
            "username": "recovery.person", "password": "recover-pass",
            "first_name": "Recovery", "surname": "Owner",
        })
        self.assertEqual(local.status_code, 200, local.get_json())
        self.assertEqual(local.get_json()["display_name"], "Recovery Owner")
        again = self.client.post("/api/auth/recover-superadmin", json={
            "username": "second.recovery", "password": "recover-pass",
            "first_name": "Second", "surname": "Owner",
        })
        self.assertEqual(again.status_code, 400, again.get_json())

    def test_client_actor_field_does_not_replace_the_session(self):
        headers, owner = self._login("owner", "owner-pass")
        named = self.client.put(
            f"/api/users/{owner['id']}",
            headers=headers,
            json={
                "first_name": "Eunice",
                "surname": "Akinyi",
                "actor": "Mary Wanjiku",
                "user_id": 999,
            },
        )
        self.assertEqual(named.status_code, 200, named.get_json())
        db = self.ac._db()
        try:
            event = db.execute(
                "SELECT user_id, actor_display_name, details FROM audit_log "
                "WHERE action='IDENTITY_CHANGE' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            note = json.loads(event["details"])
        finally:
            db.close()
        self.assertEqual(int(event["user_id"]), int(owner["id"]))
        self.assertEqual(note["after"]["display_name"], "Eunice Akinyi")
        self.assertEqual(note["source"], "web")
        self.assertNotIn("Mary Wanjiku", event["actor_display_name"])
