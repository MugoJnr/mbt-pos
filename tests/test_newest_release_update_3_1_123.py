"""3.1.123: always offer and download the newest published release.

A till that already cached 3.1.121 must drop that installer when 3.1.122 is
published, and the dashboard must not keep saying the older build is ready.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_ISOLATION = tempfile.mkdtemp(prefix='mbt-newest-release-')
os.environ['MBT_TEST_INSTANCE'] = '1'
os.environ['MBT_DATA_ROOT'] = _ISOLATION
os.environ['APPDATA'] = _ISOLATION
os.environ['LOCALAPPDATA'] = _ISOLATION


def _write_installer(folder: str, version: str, payload: bytes) -> str:
    path = os.path.join(folder, f'MBT_POS_Setup_v{version}.exe')
    with open(path, 'wb') as handle:
        handle.write(payload)
    return path


class NewestReleaseHelperTests(unittest.TestCase):
    def test_named_installer_version_and_stale_progress(self):
        from backend.update_session import (
            download_status_for_release,
            installer_matches_version,
            installer_version_from_path,
        )
        path = '/tmp/MBT_POS_Setup_v3.1.121.exe'
        self.assertEqual(installer_version_from_path(path), '3.1.121')
        self.assertFalse(installer_matches_version(path, '3.1.122'))
        self.assertTrue(installer_matches_version(path, '3.1.121'))
        stale = download_status_for_release(
            {'state': 'complete', 'percent': 100, 'version': '3.1.121', 'message': 'Ready'},
            '3.1.122',
            '3.1.120',
        )
        self.assertEqual(stale['state'], 'idle')
        self.assertEqual(stale['version'], '')
        current = download_status_for_release(
            {'state': 'downloading', 'percent': 40, 'version': '3.1.122', 'message': 'You can keep selling.'},
            '3.1.122',
            '3.1.120',
        )
        self.assertEqual(current['state'], 'downloading')
        self.assertEqual(current['version'], '3.1.122')
        self.assertEqual(current['percent'], 40)


class TillDiscardsStaleCachedInstallerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix='mbt-stale-cache-')
        self.old_bytes = b'OLD-3.1.121-' + (b'x' * 2_000_000)
        self.old_hash = hashlib.sha256(self.old_bytes).hexdigest()
        self.new_hash = '9096d11d8e192192fb77133e88b80d91b346fdcf1f0b2d25d7a10555a1f54b52'
        self.old_path = _write_installer(self.folder, '3.1.121', self.old_bytes)

    def _checker(self):
        from backend.updater import UpdateChecker
        checker = UpdateChecker('3.1.120')
        checker._installer_path = self.old_path
        checker._pending_version = '3.1.121'
        checker._pending_checksum = self.old_hash
        return checker

    def test_start_download_does_not_reuse_older_cached_installer(self):
        checker = self._checker()
        ready = []
        started = []
        checker.on_download_ready = lambda path, version: ready.append((path, version))
        checker._pending_checksum = self.new_hash
        checker._download = lambda url, version: started.append((url, version, checker._pending_checksum))
        checker._start_download('https://example.invalid/v3.1.122/MBT_POS_Setup.exe', '3.1.122')
        deadline = time.time() + 2
        while time.time() < deadline and not started:
            time.sleep(0.05)
        self.assertEqual(ready, [])
        self.assertEqual(len(started), 1)
        self.assertEqual(started[0][1], '3.1.122')
        self.assertEqual(started[0][2], self.new_hash)
        self.assertFalse(os.path.isfile(self.old_path))

    def test_empty_checksum_still_refuses_a_different_named_installer(self):
        checker = self._checker()
        ready = []
        started = []
        checker.on_download_ready = lambda path, version: ready.append((path, version))
        checker._pending_checksum = ''
        checker._download = lambda url, version: started.append(version)
        checker._start_download('https://example.invalid/v3.1.122/MBT_POS_Setup.exe', '3.1.122')
        deadline = time.time() + 2
        while time.time() < deadline and not started:
            time.sleep(0.05)
        self.assertEqual(ready, [])
        self.assertEqual(started, ['3.1.122'])

    def test_check_replaces_cached_121_when_feed_says_122(self):
        from backend.update_progress import read_update_progress, write_update_progress
        checker = self._checker()
        started = []
        ready = []
        checker.on_download_ready = lambda path, version: ready.append(version)
        checker.on_update_available = lambda version, notes, url: None
        checker._download = lambda url, version: started.append(version)
        checker._fetch_release_info = lambda: {
            'version': '3.1.122',
            'notes': '',
            'asset_url': 'https://example.invalid/v3.1.122/MBT_POS_Setup.exe',
            'min_required_version': '0.0.0',
            'checksum_sha256': self.new_hash,
        }
        with patch('backend.update_progress.get_data_dir', return_value=self.folder), \
             patch('backend.cloud.net_gate.network_up', return_value=True), \
             patch('tempfile.gettempdir', return_value=self.folder):
            write_update_progress(
                state='complete', version='3.1.121', percent=100,
                message='Ready to install.')
            self.assertTrue(checker._check())
            deadline = time.time() + 2
            while time.time() < deadline and not started:
                time.sleep(0.05)
            progress = read_update_progress()
        self.assertEqual(ready, [])
        self.assertEqual(started, ['3.1.122'])
        self.assertEqual(progress.get('version'), '3.1.122')
        self.assertNotEqual(progress.get('state'), 'complete')

    def test_install_refuses_older_installer_once_newer_is_known(self):
        checker = self._checker()
        checker._pending_version = '3.1.122'
        checker._latest_requested_version = '3.1.122'
        checker._pending_checksum = self.new_hash
        with patch('backend.updater.preflight_install', return_value={'ok': True, 'path': self.old_path}), \
             patch('backend.updater.is_safe_installer_path', return_value=True):
            ok, err = checker._install_and_restart_locked(self.old_path, unattended=False)
        self.assertFalse(ok)
        self.assertIn('3.1.121', err)
        self.assertEqual(checker.last_install_failure.get('category'), 'superseded')
        can, reason = checker.can_unattended_install()
        self.assertFalse(can)
        self.assertEqual(reason, 'superseded')

    def test_same_version_cache_is_still_reused_when_checksum_matches(self):
        checker = self._checker()
        ready = []
        started = []
        checker.on_download_ready = lambda path, version: ready.append((os.path.basename(path), version))
        checker._download = lambda url, version: started.append(version)
        checker._start_download('https://example.invalid/v3.1.121/MBT_POS_Setup.exe', '3.1.121')
        self.assertEqual(started, [])
        self.assertEqual(ready, [('MBT_POS_Setup_v3.1.121.exe', '3.1.121')])
        self.assertTrue(os.path.isfile(self.old_path))


class DashboardStaleDownloadStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        os.environ['MBT_DATA_ROOT'] = self.tmp.name
        os.environ['MBT_TEST_INSTANCE'] = '1'
        os.environ['MBT_TEST_ALLOW_UNACTIVATED_WRITES'] = '1'
        os.environ['MBT_UPDATE_FEED_JSON'] = json.dumps({
            'version': '3.1.122',
            'notes': 'QA newest release',
            'compatible': True,
            'download_url': 'https://example.invalid/v3.1.122/MBT_POS_Setup.exe',
        })

    def tearDown(self):
        os.environ.pop('MBT_UPDATE_FEED_JSON', None)
        for item in getattr(self, '_patches', []):
            item.stop()
        self.tmp.cleanup()

    def _client(self):
        import desktop.utils.api_client as ac
        import backend.app as appmod
        db_path = os.path.join(self.tmp.name, 'shop.db')
        os.makedirs(self.tmp.name, exist_ok=True)
        appmod.DB_PATH = db_path
        self._patches = [
            patch('mbt_paths.get_db_path', return_value=db_path),
            patch('desktop.utils.api_client.get_db_path', return_value=db_path),
            patch('backend.update_progress.get_data_dir', return_value=self.tmp.name),
            patch('backend.shop_update.load_release_feed', return_value=({
                'version': '3.1.122',
                'notes': 'QA newest release',
                'compatible': True,
                'download_url': 'https://example.invalid/v3.1.122/MBT_POS_Setup.exe',
            }, True)),
            patch('web.web_routes._app_version_info', return_value={
                'version': '3.1.120',
                'build': 'RC-2026-12-23-v3.1.120',
            }),
        ]
        for item in self._patches:
            item.start()
        ac._SCHEMA_READY = False
        db = ac._db()
        db.execute(
            "INSERT OR REPLACE INTO users (username, password_hash, role, full_name, is_active) VALUES (?,?,?,?,1)",
            ('admin', ac._hash_pw('admin-pass'), 'admin', 'Admin'),
        )
        db.commit()
        db.close()
        return appmod.app.test_client(), ac

    def _login(self, client):
        response = client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin-pass'})
        self.assertEqual(response.status_code, 200, response.get_json())
        return {'Authorization': f"Bearer {response.get_json()['token']}"}

    def test_status_hides_completed_older_download_when_newer_release_exists(self):
        from backend.update_progress import write_update_progress
        client, _ac = self._client()
        headers = self._login(client)
        write_update_progress(
            state='complete', version='3.1.121', percent=100,
            written=62_000_000, expected=62_000_000, message='Ready to install.')
        response = client.get('/api/updates/status', headers=headers)
        self.assertEqual(response.status_code, 200, response.get_json())
        body = response.get_json()
        self.assertEqual(body.get('available_version'), '3.1.122')
        self.assertEqual(body.get('state'), 'available')
        download = body.get('till_download') or {}
        self.assertNotEqual(download.get('version'), '3.1.121')
        self.assertNotEqual(download.get('state'), 'complete')
        self.assertNotEqual(download.get('percent'), 100)

    def test_status_keeps_progress_for_the_newest_release(self):
        from backend.update_progress import write_update_progress
        client, _ac = self._client()
        headers = self._login(client)
        write_update_progress(
            state='downloading', version='3.1.122', percent=40,
            written=24_000_000, expected=62_000_000, message='You can keep selling.')
        body = client.get('/api/updates/status', headers=headers).get_json()
        download = body.get('till_download') or {}
        self.assertEqual(download.get('version'), '3.1.122')
        self.assertEqual(download.get('state'), 'downloading')
        self.assertEqual(download.get('percent'), 40)


class UpdaterReleaseSwitchRegressionTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix='mbt-release-switch-')
        self.old_bytes = b'OLD-3.1.121-' + (b'x' * 2_000_000)
        self.new_bytes = b'NEW-3.1.122-' + (b'y' * 2_000_000)
        self.old_hash = hashlib.sha256(self.old_bytes).hexdigest()
        self.new_hash = hashlib.sha256(self.new_bytes).hexdigest()
        self.old_path = _write_installer(self.folder, '3.1.121', self.old_bytes)
        self.new_path = _write_installer(self.folder, '3.1.122', self.new_bytes)

    def _checker(self):
        from backend.updater import UpdateChecker
        checker = UpdateChecker('3.1.120')
        checker._installer_path = self.old_path
        checker._pending_version = '3.1.121'
        checker._pending_checksum = self.old_hash
        checker._pending_signature = 'sig-for-3.1.121'
        checker._pending_signature_version = '3.1.121'
        checker._pending_asset_url = 'https://example.invalid/v3.1.121/MBT_POS_Setup.exe'
        checker._pending_notes = 'old notes'
        checker._expected_bytes = 111
        checker._latest_requested_version = '3.1.121'
        checker._latest_requested_url = checker._pending_asset_url
        return checker

    def test_switching_release_clears_cached_signature_and_installs_122(self):
        checker = self._checker()
        # First install attempt on cached 3.1.121 caches that release signature.
        with patch.object(checker, '_ensure_release_signature', return_value='sig-for-3.1.121'):
            checker._pending_signature = 'sig-for-3.1.121'
            checker._pending_signature_version = '3.1.121'

        adopted = checker._adopt_remote_release({
            'version': '3.1.122',
            'notes': 'new notes',
            'asset_url': 'https://example.invalid/v3.1.122/MBT_POS_Setup.exe',
            'checksum_sha256': self.new_hash,
            'asset_size': 2_000_012,
        })
        self.assertTrue(adopted)
        self.assertEqual(checker._pending_signature, '')
        self.assertEqual(checker._pending_signature_version, '')
        self.assertEqual(checker._pending_checksum, self.new_hash)
        self.assertEqual(checker._pending_notes, 'new notes')
        self.assertEqual(
            checker._pending_asset_url,
            'https://example.invalid/v3.1.122/MBT_POS_Setup.exe')
        self.assertEqual(checker._expected_bytes, 2_000_012)

        checker._installer_path = self.new_path
        checker._pending_version = '3.1.122'
        fetched = []

        def _fetch_sig():
            fetched.append(checker._pending_asset_url)
            checker._pending_signature = 'sig-for-3.1.122'
            checker._pending_signature_version = '3.1.122'
            return 'sig-for-3.1.122'

        def _verify(version, checksum, signature):
            if signature == 'sig-for-3.1.121':
                return False, 'bad_signature'
            if signature == 'sig-for-3.1.122' and version == '3.1.122':
                return True, ''
            return False, 'bad_signature'

        with patch.object(checker, '_ensure_release_signature', side_effect=_fetch_sig), \
             patch('backend.update_signing.verify_release', side_effect=_verify), \
             patch('backend.updater.preflight_install', return_value={'ok': True, 'path': self.new_path}), \
             patch('backend.updater.is_safe_installer_path', return_value=True), \
             patch('backend.windows_install.install_requires_elevation', return_value=False), \
             patch('backend.updater.can_attempt_auto_install', return_value=(True, '')), \
             patch('backend.updater._stage_installer', side_effect=lambda path: path):
            for attempt in range(3):
                ok_sig, detail = checker.release_signature_status(self.new_hash)
                self.assertTrue(ok_sig, f'attempt {attempt + 1} signature: {detail}')
                self.assertNotEqual(checker.last_install_failure.get('category'), 'damaged')
        self.assertGreaterEqual(len(fetched), 1)
        self.assertTrue(os.path.isfile(self.new_path))

    def test_newer_release_supersedes_in_flight_download_promptly(self):
        from backend.updater import UpdateChecker
        checker = UpdateChecker('3.1.120')
        started = []
        release_old = threading.Event()

        def _download(url, version, epoch=None):
            started.append(version)
            active_epoch = checker._download_epoch if epoch is None else epoch
            if version == '3.1.121':
                while not checker._download_is_superseded(version, active_epoch):
                    if release_old.wait(0.02):
                        break
                if checker._download_is_superseded(version, active_epoch):
                    checker._finish_superseded_download(version)

        checker._download = _download
        checker._start_download('https://example.invalid/v3.1.121/MBT_POS_Setup.exe', '3.1.121')
        deadline = time.time() + 2
        while time.time() < deadline and '3.1.121' not in started:
            time.sleep(0.02)
        self.assertEqual(started, ['3.1.121'])
        began = time.time()
        checker._pending_checksum = self.new_hash
        checker._start_download('https://example.invalid/v3.1.122/MBT_POS_Setup.exe', '3.1.122')
        deadline = time.time() + 2
        while time.time() < deadline and '3.1.122' not in started:
            time.sleep(0.02)
        self.assertIn('3.1.122', started)
        self.assertLess(time.time() - began, 2.0)
        self.assertEqual(started.count('3.1.122'), 1)
        release_old.set()

    def test_superseded_retry_does_not_delete_newer_installer(self):
        checker = self._checker()
        checker._installer_path = self.new_path
        checker._pending_version = '3.1.122'
        checker._latest_requested_version = '3.1.122'
        checker._latest_requested_url = 'https://example.invalid/v3.1.122/MBT_POS_Setup.exe'
        checker._pending_checksum = self.new_hash
        started = []
        checker._download = lambda url, version, epoch=None: started.append(version)
        self.assertFalse(checker._retry_is_current('3.1.121'))
        with patch('backend.updater.DOWNLOAD_RETRY_INTERVAL', 0):
            checker._schedule_download_retry(
                'https://example.invalid/v3.1.121/MBT_POS_Setup.exe', '3.1.121')
            time.sleep(0.2)
        self.assertEqual(started, [])
        self.assertTrue(os.path.isfile(self.new_path))
        checker._start_download(
            'https://example.invalid/v3.1.121/MBT_POS_Setup.exe', '3.1.121')
        time.sleep(0.1)
        self.assertEqual(started, [])
        self.assertTrue(os.path.isfile(self.new_path))
        self.assertEqual(checker.get_cached_installer(), self.new_path)

    def test_newer_release_starts_when_older_download_thread_is_exiting(self):
        from backend.updater import UpdateChecker
        checker = UpdateChecker('3.1.120')
        started = []
        body_done = threading.Event()
        allow_exit = threading.Event()

        def _body(url, version, dest, epoch, download_checksum):
            started.append(version)
            if version == '3.1.121':
                body_done.set()
                allow_exit.wait(2)

        checker._download_body = _body
        checker._start_download('https://example.invalid/v3.1.121/MBT_POS_Setup.exe', '3.1.121')
        self.assertTrue(body_done.wait(2))
        began = time.time()
        checker._start_download('https://example.invalid/v3.1.122/MBT_POS_Setup.exe', '3.1.122')
        allow_exit.set()
        deadline = time.time() + 2
        while time.time() < deadline and '3.1.122' not in started:
            time.sleep(0.02)
        self.assertIn('3.1.122', started)
        self.assertLess(time.time() - began, 2.0)
        self.assertEqual(started.count('3.1.122'), 1)

    def test_feed_going_backwards_keeps_verified_newer_installer(self):
        checker = self._checker()
        checker._installer_path = self.new_path
        checker._pending_version = '3.1.122'
        checker._pending_checksum = self.new_hash
        checker._latest_requested_version = '3.1.122'
        checker._latest_requested_url = 'https://example.invalid/v3.1.122/MBT_POS_Setup.exe'
        started = []
        checker._download = lambda url, version, epoch=None: started.append(version)
        checker._fetch_release_info = lambda: {
            'version': '3.1.121',
            'notes': 'older feed',
            'asset_url': 'https://example.invalid/v3.1.121/MBT_POS_Setup.exe',
            'min_required_version': '0.0.0',
            'checksum_sha256': self.old_hash,
            'asset_size': 2_000_012,
        }
        with patch('backend.cloud.net_gate.network_up', return_value=True):
            self.assertTrue(checker._check())
        self.assertEqual(started, [])
        self.assertTrue(os.path.isfile(self.new_path))
        self.assertEqual(checker._pending_version, '3.1.122')
        self.assertEqual(checker._latest_requested_version, '3.1.122')
        self.assertEqual(checker.get_cached_installer(), self.new_path)


if __name__ == '__main__':
    unittest.main()
