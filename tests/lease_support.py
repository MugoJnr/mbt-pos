"""Shared fixtures for the signed-lease regression tests (MBT-033/034/035, MBT-005/006).

A throwaway Ed25519 key pair is generated per test. Its public half is
injected through MBT_TEST_LEASE_PUBKEYS (honoured only by source-tree runs,
never by frozen or MBT_ENV=production builds); the private half lives only in
this process, standing in for the Portal's MBT_LICENSE_SIGNING_KEY. No key is
written to disk or committed.

The lease format is re-implemented here from its spec on purpose, so these
tests also run (and fail for the right reason) against the pre-lease code.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import tempfile
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

KID = 'test-lease-1'
DEVICE = 'b' * 40


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def sign(private_key, payload: dict, kid: str = KID) -> str:
    body = dict(payload)
    body['kid'] = kid
    body.setdefault('v', 1)
    pb = json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
    sig = private_key.sign(b'MBT-POS-LEASE-V1\n' + kid.encode('ascii') + b'\n' + pb)
    return '.'.join(('MBTL1', kid, _b64url(pb), _b64url(sig)))


def payload(*, device_id=DEVICE, plan='basic', status='active', typ='lease',
            issued_at=None, lease_days=14, grace_days=3, license_days=200,
            license_expires_at='auto', client_nonce='', org_id='org-qa', license_id='lic-qa'):
    now = int(time.time()) if issued_at is None else int(issued_at)
    if license_expires_at == 'auto':
        license_expires_at = now + license_days * 86400
    not_after = now + lease_days * 86400
    grace_until = not_after + grace_days * 86400
    if license_expires_at:
        not_after = min(not_after, license_expires_at)
        grace_until = min(grace_until, license_expires_at)
    return {
        'v': 1, 'typ': typ, 'license_id': license_id, 'org_id': org_id,
        'device_id': device_id, 'device_ids': [device_id], 'plan': plan,
        'entitlements': {'max_users': 5, 'max_products': 500, 'max_devices': 1},
        'status': status, 'license_expires_at': license_expires_at,
        'issued_at': now, 'not_after': not_after, 'grace_until': grace_until,
        'nonce': secrets.token_hex(16), 'client_nonce': client_nonce, 'key_hint': 'QA01',
    }


def raw_pub_b64(private_key) -> str:
    return base64.b64encode(private_key.public_key().public_bytes(
        Encoding.Raw, PublicFormat.Raw)).decode('ascii')


def seed_b64(private_key) -> str:
    from cryptography.hazmat.primitives.serialization import PrivateFormat, NoEncryption
    return base64.b64encode(private_key.private_bytes(
        Encoding.Raw, PrivateFormat.Raw, NoEncryption())).decode('ascii')


class LeaseKeyMixin:
    """Per-test key pair + env wiring. Call _lease_keys_up() in setUp."""

    def _lease_keys_up(self):
        self.priv = Ed25519PrivateKey.generate()
        env = {
            'MBT_TEST_LEASE_PUBKEYS': f'{KID}:{raw_pub_b64(self.priv)}',
            'MBT_LICENSE_SIGNING_KEY': seed_b64(self.priv),
            'MBT_LICENSE_SIGNING_KID': KID,
        }
        p = patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        try:
            import licensing.lease as L
            L._VERIFY_CACHE.clear()
            self.addCleanup(L._VERIFY_CACHE.clear)
        except ImportError:
            pass

    def lease(self, **kw) -> str:
        return sign(self.priv, payload(**kw))


class IsolatedEngineBase(LeaseKeyMixin, unittest.TestCase):
    """Licence engine on a disposable lc.db; leases required; no network."""

    lease_mode = True

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmpdir.cleanup)
        self.db_path = os.path.join(self._tmpdir.name, 'lc.db')
        if self.lease_mode:
            self._lease_keys_up()
        import licensing.license_engine as le
        self.le = le
        patches = [
            patch.object(le, '_hidden_db_path', return_value=self.db_path),
            patch.object(le, 'resolve_device_id', return_value=DEVICE),
            patch.object(le, '_get_device_fingerprint', return_value=DEVICE),
            patch.object(le, '_cloud_identity_device_ids', return_value=[]),
            patch.object(le, '_sync_cloud_identity_fingerprint', lambda *a, **k: None),
            patch('backend.cloud_backup.device_manager.get_or_create_device_id', return_value=DEVICE),
            patch('mbt_paths.get_project_root', return_value=self._tmpdir.name),
            # Any network use on these paths is a bug unless a test allows it.
            patch('backend.cloud.net_gate.network_up', return_value=False),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        le._TRUSTED_TIME_CACHE.update({'ts': None, 'fetched_at': 0.0, 'fail_until': 0.0})
        le._MASTER_SECRET_CACHE = None
        le._LEGACY_SECRET_CANDIDATES = None
        breaker = getattr(le, '_LEASE_BREAKER', None)
        if breaker is not None:
            breaker.record_success()
            breaker.cool_down_s = 60.0
        try:
            import licensing.lease as L
            p = patch.object(L, 'LEGACY_TOKEN_SUNSET_UTC', '2000-01-01')
            p.start()
            self.addCleanup(p.stop)
        except ImportError:
            pass

    def engine(self):
        return self.le.LicenseEngine()

    def put_lease(self, token: str):
        """Write a lease straight into lc.db, as a cached copy would be."""
        import sqlite3
        self.le.LicenseStore(DEVICE)  # schema
        db = sqlite3.connect(self.db_path)
        db.execute('CREATE TABLE IF NOT EXISTS lease_cache '
                   '(key TEXT PRIMARY KEY, value TEXT NOT NULL, ts INTEGER DEFAULT 0)')
        db.execute("INSERT OR REPLACE INTO lease_cache (key,value,ts) VALUES ('current',?,0)", (token,))
        db.commit()
        db.close()

    def forge_legacy_store(self, *, plan='lifetime', expires_at=None, revoked=False,
                           tampered=False, highest=None, license_key='MBT-LIF-FORG-ED00'):
        """What MBT-033 proved: rebuild K from crypto.secret/MachineGuid and write
        any value the engine's own decrypt accepts (engine helpers stand in for
        an attacker's re-implementation)."""
        le = self.le
        store = le.LicenseStore(DEVICE)
        now = int(time.time())
        exp = expires_at or int(time.mktime((2036, 11, 25, 0, 0, 0, 0, 0, 0)))
        lic = {
            'device_id': DEVICE, 'plan': plan, 'issued_at': now - 86400,
            'expires_at': exp, 'duration_days': 3650, 'activated_at': now - 86400,
            'issued_by': 'MugoByte Platform', 'license_key': license_key,
            'source': 'mbt_cloud', 'version': 2,
        }
        store.set('license_token', le.encrypt_payload(lic, DEVICE))
        store.set('revoked', revoked)
        store.set('tampered', tampered)
        if highest is not None:
            store.set('highest_ts_seen', highest)
            store.set('last_checked_ts', highest)
        store.set('cloud_license_key', license_key)
        return store
