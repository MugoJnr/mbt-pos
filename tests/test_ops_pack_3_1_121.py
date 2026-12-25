"""3.1.121: remote updates, bulk products, backdate stock, health, restock, guards."""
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


class WindowsInstallTests(unittest.TestCase):
    def test_per_user_paths_and_silent_command(self):
        from backend.windows_install import (
            per_user_install_dir, silent_install_args, silent_install_command,
        )
        folder = per_user_install_dir(r'C:\Users\shop\AppData\Local')
        self.assertTrue(folder.replace('/', '\\').endswith(r'Programs\MugoByte\MBT POS'))
        self.assertEqual(silent_install_args(), ['/S'])
        cmd = silent_install_command(r'C:\Temp\MBT_POS_Setup.exe', folder)
        self.assertEqual(cmd[0], r'C:\Temp\MBT_POS_Setup.exe')
        self.assertEqual(cmd[1], '/S')
        self.assertTrue(cmd[2].startswith('/D='))
        self.assertIn('Programs', cmd[2])

    def test_installer_is_per_user_and_keeps_data_paths(self):
        nsi = open(os.path.join(ROOT, 'installer.nsi'), encoding='utf-8').read()
        self.assertIn('RequestExecutionLevel user', nsi)
        self.assertNotIn('RequestExecutionLevel admin', nsi)
        self.assertIn(r'$LOCALAPPDATA\Programs\MugoByte\MBT POS', nsi)
        self.assertIn(r'$ShopLocalAppData\MugoByte\MBT POS\data\mbt_pos.db', nsi)
        self.assertIn('resolve_shop_profile.ps1', nsi)
        self.assertIn('/S', open(os.path.join(ROOT, 'backend', 'updater.py'), encoding='utf-8').read())


class PriceGuardTests(unittest.TestCase):
    def test_zero_and_negative_margin_need_confirm(self):
        from backend.price_guard import confirm_required, price_warnings
        self.assertTrue(confirm_required(0, 10))
        self.assertTrue(confirm_required(8, 10))
        self.assertFalse(confirm_required(12, 10))
        codes = {item['code'] for item in price_warnings(0, 5)}
        self.assertIn('zero_selling_price', codes)


class RemoteUpdateAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        os.environ['MBT_DATA_ROOT'] = self.tmp.name
        os.environ['MBT_TEST_INSTANCE'] = '1'
        os.environ['MBT_TEST_ALLOW_UNACTIVATED_WRITES'] = '1'
        os.environ['MBT_UPDATE_FEED_JSON'] = json.dumps({
            'version': '9.9.9', 'notes': 'QA', 'compatible': True, 'download_url': '',
        })

    def _bind_db(self):
        import backend.app as appmod
        db_path = os.path.join(self.tmp.name, 'shop.db')
        os.makedirs(self.tmp.name, exist_ok=True)
        appmod.DB_PATH = db_path
        self._patches = [
            patch('mbt_paths.get_db_path', return_value=db_path),
            patch('desktop.utils.api_client.get_db_path', return_value=db_path),
        ]
        for item in self._patches:
            item.start()
        return db_path

    def tearDown(self):
        os.environ.pop('MBT_UPDATE_FEED_JSON', None)
        for item in getattr(self, '_patches', []):
            item.stop()
        self.tmp.cleanup()

    def _client(self):
        import desktop.utils.api_client as ac
        self._bind_db()
        ac._SCHEMA_READY = False
        db = ac._db()
        for username, password, role, name in (
            ('owner', 'owner-pass', 'superadmin', 'Owner'),
            ('admin', 'admin-pass', 'admin', 'Admin'),
            ('cashier', 'cashier-pass', 'cashier', 'Cashier'),
        ):
            db.execute(
                "INSERT OR REPLACE INTO users (username, password_hash, role, full_name, is_active) VALUES (?,?,?,?,1)",
                (username, ac._hash_pw(password), role, name),
            )
        db.commit()
        db.close()
        import backend.app as appmod
        self._bind_db()
        return appmod.app.test_client(), ac

    def _login(self, client, username, password):
        response = client.post('/api/auth/login', json={'username': username, 'password': password})
        self.assertEqual(response.status_code, 200, response.get_json())
        return {'Authorization': f"Bearer {response.get_json()['token']}"}

    def test_install_rejects_anonymous_and_cashier(self):
        client, _ac = self._client()
        denied = client.post('/api/updates/install', json={})
        self.assertIn(denied.status_code, (401, 403))
        cashier = self._login(client, 'cashier', 'cashier-pass')
        blocked = client.post('/api/updates/install', json={}, headers=cashier)
        self.assertEqual(blocked.status_code, 403)

    def test_admin_install_records_audit_and_waiting_state(self):
        from backend.remote_update import write_till_idle, read_request
        client, ac = self._client()
        admin = self._login(client, 'admin', 'admin-pass')
        write_till_idle(idle=False, reason='active_cart', cart_items=2)
        started = client.post('/api/updates/install', json={}, headers=admin)
        self.assertEqual(started.status_code, 200, started.get_json())
        self.assertTrue(started.get_json().get('success'))
        self.assertEqual(read_request().get('to_version'), '9.9.9')
        status = client.get('/api/updates/status', headers=admin)
        self.assertEqual(status.status_code, 200)
        body = status.get_json()
        self.assertTrue(body.get('can_install') or body.get('state') == 'available')
        self.assertIn(body.get('remote_update', {}).get('state'), ('requested', 'waiting_idle'))
        db = ac._db()
        row = db.execute(
            "SELECT action, details FROM audit_log WHERE action='REMOTE_UPDATE_REQUESTED'"
        ).fetchone()
        db.close()
        self.assertIsNotNone(row)
        self.assertIn('9.9.9', row['details'])

    def test_signature_and_checksum_still_required_for_unattended(self):
        from backend.updater import UpdateChecker
        uc = UpdateChecker('3.1.120')
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, 'MBT_POS_Setup_v9.9.9.exe')
            with open(path, 'wb') as handle:
                handle.write(b'z' * 2_000_000)
            uc._installer_path = path
            uc._pending_version = '9.9.9'
            uc._pending_checksum = ''
            with patch('backend.windows_install.install_requires_elevation', return_value=False), \
                 patch('backend.updater.can_attempt_auto_install', return_value=(True, '')), \
                 patch('backend.updater.is_safe_installer_path', return_value=True), \
                 patch('backend.updater.preflight_install', return_value={'ok': True, 'path': path}):
                can, reason = uc.can_unattended_install()
                self.assertFalse(can)
                self.assertEqual(reason, 'missing_checksum')


class BulkAndHealthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        os.environ['MBT_DATA_ROOT'] = self.tmp.name
        os.environ['MBT_TEST_INSTANCE'] = '1'
        os.environ['MBT_TEST_ALLOW_UNACTIVATED_WRITES'] = '1'

    def tearDown(self):
        for item in getattr(self, '_patches', []):
            item.stop()
        self.tmp.cleanup()

    def _shop(self):
        import desktop.utils.api_client as ac
        import backend.app as appmod
        db_path = os.path.join(self.tmp.name, 'shop.db')
        os.makedirs(self.tmp.name, exist_ok=True)
        appmod.DB_PATH = db_path
        self._patches = [
            patch('mbt_paths.get_db_path', return_value=db_path),
            patch('desktop.utils.api_client.get_db_path', return_value=db_path),
        ]
        for item in self._patches:
            item.start()
        ac._SCHEMA_READY = False
        db = ac._db()
        for username, password, role, name in (
            ('owner', 'owner-pass', 'superadmin', 'Owner'),
            ('cashier', 'cashier-pass', 'cashier', 'Cashier'),
        ):
            db.execute(
                "INSERT OR REPLACE INTO users (username, password_hash, role, full_name, is_active) VALUES (?,?,?,?,1)",
                (username, ac._hash_pw(password), role, name),
            )
        db.execute(
            "INSERT INTO products (name, sku, category, price, cost_price, stock, min_stock, is_active) "
            "VALUES ('Soap', 'SOAP121', 'Care', 0, 0, 1, 5, 1)"
        )
        db.commit()
        db.close()
        return appmod.app.test_client(), ac

    def _login(self, client, username, password):
        response = client.post('/api/auth/login', json={'username': username, 'password': password})
        self.assertEqual(response.status_code, 200, response.get_json())
        return {'Authorization': f"Bearer {response.get_json()['token']}"}

    def test_bulk_edit_is_admin_only_and_filters_missing_price(self):
        client, ac = self._shop()
        cashier = self._login(client, 'cashier', 'cashier-pass')
        denied = client.get('/api/products/bulk', headers=cashier)
        self.assertEqual(denied.status_code, 403)
        owner = self._login(client, 'owner', 'owner-pass')
        listed = client.get('/api/products/bulk?filter=missing_price', headers=owner)
        self.assertEqual(listed.status_code, 200, listed.get_json())
        products = listed.get_json()['products']
        self.assertTrue(any(row['sku'] == 'SOAP121' for row in products))
        pid = products[0]['id']
        saved = client.post('/api/products/bulk', json={'items': [
            {'id': pid, 'price': 50, 'cost_price': 20, 'min_stock': 4},
        ]}, headers=owner)
        self.assertEqual(saved.status_code, 200, saved.get_json())
        db = ac._db()
        row = db.execute('SELECT price, cost_price, min_stock FROM products WHERE id=?', (pid,)).fetchone()
        audit = db.execute("SELECT action FROM audit_log WHERE action='BULK_UPDATE_PRODUCTS'").fetchone()
        db.close()
        self.assertEqual(float(row['price']), 50)
        self.assertEqual(float(row['cost_price']), 20)
        self.assertIsNotNone(audit)

    def test_health_summary_and_smart_restock(self):
        client, _ac = self._shop()
        owner = self._login(client, 'owner', 'owner-pass')
        health = client.get('/api/shop/health-summary', headers=owner)
        self.assertEqual(health.status_code, 200, health.get_json())
        body = health.get_json()
        self.assertIn('whatsapp_summary', body)
        self.assertIn('expected_cash_in_drawer', body)
        restock = client.get('/api/restock/smart-list', headers=owner)
        self.assertEqual(restock.status_code, 200, restock.get_json())
        self.assertGreaterEqual(restock.get_json().get('count') or 0, 1)
        csv_res = client.get('/api/restock/smart-list/export?format=csv', headers=owner)
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn(b'Soap', csv_res.data)


class BackdateShortfallTests(unittest.TestCase):
    def test_shortfall_shape(self):
        from backend.backdate_stock import stock_shortfalls
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        os.environ['MBT_DATA_ROOT'] = tmp.name
        os.environ['MBT_TEST_INSTANCE'] = '1'
        import desktop.utils.api_client as ac
        db_path = os.path.join(tmp.name, 'shop.db')
        patches = [
            patch('mbt_paths.get_db_path', return_value=db_path),
            patch('desktop.utils.api_client.get_db_path', return_value=db_path),
        ]
        for item in patches:
            item.start()
        ac._SCHEMA_READY = False
        db = ac._db()
        db.execute(
            "INSERT INTO products (name, price, cost_price, stock, min_stock, is_active) "
            "VALUES ('Salt', 10, 4, 1, 2, 1)"
        )
        pid = db.execute("SELECT id FROM products WHERE name='Salt'").fetchone()[0]
        from backend.backdate_requests import ensure_schema
        ensure_schema(db)
        db.execute(
            "INSERT INTO backdate_requests (reference, cashier_id, cashier_name, business_date, reason, status, version, created_at, updated_at) "
            "VALUES ('BD-1', 1, 'Cashier', '2026-12-01', 'late entry', 'submitted', 1, '2026-12-01', '2026-12-01')"
        )
        rid = db.execute("SELECT id FROM backdate_requests").fetchone()[0]
        db.execute(
            "INSERT INTO backdate_sales (request_id, payment_method, amount_paid) VALUES (?, 'Cash', 50)",
            (rid,),
        )
        sid = db.execute("SELECT id FROM backdate_sales").fetchone()[0]
        db.execute(
            "INSERT INTO backdate_lines (backdate_sale_id, product_id, product_name, quantity, unit_price, discount, total) "
            "VALUES (?, ?, 'Salt', 5, 10, 0, 50)",
            (sid, pid),
        )
        db.commit()
        items = stock_shortfalls(db, rid)
        db.close()
        for item in patches:
            item.stop()
        tmp.cleanup()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['current_stock'], 1)
        self.assertEqual(items[0]['needed'], 5)
        self.assertEqual(items[0]['shortfall'], 4)


if __name__ == '__main__':
    unittest.main()
