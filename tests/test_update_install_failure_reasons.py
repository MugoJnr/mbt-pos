"""The till must say why an update did not install, not just "Install failed".

Regression for the Edmus till showing "Update did not finish / Install failed"
on 3.1.105 with no reason. Every failure path now records a plain-words line
for the update strip, writes the full error to mbt_update.log, and a damaged
or missing installer is thrown away and downloaded again.
No network, no shop database, no real installer.
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_ISOLATION = tempfile.mkdtemp(prefix='mbt-install-failure-')
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['MBT_TEST_INSTANCE'] = '1'
os.environ['MBT_DATA_ROOT'] = _ISOLATION
os.environ['APPDATA'] = _ISOLATION
os.environ['LOCALAPPDATA'] = _ISOLATION
os.environ['PROGRAMDATA'] = _ISOLATION

UAC_LINE = 'Windows permission was declined. Click Try again and choose Yes.'
DAMAGED_LINE = 'Download was damaged. Trying a fresh download.'
PAYLOAD = b'z' * 2_000_000
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


class _LogMixin:
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.td = self._td.name
        self.log = os.path.join(self.td, 'mbt_update.log')
        self._log_patch = patch('backend.updater.UPDATE_LOG', self.log)
        self._log_patch.start()

    def tearDown(self):
        self._log_patch.stop()
        self._td.cleanup()

    def write_log(self, *lines):
        with open(self.log, 'a', encoding='utf-8') as f:
            for line in lines:
                f.write(line + '\n')

    def read_log(self):
        try:
            with open(self.log, encoding='utf-8') as f:
                return f.read()
        except FileNotFoundError:
            return ''


class DiagnoseFromLogTests(_LogMixin, unittest.TestCase):
    """Failures after the till closed come back from mbt_update.log."""

    def diag(self):
        from backend.updater import diagnose_install_failure
        return diagnose_install_failure('3.1.105')

    def test_uac_declined(self):
        self.write_log(
            '[08/12/2026 18:20:01] Update launcher started v3.1.105',
            'Running installer: C:\\x\\MBT_POS_Setup_v3.1.105.exe /S',
            'Start-Process error: This command cannot be run due to the error: '
            'The operation was canceled by the user.',
            'Silent install failed (exit 1), showing installer UI',
            'Start-Process error: The operation was canceled by the user.',
            '[08/12/2026 18:20:30] Install FAILED v3.1.105 err=1',
        )
        d = self.diag()
        self.assertEqual(d['category'], 'uac_denied')
        self.assertEqual(d['line'], UAC_LINE)

    def test_installer_exit_code(self):
        self.write_log(
            '[08/12/2026 18:20:01] Update launcher started v3.1.105',
            'Running installer: C:\\x\\MBT_POS_Setup_v3.1.105.exe /S',
            'Installer exit code: 2',
            'Silent install failed (exit 2), showing installer UI',
            'Running installer: C:\\x\\MBT_POS_Setup_v3.1.105.exe ',
            'Installer exit code: 2',
            '[08/12/2026 18:21:00] Install FAILED v3.1.105 err=2',
        )
        d = self.diag()
        self.assertEqual(d['category'], 'installer_exit')
        self.assertIn('error code 2', d['line'])
        self.assertNotIn('Install failed', d['line'])

    def test_helper_timeout(self):
        self.write_log(
            '[08/12/2026 18:20:01] Helper install start v3.1.105',
            '[08/12/2026 18:30:01] Install FAILED v3.1.105 err=timeout',
        )
        d = self.diag()
        self.assertEqual(d['category'], 'helper_timeout')
        self.assertIn('did not finish in time', d['line'])

    def test_helper_result_failure(self):
        self.write_log(
            '[08/12/2026 18:20:01] Helper install start v3.1.105',
            '[08/12/2026 18:20:40] Helper result:',
            '{"request_id":"abc","ok":false,"error":"installer_exit","exit_code":2}',
            '[08/12/2026 18:20:40] Install FAILED v3.1.105 err=helper_result',
        )
        d = self.diag()
        self.assertEqual(d['category'], 'helper_failed')

    def test_helper_refused_damaged_file(self):
        self.write_log(
            '[08/12/2026 18:20:01] Helper install start v3.1.105',
            '{"ok":false,"error":"checksum_mismatch"}',
            '[08/12/2026 18:20:40] Install FAILED v3.1.105 err=helper_result',
        )
        d = self.diag()
        self.assertEqual(d['category'], 'damaged')
        self.assertEqual(d['line'], DAMAGED_LINE)

    def test_only_the_last_attempt_counts(self):
        # An old UAC cancel must not explain a newer helper timeout.
        self.write_log(
            '[01/12/2026 10:00:00] Update launcher started v3.1.104',
            'Start-Process error: The operation was canceled by the user.',
            '[01/12/2026 10:00:10] Install FAILED v3.1.104 err=1',
            '[08/12/2026 18:20:01] Helper install start v3.1.105',
            '[08/12/2026 18:30:01] Install FAILED v3.1.105 err=timeout',
        )
        self.assertEqual(self.diag()['category'], 'helper_timeout')

    def test_recorded_category_wins(self):
        from backend.updater import UpdateChecker
        uc = UpdateChecker('3.1.104')
        uc._pending_version = '3.1.105'
        uc._install_failed('low_disk', 'Not enough disk space\n\nFree 200 MB.')
        d = self.diag()
        self.assertEqual(d['category'], 'low_disk')
        self.assertIn('disk space', d['line'])

    def test_every_answer_has_a_line(self):
        self.write_log('[08/12/2026 18:20:01] Install FAILED v3.1.105 err=weird')
        d = self.diag()
        self.assertTrue(d['line'])
        self.assertNotEqual(d['line'], 'Install failed')


class InstallPathTests(_LogMixin, unittest.TestCase):
    """Failures before the till closes are reported right away."""

    def checker(self):
        from backend.updater import UpdateChecker
        uc = UpdateChecker('3.1.104')
        uc._pending_version = '3.1.105'
        uc._pending_checksum = DIGEST
        uc._pending_asset_url = 'https://example.invalid/MBT_POS_Setup.exe'
        self.progress = []
        uc.on_download_progress = lambda v, p, m: self.progress.append(
            (uc._progress_state, m))
        self.downloads = []
        uc._start_download = lambda url, ver: self.downloads.append(ver)
        return uc

    def installer(self, name='MBT_POS_Setup_v3.1.105.exe', data=PAYLOAD):
        path = os.path.join(self.td, name)
        with open(path, 'wb') as f:
            f.write(data)
        return path

    def run_install(self, uc, path, unattended=False, **patches):
        defaults = {
            'backend.updater.preflight_install': {'return_value': {'ok': True, 'path': path}},
            'backend.updater.is_safe_installer_path': {'return_value': True},
            'backend.updater.can_attempt_auto_install': {'return_value': (True, '')},
        }
        defaults.update(patches)
        ctx = [patch(k, **v) for k, v in defaults.items()]
        for c in ctx:
            c.start()
        try:
            return uc.install_and_restart(path, unattended=unattended)
        finally:
            for c in reversed(ctx):
                c.stop()

    def last_failed_message(self):
        failed = [m for state, m in self.progress if state == 'failed']
        return failed[-1] if failed else None

    def test_checksum_mismatch_says_damaged_and_downloads_again(self):
        uc = self.checker()
        path = self.installer(data=b'x' * 2_000_000)
        uc._installer_path = path
        ok, err = self.run_install(uc, path)
        self.assertFalse(ok)
        self.assertEqual(self.last_failed_message(), DAMAGED_LINE)
        self.assertEqual(uc.last_install_failure['category'], 'damaged')
        self.assertFalse(os.path.exists(path), 'damaged installer must be deleted')
        self.assertIsNone(uc._installer_path)
        self.assertEqual(self.downloads, ['3.1.105'])
        log = self.read_log()
        self.assertIn('Install FAILED v3.1.105 category=damaged', log)
        self.assertIn('security verification', log)

    def test_bad_signature_says_damaged(self):
        uc = self.checker()
        path = self.installer()
        with patch.object(type(uc), 'release_signature_status',
                          return_value=(False, 'bad_signature')):
            ok, _ = self.run_install(uc, path)
        self.assertFalse(ok)
        self.assertEqual(self.last_failed_message(), DAMAGED_LINE)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.downloads, ['3.1.105'])
        self.assertIn('signature verification', self.read_log())

    def test_preflight_missing_file(self):
        uc = self.checker()
        path = os.path.join(self.td, 'MBT_POS_Setup_v3.1.105.exe')
        from backend.updater import preflight_install
        pre = preflight_install(path)
        self.assertEqual(pre.get('category'), 'missing_file')
        ok, _ = self.run_install(uc, path, **{
            'backend.updater.preflight_install': {'return_value': pre}})
        self.assertFalse(ok)
        self.assertIn('missing', self.last_failed_message())
        self.assertEqual(self.downloads, ['3.1.105'])
        self.assertIn('category=missing_file', self.read_log())

    def test_preflight_low_disk(self):
        uc = self.checker()
        path = self.installer()
        with patch('backend.updater._free_disk_bytes', return_value=10):
            ok, _ = self.run_install(uc, path, **{
                'backend.updater.preflight_install': {
                    'new': __import__('backend.updater', fromlist=['x']).preflight_install}})
        self.assertFalse(ok)
        self.assertIn('disk space', self.last_failed_message())
        self.assertEqual(self.downloads, [], 'low disk must not start a new download')
        self.assertTrue(os.path.exists(path))

    def test_preflight_tiny_file_is_damaged(self):
        from backend.updater import preflight_install
        path = self.installer(data=b'x' * 10)
        pre = preflight_install(path)
        self.assertEqual(pre.get('category'), 'damaged')

    def test_installer_missing_after_staging(self):
        uc = self.checker()
        path = os.path.join(self.td, 'gone.exe')
        ok, _ = self.run_install(uc, path, **{
            'backend.updater.preflight_install': {'return_value': {'ok': True, 'path': path}}})
        self.assertFalse(ok)
        self.assertEqual(uc.last_install_failure['category'], 'missing_file')
        self.assertIn('missing', self.last_failed_message())
        self.assertEqual(self.downloads, ['3.1.105'])

    def test_launch_error_is_logged_in_full(self):
        uc = self.checker()
        path = self.installer()
        with patch.object(type(uc), 'release_signature_status', return_value=(True, 'ok')), \
             patch('backend.updater.is_update_helper_registered', return_value=False), \
             patch('backend.updater.find_update_helper_script', return_value=''), \
             patch('backend.updater.mark_install_started'), \
             patch('backend.updater.mark_install_finished'), \
             patch('subprocess.Popen', side_effect=OSError('cmd.exe not found')):
            ok, err = self.run_install(uc, path)
        self.assertFalse(ok)
        self.assertEqual(uc.last_install_failure['category'], 'launch_failed')
        self.assertIn('could not be started', self.last_failed_message())
        self.assertIn('cmd.exe not found', self.read_log())

    def test_unattended_block_keeps_install_now(self):
        uc = self.checker()
        path = self.installer()
        with patch('backend.updater.is_update_helper_registered', return_value=False), \
             patch.object(type(uc), 'release_signature_status', return_value=(True, 'ok')):
            ok, err = self.run_install(uc, path, unattended=True)
        self.assertFalse(ok)
        self.assertIn('helper', err.lower())
        self.assertTrue(uc.last_install_failure['soft'])
        self.assertIsNone(self.last_failed_message(), 'a skipped auto-install is not a failure')
        self.assertEqual(self.progress[-1][0], 'complete')
        self.assertIn('Install BLOCKED v3.1.105 category=helper_missing', self.read_log())
        self.assertNotIn('Install FAILED', self.read_log())

    def test_no_generic_install_failed_text(self):
        uc = self.checker()
        path = self.installer(data=b'x' * 2_000_000)
        self.run_install(uc, path)
        self.assertNotIn('Install failed', [m for _, m in self.progress])


class LinesTests(unittest.TestCase):
    def test_required_wording(self):
        from backend.updater import install_failure_line
        self.assertEqual(install_failure_line('uac_denied'), UAC_LINE)
        self.assertEqual(install_failure_line('damaged'), DAMAGED_LINE)
        self.assertIn('error code 3010', install_failure_line('installer_exit', 3010))
        self.assertEqual(install_failure_line('nonsense'),
                         install_failure_line('install_unknown'))

    def test_lines_fit_the_strip(self):
        from backend.updater import INSTALL_FAILURE_LINES
        for cat, line in INSTALL_FAILURE_LINES.items():
            self.assertLessEqual(len(line.replace('{code}', '12345')), 120, cat)
            self.assertNotIn('\u2014', line)

    def test_strip_shows_the_line(self):
        from backend.update_session import session_view
        view = session_view('failed', '3.1.105', detail=UAC_LINE)
        self.assertEqual(view['title'], 'Update did not finish')
        self.assertEqual(view['detail'], UAC_LINE)


class TillWiringTests(unittest.TestCase):
    """The till window reads the plain line, not the word "fail"."""

    def src(self):
        with open(os.path.join(_ROOT, 'desktop', 'main.py'), encoding='utf-8') as f:
            return f.read()

    def test_progress_failure_uses_updater_state(self):
        s = self.src()
        self.assertIn("_progress_state', '') or '') == 'failed'", s)
        self.assertIn('if failed or ', s)

    def test_install_click_uses_plain_line(self):
        s = self.src()
        self.assertIn("info.get('line') or (err or 'Try again.')", s)

    def test_failed_after_restart_shows_strip(self):
        s = self.src()
        start = s.index('def _on_install_failed')
        body = s[start:start + 2500]
        self.assertIn('last_install_failure', body)
        self.assertIn("_show_update_session('failed', version, detail=line[:120])", body)

    def test_helper_batch_logs_result(self):
        with open(os.path.join(_ROOT, 'backend', 'updater.py'), encoding='utf-8') as f:
            s = f.read()
        self.assertIn('Helper result:', s)
        self.assertIn('type "{result_file}" >> "{update_log}"', s)


if __name__ == '__main__':
    unittest.main()
