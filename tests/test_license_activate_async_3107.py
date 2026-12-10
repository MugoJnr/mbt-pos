"""3.1.107: Licence activation runs off the GUI thread with identical results.

The Licence tab used to call activate_key() on the GUI thread, freezing the
till for 45-90 s when the Portal could not be reached. The tab now runs the
same call on a worker and gets the result back through a queued Qt signal.
These tests compare the tab against the old synchronous call on a second,
independent engine: same ok flag, same message, same licence data on disk.
Scratch dirs only; no network (sockets are patched to fail like a dead link).
"""
from __future__ import annotations

import os
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PyQt5.QtCore import QElapsedTimer, QTimer  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

_APP = QApplication.instance() or QApplication([])
from desktop.utils.qt_dispatch import install_ui_dispatcher  # noqa: E402
install_ui_dispatcher(_APP)

DEVICE = 'd' * 40
PORTAL_KEY = 'MBT-PRO-QAQA-QAQA-0001'


class _Svc:
    """The two things LicenseTab needs from LicenseService, on a real engine."""

    def __init__(self, engine):
        self.engine = engine
        self.calls = 0

    def activate_key(self, key):
        self.calls += 1
        return self.engine.activate_with_key(key)

    def get_status(self):
        return self.engine.get_status_dict()

    @property
    def masked_device_id(self):
        return DEVICE[:6] + '…'


class _FrozenTime:
    """time module stand-in for the licence engine: same clock for both runs."""
    NOW = float(int(time.time()))

    def __getattr__(self, name):
        return getattr(time, name)

    def time(self):
        return self.NOW


