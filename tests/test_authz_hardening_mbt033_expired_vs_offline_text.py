"""MBT-033 UX residual: "needs internet" is no longer shown as "License expired".

Before: a till whose signed lease had run out while offline (licence still
paid up) showed the cashier "License expired - renew to continue", so shops
were told to pay again when they only had to reconnect.
"""
from __future__ import annotations

import time
import unittest

from lease_support import IsolatedEngineBase


class ExpiredTextHelper(unittest.TestCase):
    def setUp(self):
        from licensing import license_engine as le
        self.le = le

    def test_lease_needs_online_is_not_called_expired(self):
        t = self.le.expired_state_text({'state': 'expired',
                                        'lease': {'required': True, 'needs_online': True}})
        self.assertEqual(t['kind'], 'needs_online')
        for key in ('title', 'body', 'short', 'tab'):
            self.assertNotIn('expired', t[key].lower(), key)
        self.assertIn('internet', t['short'].lower())

    def test_real_expiry_still_says_expired(self):
        t = self.le.expired_state_text({'state': 'expired',
                                        'requires_online': True,  # stale flag must not win
                                        'lease': {'required': True, 'needs_online': False}})
        self.assertEqual(t['kind'], 'expired')
        self.assertIn('expired', t['short'].lower())
        self.assertIn('renew', t['short'].lower())

    def test_legacy_offline_lock_asks_for_internet(self):
        t = self.le.expired_state_text({'state': 'expired', 'offline_lock': True,
                                        'lease': {'required': False}})
        self.assertEqual(t['kind'], 'needs_online')
        self.assertEqual(self.le.expired_state_text({'state': 'expired'})['kind'], 'expired')


class CashierBannerUsesTheHelper(unittest.TestCase):
    def test_banner_and_licence_tab_use_expired_state_text(self):
        import os
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for rel in ('desktop/main.py', 'desktop/tabs/license_tab.py', 'licensing/activation_ui.py'):
            with open(os.path.join(root, rel), encoding='utf-8', errors='replace') as fh:
                text = fh.read()
            self.assertIn('expired_state_text', text, rel)
        with open(os.path.join(root, 'desktop/main.py'), encoding='utf-8', errors='replace') as fh:
            self.assertNotIn("STATE_EXPIRED: 'License expired", fh.read())


class ExpiredTextFromEngine(IsolatedEngineBase):
    def test_offline_past_grace_with_paid_licence(self):
        issued = int(time.time()) - 20 * 86400
        self.put_lease(self.lease(issued_at=issued, lease_days=14, grace_days=3, license_days=365))
        eng = self.engine()
        self.assertEqual(eng.state, self.le.STATE_EXPIRED)
        self.assertEqual(self.le.expired_state_text(eng.get_status_dict())['kind'], 'needs_online')

    def test_licence_itself_over(self):
        issued = int(time.time()) - 20 * 86400
        self.put_lease(self.lease(issued_at=issued, lease_days=14, grace_days=3, license_days=10))
        eng = self.engine()
        self.assertEqual(eng.state, self.le.STATE_EXPIRED)
        self.assertEqual(self.le.expired_state_text(eng.get_status_dict())['kind'], 'expired')


if __name__ == '__main__':
    unittest.main()
