"""Portal-side licence lease signer (MBT-033 / MBT-001).

Only the Portal host signs leases. The private Ed25519 key comes from the
environment and is never read from, or written to, the repository or a shop
PC:

    MBT_LICENSE_SIGNING_KEY   PEM (unencrypted PKCS#8) or base64 of the 32-byte seed
    MBT_LICENSE_SIGNING_KID   key id pinned in licensing/lease.py (default mbt-lease-1)
    MBT_LICENSE_LEASE_DAYS    lease length, 1..30 (default 14)
    MBT_LICENSE_GRACE_DAYS    signed grace after the lease, 0..7 (default 3)

Create the key with ``scripts/license_signing_key.py keygen``.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

from licensing import lease as _lease

logger = logging.getLogger('cloud.lease')

DEFAULT_KID = 'mbt-lease-1'


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return max(lo, min(hi, v))


def signing_kid() -> str:
    return (os.environ.get('MBT_LICENSE_SIGNING_KID') or DEFAULT_KID).strip() or DEFAULT_KID


def _private_key():
    return _lease.load_private_key(os.environ.get('MBT_LICENSE_SIGNING_KEY') or '')


def signer_configured() -> bool:
    try:
        _private_key()
        return True
    except Exception:
        return False


def iso_to_unix(value) -> int | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def entitlements_for(lic: dict) -> dict:
    """Server-side plan table. Nothing here comes from the client."""
    from backend.cloud.license_server import PLANS
    info = PLANS.get(str(lic.get('plan') or ''), {})
    out = {
        'max_users': int(info.get('max_users') or 0),
        'max_products': int(info.get('max_products') or 0),
        'max_devices': int(lic.get('max_devices') or info.get('max_devices') or 1),
    }
    return out


def issue(lic: dict, *, device_id: str, device_ids: list[str], status: str,
          client_nonce: str = '', now: int | None = None) -> str:
    """Sign a lease (status active) or a revocation notice for one seat."""
    key = _private_key()
    typ = 'lease' if status == _lease.STATUS_ACTIVE else 'revocation'
    if status == 'expired':
        typ = 'lease'
    payload = _lease.build_payload(
        typ=typ,
        license_id=str(lic.get('id') or ''),
        org_id=str(lic.get('org_id') or ''),
        device_id=device_id,
        device_ids=device_ids,
        plan=str(lic.get('plan') or ''),
        entitlements=entitlements_for(lic),
        status=status,
        license_expires_at=iso_to_unix(lic.get('expires_at')),
        now=now,
        lease_days=_int_env('MBT_LICENSE_LEASE_DAYS', _lease.DEFAULT_LEASE_DAYS, 1, 30),
        grace_days=_int_env('MBT_LICENSE_GRACE_DAYS', _lease.DEFAULT_GRACE_DAYS, 0, 7),
        client_nonce=client_nonce,
        key_hint=str(lic.get('license_key') or ''),
    )
    return _lease.sign_lease(payload, key, signing_kid())
