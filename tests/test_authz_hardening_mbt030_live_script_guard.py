"""MBT-030 regression: live/service-role maintenance scripts fail closed.

Before: scripts such as _backfill_edmus_from_backup.py or
_qa_set_portal_verify_name.py ran straight against the live Portal with the
service-role key from config as soon as someone typed their name.
Now each one stops at start-up unless MBT_ALLOW_LIVE_SCRIPTS=1 is set and the
target is local/staging, or MBT_CONFIRM_PRODUCTION names the production host.
No script is executed against any network here; they are run in a subprocess
with no allow flag and must exit 2 before importing anything that connects.
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, 'scripts')
sys.path.insert(0, SCRIPTS)

import _live_guard as lg  # noqa: E402

GUARDED = [
    '_audit_portal_licenses', '_backfill_edmus_from_backup', '_confirm_install_runtime',
    '_e2e_assign_license_service', '_portal_confirm_3049', '_probe_analytics_api',
    '_probe_analytics_data', '_probe_today_sales', '_qa_probe_portal_analytics',
    '_qa_set_portal_verify_name', '_verify_shop_jwt_licenses', '_verify_shop_org_fix',
    '_rename_shop_testshop', 'apply_app_updates_rls', '_apply_app_updates_rls_browser',
    '_validate_app_updates_rls',
]


class GuardLogic(unittest.TestCase):
    def test_refuses_without_allow_flag(self):
        ok, why = lg.check_live_ok('x.py', 'http://127.0.0.1:54321', env={})
        self.assertFalse(ok)
        self.assertIn(lg.ALLOW_ENV, why)

    def test_local_or_staging_target_runs_with_allow_flag(self):
        env = {lg.ALLOW_ENV: '1'}
        for t in ('http://127.0.0.1:54321', 'http://localhost:8000', 'https://mbt-staging.supabase.co',
                  'https://db.qa-shop.test'):
            self.assertTrue(lg.check_live_ok('x.py', t, env=env)[0], t)

    def test_production_needs_exact_host_confirmation(self):
        t = 'https://abcdefgh.supabase.co'
        self.assertFalse(lg.check_live_ok('x.py', t, env={lg.ALLOW_ENV: '1'})[0])
        self.assertFalse(lg.check_live_ok('x.py', t, env={lg.ALLOW_ENV: '1', lg.CONFIRM_ENV: '1'})[0])
        self.assertFalse(lg.check_live_ok('x.py', t, env={lg.ALLOW_ENV: '1', lg.CONFIRM_ENV: 'yes'})[0])
        self.assertTrue(lg.check_live_ok('x.py', t, env={lg.ALLOW_ENV: '1',
                                                          lg.CONFIRM_ENV: 'abcdefgh.supabase.co'})[0])

    def test_no_target_means_production(self):
        ok, why = lg.check_live_ok('x.py', None, env={lg.ALLOW_ENV: '1'})
        self.assertFalse(ok)
        self.assertIn('production', why)


class GuardedScriptsFailClosed(unittest.TestCase):
    def test_every_guarded_script_calls_the_guard_first(self):
        for name in GUARDED:
            with open(os.path.join(SCRIPTS, f'{name}.py'), encoding='utf-8', errors='replace') as fh:
                text = fh.read()
            self.assertIn('_require_live_ok(__file__)', text, name)
            # the guard runs before any other import line after __future__
            head = text.split('_require_live_ok(__file__)', 1)[0]
            self.assertNotIn('import requests', head, name)
            self.assertNotIn('from backend', head, name)

    def test_publish_is_guarded_but_stamp_only_is_not(self):
        with open(os.path.join(SCRIPTS, 'publish_release_3.py'), encoding='utf-8') as fh:
            text = fh.read()
        self.assertIn('require_live_ok(__file__)', text.split('if args.publish:', 1)[1][:600])
        self.assertNotIn('require_live_ok', text.split('def main', 1)[0])

    def test_scripts_exit_2_without_the_flag(self):
        env = {k: v for k, v in os.environ.items()
               if k not in (lg.ALLOW_ENV, lg.CONFIRM_ENV, lg.TARGET_ENV, 'MBT_SUPABASE_URL')}
        for name in ('_backfill_edmus_from_backup', '_qa_set_portal_verify_name', '_audit_portal_licenses'):
            r = subprocess.run([sys.executable, os.path.join(SCRIPTS, f'{name}.py')],
                               capture_output=True, text=True, env=env, timeout=60, cwd=ROOT)
            self.assertEqual(r.returncode, 2, (name, r.stdout[-300:], r.stderr[-300:]))
            self.assertIn(lg.ALLOW_ENV, r.stderr)


if __name__ == '__main__':
    unittest.main()
