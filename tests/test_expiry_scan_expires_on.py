"""The expiry scan reads the column receiving writes: cost_layers.expires_on.

Regression (Dec 2026 release check): the Issues scan read cost_layers.expiry_date
only. Receiving stores a batch's expiry in expires_on, so an expired batch
recorded through receiving never raised BATCH-EXPIRED, and an expired older
batch was still counted as stock the newer batch skipped (FIFO-SKIPPED).
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class ExpiryScanExpiresOnTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self.tmp.name, "expiry.db")
        for key in ("MBT_DATA_ROOT", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA"):
            os.environ[key] = self.tmp.name
        os.environ["MBT_TEST_INSTANCE"] = "1"
        self.patches = [
            patch("mbt_paths.get_db_path", return_value=self.db_path),
            patch("desktop.utils.api_client.get_db_path", return_value=self.db_path),
        ]
        for item in self.patches:
            item.start()
        import desktop.utils.api_client as ac
        from desktop.utils.stock_layers import ensure_cost_layers
        ac._SCHEMA_READY = False
        ac._SCHEMA_READY_PATH = None
        self.ac = ac
        self.db = ac._db()
        ensure_cost_layers(self.db)
        self.db.execute(
            "INSERT INTO products (id,name,sku,price,cost_price,stock,unit,is_active) "
            "VALUES (1,'QA Milk',NULL,100,60,30,'l',1)"
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()
        for item in self.patches:
            item.stop()
        self.tmp.cleanup()

    def _layer(self, lid, qty, cost, expires_on):
        self.db.execute(
            "INSERT INTO cost_layers (id, product_id, source_type, source_id, original_qty, remaining_qty, "
            "unit_cost, expires_on) VALUES (?,1,'receipt',?,?,?,?,?)",
            (lid, f"r{lid}", qty, qty, cost, expires_on),
        )

    def _codes(self):
        from desktop.utils.business_issues import list_issues, scan
        scan(self.db, "owner")
        admin = {"id": 1, "username": "owner", "role": "superadmin",
                 "permission_grants": [], "permission_denials": []}
        return {(i["rule_code"], str(i["entity_id"])) for i in list_issues(self.db, admin)}

    def test_schema_receiving_uses_expires_on(self):
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(cost_layers)")}
        self.assertIn("expires_on", cols)

    def test_expired_batch_written_by_receiving_is_found(self):
        from desktop.utils.shop_time import shop_today
        today = shop_today()
        self._layer(1, 10, 60, (today - timedelta(days=5)).isoformat())
        self._layer(2, 20, 60, (today + timedelta(days=3)).isoformat())
        self._layer(3, 20, 60, (today + timedelta(days=60)).isoformat())
        self.db.commit()
        codes = self._codes()
        self.assertIn(("BATCH-EXPIRED", "1"), codes)
        self.assertIn(("BATCH-NEAR-EXPIRY", "2"), codes)
        self.assertNotIn(("BATCH-EXPIRED", "3"), codes)
        self.assertNotIn(("BATCH-NEAR-EXPIRY", "3"), codes)

    def test_expired_older_batch_is_not_a_fifo_skip(self):
        from desktop.utils.shop_time import shop_today
        today = shop_today()
        self._layer(1, 5, 50, (today - timedelta(days=2)).isoformat())
        self._layer(2, 5, 70, None)
        self.db.execute(
            "INSERT INTO sales (id, receipt_number, total, amount_paid, status) VALUES (1,'R1',100,100,'completed')"
        )
        self.db.execute(
            "INSERT INTO cost_layer_uses (layer_id, product_id, sale_id, quantity, unit_cost, reversed) "
            "VALUES (2,1,1,2,70,0)"
        )
        self.db.commit()
        codes = self._codes()
        self.assertNotIn("FIFO-SKIPPED", {code for code, _ in codes})


if __name__ == "__main__":
    unittest.main()
