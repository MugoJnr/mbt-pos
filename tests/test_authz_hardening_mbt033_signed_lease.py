"""MBT-033/034/035 (MBT-005/006) regression: the signed Portal lease decides.

Original attacks (LICENCE_ATTACK_REPORT.md, PoC on a copied lc.db):
  1. rebuild K = PBKDF2(device.id, crypto.secret | sha256(MachineGuid)) and
     write revoked=False / tampered=False / a lifetime token expiring 2036;
  2. rewind highest_ts_seen together with the system clock;
  3. delete crypto.secret: the MachineGuid fallback recomputes the same key.
All three gave the engine a licence it accepted. With a pinned lease key the
only thing that grants use is an Ed25519 lease signed by the Portal.
No network is used (network_up is patched to False; requests is patched to
fail where a test allows a refresh attempt).
"""
from __future__ import annotations

import os
import time
import unittest
from unittest.mock import MagicMock, patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from lease_support import DEVICE, KID, IsolatedEngineBase, payload, sign


VALID_STATES = ('active', 'expiring', 'warning', 'critical')


class Attack1ForgedStoreDoesNotGrant(IsolatedEngineBase):
    def test_forged_lifetime_token_without_lease_is_not_valid(self):
        self.forge_legacy_store(plan='lifetime')
        eng = self.engine()
        self.assertFalse(eng.is_valid, 'a forged local token must not grant use')
        self.assertNotIn(eng.state, VALID_STATES)
        self.assertTrue(self.le.protected_write_block_reason(eng))

    def test_forged_token_cannot_upgrade_a_real_lease(self):
        self.put_lease(self.lease(plan='basic', license_days=30))
        self.forge_legacy_store(plan='lifetime')
        eng = self.engine()
        self.assertTrue(eng.is_valid)
        self.assertEqual(eng.plan, 'basic', 'plan comes from the signed lease')
        self.assertLessEqual(eng.days_remaining, 30, 'expiry comes from the signed lease')

    def test_forged_revoked_false_cannot_undo_a_signed_revocation(self):
        self.put_lease(self.lease(status='revoked', typ='revocation'))
        self.forge_legacy_store(plan='lifetime', revoked=False, tampered=False)
        eng = self.engine()
        self.assertFalse(eng.is_valid)
        self.assertEqual(eng.state, self.le.STATE_INACTIVE)
        self.assertTrue(self.le.protected_write_block_reason(eng))

    def test_edited_lease_payload_is_rejected(self):
        good = self.lease(plan='basic', license_days=30)
        prefix, kid, body, sig = good.split('.')
        import base64, json
        pad = '=' * (-len(body) % 4)
        data = json.loads(base64.urlsafe_b64decode(body + pad))
        data['plan'] = 'lifetime'
        data['license_expires_at'] = data['not_after'] = data['grace_until'] = 2100000000
        forged_body = base64.urlsafe_b64encode(
            json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).decode().rstrip('=')
        self.put_lease('.'.join((prefix, kid, forged_body, sig)))
        eng = self.engine()
        self.assertFalse(eng.is_valid)
        self.assertNotEqual(eng.plan, 'lifetime')

    def test_lease_for_another_pc_is_not_accepted(self):
        self.put_lease(self.lease(device_id='c' * 40))
        eng = self.engine()
        self.assertFalse(eng.is_valid)


