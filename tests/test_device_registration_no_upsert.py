"""Device registration must not depend on an on_conflict key the live table lacks.

The live devices table has no unique key on (business_id, device_id). Every
upsert with on_conflict=business_id,device_id was refused with 400 (42P10):
the touch after each cloud backup, and every brand-new till registering with
the Portal, so a new till never got an org link and its Portal sync never
started. Reproduced on a local copy of the production schema on 8 Dec 2026.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _response(status=200, body=None):
    r = MagicMock()
    r.status_code = status
    r.content = b"x" if body is not None else b""
    r.json.return_value = body
    r.text = str(body)
    return r


class TillTouch(unittest.TestCase):
    def _client(self):
        from backend.cloud_backup.supabase_client import SupabaseClient
        client = SupabaseClient({"supabase_url": "https://qa.invalid", "anon_key": "anon"})
        session = MagicMock()
        client.__dict__["_http"] = session
        session._abandoned = False
        return client, session

    def test_existing_row_is_patched_and_never_reactivated(self):
        client, session = self._client()
        session.patch.return_value = _response(200, [{"id": "d1", "is_active": False}])
        with patch.object(type(client), "access_token", lambda self: "tok"):
            out = client.register_device("biz-1", "MBT-PC-AAAA", hostname="till", mbt_version="3.1.104")
        self.assertEqual(out[0]["id"], "d1")
        session.post.assert_not_called()
        url = session.patch.call_args.args[0]
        self.assertIn("business_id=eq.biz-1", url)
        self.assertIn("device_id=eq.MBT-PC-AAAA", url)
        self.assertNotIn("is_active", session.patch.call_args.kwargs["json"])

    def test_missing_row_is_inserted_without_on_conflict(self):
        client, session = self._client()
        session.patch.return_value = _response(200, [])
        session.post.return_value = _response(201, [{"id": "d2"}])
        with patch.object(type(client), "access_token", lambda self: "tok"):
            client.register_device("biz-1", "MBT-PC-NEW1")
        url = session.post.call_args.args[0]
        self.assertNotIn("on_conflict", url)
        self.assertNotIn("merge-duplicates", session.post.call_args.kwargs["headers"].get("Prefer", ""))


class PortalRegistration(unittest.TestCase):
    def setUp(self):
        import backend.cloud.platform_service as ps
        self.ps = ps
        self.calls = []
        self._patches = [
            patch.object(ps, "_log_device_event", lambda *a, **k: None),
            patch.object(ps, "service_update", side_effect=lambda t, q, p: self.calls.append(("update", t, q, p))),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()

    def _select(self, legacy):
        def fake(table, query):
            if "org_id=eq." in query:
                return []
            if "business_id=eq." in query:
                return [legacy] if legacy else []
            return []
        return fake

    def test_legacy_row_without_org_is_linked_not_duplicated(self):
        legacy = {"id": "dev-legacy", "org_id": None, "approval_status": "pending", "is_active": True}
        with patch.object(self.ps, "service_select", side_effect=self._select(legacy)), \
                patch.object(self.ps, "service_insert") as insert:
            row = self.ps.register_or_refresh_device(
                "org-a", device_id="MBT-PC-LEGACY", business_id="biz-a", actor_user_id="owner-a",
            )
        insert.assert_not_called()
        self.assertEqual(row["org_id"], "org-a")
        self.assertEqual(row["approval_status"], "approved")
        self.assertEqual(self.calls[0][2], "id=eq.dev-legacy")

    def test_revoked_legacy_row_stays_revoked(self):
        legacy = {"id": "dev-legacy", "org_id": None, "approval_status": "rejected",
                  "is_active": False, "rejected_at": "2026-12-01T00:00:00Z"}
        with patch.object(self.ps, "service_select", side_effect=self._select(legacy)), \
                patch.object(self.ps, "service_insert") as insert:
            row = self.ps.register_or_refresh_device(
                "org-a", device_id="MBT-PC-LEGACY", business_id="biz-a", actor_user_id="owner-a",
            )
        insert.assert_not_called()
        self.assertNotEqual(row.get("approval_status"), "approved")
        self.assertNotIn("approval_status", self.calls[0][3])

    def test_row_of_another_org_is_not_taken_over(self):
        other = {"id": "dev-other", "org_id": "org-b", "approval_status": "approved", "is_active": True}
        with patch.object(self.ps, "service_select", side_effect=self._select(other)), \
                patch.object(self.ps, "service_insert", return_value={"id": "dev-new", "approval_status": "approved"}) as insert:
            self.ps.register_or_refresh_device(
                "org-a", device_id="MBT-PC-X", business_id="biz-a", actor_user_id="owner-a",
            )
        self.assertFalse(any(call[2] == "id=eq.dev-other" for call in self.calls))
        insert.assert_called_once()

    def test_brand_new_device_is_a_plain_insert(self):
        with patch.object(self.ps, "service_select", side_effect=self._select(None)), \
                patch.object(self.ps, "service_insert", return_value={"id": "dev-new", "approval_status": "approved"}) as insert:
            self.ps.register_or_refresh_device(
                "org-a", device_id="MBT-PC-NEW", business_id="biz-a", actor_user_id="owner-a",
            )
        self.assertEqual(insert.call_args.args[0], "devices")
        self.assertNotIn("on_conflict", insert.call_args.kwargs)
        self.assertFalse(insert.call_args.kwargs.get("upsert"))


class SilentStallIsReported(unittest.TestCase):
    def test_unlinked_till_with_queued_changes_says_why(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "s.db")
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE sync_outbox (id INTEGER PRIMARY KEY, event_id TEXT, entity_type TEXT, "
                     "row_id TEXT, operation TEXT, processed_at TEXT, last_error TEXT, attempts INTEGER DEFAULT 0, "
                     "available_at TEXT DEFAULT CURRENT_TIMESTAMP, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        conn.execute("INSERT INTO sync_outbox (event_id, entity_type, row_id, operation) VALUES ('e1','sale','1','upsert')")
        conn.commit()
        conn.close()
        import backend.cloud_backup.sync_manager as sm
        mgr = sm.SyncManager.__new__(sm.SyncManager)
        mgr._last_status = "idle"
        mgr._last_error = ""
        with patch.object(sm, "get_db_path", return_value=db), \
                patch.object(sm, "load_identity", return_value={"access_token": "tok", "org_id": ""}), \
                patch.object(sm, "get_or_create_device_id", return_value="MBT-PC-AAAA"):
            self.assertEqual(mgr.flush_entity_outbox(), 0)
            self.assertEqual(sm._pending_outbox_count(), 1)
        self.assertIn("not linked to a Portal organisation", mgr._last_status)
        self.assertIn("1 change", mgr._last_status)


if __name__ == "__main__":
    unittest.main()
