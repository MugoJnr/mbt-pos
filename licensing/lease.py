"""Signed licence leases (MBT-033/034/035, MBT-005/006).

Trust model
-----------
The MugoByte Portal holds an Ed25519 private key and is the only party that
can mint a lease. A lease is a short-lived, device-bound grant:

    {v, typ, kid, license_id, org_id, device_id, device_ids, plan,
     entitlements, status, license_expires_at, issued_at, not_after,
     grace_until, nonce, client_nonce, key_hint}

The till ships only the public key (``PINNED_LEASE_PUBLIC_KEYS`` below). It
verifies, it never signs. ``lc.db`` is just a cache of the last lease the
server sent: editing it breaks the signature, so the worst a local user can
do is delete it (which removes their own entitlement).

Token format (ASCII, one line)::

    MBTL1.<kid>.<base64url(payload json)>.<base64url(signature)>

The signature covers ``MBT-POS-LEASE-V1\\n<kid>\\n<payload bytes>``.

Nothing in this module touches the network or the local licence secret.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from typing import Iterable, Optional

LEASE_PREFIX = 'MBTL1'
_SIG_CONTEXT = b'MBT-POS-LEASE-V1\n'
LEASE_VERSION = 1

# Server defaults (the server decides; the client only reads the signed values).
DEFAULT_LEASE_DAYS = 14
DEFAULT_GRACE_DAYS = 3
MAX_LEASE_TOKEN_LEN = 8192

# Production lease public keys: kid -> base64 (standard or url-safe) of the raw
# 32-byte Ed25519 public key. Empty until the owner creates the Portal signing
# key with ``scripts/license_signing_key.py keygen`` and pastes the printed
# line here. While this is empty the till keeps the old (local) licence
# behaviour, because without a pinned key nothing could ever verify.
PINNED_LEASE_PUBLIC_KEYS: dict[str, str] = {'mbt-lease-1': 'M33LcxmKRRJ06yHWEg9H7UA29hLhUSms60uqdjRWYqg='}

# Legacy local tokens (the pre-lease lc.db format) keep working on a till that
# has a pinned key but has not yet received a lease, up to this date (UTC).
# Set it to roughly release date + 60 days when the production key is pinned.
# After it, a till must have fetched a lease from the Portal once.
LEGACY_TOKEN_SUNSET_UTC = '2027-03-31'

_KID_RE = re.compile(r'^[A-Za-z0-9_.-]{1,40}$')
STATUS_ACTIVE = 'active'
LEASE_TYPES = ('lease', 'revocation')


class LeaseError(Exception):
    def __init__(self, code: str, message: str = ''):
        super().__init__(message or code)
        self.code = code


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _b64_decode_any(text: str) -> bytes:
    s = (text or '').strip()
    pad = '=' * (-len(s) % 4)
    if '-' in s or '_' in s:
        return base64.urlsafe_b64decode(s + pad)
    return base64.b64decode(s + pad)


def canonical_payload(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True).encode('ascii')


def _signed_message(kid: str, payload_bytes: bytes) -> bytes:
    return _SIG_CONTEXT + kid.encode('ascii') + b'\n' + payload_bytes


# ── key handling ────────────────────────────────────────────────────────────

def _harness_override_allowed() -> bool:
    """Test-only key injection. Never honoured by frozen or production builds."""
    if getattr(sys, 'frozen', False):
        return False
    if (os.environ.get('MBT_ENV') or '').strip().lower() in ('prod', 'production'):
        return False
    return True


def _parse_key_map(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (text or '').split(','):
        part = part.strip()
        if not part or ':' not in part:
            continue
        kid, val = part.split(':', 1)
        kid, val = kid.strip(), val.strip()
        if _KID_RE.match(kid) and val:
            out[kid] = val
    return out


def lease_public_keys() -> dict:
    """kid -> Ed25519PublicKey. Pinned constants, plus a source-tree test hook."""
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except Exception:  # pragma: no cover - cryptography ships in every build
        return {}
    raw: dict[str, str] = dict(PINNED_LEASE_PUBLIC_KEYS)
    if _harness_override_allowed():
        raw.update(_parse_key_map(os.environ.get('MBT_TEST_LEASE_PUBKEYS') or ''))
    keys = {}
    for kid, b64 in raw.items():
        try:
            data = _b64_decode_any(b64)
            if len(data) != 32:
                continue
            keys[kid] = Ed25519PublicKey.from_public_bytes(data)
        except Exception:
            continue
    return keys


def lease_enforcement_active() -> bool:
    """True when this build can verify leases, so leases are required."""
    return bool(lease_public_keys())


def legacy_sunset_ts() -> int:
    from datetime import datetime, timezone
    try:
        d = datetime.strptime(LEGACY_TOKEN_SUNSET_UTC, '%Y-%m-%d')
        return int(d.replace(tzinfo=timezone.utc).timestamp())
    except Exception:
        return 0


def load_private_key(text: str):
    """Ed25519 private key from PEM, or base64 of the 32-byte seed."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    t = (text or '').strip()
    if not t:
        raise LeaseError('no_signing_key', 'Lease signing key is not configured')
    if t.startswith('-----BEGIN'):
        key = load_pem_private_key(t.encode('ascii'), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise LeaseError('bad_signing_key', 'Lease signing key must be Ed25519')
        return key
    seed = _b64_decode_any(t)
    if len(seed) != 32:
        raise LeaseError('bad_signing_key', 'Lease signing key seed must be 32 bytes')
    return Ed25519PrivateKey.from_private_bytes(seed)


def public_key_b64(private_key) -> str:
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    raw = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(raw).decode('ascii')


# ── sign / verify ───────────────────────────────────────────────────────────

def sign_lease(payload: dict, private_key, kid: str) -> str:
    """Server side only. The till never has a private key."""
    if not _KID_RE.match(kid or ''):
        raise LeaseError('bad_kid', 'Invalid key id')
    body = dict(payload)
    body['kid'] = kid
    body.setdefault('v', LEASE_VERSION)
    payload_bytes = canonical_payload(body)
    sig = private_key.sign(_signed_message(kid, payload_bytes))
    return '.'.join((LEASE_PREFIX, kid, _b64url_encode(payload_bytes), _b64url_encode(sig)))


def looks_like_lease(token) -> bool:
    return isinstance(token, str) and token.startswith(LEASE_PREFIX + '.')


_VERIFY_CACHE: dict[tuple, dict] = {}
_VERIFY_CACHE_MAX = 16


def verify_lease(token: str, *, public_keys: Optional[dict] = None) -> dict:
    """Return the signed payload or raise LeaseError. Pure CPU, no I/O."""
    if not isinstance(token, str) or not token or len(token) > MAX_LEASE_TOKEN_LEN:
        raise LeaseError('malformed', 'Lease is missing or too long')
    parts = token.strip().split('.')
    if len(parts) != 4 or parts[0] != LEASE_PREFIX:
        raise LeaseError('malformed', 'Not a lease token')
    _prefix, kid, payload_b64, sig_b64 = parts
    if not _KID_RE.match(kid):
        raise LeaseError('malformed', 'Bad key id')
    keys = lease_public_keys() if public_keys is None else public_keys
    key = keys.get(kid)
    if key is None:
        raise LeaseError('unknown_key', 'Lease was signed with a key this build does not trust')
    try:
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        key_raw = key.public_bytes(Encoding.Raw, PublicFormat.Raw)
    except Exception:
        key_raw = b''
    cache_key = (token, key_raw) if key_raw else None
    hit = _VERIFY_CACHE.get(cache_key) if cache_key else None
    if hit is not None:
        return dict(hit)
    try:
        payload_bytes = _b64_decode_any(payload_b64)
        sig = _b64_decode_any(sig_b64)
    except Exception:
        raise LeaseError('malformed', 'Lease encoding is invalid')
    try:
        from cryptography.exceptions import InvalidSignature
        try:
            key.verify(sig, _signed_message(kid, payload_bytes))
        except InvalidSignature:
            raise LeaseError('bad_signature', 'Lease signature is invalid')
    except LeaseError:
        raise
    except Exception:
        raise LeaseError('bad_signature', 'Lease signature could not be checked')
    try:
        payload = json.loads(payload_bytes.decode('ascii'))
    except Exception:
        raise LeaseError('malformed', 'Lease payload is not JSON')
    if not isinstance(payload, dict) or payload.get('kid') != kid:
        raise LeaseError('malformed', 'Lease key id mismatch')
    if payload.get('v') != LEASE_VERSION or payload.get('typ') not in LEASE_TYPES:
        raise LeaseError('malformed', 'Unsupported lease version')
    for field in ('issued_at', 'not_after'):
        if not isinstance(payload.get(field), int):
            raise LeaseError('malformed', f'Lease {field} missing')
    if cache_key is not None:
        if len(_VERIFY_CACHE) >= _VERIFY_CACHE_MAX:
            _VERIFY_CACHE.clear()
        _VERIFY_CACHE[cache_key] = dict(payload)
    return payload


# ── decision ────────────────────────────────────────────────────────────────

DECISION_VALID = 'valid'            # inside not_after
DECISION_GRACE = 'grace'            # past not_after, inside signed grace_until
DECISION_NEEDS_ONLINE = 'needs_online'  # past grace, licence itself still in date
DECISION_EXPIRED = 'expired'        # the licence term itself ended
DECISION_REVOKED = 'revoked'        # server said revoked / suspended
DECISION_WRONG_DEVICE = 'wrong_device'


@dataclass
class LeaseDecision:
    decision: str
    payload: dict
    now: int
    seconds_left: int = 0

    @property
    def grants_use(self) -> bool:
        return self.decision in (DECISION_VALID, DECISION_GRACE)


def lease_device_ids(payload: dict) -> list[str]:
    ids = []
    for v in [payload.get('device_id')] + list(payload.get('device_ids') or []):
        s = str(v or '').strip()
        if s and s not in ids:
            ids.append(s)
    return ids


def decide(payload: dict, *, device_ids: Iterable[str], now: int) -> LeaseDecision:
    """Turn a verified payload into a decision.

    ``now`` is never allowed below the server-signed ``issued_at``: a clock
    set backwards cannot make a lease look newer than when it was issued, so
    the most a rolled-back clock can buy is the remainder of the lease window
    the server already granted for the plan already paid for.
    """
    issued = int(payload.get('issued_at') or 0)
    eff_now = max(int(now), issued)
    mine = {str(d or '').strip() for d in device_ids if str(d or '').strip()}
    if not mine.intersection(lease_device_ids(payload)):
        return LeaseDecision(DECISION_WRONG_DEVICE, payload, eff_now)
    status = str(payload.get('status') or '').lower()
    if payload.get('typ') == 'revocation' or status in ('revoked', 'suspended'):
        return LeaseDecision(DECISION_REVOKED, payload, eff_now)
    lic_exp = payload.get('license_expires_at')
    if status == 'expired' or (isinstance(lic_exp, int) and lic_exp and eff_now > lic_exp):
        return LeaseDecision(DECISION_EXPIRED, payload, eff_now)
    if status != STATUS_ACTIVE:
        return LeaseDecision(DECISION_REVOKED, payload, eff_now)
    not_after = int(payload.get('not_after') or 0)
    if eff_now <= not_after:
        return LeaseDecision(DECISION_VALID, payload, eff_now, not_after - eff_now)
    grace_until = int(payload.get('grace_until') or not_after)
    if isinstance(lic_exp, int) and lic_exp:
        grace_until = min(grace_until, lic_exp)
    if eff_now <= grace_until:
        return LeaseDecision(DECISION_GRACE, payload, eff_now, grace_until - eff_now)
    return LeaseDecision(DECISION_NEEDS_ONLINE, payload, eff_now)


def build_payload(*, typ: str, license_id: str, org_id: str, device_id: str,
                  device_ids: Iterable[str], plan: str, entitlements: dict,
                  status: str, license_expires_at: Optional[int], now: Optional[int] = None,
                  lease_days: int = DEFAULT_LEASE_DAYS, grace_days: int = DEFAULT_GRACE_DAYS,
                  client_nonce: str = '', key_hint: str = '') -> dict:
    """Server helper: a payload whose window never outlives the licence term."""
    import secrets
    now = int(time.time()) if now is None else int(now)
    not_after = now + max(1, int(lease_days)) * 86400
    grace_until = not_after + max(0, int(grace_days)) * 86400
    if isinstance(license_expires_at, int) and license_expires_at:
        not_after = min(not_after, license_expires_at)
        grace_until = min(grace_until, license_expires_at)
    ids = []
    for v in [device_id] + list(device_ids or []):
        s = str(v or '').strip()
        if s and s not in ids:
            ids.append(s)
    return {
        'v': LEASE_VERSION,
        'typ': typ,
        'license_id': str(license_id or ''),
        'org_id': str(org_id or ''),
        'device_id': str(device_id or ''),
        'device_ids': ids[:6],
        'plan': str(plan or ''),
        'entitlements': dict(entitlements or {}),
        'status': str(status or ''),
        'license_expires_at': int(license_expires_at) if license_expires_at else None,
        'issued_at': now,
        'not_after': int(not_after),
        'grace_until': int(grace_until),
        'nonce': secrets.token_hex(16),
        'client_nonce': str(client_nonce or '')[:64],
        'key_hint': str(key_hint or '')[-4:],
    }