class Attack2ClockRollbackIsBounded(IsolatedEngineBase):
    def test_expired_lease_with_rewound_clock_and_high_water_mark(self):
        real_now = int(time.time())
        issued = real_now - 30 * 86400          # lease ran out 13 days ago
        self.put_lease(self.lease(issued_at=issued, lease_days=14, grace_days=3, license_days=365))
        # Attacker: rewind the store's high-water marks and the clock.
        self.forge_legacy_store(plan='lifetime', highest=0)
        # The till saw server time recently (signed issued_at of the last
        # online contact, or the time anchor) -> the rewind is ignored.
        self.le._TRUSTED_TIME_CACHE.update({'ts': real_now, 'fetched_at': time.time()})
        with patch.object(self.le.time, 'time', return_value=float(issued - 365 * 86400)):
            eng = self.engine()
            self.assertFalse(eng.is_valid)
            self.assertEqual(eng.state, self.le.STATE_EXPIRED)
            self.assertEqual(self.le.protected_write_block_reason(eng),
                             self.le.LEASE_NEEDS_ONLINE_MESSAGE)

    def test_rewind_never_buys_more_than_the_signed_window(self):
        real_now = int(time.time())
        issued = real_now - 30 * 86400
        token = self.lease(issued_at=issued, lease_days=14, grace_days=3, license_days=365)
        self.put_lease(token)
        self.forge_legacy_store(plan='lifetime', highest=0)
        # Fully offline, clock set to before the lease was issued: "now" is
        # clamped to the signed issued_at, so at most the 14-day window the
        # server already granted (for the plan already paid) is available.
        with patch.object(self.le.time, 'time', return_value=float(issued - 400 * 86400)):
            eng = self.engine()
            st = eng._lease_status()
            d = eng._lease_decision
            self.assertEqual(eng.plan, 'basic')
            self.assertLessEqual(d.seconds_left, 14 * 86400)
            self.assertGreaterEqual(d.now, issued)
            self.assertEqual(st['issued_at'], issued)


class Attack3NoLocalSecretCanMint(IsolatedEngineBase):
    def _locally_derivable_keys(self):
        import hashlib
        out = []
        for secret in (b'x' * 48, hashlib.sha256(b'mbt-pos-local-v2:SOME-MACHINE-GUID').hexdigest().encode()):
            seed = hashlib.sha256(secret).digest()
            out.append(Ed25519PrivateKey.from_private_bytes(seed))
        out.append(Ed25519PrivateKey.generate())
        return out

    def test_leases_signed_with_any_local_key_are_rejected(self):
        for k in self._locally_derivable_keys():
            for kid in (KID, 'local'):
                self.put_lease(sign(k, payload(plan='lifetime'), kid=kid))
                eng = self.engine()
                self.assertFalse(eng.is_valid, kid)
                self.assertNotEqual(eng.plan, 'lifetime')

    def test_store_rebuilt_from_machine_guid_after_deleting_crypto_secret_does_not_grant(self):
        secret = os.path.join(os.path.dirname(self.db_path), 'crypto.secret')
        with patch.object(self.le, '_win_machine_guid', return_value='4c4c4544-QA-GUID'):
            self.le._MASTER_SECRET_CACHE = None
            self.le._LEGACY_SECRET_CANDIDATES = None
            if os.path.exists(secret):
                os.remove(secret)
            # The deterministic fallback key K is recomputable from the registry.
            self.assertTrue(self.le._machine_guid_recovery_secret())
            self.forge_legacy_store(plan='lifetime')
            eng = self.engine()
            self.assertFalse(eng.is_valid, 'a store keyed from MachineGuid must not grant use')
            self.assertNotEqual(eng.plan if eng.is_valid else '', 'lifetime')

    def test_hmac_style_token_is_rejected(self):
        import hmac, hashlib
        body = sign(self.priv, payload(plan='lifetime')).split('.')[2]
        fake_sig = hmac.new(b'crypto.secret contents', body.encode(), hashlib.sha256).hexdigest()
        self.put_lease('.'.join(('MBTL1', KID, body, fake_sig)))
        self.assertFalse(self.engine().is_valid)

    def test_deleting_crypto_secret_does_not_strand_a_paying_till(self):
        self.put_lease(self.lease(plan='pro', license_days=300))
        self.forge_legacy_store(plan='pro')
        secret = os.path.join(os.path.dirname(self.db_path), 'crypto.secret')
        if os.path.exists(secret):
            os.remove(secret)
        self.le._MASTER_SECRET_CACHE = None
        self.le._LEGACY_SECRET_CANDIDATES = None
        eng = self.engine()
        self.assertTrue(eng.is_valid)
        self.assertEqual(eng.plan, 'pro')


