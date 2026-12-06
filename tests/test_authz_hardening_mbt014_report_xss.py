"""MBT-014 regression: stored/reflected XSS in the generated sales-report HTML.

Original attack: product, shop, cashier, payment and filter strings were put
into the HTML with no escaping (and the date query value was echoed), so
`<img src=x onerror=...>` ran when a manager opened the report.
"""
from __future__ import annotations

import re
import unittest
from datetime import date

from authz_support import AuthzBase

PAYLOAD = '<img src=x onerror=alert(1)>'
SCRIPT = '</script><script>alert(2)</script>'


class Mbt014ReportXss(AuthzBase):
    def setUp(self):
        super().setUp()
        db = self.ac._db()
        today = str(date.today())
        db.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('shop_name', ?)", ('Shop ' + PAYLOAD,))
        db.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('shop_address', ?)", (PAYLOAD,))
        db.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('shop_phone', ?)", (PAYLOAD,))
        db.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('currency_symbol', ?)", ('K"' + SCRIPT,))
        db.execute("INSERT INTO products (name, sku, price, cost_price, stock, min_stock, unit, is_active) "
                   "VALUES (?,?,?,?,?,?,?,1)", (PAYLOAD, 'XSS1', 10, 5, 1, 5, SCRIPT))
        db.execute("INSERT INTO sales (receipt_number, subtotal, total, payment_method, status, cashier_name, created_at) "
                   "VALUES (?,?,?,?,?,?,?)", (PAYLOAD, 100, 100, SCRIPT, 'completed', PAYLOAD, today + ' 10:00:00'))
        sid = db.execute("SELECT id FROM sales").fetchone()["id"]
        db.execute("INSERT INTO sale_items (sale_id, product_id, product_name, quantity, unit_price, total) "
                   "VALUES (?,?,?,?,?,?)", (sid, 1, PAYLOAD, 1, 100, 100))
        db.commit()
        db.close()
        self.today = today

    def _assert_inert(self, html):
        self.assertNotIn("<img src=x", html)
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("</script><script>", html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)

    def test_dashboard_report_escapes_every_value(self):
        r = self.client.get(f"/api/reports/html?date={self.today}", headers=self.login("manager"))
        self.assertEqual(r.status_code, 200, r.data[:300])
        html = r.get_data(as_text=True)
        self._assert_inert(html)
        # Only the one nonced script block and the SRI-pinned Chart.js may run.
        scripts = re.findall(r"<script\b[^>]*>", html)
        self.assertEqual(len(scripts), 2, scripts)
        self.assertTrue(all("nonce=" in x or "integrity=" in x for x in scripts), scripts)
        self.assertIn("Content-Security-Policy", html)

    def test_reflected_date_parameter_is_rejected(self):
        r = self.client.get('/api/reports/html?date=2026-01-01"><script>alert(1)</script>',
                            headers=self.login("manager"))
        self.assertEqual(r.status_code, 400)
        self.assertNotIn(b"<script>alert", r.data)

    def test_export_html_report_escapes_and_has_csp(self):
        r = self.client.get(
            f"/api/reports/export?format=html&start={self.today}&end={self.today}&cashier={PAYLOAD}",
            headers=self.login("manager"))
        self.assertEqual(r.status_code, 200, r.data[:300])
        html = r.get_data(as_text=True)
        self._assert_inert(html)
        csp = r.headers.get("Content-Security-Policy", "")
        self.assertIn("default-src 'none'", csp)
        self.assertNotIn("unsafe-inline'; ", csp.split("style-src")[0])  # scripts: nonce only
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")


if __name__ == "__main__":
    unittest.main()
