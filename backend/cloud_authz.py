"""Authorisation helpers for cloud-facing routes (MBT-002, MBT-003, MBT-004).

Principles
- A local till session is NOT the cloud owner. The shop's stored cloud identity
  may be *delegated* to a local session only when that account holds an
  explicit local permission. Cashiers and viewers never get it.
- A Supabase login proves "some platform user", not "belongs to this shop".
  Shop-local data routes admit a Supabase user only when they own or belong to
  the organisation this shop is linked to (or are a server-controlled
  platform_admin).
- Everything here fails closed: an error is a denial.
"""
from __future__ import annotations

import logging
import time
from typing import Optional

logger = logging.getLogger('cloud_authz')

# Routes whose handlers perform their own organisation checks (Portal API).
CLOUD_SCOPED_PREFIXES = ('/api/cloud/', '/api/platform/', '/api/public/', '/api/auth/')

# Local permission needed before a local session may borrow the shop's cloud
# identity at all (read of org-scoped data), and for each org-admin action.
DELEGATE_READ_PERMISSION = 'settings.view'      # manager, admin, superadmin
DELEGATE_ADMIN_PERMISSION = 'settings.edit'     # admin, superadmin (not grantable)
LICENCE_ADMIN_PERMISSION = 'license.manage'     # superadmin only (not grantable)
ANALYTICS_PERMISSION = 'reports.view_all'
FINANCE_ANALYTICS_PERMISSION = 'accounting.view_reports'

_MEMBERSHIP_TTL = 60.0
_membership_cache: dict[tuple[str, str], tuple[float, bool]] = {}


def is_local_session(g_obj) -> bool:
    """True for a till/dashboard session authenticated by the local JWT."""
    return str(getattr(g_obj, 'auth_provider', '') or '') == 'local'


def local_has_permission(user: dict, action: str) -> bool:
    from desktop.utils.security import has_permission
    return bool(has_permission(user or {}, action))


def shop_org_ids() -> set[str]:
    """Organisation ids this shop is linked to (from the stored cloud identity)."""
    ids: set[str] = set()
    try:
        from backend.cloud_backup.paths import load_identity
        ident = load_identity() or {}
        org = str(ident.get('org_id') or '').strip()
        if org:
            ids.add(org)
        owner = str(ident.get('user_id') or '').strip()
        if not ids and owner:
            from backend.cloud.platform_service import list_organizations_for_user
            for item in list_organizations_for_user(owner) or []:
                oid = str((item or {}).get('id') or '').strip()
                if oid:
                    ids.add(oid)
    except Exception:
        logger.warning('shop org lookup failed', exc_info=True)
        return set()
    return ids


def shop_owner_user_id() -> str:
    try:
        from backend.cloud_backup.paths import load_identity
        return str((load_identity() or {}).get('user_id') or '').strip()
    except Exception:
        return ''


def supabase_user_belongs_to_shop(user_id: str, platform_role: str = '') -> bool:
    """Membership of the organisation linked to this shop. Fails closed."""
    uid = str(user_id or '').strip()
    if not uid:
        return False
    if str(platform_role or '').lower() == 'platform_admin':
        return True
    now = time.time()
    cached = _membership_cache.get((uid, 'shop'))
    if cached and now - cached[0] < _MEMBERSHIP_TTL:
        return cached[1]
    ok = False
    try:
        if uid == shop_owner_user_id():
            ok = True
        else:
            from backend.cloud.platform_service import get_org_membership
            for org_id in shop_org_ids():
                if get_org_membership(uid, org_id):
                    ok = True
                    break
    except Exception:
        logger.warning('shop membership check failed', exc_info=True)
        ok = False
    _membership_cache[(uid, 'shop')] = (now, ok)
    return ok


def clear_membership_cache() -> None:
    _membership_cache.clear()


def path_is_cloud_scoped(path: str) -> bool:
    p = path or ''
    return any(p.startswith(prefix) for prefix in CLOUD_SCOPED_PREFIXES)


def cloud_identity_for_session(g_obj) -> str:
    """Cloud user id to authorise against, derived from THIS request's session.

    - Supabase session: the caller's own Supabase user id.
    - Local session: the shop's stored cloud identity, delegated ONLY when the
      local account holds DELEGATE_READ_PERMISSION. Otherwise '' (no identity).
    """
    user = getattr(g_obj, 'current_user', None) or {}
    provider = str(getattr(g_obj, 'auth_provider', '') or '')
    uid = user.get('id')
    if provider == 'supabase' and uid:
        return str(uid)
    if provider == 'local':
        if not local_has_permission(user, DELEGATE_READ_PERMISSION):
            return ''
        return shop_owner_user_id()
    return ''


def trusted_platform_role(g_obj) -> str:
    """platform_role is trusted only for server-validated sessions."""
    provider = str(getattr(g_obj, 'auth_provider', '') or '')
    if provider in ('supabase', 'test-developer'):
        return str((getattr(g_obj, 'current_user', None) or {}).get('role') or '')
    return ''


def local_action_denied(g_obj, permission: str) -> Optional[str]:
    """For org-admin operations: a LOCAL session needs `permission` explicitly.

    Returns an error message when denied, None when allowed or when the
    session is not local (Supabase sessions are checked against org roles).
    """
    if not is_local_session(g_obj):
        return None
    user = getattr(g_obj, 'current_user', None) or {}
    if local_has_permission(user, permission):
        return None
    return 'Your account is not allowed to do this.'
