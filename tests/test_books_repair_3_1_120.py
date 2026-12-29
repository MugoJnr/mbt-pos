"""Books repairs for sales with no journal, misdated cost corrections, and backups (3.1.120).

Disposable shop only. The seed looks like a till whose journals started late:
October and November sales with no sale journal, some lines costed later with
a December cost-correction journal, voids, credit, cloud and rotated backups,
and a closed month.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from datetime import date
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TABS = '["dashboard","sales","receipts","consumption","inventory","reports"]'
PIN = "135790"
TODAY = date.today().isoformat()
OCT = "2026-10-15"
NOV = "2026-11-05"
NOV_LATE = "2026-11-12"
DEC_WRONG = "2026-12-22"


class _Shop(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db_path = os.path.join(self._tmp.name, "shop.db")
        self._env = patch.dict(os.environ, {
            "MBT_DATA_ROOT": self._tmp.name,
            "APPDATA": os.path.join(self._tmp.name, "roaming"),
            "LOCALAPPDATA": os.path.join(self._tmp.name, "local"),
            "PROGRAMDATA": os.path.join(self._tmp.name, "programdata"),
            "MBT_TEST_INSTANCE": "1",
        })
        self._env.start()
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
        for name, role in (("owner", "superadmin"), ("mercy", "cashier"), ("mgr", "manager"), ("ada", "admin")):
            db.execute(
                "INSERT INTO users (username, password_hash, role, full_name, is_active, tab_permissions) "
                "VALUES (?,?,?,?,1,?)",
                (name, ac._hash_pw(name + "-pass"), role, name.title(), TABS),
            )
        from desktop.utils.security import _pin_hash
        db.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES ('superadmin_pin_hash', ?)",
                   (_pin_hash(PIN),))
        db.commit()
        self.ids = {r["username"]: r["id"] for r in db.execute("SELECT id, username FROM users")}
        db.close()
        import backend.app as appmod
        appmod.DB_PATH = self._db_path
        self.client = appmod.app.test_client()
        self.owner = self._api("owner")
        self.admin = self._api("ada")

    def tearDown(self):
        for item in self._patches:
            item.stop()
        self._env.stop()
        self._tmp.cleanup()
        self.ac._SCHEMA_READY = False

    def _api(self, name):
        api = self.ac.APIClient()
        api._user_id = self.ids[name]
        api._username = name
        api._role = {"owner": "superadmin", "mercy": "cashier", "mgr": "manager", "ada": "admin"}[name]
        return api

    def _login(self, name):
        r = self.client.post("/api/auth/login", json={"username": name, "password": name + "-pass"})
        self.assertEqual(r.status_code, 200, r.get_json())
        return {"Authorization": "Bearer " + r.get_json()["token"]}

    def q(self, sql, *args):
        db = self.ac._db()
        try:
            return [dict(r) for r in db.execute(sql, args).fetchall()]
        finally:
            db.close()

    def stock_map(self):
        return {row["id"]: float(row["stock"]) for row in self.q("SELECT id, stock FROM products")}

    def fifo_map(self):
        return [
            (row["id"], row["product_id"], float(row["remaining_qty"]), float(row["unit_cost"]), row["source_type"])
            for row in self.q("SELECT id, product_id, remaining_qty, unit_cost, source_type FROM cost_layers ORDER BY id")
        ]

    def sale_totals(self):
        return {
            row["id"]: (float(row["total"]), row["status"], row["sale_date"])
            for row in self.q("SELECT id, total, status, sale_date FROM sales")
        }

    def trial_balanced(self):
        from desktop.utils.accounting_engine import trial_balance
        db = self.ac._db()
        try:
            tb = trial_balance(db, TODAY)
        finally:
            db.close()
        self.assertEqual(round(float(tb["total_debit"]), 2), round(float(tb["total_credit"]), 2))
        self.assertTrue(tb.get("balanced"))
        return tb

    def pnl(self, start, end):
        from desktop.utils.accounting_engine import profit_and_loss
        db = self.ac._db()
        try:
            return profit_and_loss(db, start, end)
        finally:
            db.close()

    def cogs_5000(self):
        row = self.q(
            """SELECT COALESCE(SUM(l.debit - l.credit),0) AS n
               FROM journal_lines l JOIN journal_entries j ON j.id=l.journal_id
               WHERE l.account_code='5000' AND j.status='posted' AND j.deleted_at IS NULL"""
        )[0]
        return round(float(row["n"] or 0), 2)

    def product(self, name, price, cost, stock):
        made = self.owner.create_product({
            "name": name, "sku": name[:10].upper().replace(" ", ""), "price": price,
            "cost_price": cost, "stock": stock, "unit": "pcs",
        })
        self.assertTrue(made.get("success"), made)
        return made["id"]

    def sell(self, pid, qty, price, token, day, method="Cash", paid=None, customer_id=None):
        total = round(qty * price, 2)
        body = {
            "items": [{"product_id": pid, "quantity": qty, "unit_price": price}],
            "subtotal": total, "discount": 0, "tax": 0, "total": total,
            "payment_method": method, "amount_paid": total if paid is None else paid,
            "client_token": token, "sale_date": day,
        }
        if customer_id:
            body["customer_id"] = customer_id
        out = self.owner.create_sale(body)
        self.assertTrue(out.get("success"), out)
        return out

    def strip_sale_journals(self, sale_ids):
        db = self.ac._db()
        for sale_id in sale_ids:
            db.execute(
                "DELETE FROM journal_lines WHERE journal_id IN ("
                "SELECT id FROM journal_entries WHERE source_module='sales' "
                "AND (source_id=? OR source_id LIKE ?) AND entry_type IN ('sale','sale_unvoid'))",
                (str(sale_id), str(sale_id) + "#%"),
            )
            db.execute(
                "DELETE FROM journal_entries WHERE source_module='sales' "
                "AND (source_id=? OR source_id LIKE ?) AND entry_type IN ('sale','sale_unvoid')",
                (str(sale_id), str(sale_id) + "#%"),
            )
        db.commit()
        db.close()

    def seed_edmus(self):
        rice = self.product("Edmus Rice", 100, 40, 80)
        beans = self.product("Edmus Beans", 80, 30, 80)
        sugar = self.product("Edmus Sugar", 50, 0, 40)
        oct_cash = self.sell(rice, 2, 100, "oct-cash", OCT)
        nov_cash = self.sell(beans, 3, 80, "nov-cash", NOV)
        late = self.sell(rice, 1, 100, "nov-late", NOV_LATE)
        voided = self.sell(beans, 1, 80, "void-me", OCT)
        self.owner.void_sale(voided["sale_id"], "wrong item")
        customer = self.owner.create_customer({"name": "Amina Credit", "phone": "0700000000"})
        cid = customer.get("id") or customer.get("customer_id")
        credit = self.sell(rice, 1, 100, "credit-1", NOV, method="Credit Sale", paid=0, customer_id=cid)
        uncosted = self.sell(sugar, 2, 50, "sugar-oct", OCT)
        db = self.ac._db()
        db.execute("UPDATE products SET cost_price=20 WHERE id=?", (sugar,))
        db.commit()
        db.close()
        filled = self.owner.apply_product_cost_backfill(sugar)
        self.assertTrue(filled.get("success"), filled)
        db = self.ac._db()
        db.execute(
            "UPDATE journal_entries SET entry_date=? WHERE entry_type='cost_correction'",
            (DEC_WRONG,),
        )
        db.commit()
        db.close()
        missing = [oct_cash["sale_id"], nov_cash["sale_id"], late["sale_id"], credit["sale_id"], uncosted["sale_id"]]
        self.strip_sale_journals(missing)
        db = self.ac._db()
        db.execute(
            """CREATE TABLE IF NOT EXISTS cc_backup_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT, status TEXT, reason TEXT, path TEXT,
                size_bytes INTEGER, detail TEXT, created_at TEXT)"""
        )
        db.execute(
            "INSERT INTO cc_backup_history (status, reason, path, size_bytes, detail) VALUES (?,?,?,?,?)",
            ("ok", "cloud", "org/shop/backup-2026-10-01.mbtenc", 4096, "cloud"),
        )
        db.execute(
            "INSERT INTO cc_backup_history (status, reason, path, size_bytes, detail) VALUES (?,?,?,?,?)",
            ("ok", "local", os.path.join(self._tmp.name, "gone", "MBT_POS_DB_local_20260101_000000.zip"), 100, "old"),
        )
        current = os.path.join(self._tmp.name, "MBT_POS_DB_local_now.zip")
        with open(current, "wb") as handle:
            handle.write(b"zip-bytes")
        db.execute(
            "INSERT INTO cc_backup_history (status, reason, path, size_bytes, detail) VALUES (?,?,?,?,?)",
            ("ok", "local", current, 9, "current"),
        )
        db.execute(
            "INSERT INTO cc_backup_history (status, reason, path, size_bytes, detail) VALUES (?,?,?,?,?)",
            ("ok", "legacy", "", 0, "empty"),
        )
        missing_now = os.path.join(self._tmp.name, "MBT_POS_DB_local_missing_now.zip")
        db.execute(
            "INSERT INTO cc_backup_history (status, reason, path, size_bytes, detail) VALUES (?,?,?,?,?)",
            ("ok", "local", missing_now, 50, "current-missing"),
        )
        db.execute(
            "INSERT INTO accounting_periods (name, start_date, end_date, status) VALUES (?,?,?,?)",
            ("Closed September", "2026-09-01", "2026-09-30", "closed"),
        )
        db.commit()
        db.close()
        closed_sale = self.sell(rice, 1, 100, "sep-closed", "2026-09-20")
        self.strip_sale_journals([closed_sale["sale_id"]])
        return {
            "rice": rice, "beans": beans, "sugar": sugar,
            "oct": oct_cash["sale_id"], "nov": nov_cash["sale_id"],
            "late": late["sale_id"], "voided": voided["sale_id"],
            "credit": credit["sale_id"], "uncosted": uncosted["sale_id"],
            "closed": closed_sale["sale_id"],
            "current_backup": current,
        }


class BooksRepair(_Shop):
    def test_preview_apply_keeps_books_stock_and_fifo(self):
        seed = self.seed_edmus()
        stock_before = self.stock_map()
        fifo_before = self.fifo_map()
        totals_before = self.sale_totals()
        headers = self._login("owner")
        sales_preview = self.client.get("/api/finance/sale-journals/backfill", headers=headers).get_json()
        dates_preview = self.client.get("/api/finance/cost-corrections/redate", headers=headers).get_json()
        self.assertGreaterEqual(int(sales_preview["eligible_sales"]), 5)
        self.assertGreaterEqual(int(sales_preview["skipped_closed"]), 1)
        self.assertGreaterEqual(int(dates_preview["eligible_journals"]), 1)
        self.assertAlmostEqual(float(dates_preview["amount"]), 40.0, places=2)
        self.preview_before = {"sales": sales_preview, "dates": dates_preview}

        dated = self.client.post("/api/finance/cost-corrections/redate", headers=headers, json={}).get_json()
        self.assertTrue(dated.get("success"), dated)
        self.assertGreaterEqual(int(dated["moved"]), 1)
        self.trial_balanced()
        posted = self.client.post("/api/finance/sale-journals/backfill", headers=headers, json={}).get_json()
        self.assertTrue(posted.get("success"), posted)
        self.assertGreaterEqual(int(posted["posted"]), 5)
        self.trial_balanced()

        oct_pnl = self.pnl("2026-10-01", "2026-10-31")
        nov_pnl = self.pnl("2026-11-01", "2026-11-30")
        dec_pnl = self.pnl("2026-12-01", "2026-12-31")
        self.assertGreater(float(oct_pnl["total_income"]), 0)
        self.assertGreater(float(nov_pnl["total_income"]), 0)
        live_dec_corrections = self.q(
            "SELECT id FROM journal_entries WHERE entry_type='cost_correction' "
            "AND status='posted' AND deleted_at IS NULL AND reversed_by_id IS NULL "
            "AND entry_date LIKE '2026-12-%'"
        )
        self.assertEqual(live_dec_corrections, [])
        self.assertGreater(float(oct_pnl["total_cogs"]), 0)
        self.assertGreater(float(nov_pnl["total_cogs"]), 0)

        sugar_sale_cogs = self.q(
            """SELECT COALESCE(SUM(l.debit),0) AS n FROM journal_lines l
               JOIN journal_entries j ON j.id=l.journal_id
               WHERE l.account_code='5000' AND j.source_module='sales' AND j.source_id=?
                 AND j.entry_type='sale' AND j.reversed_by_id IS NULL""",
            str(seed["uncosted"]),
        )[0]["n"]
        self.assertAlmostEqual(float(sugar_sale_cogs), 0.0, places=2)

        recon_uses = self.q(
            """SELECT COALESCE(SUM(u.quantity * u.unit_cost),0) AS n
               FROM cost_layer_uses u JOIN cost_layers l ON l.id=u.layer_id
               WHERE l.source_type='reconciliation' AND COALESCE(u.reversed,0)=0"""
        )[0]["n"]
        sale_cogs = self.q(
            """SELECT COALESCE(SUM(l.debit),0) AS n FROM journal_lines l
               JOIN journal_entries j ON j.id=l.journal_id
               WHERE l.account_code='5000' AND j.entry_type='sale' AND j.status='posted'
                 AND j.deleted_at IS NULL AND j.reversed_by_id IS NULL"""
        )[0]["n"]
        correction_cogs = self.q(
            """SELECT COALESCE(SUM(l.debit),0) AS n FROM journal_lines l
               JOIN journal_entries j ON j.id=l.journal_id
               WHERE l.account_code='5000' AND j.entry_type='cost_correction' AND j.status='posted'
                 AND j.deleted_at IS NULL AND j.reversed_by_id IS NULL"""
        )[0]["n"]
        uses = self.q(
            "SELECT COALESCE(SUM(quantity * unit_cost),0) AS n FROM cost_layer_uses WHERE COALESCE(reversed,0)=0"
        )[0]["n"]
        closed_uses = self.q(
            "SELECT COALESCE(SUM(quantity * unit_cost),0) AS n FROM cost_layer_uses "
            "WHERE sale_id=? AND COALESCE(reversed,0)=0",
            seed["closed"],
        )[0]["n"]
        self.assertAlmostEqual(float(sale_cogs) + float(correction_cogs), float(uses) - float(closed_uses), places=2)
        self.assertAlmostEqual(float(correction_cogs), float(recon_uses), places=2)

        live_corrections = self.q(
            "SELECT entry_date FROM journal_entries WHERE entry_type='cost_correction' "
            "AND status='posted' AND deleted_at IS NULL AND reversed_by_id IS NULL"
        )
        self.assertTrue(live_corrections)
        self.assertTrue(all(row["entry_date"] == OCT for row in live_corrections))

        self.assertEqual(self.stock_map(), stock_before)
        self.assertEqual(self.fifo_map(), fifo_before)
        self.assertEqual(self.sale_totals(), totals_before)

        again_dates = self.client.post("/api/finance/cost-corrections/redate", headers=headers, json={}).get_json()
        again_sales = self.client.post("/api/finance/sale-journals/backfill", headers=headers, json={}).get_json()
        self.assertEqual(int(again_dates.get("moved") or 0), 0)
        self.assertEqual(int(again_sales.get("posted") or 0), 0)
        self.trial_balanced()
        after_sales = self.client.get("/api/finance/sale-journals/backfill", headers=headers).get_json()
        after_dates = self.client.get("/api/finance/cost-corrections/redate", headers=headers).get_json()
        self.assertEqual(int(after_sales["eligible_sales"]), 0)
        self.assertEqual(int(after_dates["eligible_journals"]), 0)
        self.preview_after = {"sales": after_sales, "dates": after_dates}

        closed_journal = self.q(
            "SELECT id FROM journal_entries WHERE source_module='sales' AND source_id=? AND entry_type='sale' "
            "AND reversed_by_id IS NULL",
            str(seed["closed"]),
        )
        self.assertEqual(closed_journal, [])

    def test_cogs_is_not_counted_twice_when_sale_journal_posts_after_correction(self):
        seed = self.seed_edmus()
        before = self.cogs_5000()
        headers = self._login("ada")
        posted = self.client.post("/api/finance/sale-journals/backfill", headers=headers, json={}).get_json()
        self.assertTrue(posted.get("success"), posted)
        after = self.cogs_5000()
        recon = float(self.q(
            """SELECT COALESCE(SUM(u.quantity * u.unit_cost),0) AS n
               FROM cost_layer_uses u JOIN cost_layers l ON l.id=u.layer_id
               WHERE u.sale_id=? AND l.source_type='reconciliation' AND COALESCE(u.reversed,0)=0""",
            seed["uncosted"],
        )[0]["n"])
        self.assertGreater(recon, 0)
        self.assertGreater(after, before)
        self.assertAlmostEqual(after, before + 250.0, places=2)
        sale_lines = self.q(
            """SELECT l.account_code, l.debit, l.credit FROM journal_lines l
               JOIN journal_entries j ON j.id=l.journal_id
               WHERE j.source_module='sales' AND j.source_id=? AND j.entry_type='sale'
                 AND j.reversed_by_id IS NULL""",
            str(seed["uncosted"]),
        )
        cogs_on_sale = sum(float(row["debit"] or 0) for row in sale_lines if row["account_code"] == "5000")
        self.assertAlmostEqual(cogs_on_sale, 0.0, places=2)
        self.trial_balanced()

    def test_honest_issue_count_is_not_capped_at_100(self):
        rice = self.product("Count Rice", 10, 4, 200)
        ids = []
        for i in range(105):
            sold = self.sell(rice, 1, 10, f"count-{i}", OCT)
            ids.append(sold["sale_id"])
        self.strip_sale_journals(ids)
        from desktop.utils.business_issues import list_issues, scan, summary
        db = self.ac._db()
        try:
            scan(db, "qa")
            items = [item for item in list_issues(db, {"role": "superadmin", "username": "owner"}, "open")
                     if item["rule_code"] == "ACCT-SALE-NO-JOURNAL"]
            counts = summary(db, {"role": "superadmin", "username": "owner"})
        finally:
            db.close()
        self.assertEqual(len(items), 105)
        self.assertGreaterEqual(counts["open"], 105)

    def test_permissions_and_single_issue_repair(self):
        seed = self.seed_edmus()
        denied_mgr = self.client.post("/api/finance/sale-journals/backfill", headers=self._login("mgr"), json={})
        denied_cash = self.client.post("/api/finance/cost-corrections/redate", headers=self._login("mercy"), json={})
        self.assertEqual(denied_mgr.status_code, 403)
        self.assertEqual(denied_cash.status_code, 403)
        from desktop.utils.business_issues import list_issues, scan
        from desktop.utils.issue_repairs import repair_issue
        db = self.ac._db()
        try:
            scan(db, "qa")
            issue = next(
                item for item in list_issues(db, {"role": "superadmin", "username": "owner"}, "open")
                if item["rule_code"] == "ACCT-SALE-NO-JOURNAL" and str(item["entity_id"]) == str(seed["oct"])
            )
            saved = repair_issue(db, {"role": "superadmin", "username": "owner", "id": self.ids["owner"]},
                                 issue["id"], {"confirm": True})
        finally:
            db.close()
        self.assertTrue(saved.get("success") or saved.get("resolved"), saved)
        live = self.q(
            "SELECT id FROM journal_entries WHERE source_module='sales' AND source_id=? AND entry_type='sale' "
            "AND reversed_by_id IS NULL",
            str(seed["oct"]),
        )
        self.assertTrue(live)
        self.trial_balanced()

    def test_backup_false_positives_and_real_missing_current(self):
        self.seed_edmus()
        from desktop.utils.business_issues import list_issues, scan
        from desktop.utils.issue_repairs import repair_issue
        db = self.ac._db()
        try:
            scan(db, "qa")
            issues = [item for item in list_issues(db, {"role": "superadmin", "username": "owner"}, "open")
                      if item["rule_code"] == "BACKUP-UNVERIFIED"]
            paths = [item["evidence"]["path"] for item in issues]
            self.assertFalse(any(str(path).endswith(".mbtenc") for path in paths), paths)
            self.assertFalse(any(path == "" for path in paths), paths)
            self.assertFalse(any("20260101" in str(path) for path in paths), paths)
            self.assertTrue(any("missing_now" in str(path) for path in paths), paths)
            cloud = db.execute("SELECT id, status FROM cc_backup_history WHERE path LIKE '%.mbtenc'").fetchone()
            from desktop.utils.business_issues import backup_repair_blocked
            self.assertTrue(backup_repair_blocked(db, int(cloud["id"])))
            still = db.execute("SELECT status FROM cc_backup_history WHERE id=?", (cloud["id"],)).fetchone()
            self.assertEqual(still["status"], "ok")
            missing = next(item for item in issues if "missing_now" in str(item["evidence"]["path"]))
            saved = repair_issue(
                db, {"role": "superadmin", "username": "owner", "id": self.ids["owner"]},
                missing["id"], {"confirm": True},
            )
            self.assertTrue(saved.get("resolved") or saved.get("success"), saved)
            rotated = db.execute(
                "SELECT status FROM cc_backup_history WHERE path LIKE '%20260101%'"
            ).fetchone()
            self.assertEqual(rotated["status"], "rotated")
        finally:
            db.close()

    def test_prune_marks_rotated_history(self):
        from backend.local_db_backup import KEEP_COUNT, _prune
        folder = os.path.join(self._tmp.name, "backups")
        os.makedirs(folder, exist_ok=True)
        db = self.ac._db()
        db.execute(
            """CREATE TABLE IF NOT EXISTS cc_backup_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT, status TEXT, reason TEXT, path TEXT,
                size_bytes INTEGER, detail TEXT, created_at TEXT)"""
        )
        paths = []
        for i in range(KEEP_COUNT + 2):
            path = os.path.join(folder, f"MBT_POS_DB_local_202601{i:02d}_000000.zip")
            with open(path, "wb") as handle:
                handle.write(b"x" * (i + 1))
            os.utime(path, (1_700_000_000 + i, 1_700_000_000 + i))
            db.execute(
                "INSERT INTO cc_backup_history (status, path, size_bytes) VALUES ('ok', ?, ?)",
                (path, i + 1),
            )
            paths.append(path)
        db.commit()
        db.close()
        with patch("mbt_paths.get_db_path", return_value=self._db_path):
            _prune(folder)
        left = [name for name in os.listdir(folder) if name.endswith(".zip")]
        self.assertEqual(len(left), KEEP_COUNT)
        rotated = self.q("SELECT status FROM cc_backup_history WHERE path=?", paths[0])
        self.assertEqual(rotated[0]["status"], "rotated")


class MainTillBooksRepair(_Shop):
    def setUp(self):
        super().setUp()
        from PyQt5.QtWidgets import QApplication
        self._app = QApplication.instance() or QApplication(["mbt-books-repair"])
        self._tabs = []

    def tearDown(self):
        for tab in self._tabs:
            try:
                tab.deleteLater()
            except RuntimeError:
                pass
        self._app.processEvents()
        super().tearDown()

    def test_till_issues_and_finance_run_both_books_actions(self):
        from PyQt5.QtWidgets import QDialog, QMessageBox, QPushButton
        from desktop.tabs.inventory_tab import InventoryTab
        from desktop.tabs.finance_tab import FinanceTab
        self.seed_edmus()
        user = dict(self.q("SELECT * FROM users WHERE id=?", self.ids["owner"])[0])
        inv = InventoryTab(self.owner, user, self._db_path, lambda: {})
        inv.refresh()
        inv.show()
        self._app.processEvents()
        self._tabs.append(inv)
        seen = []

        def fake_exec(dialog):
            buttons = [btn.text() for btn in dialog.findChildren(QPushButton)]
            seen.append(buttons)
            for label in ("Move cost corrections to the sale day", "Post missing sale journals"):
                if label in buttons:
                    next(btn for btn in dialog.findChildren(QPushButton) if btn.text() == label).click()
            return QDialog.Accepted

        from desktop.utils.qt_dispatch import install_ui_dispatcher
        install_ui_dispatcher()
        with patch.object(QDialog, "exec_", fake_exec), \
                patch.object(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes), \
                patch.object(QMessageBox, "information", lambda *a, **k: None):
            inv._open_issues()
            deadline = time.time() + 8
            preview = self.owner.sale_journal_backfill_preview()
            dates = self.owner.cost_correction_redate_preview()
            while time.time() < deadline and (
                int(preview.get("eligible_sales") or 0) or int(dates.get("eligible_journals") or 0)
            ):
                self._app.processEvents()
                time.sleep(0.05)
                preview = self.owner.sale_journal_backfill_preview()
                dates = self.owner.cost_correction_redate_preview()
            for _ in range(10):
                self._app.processEvents()
        self.assertTrue(seen, seen)
        self.assertIn("Post missing sale journals", seen[0])
        self.assertIn("Move cost corrections to the sale day", seen[0])
        self.assertEqual(int(preview.get("eligible_sales") or 0), 0)
        self.assertEqual(int(dates.get("eligible_journals") or 0), 0)
        self.trial_balanced()

        fin = FinanceTab(self.owner, user, self._db_path, lambda: {})
        self._tabs.append(fin)
        overview = fin._pages["overview"]
        overview.refresh()
        self.assertFalse(overview._sale_jnl_btn.isVisible() and overview._sale_jnl_btn.isEnabled()
                         and int(self.owner.sale_journal_backfill_preview().get("eligible_sales") or 0) > 0)
