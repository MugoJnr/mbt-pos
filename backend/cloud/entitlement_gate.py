"""Server-side entitlement check for cloud writes.

The decision uses the licence stored for the authenticated organization and
device. A plan or flag sent by the client is ignored. A slow lookup is cut
off; failure does not grant the operation.
"""
from __future__ import annotations

import time
from datetime import datetime
from urllib.parse import quote

from backend.cloud.circuit_breaker import CircuitBreaker
from backend.cloud.net_gate import call_with_deadline

_BREAKER = CircuitBreaker(failure_limit=3, cool_down_s=30.0)
_LOOKUP_TIMEOUT_S = 4.0


def lookup_org_device_license(org_id: str, device_id: str) -> dict | None:
    """Active licence for this org, and for this device when a device is given."""
    from backend.cloud.platform_service import service_select

    org = quote(str(org_id or '').strip(), safe='')
    if not org:
        return None
    rows = service_select(
        'licenses',
        f'org_id=eq.{org}&status=eq.active&select=id,plan,status,expires_at&limit=20',
    ) or []
    device = str(device_id or '').strip()
    for lic in rows:
        if not isinstance(lic, dict) or not lic.get('id'):
            continue
        if device:
            acts = service_select(
                'license_activations',
                'license_id=eq.'
                + quote(str(lic['id']), safe='')
                + '&device_id=eq.'
                + quote(device, safe='')
                + '&is_active=eq.true&select=id,device_id&limit=1',
            ) or []
            if not acts:
                continue
        return {
            'status': 'active',
            'plan': lic.get('plan') or '',
            'expires_at': lic.get('expires_at'),
            'device_id': device,
            'license_id': lic.get('id'),
        }
    return None


def _lookup_with_deadline(org_id: str, device_id: str) -> dict | None:
    if not _BREAKER.allow():
        raise TimeoutError('Entitlement checks are paused after earlier failures')
    try:
        row = call_with_deadline(
            lambda: lookup_org_device_license(org_id, device_id),
            _LOOKUP_TIMEOUT_S,
            label='entitlement',
        )
    except Exception:
        _BREAKER.record_failure()
        raise
    _BREAKER.record_success()
    return row


def _expired(value) -> bool:
    if value is None or value == '':
        return False
    try:
        if isinstance(value, (int, float)):
            stamp = float(value)
        else:
            stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except Exception:
        return False
    return stamp < time.time()


def entitlement_block(org_id: str, device_id: str, client_plan=None, *, lookup=None) -> dict | None:
    """None when the operation may proceed. Otherwise an error and HTTP status.

    ``client_plan`` is accepted so callers can pass the body through, and it
    is not used.
    """
    del client_plan
    org = str(org_id or '').strip()
    device = str(device_id or '').strip()
    if not org:
        return {
            'error': 'This organization does not have an active licence for this device.',
            'status': 403,
        }
    fn = lookup or _lookup_with_deadline
    try:
        row = fn(org, device)
    except Exception:
        return {
            'error': 'Entitlement could not be confirmed. Try again shortly.',
            'status': 503,
        }
    if not isinstance(row, dict):
        return {
            'error': 'This organization does not have an active licence for this device.',
            'status': 403,
        }
    status = str(row.get('status') or '').strip().lower()
    if status not in ('active', 'trial'):
        return {
            'error': 'This organization does not have an active licence for this device.',
            'status': 403,
        }
    bound = str(row.get('device_id') or '').strip()
    if device and bound and bound != device:
        return {
            'error': 'This device is not licensed for this organization.',
            'status': 403,
        }
    if _expired(row.get('expires_at')):
        return {
            'error': 'This licence has expired.',
            'status': 403,
        }
    return None
