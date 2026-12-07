"""Which MugoByte products an account actually has.

There is no entitlements table. Ownership is inferred:

- MBT POS: a cloud organization the user belongs to, a named local shop, or a
  held licence whose product_id is mbt-pos (a blank product_id counts as POS).
- MBT Pulse, ExamHub Kenya, MBT Trading: a held licence with that product_id.
  Held means active, trial, or suspended. Expired and revoked do not count.

Pulse, ExamHub and Trading have no product API in this platform. ``app_updates``
has no product column, so only MBT POS has a release feed. Trading's public
site is trading.mugobyte.com. ExamHub and Pulse have no site configured here.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

HELD_STATUSES = frozenset({'active', 'trial', 'suspended'})

_ALIASES = {
    'pos': 'mbt-pos',
    'mbtpos': 'mbt-pos',
    'mbt-pulse': 'pulse',
    'examhub': 'exam-hub',
    'examhub-kenya': 'exam-hub',
    'exam-hub-kenya': 'exam-hub',
}

# Order is the customer navigation order.
PORTAL_PRODUCTS: tuple[dict[str, Any], ...] = (
    {
        'id': 'mbt-pos',
        'name': 'MBT POS',
        'summary': 'Shops, tills, licences, reports, downloads and backups.',
        'placeholder': '',
        'product_api': True,
        'release_feed': True,
        'site_url': '',
        'portal_path': '/pos',
    },
    {
        'id': 'pulse',
        'name': 'MBT Pulse',
        'summary': 'Desktop monitor for CPU, GPU and memory. Separate Pulse licence.',
        'placeholder': (
            'Pulse licences can sit on this account. '
            'There is no Pulse release feed or product API in the portal yet.'
        ),
        'product_api': False,
        'release_feed': False,
        'site_url': '',
        'portal_path': '/pulse',
    },
    {
        'id': 'exam-hub',
        'name': 'ExamHub Kenya',
        'summary': 'Exams, classes and results.',
        'placeholder': (
            'ExamHub Kenya has no portal API, and no product site is configured here. '
            'A licence on the account is the only record.'
        ),
        'product_api': False,
        'release_feed': False,
        'site_url': '',
        'portal_path': '/examhub',
    },
    {
        'id': 'trading',
        'name': 'MBT Trading',
        'summary': 'Trading desk at trading.mugobyte.com.',
        'placeholder': (
            'MBT Trading is not connected to the portal. There is no trading API here.'
        ),
        'product_api': False,
        'release_feed': False,
        'site_url': 'https://trading.mugobyte.com',
        'portal_path': '/trading',
    },
)

_BY_ID = {item['id']: item for item in PORTAL_PRODUCTS}


def canonical_product_id(product_id: str | None) -> str:
    pid = (product_id or '').strip().lower().replace('_', '-')
    if not pid:
        return 'mbt-pos'
    return _ALIASES.get(pid, pid)


def product_spec(product_id: str | None) -> dict[str, Any] | None:
    return _BY_ID.get(canonical_product_id(product_id))


def _org_rows(organizations: list[dict] | None) -> list[dict]:
    out = []
    seen = set()
    for org in organizations or []:
        oid = str((org or {}).get('id') or '').strip()
        if not oid or oid in seen:
            continue
        seen.add(oid)
        source = 'local_shop' if oid == 'local-primary' else 'organization'
        out.append({
            'id': oid,
            'name': (org or {}).get('name') or 'Organization',
            'role': (org or {}).get('role') or '',
            'source': source,
        })
    return out


def _license_rows(licenses: list[dict] | None) -> list[dict]:
    out = []
    seen = set()
    for lic in licenses or []:
        lid = str((lic or {}).get('id') or '')
        if lid and lid in seen:
            continue
        if lid:
            seen.add(lid)
        status = str((lic or {}).get('status') or 'active').strip().lower()
        out.append({
            'product_id': canonical_product_id((lic or {}).get('product_id')),
            'status': status,
            'held': status in HELD_STATUSES,
        })
    return out


def build_account_products(
    *,
    organizations: list[dict] | None,
    licenses: list[dict] | None,
    cloud_configured: bool,
) -> dict:
    """Pure entitlement snapshot. Does not invent products or counts."""
    orgs = _org_rows(organizations)
    held = _license_rows(licenses)
    cloud_orgs = [org for org in orgs if org['source'] == 'organization']
    products = []
    for spec in PORTAL_PRODUCTS:
        pid = spec['id']
        matched = [row for row in held if row['product_id'] == pid]
        active = [row for row in matched if row['held']]
        sources: list[str] = []
        if pid == 'mbt-pos' and cloud_orgs:
            sources.append('organization')
        elif pid == 'mbt-pos' and orgs:
            sources.append('local_shop')
        if active:
            sources.append('license')
        entitled = bool(sources) if pid == 'mbt-pos' else bool(active)
        products.append({
            'id': pid,
            'name': spec['name'],
            'summary': spec['summary'],
            'placeholder': spec['placeholder'],
            'entitled': entitled,
            'sources': sources,
            'license_count': len(active),
            'license_total': len(matched),
            'organization_count': len(orgs) if pid == 'mbt-pos' and entitled else 0,
            'organizations': orgs if pid == 'mbt-pos' and entitled else [],
            'product_api': bool(spec['product_api']),
            'release_feed': bool(spec['release_feed']),
            'site_url': spec['site_url'],
            'portal_path': spec['portal_path'],
        })
    return {
        'cloud_configured': bool(cloud_configured),
        'products': products,
    }


def attach_local_shop(payload: dict, shop: dict) -> dict:
    """Add a named local shop as MBT POS when the account has no POS seat yet."""
    if not shop or not str(shop.get('id') or '').strip() or not str(shop.get('name') or '').strip():
        return payload
    products = []
    for product in payload.get('products') or []:
        if product.get('id') != 'mbt-pos' or product.get('entitled'):
            products.append(product)
            continue
        org = {
            'id': str(shop.get('id')),
            'name': shop.get('name') or 'Shop',
            'role': shop.get('role') or 'owner',
            'source': 'local_shop',
        }
        sources = list(product.get('sources') or [])
        if 'local_shop' not in sources:
            sources.append('local_shop')
        products.append({
            **product,
            'entitled': True,
            'sources': sources,
            'organization_count': 1,
            'organizations': [org],
        })
    return {**payload, 'products': products}


def load_account_entitlements(user: dict | None) -> dict:
    """Read this caller's orgs and licences. Never lists another account."""
    user = user or {}
    raw_id = user.get('id')
    uid = str(raw_id).strip() if raw_id and not isinstance(raw_id, int) else ''
    email = str(user.get('email') or '').strip().lower()
    from backend.cloud_backup.paths import is_cloud_configured
    configured = bool(is_cloud_configured())
    orgs: list[dict] = []
    licenses: list[dict] = []
    if configured and uid:
        from backend.cloud.platform_service import (
            licenses_assigned_to_email,
            list_licenses_for_org,
            list_organizations_for_user,
        )
        orgs = list_organizations_for_user(uid, email, allow_create=False) or []
        seen = set()
        for org in orgs:
            oid = str(org.get('id') or '')
            if not oid or oid == 'local-primary' or oid in seen:
                continue
            seen.add(oid)
            licenses.extend(list_licenses_for_org(oid) or [])
        if email:
            licenses.extend(licenses_assigned_to_email(email) or [])
    return build_account_products(
        organizations=orgs,
        licenses=licenses,
        cloud_configured=configured,
    )