class LeaseFunctionalTests(IsolatedEngineBase):
    def _portal_reply(self, eng_holder, **lease_kw):
        """Fake Portal: signs a lease bound to the nonce the till sent."""
        test = self

        def _post(url, json=None, headers=None, timeout=None):
            assert url.endswith('/api/public/licenses/lease'), url
            assert isinstance(timeout, tuple) and timeout[1] <= 15.0
            r = MagicMock()
            r.status_code = 200
            body = {'ok': True, 'lease': sign(test.priv, payload(
                client_nonce=json['client_nonce'], **lease_kw))}
            r.content = b'x'
            r.json.return_value = body
            eng_holder.append(json)
            return r
        return _post

    def test_fresh_activation_installs_the_portal_lease(self):
        eng = self.engine()
        result = {
            'ok': True, 'license': {'plan': 'annual', 'expires_at': '2027-12-01T00:00:00+00:00', 'org_id': 'org-qa'},
            'activation': {}, 'lease': self.lease(plan='annual', license_days=360),
        }
        with patch('backend.cloud.platform_service.activate_license_on_device', return_value=result):
            ok, msg = eng.activate_with_key('MBT-ANN-AAAA-BBBB-CCCC')
        self.assertTrue(ok, msg)
        self.assertTrue(eng.is_valid)
        self.assertEqual(eng.plan, 'annual')
        self.assertTrue(self.engine().is_valid, 'survives restart')

    def test_offline_start_with_valid_lease_is_fast_and_networkless(self):
        self.put_lease(self.lease(plan='basic'))
        self.forge_legacy_store(plan='basic', license_key='MBT-BAS-REAL-KEY0')
        boom = MagicMock(side_effect=AssertionError('network on the hot path'))
        with patch('requests.post', boom), patch('requests.get', boom), \
                patch('socket.create_connection', boom):
            t0 = time.perf_counter()
            eng = self.engine()
            ok = eng.is_valid and eng.state in VALID_STATES
            write_ok = self.le.protected_write_block_reason(eng) == ''
            elapsed = time.perf_counter() - t0
        self.assertTrue(ok)
        self.assertTrue(write_ok)
        self.assertLess(elapsed, 2.0)
        boom.assert_not_called()

    def test_expired_lease_and_unreachable_server_degrades_cleanly(self):
        issued = int(time.time()) - 20 * 86400
        self.put_lease(self.lease(issued_at=issued, lease_days=14, grace_days=3, license_days=365))
        self.forge_legacy_store(plan='basic', license_key='MBT-BAS-REAL-KEY0')
        eng = self.engine()
        self.assertFalse(eng.is_valid)
        self.assertEqual(eng.state, self.le.STATE_EXPIRED)
        self.assertTrue(eng.get_status_dict()['requires_online'])
        self.assertEqual(self.le.protected_write_block_reason(eng), self.le.LEASE_NEEDS_ONLINE_MESSAGE)
        # Server unreachable: refresh is bounded, backs off, never raises.
        with patch('backend.cloud.net_gate.network_up', return_value=True), \
                patch('requests.post', side_effect=OSError('unreachable')) as post:
            for _ in range(6):
                ok, _msg = eng.refresh_lease()
                self.assertFalse(ok)
        self.assertEqual(post.call_count, 3, 'circuit breaker opens after 3 failures')
        self.assertFalse(eng.is_valid)

    def test_grace_window_keeps_selling_and_asks_for_internet(self):
        issued = int(time.time()) - 15 * 86400
        self.put_lease(self.lease(issued_at=issued, lease_days=14, grace_days=3, license_days=365))
        eng = self.engine()
        self.assertTrue(eng.is_valid)
        self.assertEqual(eng.state, self.le.STATE_CRITICAL)
        self.assertTrue(eng.get_status_dict()['requires_online'])
        allowed, msg = eng.enforce_offline_grace(7)
        self.assertFalse(allowed)
        self.assertIn('internet', msg.lower())

    def test_revocation_from_portal_hard_locks(self):
        self.put_lease(self.lease(plan='basic'))
        self.forge_legacy_store(plan='basic', license_key='MBT-BAS-REAL-KEY0')
        eng = self.engine()
        self.assertTrue(eng.is_valid)
        sent = []
        with patch('backend.cloud.net_gate.network_up', return_value=True), \
                patch('requests.post', side_effect=self._portal_reply(sent, status='revoked', typ='revocation')):
            ok, msg = eng.refresh_lease()
        self.assertTrue(ok, msg)
        self.assertEqual(sent[0]['license_key'], 'MBT-BAS-REAL-KEY0')
        self.assertNotIn('plan', sent[0], 'the till sends no plan/entitlement')
        self.assertFalse(eng.is_valid)
        self.assertEqual(eng.state, self.le.STATE_INACTIVE)
        self.assertFalse(self.engine().is_valid, 'still locked after restart')

    def test_unsigned_cloud_revoke_also_clears_the_lease(self):
        self.put_lease(self.lease(plan='basic'))
        eng = self.engine()
        self.assertTrue(eng.is_valid)
        eng.apply_cloud_validation(False, {'status': 'revoked'}, 'License revoked')
        self.assertFalse(eng.is_valid)
        self.assertFalse(self.engine().is_valid)

    def test_trial_to_paid_upgrade_and_old_lease_replay_refused(self):
        old = self.lease(plan='trial', license_days=30, issued_at=int(time.time()) - 3600)
        self.put_lease(old)
        self.forge_legacy_store(plan='trial', license_key='MBT-TRI-REAL-KEY0')
        eng = self.engine()
        self.assertEqual(eng.plan, 'trial')
        sent = []
        with patch('backend.cloud.net_gate.network_up', return_value=True), \
                patch('requests.post', side_effect=self._portal_reply(sent, plan='annual', license_days=365)):
            ok, msg = eng.refresh_lease()
        self.assertTrue(ok, msg)
        self.assertEqual(eng.plan, 'annual')
        ok, msg = eng.install_lease(old)
        self.assertFalse(ok)
        self.assertEqual(self.engine().plan, 'annual')

    def test_reply_with_wrong_nonce_is_refused(self):
        self.forge_legacy_store(plan='basic', license_key='MBT-BAS-REAL-KEY0')
        eng = self.engine()
        r = MagicMock(status_code=200, content=b'x')
        r.json.return_value = {'lease': self.lease(plan='pro', client_nonce='not-yours')}
        with patch('backend.cloud.net_gate.network_up', return_value=True), \
                patch('requests.post', return_value=r):
            ok, _ = eng.refresh_lease()
        self.assertFalse(ok)

    def test_legacy_install_migrates_on_first_online_contact(self):
        import licensing.lease as L
        with patch.object(L, 'LEGACY_TOKEN_SUNSET_UTC', '2099-01-01'):
            self.forge_legacy_store(plan='basic', expires_at=int(time.time()) + 100 * 86400,
                                    license_key='MBT-BAS-REAL-KEY0')
            eng = self.engine()
            self.assertTrue(eng.is_valid, 'paying customer keeps trading in the window')
            self.assertTrue(eng.lease_refresh_due())
            sent = []
            with patch('backend.cloud.net_gate.network_up', return_value=True), \
                    patch('requests.post', side_effect=self._portal_reply(sent, plan='basic', license_days=100)):
                ok, msg = eng.refresh_lease()
            self.assertTrue(ok, msg)
            self.assertTrue(eng.lease_usable())
            self.assertTrue(self.engine().is_valid)

    def test_legacy_window_is_capped_at_the_sunset(self):
        import licensing.lease as L
        sunset_in_10_days = time.strftime('%Y-%m-%d', time.gmtime(time.time() + 10 * 86400))
        with patch.object(L, 'LEGACY_TOKEN_SUNSET_UTC', sunset_in_10_days):
            self.forge_legacy_store(plan='lifetime')   # claims 2036
            eng = self.engine()
            self.assertLessEqual(eng.days_remaining if eng.is_valid else 0, 10)
            self.assertTrue(eng.get_status_dict()['requires_online'])


