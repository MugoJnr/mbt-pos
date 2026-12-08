"""The update strip must only offer a release newer than the running build.

Regression for the till that kept showing "Update v3.1.102 found" after it had
already updated to 3.1.102. No network and no shop database.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_ISOLATION = tempfile.mkdtemp(prefix='mbt-stale-update-bar-')
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['MBT_TEST_INSTANCE'] = '1'
os.environ['MBT_DATA_ROOT'] = _ISOLATION
os.environ['APPDATA'] = _ISOLATION
os.environ['LOCALAPPDATA'] = _ISOLATION
os.environ['PROGRAMDATA'] = _ISOLATION


class NewerReleaseRuleTests(unittest.TestCase):
    def test_only_strictly_newer_counts(self):
        from backend.update_session import is_newer_release
        self.assertFalse(is_newer_release('3.1.102', '3.1.102'))
        self.assertFalse(is_newer_release('v3.1.102', '3.1.102'))
        self.assertFalse(is_newer_release('3.1.101', '3.1.102'))
        self.assertFalse(is_newer_release('3.1.9', '3.1.10'))
        self.assertFalse(is_newer_release('', '3.1.102'))
        self.assertFalse(is_newer_release('?', '3.1.102'))
        self.assertFalse(is_newer_release('soon', '3.1.102'))
        self.assertTrue(is_newer_release('3.1.103', '3.1.102'))
        self.assertTrue(is_newer_release('v3.2.0', '3.1.102'))
        self.assertTrue(is_newer_release('3.1.10', '3.1.9'))


class CheckerUpToDateTests(unittest.TestCase):
    def _checker(self, current, remote, min_version='0.0.0'):
        from backend import updater
        checker = updater.UpdateChecker(current)
        events = []
        checker.on_update_available = lambda *a: events.append(('available', a[0]))
        checker.on_force_required = lambda *a: events.append(('force', a[0]))
        checker.on_up_to_date = lambda *a: events.append(('up_to_date', a[0] if a else ''))
        checker._start_download = lambda url, ver: events.append(('download', ver))
        checker._fetch_release_info = lambda: {
            'version': remote,
            'notes': '',
            'asset_url': 'https://example.invalid/MBT_POS_Setup.exe',
            'min_required_version': min_version,
            'checksum_sha256': '',
        }
        return checker, events

    def _run(self, checker):
        with patch('backend.cloud.net_gate.network_up', return_value=True):
            return checker._check()

    def test_same_version_reports_up_to_date(self):
        checker, events = self._checker('3.1.102', '3.1.102')
        self.assertTrue(self._run(checker))
        self.assertEqual(events, [('up_to_date', '3.1.102')])

    def test_older_feed_reports_up_to_date(self):
        checker, events = self._checker('3.1.102', '3.1.101')
        self.assertTrue(self._run(checker))
        self.assertEqual(events, [('up_to_date', '3.1.102')])

    def test_minimum_version_alone_does_not_announce_installed_build(self):
        checker, events = self._checker('3.1.102', '3.1.102', min_version='3.1.103')
        self.assertTrue(self._run(checker))
        self.assertEqual(events, [('up_to_date', '3.1.102')])

    def test_newer_release_is_still_announced(self):
        checker, events = self._checker('3.1.102', '3.1.103')
        self.assertTrue(self._run(checker))
        self.assertEqual(events, [('available', '3.1.103'), ('download', '3.1.103')])

    def test_newer_release_below_minimum_is_forced(self):
        checker, events = self._checker('3.1.100', '3.1.103', min_version='3.1.102')
        self.assertTrue(self._run(checker))
        self.assertEqual(events, [('force', '3.1.103'), ('download', '3.1.103')])

    def test_unreachable_feed_does_not_clear_anything(self):
        checker, events = self._checker('3.1.102', '3.1.102')
        checker._fetch_release_info = lambda: {}
        self.assertFalse(self._run(checker))
        self.assertEqual(events, [])

    def test_up_to_date_resets_saved_download_status_for_this_build(self):
        from backend.update_progress import read_update_progress, write_update_progress
        write_update_progress(state='complete', version='3.1.102', percent=100)
        checker, events = self._checker('3.1.102', '3.1.102')
        self._run(checker)
        self.assertEqual(read_update_progress().get('state'), 'idle')

    def test_up_to_date_keeps_saved_status_for_a_newer_download(self):
        from backend.update_progress import read_update_progress, write_update_progress
        write_update_progress(state='complete', version='3.1.103', percent=100)
        checker, events = self._checker('3.1.102', '3.1.102')
        self._run(checker)
        self.assertEqual(read_update_progress().get('state'), 'complete')
        write_update_progress(state='idle')


def _app():
    from PyQt5.QtWidgets import QApplication
    from desktop.utils.theme import ThemeManager
    app = QApplication.instance() or QApplication([])
    ThemeManager.apply(False, app)
    return app


class TillStripTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def _window(self):
        """A stand-in with the real MainWindow update-strip methods."""
        from PyQt5.QtWidgets import QPushButton
        import desktop.main as dm
        from desktop.utils.update_session_banner import UpdateSessionBanner

        class Stub:
            pass

        for name in (
            '_show_update_session', '_update_is_newer', '_clear_pending_update',
            '_hide_update_strip', '_hide_update_strip_if_stale',
            '_on_update_up_to_date', '_restore_pending_update', '_ui_update_ready',
            '_on_update_later',
        ):
            setattr(Stub, name, getattr(dm.MainWindow, name))
        win = Stub()
        # Parent the strip like MainWindow does. Other tests in the suite install
        # the orphan flash filter (desktop/utils/quiet_ui.py), which hides any
        # parentless widget that is shown, so an unparented strip went hidden
        # depending on test order.
        from PyQt5.QtWidgets import QWidget
        win._host = QWidget()
        win._update_banner = UpdateSessionBanner(win._host)
        win._update_btn = QPushButton('Update', win._host)
        win._update_btn.hide()
        win._pending_update_version = ''
        win._pending_update_notes = ''
        win._pending_installer_path = None
        win._running = dm.APP_VERSION
        return win

    def _state(self, win):
        return win._update_banner.view().get('state')

    def _shown(self, widget):
        """The widget's own show state, without needing the host window on screen."""
        self.app.processEvents()
        return not widget.isHidden()

    def test_strip_refuses_the_running_version(self):
        win = self._window()
        win._show_update_session('available', win._running)
        self.assertEqual(self._state(win), 'idle')
        self.assertFalse(self._shown(win._update_banner))

    def test_strip_refuses_ready_for_the_running_version(self):
        win = self._window()
        win._show_update_session('complete', win._running, percent=100)
        self.assertEqual(self._state(win), 'idle')

    def test_strip_shows_a_newer_version(self):
        win = self._window()
        newer = '.'.join(str(n) for n in (
            tuple(int(p) for p in win._running.split('.'))[:2] + (
                int(win._running.split('.')[2]) + 1,)))
        win._show_update_session('available', newer)
        self.assertEqual(self._state(win), 'available')
        self.assertIn(newer, win._update_banner._title.text())

    def test_up_to_date_callback_hides_a_stale_strip(self):
        win = self._window()
        # Force the stale state in directly, as an older code path might.
        win._update_banner.show_state('available', win._running)
        win._pending_update_version = win._running
        self.assertTrue(self._shown(win._update_banner))
        win._on_update_up_to_date(win._running)
        self.app.processEvents()
        self.assertEqual(self._state(win), 'idle')
        self.assertFalse(self._shown(win._update_banner))
        self.assertEqual(win._pending_update_version, '')

    def test_startup_restore_clears_strip_when_nothing_newer_is_cached(self):
        win = self._window()
        win._update_banner.show_state('available', win._running)
        win._pending_update_version = win._running
        with patch('tempfile.gettempdir', return_value=tempfile.mkdtemp()):
            win._restore_pending_update()
        self.assertEqual(self._state(win), 'idle')
        self.assertFalse(self._shown(win._update_banner))

    def test_later_does_not_leave_a_stale_update_button(self):
        win = self._window()
        win._pending_update_version = win._running
        win._update_btn.show()
        win._on_update_later()
        self.assertFalse(self._shown(win._update_btn))


if __name__ == '__main__':
    unittest.main()