def portal_health_snapshot(
    *,
    cloud_configured: bool,
    service_role: bool,
    version: dict | None = None,
) -> dict:
    """Portal process health. Booleans only — no keys, URLs or secrets."""
    checks = [
        {
            'id': 'api',
            'name': 'Portal API',
            'ok': True,
            'detail': 'This process answered the health request.',
            'weight': 40,
        },
        {
            'id': 'cloud',
            'name': 'Cloud connection',
            'ok': bool(cloud_configured),
            'detail': (
                'Cloud credentials are configured on this server.'
                if cloud_configured else
                'Cloud is not configured on this server.'
            ),
            'weight': 30,
        },
        {
            'id': 'service_role',
            'name': 'Admin data access',
            'ok': bool(service_role),
            'detail': (
                'The server can list Portal users and organizations.'
                if service_role else
                'Admin user and organization lists are not configured on this server.'
            ),
            'weight': 30,
        },
    ]
    weight = sum(int(item['weight']) for item in checks) or 1
    score = round(sum(int(item['weight']) for item in checks if item['ok']) * 100 / weight)
    if all(item['ok'] for item in checks):
        overall = 'healthy'
    elif any(item['ok'] for item in checks):
        overall = 'warn'
    else:
        overall = 'err'
    ver = version if isinstance(version, dict) else {}
    safe_version = {}
    for key in ('version', 'build', 'channel'):
        if ver.get(key):
            safe_version[key] = ver.get(key)
    return {
        'score': score,
        'overall': overall,
        'checks': checks,
        'time': datetime.now(timezone.utc).isoformat(),
        'version': safe_version,
        'scope': 'portal',
    }