class NoKeyPinnedKeepsOldBehaviour(IsolatedEngineBase):
    """(a) With no lease key pinned, activation works the old way.

    Production builds now pin kid mbt-lease-1 in licensing/lease.py, so this
    case clears the pin for the duration of the test to keep proving the
    pre-lease path (the rollout fallback) still works.
    """
    lease_mode = False

    def setUp(self):
        import licensing.lease as L
        p = patch.object(L, 'PINNED_LEASE_PUBLIC_KEYS', {})
        p.start()
        self.addCleanup(p.stop)
        e = patch.dict(os.environ, {'MBT_TEST_LEASE_PUBKEYS': ''})
        e.start()
        self.addCleanup(e.stop)
        L._VERIFY_CACHE.clear()
        self.addCleanup(L._VERIFY_CACHE.clear)
        super().setUp()

    def test_without_a_pinned_key_activation_works_as_before(self):
        import licensing.lease as L
        self.assertFalse(L.lease_enforcement_active())
        eng = self.engine()
        ok, msg = eng.activate_from_cloud(plan='pro', duration_days=365, license_key='MBT-PRO-OLD-PATH')
        self.assertTrue(ok, msg)
        self.assertTrue(self.engine().is_valid)


class ProductionPinEnforcesLeases(IsolatedEngineBase):
    """(b) With the real production pin (no test key), lease enforcement is on."""
    lease_mode = False

    def setUp(self):
        e = patch.dict(os.environ, {'MBT_TEST_LEASE_PUBKEYS': ''})
        e.start()
        self.addCleanup(e.stop)
        super().setUp()

    def test_production_key_is_pinned_and_enforcement_active(self):
        import licensing.lease as L
        self.assertIn('mbt-lease-1', L.PINNED_LEASE_PUBLIC_KEYS)
        self.assertIn('mbt-lease-1', L.lease_public_keys())
        self.assertTrue(L.lease_enforcement_active())

    def test_old_path_activation_without_a_lease_does_not_grant_use(self):
        eng = self.engine()
        eng.activate_from_cloud(plan='pro', duration_days=365, license_key='MBT-PRO-OLD-PATH')
        fresh = self.engine()
        self.assertFalse(fresh.is_valid, 'a legacy token must not grant use once a key is pinned')
        self.assertTrue(self.le.protected_write_block_reason(fresh))

    def test_forged_legacy_store_does_not_grant_use_under_the_real_pin(self):
        self.forge_legacy_store(plan='lifetime')
        eng = self.engine()
        self.assertFalse(eng.is_valid)
        self.assertTrue(self.le.protected_write_block_reason(eng))


