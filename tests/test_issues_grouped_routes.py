"""The web endpoints behind the grouped Issues page, on the app's real database schema."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class IssuesGroupedRouteTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db_path = os.path.join(self._tmpdir.name, "issues.db")
        for key in ("MBT_DATA_ROOT", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA"):
            os.environ[key] = self._tmpdir.name
        os.environ["MBT_TEST_INSTANCE"] = "1"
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
        for name, password, role in (("owner", "owner-pass", "superadmin"), ("cashier", "cashier-pass", "cashier")):
            db.execute(
                "INSERT INTO users (username, password_hash, role, full_name, is_active) VALUES (?,?,?,?,1)",
                (name, ac._hash_pw(password), role, name.title()),
            )
        db.execute("INSERT INTO products (id, name, sku, price, cost_price, stock, unit) VALUES (1,'Ropes big','R1',140,40,9,'pcs')")
        for n in range(1, 4):
            db.execute(
                "INSERT INTO sales (id, receipt_number, total, amount_paid, status, sale_date, created_at) "
                "VALUES (?,?,?,?,'completed',date('now'),datetime('now'))",
                (n, f"RCP-{n}", 140 * n, 140 * n),
            )
            db.execute(
                "INSERT INTO sale_items (sale_id, product_id, product_name, quantity, unit_price, total) VALUES (?,1,'Ropes big',?,140,?)",
                (n, n, 140 * n),
            )
        db.commit()
        db.close()
        import backend.app as appmod
        appmod.DB_PATH = self._db_path
        self.client = appmod.app.test_client()
        self.owner = self._login("owner", "owner-pass")
        self.cashier = self._login("cashier", "cashier-pass")

    def tearDown(self):
        for item in self._patches:
            item.stop()
        self._tmpdir.cleanup()
        self.ac._SCHEMA_READY = False

    def _login(self, username, password):
        response = self.client.post("/api/auth/login", json={"username": username, "password": password})
        self.assertEqual(response.status_code, 200, response.get_json())
        return {"Authorization": f"Bearer {response.get_json()['token']}"}

    def test_page_data_is_one_row_per_product_and_fix_resolves_every_receipt(self):
        flat = self.client.get("/api/issues?status=open&scan=1", headers=self.owner).get_json()["issues"]
        self.assertEqual(len([i for i in flat if i["rule_code"] == "SALE-UNCOSTED"]), 3)
        grouped = self.client.get("/api/issues/grouped?status=open", headers=self.owner)
        self.assertEqual(grouped.status_code, 200, grouped.get_json())
        body = grouped.get_json()
        self.assertEqual(len(body["products"]), 1)
        row = body["products"][0]
        self.assertEqual((row["product_name"], row["receipt_count"]), ("Ropes big", 3))
        problem = row["problems"][0]
        self.assertEqual(problem["rule_code"], "SALE-UNCOSTED")
        self.assertEqual(len(problem["batch_groups"][0]["lines"]), 3)
        fix = self.client.post("/api/issues/product/1/repair", headers=self.owner, json={
            "rule_code": "SALE-UNCOSTED", "unit_cost": 55, "reason": "Invoice 77",
        })
        self.assertEqual(fix.status_code, 200, fix.get_json())
        self.assertEqual(len(fix.get_json()["applied"]), 3)
        self.assertEqual(fix.get_json()["resolved"], 3)
        after = self.client.get("/api/issues/grouped?status=open", headers=self.owner).get_json()
        self.assertEqual(after["products"], [])
        again = self.client.post("/api/issues/product/1/repair", headers=self.owner, json={
            "rule_code": "SALE-UNCOSTED", "unit_cost": 55, "reason": "Invoice 77",
        })
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.get_json()["applied"], [])
        db = self.ac._db()
        try:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM cost_layer_uses").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM cost_reconciliations").fetchone()[0], 3)
        finally:
            db.close()

    def test_cashier_cannot_see_or_fix(self):
        self.client.get("/api/issues?status=open&scan=1", headers=self.owner)
        seen = self.client.get("/api/issues/grouped?status=open", headers=self.cashier)
        self.assertIn(seen.status_code, (200, 403))
        if seen.status_code == 200:
            self.assertEqual(seen.get_json()["products"], [])
        fix = self.client.post("/api/issues/product/1/repair", headers=self.cashier, json={
            "rule_code": "SALE-UNCOSTED", "unit_cost": 55, "reason": "Invoice 77",
        })
        self.assertEqual(fix.status_code, 403)
        self.assertEqual(self.client.get("/api/issues/grouped").status_code, 401)
        self.assertEqual(self.client.post("/api/issues/product/1/repair", json={}).status_code, 401)

    def test_missing_problem_or_bad_input_is_a_clean_error(self):
        self.client.get("/api/issues?status=open&scan=1", headers=self.owner)
        none = self.client.post("/api/issues/product/1/repair", headers=self.owner, json={})
        self.assertEqual(none.status_code, 400)
        bad = self.client.post("/api/issues/product/1/repair", headers=self.owner, json={
            "rule_code": "SALE-UNCOSTED", "unit_cost": -4, "reason": "Invoice 77",
        })
        self.assertEqual(bad.status_code, 400)
        unknown = self.client.post("/api/issues/product/1/repair", headers=self.owner, json={"rule_code": "NOPE"})
        self.assertEqual(unknown.status_code, 404)

    def test_dismiss_and_snooze_return_200_with_the_saved_status(self):
        self.client.get("/api/issues?status=open&scan=1", headers=self.owner)
        issues = self.client.get("/api/issues?status=open", headers=self.owner).get_json()["issues"]
        self.assertGreaterEqual(len(issues), 2)
        dismissed = self.client.post(
            f"/api/issues/{issues[0]['id']}/dismiss",
            headers=self.owner,
            json={"reason": "Seasonal sample, price is intentional"},
        )
        self.assertEqual(dismissed.status_code, 200, dismissed.get_json())
        self.assertTrue(dismissed.get_json().get("success"))
        self.assertEqual(dismissed.get_json().get("status"), "dismissed")
        snoozed = self.client.post(
            f"/api/issues/{issues[1]['id']}/snooze",
            headers=self.owner,
            json={"reason": "Check again after the delivery", "days": 3},
        )
        self.assertEqual(snoozed.status_code, 200, snoozed.get_json())
        self.assertTrue(snoozed.get_json().get("success"))
        self.assertEqual(snoozed.get_json().get("status"), "snoozed")
        short = self.client.post(
            f"/api/issues/{issues[1]['id']}/dismiss",
            headers=self.owner,
            json={"reason": "no"},
        )
        self.assertEqual(short.status_code, 400, short.get_json())


if __name__ == "__main__":
    unittest.main()