class _Env:
    """A disposable licence store + cloud identity dir."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = os.path.join(self.tmp.name, 'license.db')
        import licensing.license_engine as le
        self.le = le
        env = {k: self.tmp.name for k in ('MBT_DATA_ROOT', 'APPDATA', 'LOCALAPPDATA', 'PROGRAMDATA')}
        self.patches = [
            patch.dict(os.environ, env),
            patch.object(le, '_hidden_db_path', return_value=self.db),
            patch.object(le, 'resolve_device_id', return_value=DEVICE),
            patch.object(le, 'time', _FrozenTime()),
            patch('mbt_paths.get_project_root', return_value=self.tmp.name),
            patch('backend.cloud_backup.device_manager.get_or_create_device_id', return_value=DEVICE),
        ]

    def __enter__(self):
        for p in self.patches:
            p.start()
        self.engine = self.le.LicenseEngine()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def disk_state(self):
        """Everything the engine wrote, decrypted, with 'now' timestamps normalised."""
        now = _FrozenTime.NOW

        def norm(v):
            if isinstance(v, bool) or v is None:
                return v
            if isinstance(v, (int, float)) and abs(v - now) < 600:
                return 'NOW'
            if isinstance(v, (int, float)) and 86400 * 365 < v and abs(v - now) < 86400 * 400:
                return round((v - now) / 86400)  # expiry: compare in whole days
            if isinstance(v, dict):
                return {k: norm(x) for k, x in v.items()}
            if isinstance(v, list):
                return [norm(x) for x in v]
            return v
        db = sqlite3.connect(self.db)
        try:
            keys = sorted(r[0] for r in db.execute('SELECT key FROM license_data'))
            logs = [r[0] for r in db.execute('SELECT event FROM license_log ORDER BY rowid')]
            leases = db.execute('SELECT COUNT(*) FROM lease_cache').fetchone()[0]
        finally:
            db.close()
        data = {}
        for k in keys:
            v = self.engine.store.get(k)
            if k == 'license_token' and v:
                v = self.le.decrypt_payload(v, DEVICE)
            data[k] = norm(v)
        return {'data': data, 'log_events': logs, 'leases': leases,
                'status': norm({k: v for k, v in self.engine.get_status_dict().items()
                                if k not in ('activation_date', 'expiry_date')})}


def _make_tab(svc):
    from desktop.tabs.license_tab import LicenseTab
    tab = LicenseTab(api=None, user={'user': {'role': 'superadmin'}}, db_path='',
                     config_getter=lambda: {}, license_service=svc)
    tab.resize(1000, 800)
    tab.show()
    _APP.processEvents()
    return tab


def _drop_tab(tab):
    """Destroy the tab before its scratch licence database is removed.

    The tab refreshes itself 500 ms after it opens. If that timer fires after
    the database directory is gone, the slot raises and PyQt aborts the process.
    """
    tab.hide()
    tab.deleteLater()
    _APP.processEvents()


def _run_tab(tab, key, timeout=30.0):
    """Click Activate; return (seconds the click blocked, worst GUI gap ms, result text)."""
    et = QElapsedTimer(); et.start()
    last = [et.elapsed()]; worst = [0]

    def beat():
        now = et.elapsed(); worst[0] = max(worst[0], now - last[0] - 10); last[0] = now
    hb = QTimer(); hb.timeout.connect(beat); hb.start(10)
    tab.key_input.setText(key)
    t0 = time.time()
    tab._activate()
    blocked = time.time() - t0
    end = time.time() + timeout
    while getattr(tab, '_activating', False) and time.time() < end:
        _APP.processEvents(); time.sleep(0.005)
    _APP.processEvents()
    hb.stop()
    return blocked, worst[0], tab.act_result.text()


class _DeadNetwork:
    """Make every outbound connection behave like a blackhole or slow DNS."""

    def __init__(self, mode, delay=1.5):
        self.mode, self.delay = mode, delay
        self._real_gai = socket.getaddrinfo

    def __enter__(self):
        mode, delay, real_gai = self.mode, self.delay, self._real_gai

        def gai(host, *a, **k):
            if host in ('127.0.0.1', 'localhost', '::1'):
                return real_gai(host, *a, **k)
            if mode == 'slowdns':
                time.sleep(delay)
                raise socket.gaierror(-3, 'Temporary failure in name resolution')
            return real_gai('127.0.0.1', *a, **k)

        def connect(sock, addr):
            if mode == 'blackhole':
                time.sleep(delay)
                raise socket.timeout('timed out')
            raise ConnectionRefusedError(111, 'refused')
        self._p = [patch('socket.getaddrinfo', side_effect=gai),
                   patch.object(socket.socket, 'connect', connect)]
        for p in self._p:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self._p:
            p.stop()


def _portal_ok(expires_days=30, plan='pro'):
    # Half a day off the boundary so both runs round to the same day count.
    exp = (datetime.fromtimestamp(_FrozenTime.NOW, timezone.utc)
           + timedelta(days=expires_days, hours=12)).isoformat()
    return {'ok': True, 'license': {'plan': plan, 'expires_at': exp, 'org_id': ''},
            'activation': {'plan': plan, 'expires_at': exp}, 'lease': ''}


class GuiNotBlockedTests(unittest.TestCase):
    def _check(self, mode):
        with _Env() as old:
            with _DeadNetwork(mode):
                want_ok, want_msg = old.engine.activate_with_key(PORTAL_KEY)
            want_state = old.disk_state()
        with _Env() as new:
            tab = _make_tab(_Svc(new.engine))
            with _DeadNetwork(mode):
                blocked, worst, text = _run_tab(tab, PORTAL_KEY)
            self.assertLess(blocked, 0.25, f'{mode}: click blocked {blocked:.2f}s')
            self.assertLess(worst, 250, f'{mode}: GUI stalled {worst}ms')
            self.assertFalse(want_ok)
            self.assertEqual(text, want_msg)
            self.assertTrue(tab.activate_btn.isEnabled())
            self.assertEqual(tab.activate_btn.text(), 'ACTIVATE LICENSE')
            self.assertEqual(new.disk_state(), want_state)
            _drop_tab(tab)

    def test_blackhole(self):
        self._check('blackhole')

    def test_slow_dns(self):
        self._check('slowdns')


class SuccessTests(unittest.TestCase):
    def test_success_activates_exactly_as_before(self):
        with patch('backend.cloud.platform_service.activate_license_on_device',
                   return_value=_portal_ok()):
            with _Env() as old:
                want_ok, want_msg = old.engine.activate_with_key(PORTAL_KEY)
                want_state = old.disk_state()
            with _Env() as new:
                svc = _Svc(new.engine)
                tab = _make_tab(svc)
                refreshed = []
                orig = tab.refresh
                tab.refresh = lambda: (refreshed.append(1), orig())
                _b, _w, text = _run_tab(tab, PORTAL_KEY)
                self.assertTrue(want_ok)
                self.assertEqual(text, want_msg)
                self.assertEqual(tab.key_input.text(), '')      # cleared on success
                self.assertEqual(refreshed, [1])                # status repainted
                self.assertEqual(svc.calls, 1)
                self.assertEqual(new.disk_state(), want_state)  # same licence on disk
                self.assertTrue(new.engine.is_valid)
                _drop_tab(tab)


class FailureMessageTests(unittest.TestCase):
    def _compare(self, key, portal=None, portal_exc=None):
        kw = {}
        if portal_exc is not None:
            kw['side_effect'] = portal_exc
        else:
            kw['return_value'] = portal
        with patch('backend.cloud.platform_service.activate_license_on_device', **kw):
            with _Env() as old:
                want_ok, want_msg = old.engine.activate_with_key(key)
                want_state = old.disk_state()
            with _Env() as new:
                tab = _make_tab(_Svc(new.engine))
                _b, _w, text = _run_tab(tab, key)
                self.assertFalse(want_ok)
                self.assertEqual(text, want_msg)
                self.assertEqual(tab.key_input.text(), key)  # kept on failure
                self.assertEqual(new.disk_state(), want_state)
                _drop_tab(tab)

    def test_garbage_key(self):
        self._compare('NOT-A-KEY')

    def test_local_keygen_key_rejected(self):
        from licensing.license_engine import encrypt_payload  # noqa: F401
        import licensing.license_engine as le
        with patch.object(le, 'decode_license_key', return_value={'device_id': DEVICE, 'plan': 'pro'}):
            self._compare('LOCALKEYGENBLOB')

    def test_portal_refuses_key(self):
        self._compare(PORTAL_KEY, portal={'ok': False, 'message': 'License key not found'})

    def test_portal_seat_limit(self):
        self._compare(PORTAL_KEY, portal={'ok': False, 'message': 'All seats are in use for this licence'})

    def test_portal_raises(self):
        self._compare(PORTAL_KEY, portal_exc=RuntimeError('Could not reach MugoByte Portal'))

    def test_blank_and_no_service_messages_unchanged(self):
        with _Env() as e:
            tab = _make_tab(_Svc(e.engine))
            tab.key_input.setText('   ')
            tab._activate()
            self.assertEqual(tab.act_result.text(), 'Please enter a licence key.')
            tab.license_service = None
            tab.key_input.setText(PORTAL_KEY)
            tab._activate()
            self.assertEqual(tab.act_result.text(), 'Licence service not running.')
            self.assertFalse(getattr(tab, '_activating', False))
            _drop_tab(tab)


class GuardTests(unittest.TestCase):
    def _slow_svc(self, gate):
        class Slow:
            calls = 0
            masked_device_id = 'dddddd…'

            def activate_key(self, key):
                Slow.calls += 1
                gate.wait(5)
                return False, 'MugoByte Workspace did not answer.'

            def get_status(self):
                return {'state': 'unactivated'}
        return Slow()

    def test_double_click_and_enter_run_one_activation(self):
        gate = threading.Event()
        svc = self._slow_svc(gate)
        tab = _make_tab(svc)
        tab.key_input.setText(PORTAL_KEY)
        tab._activate(); tab._activate()
        tab.key_input.returnPressed.emit()
        self.assertFalse(tab.activate_btn.isEnabled())
        self.assertEqual(tab.activate_btn.text(), 'Activating…')
        gate.set()
        end = time.time() + 5
        while tab._activating and time.time() < end:
            _APP.processEvents(); time.sleep(0.01)
        self.assertEqual(type(svc).calls, 1)
        self.assertEqual(tab.act_result.text(), 'MugoByte Workspace did not answer.')
        _drop_tab(tab)

    def test_closing_tab_mid_call_is_safe(self):
        gate = threading.Event()
        svc = self._slow_svc(gate)
        tab = _make_tab(svc)
        tab.key_input.setText(PORTAL_KEY)
        tab._activate()
        tab.close(); tab.deleteLater()
        _APP.processEvents()
        from PyQt5.QtCore import QCoreApplication, QEvent
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        errors = []
        old_hook = sys.excepthook
        sys.excepthook = lambda *a: errors.append(a)
        try:
            gate.set()
            time.sleep(0.2)
            for _ in range(30):
                _APP.processEvents(); time.sleep(0.01)
        finally:
            sys.excepthook = old_hook
        self.assertEqual(errors, [])
        self.assertEqual(type(svc).calls, 1)

    def test_result_arrives_on_gui_thread_by_signal(self):
        from desktop.tabs import license_tab as lt
        seen = []
        gate = threading.Event()
        svc = self._slow_svc(gate)
        tab = _make_tab(svc)
        orig = tab._set_result
        tab._set_result = lambda m, error=False: (
            seen.append(threading.current_thread() is threading.main_thread()), orig(m, error))
        tab.key_input.setText(PORTAL_KEY)
        tab._activate()
        self.assertIsInstance(tab._activation_bridge, lt._ActivationBridge)
        gate.set()
        end = time.time() + 5
        while tab._activating and time.time() < end:
            _APP.processEvents(); time.sleep(0.01)
        self.assertEqual(seen, [True])
        _drop_tab(tab)


if __name__ == '__main__':
    unittest.main()