class LeaseVerifierUnitTests(unittest.TestCase):
    def test_production_builds_ignore_the_test_key_hook(self):
        import licensing.lease as L
        k = Ed25519PrivateKey.generate()
        from lease_support import raw_pub_b64
        with patch.dict(os.environ, {'MBT_TEST_LEASE_PUBKEYS': f'{KID}:{raw_pub_b64(k)}',
                                     'MBT_ENV': 'production'}):
            self.assertNotIn(KID, L.lease_public_keys())
        with patch.dict(os.environ, {'MBT_TEST_LEASE_PUBKEYS': f'{KID}:{raw_pub_b64(k)}'}), \
                patch.object(L.sys, 'frozen', True, create=True):
            self.assertNotIn(KID, L.lease_public_keys())

    def test_client_module_holds_no_private_key(self):
        import licensing.lease as L
        import licensing.license_engine as le
        for mod in (L, le):
            src = open(mod.__file__, encoding='utf-8').read()
            self.assertNotIn('BEGIN PRIVATE KEY', src)
            self.assertNotIn('MBT_LICENSE_SIGNING_KEY', src)
        for v in L.PINNED_LEASE_PUBLIC_KEYS.values():
            import base64
            self.assertEqual(len(base64.b64decode(v + '=' * (-len(v) % 4))), 32)

    def test_server_payload_never_outlives_the_licence(self):
        import licensing.lease as L
        now = int(time.time())
        p = L.build_payload(typ='lease', license_id='l', org_id='o', device_id='d', device_ids=[],
                            plan='trial', entitlements={}, status='active',
                            license_expires_at=now + 2 * 86400, now=now)
        self.assertLessEqual(p['not_after'], now + 2 * 86400)
        self.assertLessEqual(p['grace_until'], now + 2 * 86400)


if __name__ == '__main__':
    unittest.main()
