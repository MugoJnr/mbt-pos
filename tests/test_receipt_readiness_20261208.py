"""Go-live receipt checks found with a virtual printer on 8 Dec 2026.

* Every sale receipt printed "Subtotal: 0.00" because the document never
  carried the saved subtotal.
* A long receipt footer was cut at the paper edge.
* A return printed as a normal RECEIPT with "Amount paid -230" and "Paid".
* The receipt number barcode was sent at the printer's default bar width,
  which is wider than 58mm and 80mm paper.
* The saved PDF ran off the right edge on 80mm and 58mm.
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

FOOTER = "Thank you. Goods once sold are not returnable without receipt."


class ReceiptReadiness(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db_path = os.path.join(self._tmpdir.name, "receipts.db")
        self._patches = [
            patch("mbt_paths.get_db_path", return_value=self._db_path),
            patch("desktop.utils.api_client.get_db_path", return_value=self._db_path),
        ]
        for p in self._patches:
            p.start()
        import desktop.utils.api_client as ac
        ac._SCHEMA_READY = False
        self.ac = ac
        self.api = ac.APIClient()
        self.api._role = "superadmin"
        self.api._username = "admin"
        db = ac._db()
        row = db.execute("SELECT id FROM users WHERE username='admin'").fetchone()
        if row:
            self.api._user_id = int(row["id"])
            db.execute("UPDATE users SET role='superadmin' WHERE id=?", (self.api._user_id,))
        else:
            db.execute("INSERT INTO users (username, password_hash, role) VALUES ('admin','x:y','superadmin')")
            self.api._user_id = int(db.execute("SELECT last_insert_rowid()").fetchone()[0])
        db.execute(
            "INSERT INTO products (name, sku, price, cost_price, stock, min_stock) VALUES (?,?,?,?,?,?)",
            ("Receipt Widget", "RCW1", 230.0, 180.0, 50, 5),
        )
        for key, value in (("shop_name", "Receipt Test Shop"), ("receipt_footer", FOOTER)):
            db.execute("DELETE FROM system_settings WHERE key=?", (key,))
            db.execute("INSERT INTO system_settings (key, value) VALUES (?,?)", (key, value))
        db.commit()
        db.close()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmpdir.cleanup()
        self.ac._SCHEMA_READY = False

    def _sale(self):
        created = self.api.create_sale({
            "items": [{"product_id": 1, "product_name": "Receipt Widget", "sku": "RCW1",
                       "quantity": 2, "unit_price": 230.0, "discount": 0, "total": 460.0}],
            "subtotal": 460, "discount": 10, "tax": 0, "total": 450,
            "payment_method": "Cash", "amount_paid": 500, "change_amount": 50,
        })
        self.assertTrue(created.get("success"), created)
        return created

    def _doc(self, sale_id, paper="80"):
        from printing.sale_documents import build_sale_document
        db = self.ac._db()
        try:
            db.execute("DELETE FROM system_settings WHERE key='paper_size'")
            db.execute("INSERT INTO system_settings (key, value) VALUES ('paper_size', ?)", (paper,))
            db.commit()
            return build_sale_document(db, int(sale_id))
        finally:
            db.close()

    def test_receipt_shows_the_saved_subtotal(self):
        doc = self._doc(self._sale()["sale_id"])
        self.assertEqual(doc["subtotal"], 460.0)
        subtotal = [line for line in doc["lines"] if line.startswith("Subtotal:")]
        self.assertEqual(len(subtotal), 1)
        self.assertNotIn("0.00", subtotal[0].replace("450.00", "").replace("460.00", ""))
        self.assertTrue(subtotal[0].rstrip().endswith("450.00"), subtotal[0])
        self.assertIn("Subtotal 460.00", doc["html"])

    def test_long_footer_wraps_on_both_paper_sizes(self):
        sale_id = self._sale()["sale_id"]
        for paper, width in (("80", 48), ("58", 32)):
            doc = self._doc(sale_id, paper)
            self.assertTrue(all(len(line) <= width for line in doc["lines"]), paper)
            joined = " ".join(line.strip() for line in doc["lines"][-3:])
            self.assertIn("without receipt.", joined, paper)

    def test_return_prints_as_a_refund(self):
        sale = self._sale()
        lookup = self.api.get_sale_for_return(sale["receipt_number"])
        self.assertTrue(lookup.get("success"), lookup)
        line = lookup["items"][0]
        ret = self.api.return_sale(int(sale["sale_id"]), [{"sale_item_id": line["id"], "id": line["id"], "quantity": 1}],
                                   "test return", refund_method="cash")
        self.assertTrue(ret.get("success"), ret)
        doc = self._doc(ret.get("return_sale_id") or ret.get("sale_id"))
        text = doc["text"]
        self.assertIn("RETURN / REFUND", text)
        self.assertIn(sale["receipt_number"], text)
        self.assertRegex(text, r"Refunded:\s+\d")
        self.assertNotIn("Amount paid:", text)
        self.assertIn("Refunded", doc["payment_status"])
        self.assertNotIn("BALANCE DUE", text)

    def test_voided_reprint_does_not_say_paid(self):
        sale = self._sale()
        voided = self.api.void_sale(int(sale["sale_id"]), "test void")
        self.assertTrue(voided.get("success"), voided)
        doc = self._doc(sale["sale_id"])
        self.assertTrue(doc["text"].lstrip().startswith("VOIDED"))
        self.assertRegex(doc["text"], r"Status:\s+Voided")
        self.assertNotRegex(doc["text"], r"Status:\s+Paid")

    def test_receipt_barcode_width_fits_the_paper(self):
        from printing.printer_engine import text_to_escpos
        for paper, dots in (("80", 576), ("58", 384)):
            data = text_to_escpos("x", reference="RCP-20261208-0001", paper=paper)
            found = re.search(rb"\x1dw(.)", data, re.S)
            self.assertIsNotNone(found, paper)
            module = found.group(1)[0]
            self.assertGreaterEqual(module, 1)
            self.assertLessEqual((17 + 2) * 16 * module, dots, paper)
            self.assertIn(b"\x1dk\x04RCP-20261208-0001\x00", data)
            self.assertTrue(data.endswith(b"\x1dV\x01"))

    def test_saved_pdf_fits_the_page(self):
        from printing.sale_documents import lines_to_pdf
        for paper, width, cols in (("80", 226, 48), ("58", 164, 32)):
            pdf = lines_to_pdf(["=" * cols, "Total:" + " " * (cols - 14) + "1,194.80"], paper)
            size = float(re.search(rb"/F1 ([0-9.]+) Tf", pdf).group(1))
            margin = float(re.search(rb"1 0 0 1 ([0-9.]+) ", pdf).group(1))
            self.assertLessEqual(margin + 0.6 * size * cols, width - margin + 0.01, paper)
            self.assertIn(f"/MediaBox [0 0 {width} ".encode(), pdf)


if __name__ == "__main__":
    unittest.main()
