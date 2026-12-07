"""
MBT Cloud — License Server.
Cloud licensing with trial/monthly/annual/lifetime plans.
Replaces Telegram-based license admin commands.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from runtime_security import get_activation_hmac_secret
from backend.cloud.pgrest import eq_value as _pg_eq

logger = logging.getLogger('cloud.license')


def _utc_stamp() -> str:
    """A real UTC instant. Naive local time was being stored with a +00:00 label."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _licence_now_utc() -> datetime:
    """Current UTC instant. An isolated QA portal may shift this with its clock file."""
    try:
        from backend.cloud.qa_license_store import qa_clock_utc
        shifted = qa_clock_utc()
        if shifted is not None:
            return shifted
    except Exception:
        pass
    return datetime.now(timezone.utc)


def _as_utc(value) -> datetime:
    """Parse a licence instant as UTC. A trailing Z is UTC, not local time."""
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).strip().replace('Z', '+00:00'))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)

PLANS = {
    'trial': {'days': 30, 'max_devices': 1, 'max_products': 100, 'max_users': 2},
    'basic': {'days': 30, 'max_devices': 1, 'max_products': 500, 'max_users': 5},
    'pro': {'days': 30, 'max_devices': 3, 'max_products': 5000, 'max_users': 20},
    'monthly': {'days': 30, 'max_devices': 2, 'max_products': 2000, 'max_users': 10},
    'annual': {'days': 365, 'max_devices': 3, 'max_products': 5000, 'max_users': 20},
    'lifetime': {'days': 36500, 'max_devices': 5, 'max_products': 99999, 'max_users': 50},
}

LICENSE_STATUSES = ('active', 'suspended', 'expired', 'revoked', 'trial')

# Portal product ids accepted for cloud licensing (catalog + claim filter).
KNOWN_PRODUCT_IDS = frozenset({
    'mbt-pos',
    'pulse',
    'exam-hub',
    'erp',
    'crm',
    'hr',
    'inventory',
    'accounting',
    'payroll',
    'school',
    'hospital',
    'farm',
    'trading',
    'media',
    'ai',
    'marketplace',
    'developer',
})
DEFAULT_PRODUCT_ID = 'mbt-pos'

# MBT-031: device aliases sent by a client are only hints. MBT-PC-* ids are
# short (32-bit) and shown in the UI, so one only counts as "this PC" when the
# server's own devices table (in the licence's organisation) links it to the
# primary id. 40/64-hex hardware fingerprints are long hashes of the Windows
# MachineGuid and are used as before. Anything else is ignored.
_MBT_PC_ID_RE = re.compile(r'^MBT-PC-[A-Z0-9]{4,16}$')
_FINGERPRINT_RE = re.compile(r'^(?:[0-9a-f]{40}|[0-9a-f]{64})$')
MAX_DEVICE_ALIASES = 4


def _is_fingerprint(value: str) -> bool:
    return bool(_FINGERPRINT_RE.match(str(value or '').strip().lower()))


def _alias_format_ok(value: str) -> bool:
    v = str(value or '').strip()
    return bool(_MBT_PC_ID_RE.match(v)) or _is_fingerprint(v)


def normalize_product_id(product_id: str | None) -> str:
    pid = (product_id or '').strip().lower().replace('_', '-')
    if not pid:
        return DEFAULT_PRODUCT_ID
    if pid in KNOWN_PRODUCT_IDS:
        return pid
    # Allow forward-compatible ids that look like catalog slugs.
    if all(c.isalnum() or c in '-.' for c in pid) and 2 <= len(pid) <= 64:
        return pid
    return DEFAULT_PRODUCT_ID


def generate_license_key(plan: str = 'trial', product_id: str | None = None) -> str:
    """Generate a unique license key (MBT-… for all portal products)."""
    _ = normalize_product_id(product_id)  # reserved for future per-product prefixes
    prefix = plan.upper()[:3]
    # 80 random bits in five groups (was 48 bits in three, MBT-015). Older
    # three-group keys stay valid: nothing parses the group count.
    token = secrets.token_hex(10).upper()
    return 'MBT-' + prefix + '-' + '-'.join(token[i:i + 4] for i in range(0, 20, 4))


def _with_signed_lease(payload: dict, lic: dict, device_id: str) -> dict:
    """Attach a signed lease when this server holds the private key.

    Missing key or a signing error leaves the existing activation result
    unchanged. An unsigned lease is never added.
    """
    try:
        from backend.cloud.lease_signer import issue_lease
        token = issue_lease({
            'device_id': device_id,
            'org_id': (lic or {}).get('org_id') or '',
            'plan': (lic or {}).get('plan') or 'basic',
            'status': 'active',
            'license_expires_at': (lic or {}).get('expires_at'),
            'entitlements': ['pos', 'cloud_sync'],
        })
    except Exception as exc:
        logger.warning('Signed lease was not issued: %s', exc)
        token = None
    if not token:
        return payload
    issued = dict(payload)
    issued['signed_lease'] = token
    return issued


def generate_activation_token(license_key: str, device_id: str, secret: str = '') -> str:
    """Generate a secure activation token for a device."""
    payload = f'{license_key}:{device_id}:{datetime.now().strftime("%Y%m%d")}'
    signing_secret = secret or get_activation_hmac_secret()
    return hmac.new(
        signing_secret.encode(),
        payload.encode(),
        hashlib.sha256,
    ).hexdigest()[:32]


class CloudLicenseServer:
    """Manages licenses in Supabase cloud (service-role for server APIs)."""

    def __init__(self):
        self._client = None

    def _get_client(self):
        if self._client is None:
            from backend.cloud_backup.supabase_client import SupabaseClient
            self._client = SupabaseClient()
        return self._client

    def _rows(self, table: str, query: str) -> list:
        from backend.cloud.platform_service import service_select
        return service_select(table, query)

    def _insert(self, table: str, row: dict, upsert: bool = False, on_conflict: str = ''):
        from backend.cloud.platform_service import service_insert
        return service_insert(table, row, upsert=upsert, on_conflict=on_conflict)

    def _update(self, table: str, query: str, patch: dict):
        from backend.cloud.platform_service import service_update
        return service_update(table, query, patch)

    def create_license(self, org_id: str, plan: str = 'monthly', max_devices: int | None = None,
                       notes: str = '', created_by: str | None = None,
                       assigned_email: str = '', reserved_device_id: str = '',
                       product_id: str | None = None) -> dict:
        """Create a paid plan license. Optionally pre-assign to email / device."""
        plan_info = PLANS.get(plan) or PLANS['monthly']
        pid = normalize_product_id(product_id)
        key = generate_license_key(plan if plan in PLANS else 'monthly', pid)
        expires = datetime.now() + timedelta(days=plan_info['days'])
        devices = max_devices or plan_info['max_devices']
        email = (assigned_email or '').strip().lower()
        reserved = (reserved_device_id or '').strip()
        if email and '@' not in email:
            raise ValueError('assigned_email must be a valid email address')

        row = {
            'org_id': org_id,
            'license_key': key,
            'plan': plan if plan in PLANS else 'monthly',
            'status': 'active',
            'max_devices': devices,
            'activated_devices': 0,
            'expires_at': expires.isoformat(),
            'notes': notes,
            'product_id': pid,
            'claim_status': 'reserved' if email or reserved else 'unassigned',
        }
        if email:
            row['assigned_email'] = email
            row['assigned_at'] = _utc_stamp()
        if reserved:
            row['reserved_device_id'] = reserved
        if created_by:
            row['created_by'] = created_by

        try:
            return self._create_license_row(
                row, created_by=created_by, plan=plan, key=key, email=email, reserved=reserved,
            )
        except Exception as e:
            # Resilient fallback when assign / product columns are not yet migrated
            msg = str(e).lower()
            missing_product = any(
                tok in msg for tok in ('product_id', '42703', 'pgrst204')
            )
            if missing_product and 'product_id' in row:
                logger.warning(
                    'create_license: product_id column missing (%s); retrying without it', e
                )
                row.pop('product_id', None)
                try:
                    return self._create_license_row(
                        row, created_by=created_by, plan=plan, key=key, email=email, reserved=reserved,
                    )
                except Exception:
                    pass
            if email or reserved:
                missing = any(
                    tok in msg for tok in (
                        'assigned_email', 'reserved_device_id', 'claim_status',
                        'assigned_at', '42703', 'pgrst204',
                    )
                )
                if missing:
                    logger.warning(
                        'create_license: assign columns missing (%s); retrying without them', e
                    )
                    base = {
                        'org_id': org_id,
                        'license_key': key,
                        'plan': plan if plan in PLANS else 'monthly',
                        'status': 'active',
                        'max_devices': devices,
                        'activated_devices': 0,
                        'expires_at': expires.isoformat(),
                        'notes': notes,
                    }
                    if 'product_id' in row:
                        base['product_id'] = pid
                    if created_by:
                        base['created_by'] = created_by
                    return self._create_license_row(
                        base, created_by=created_by, plan=plan, key=key, email='', reserved='',
                    )
            raise

    def _create_license_row(
        self,
        row: dict,
        *,
        created_by: str | None,
        plan: str,
        key: str,
        email: str,
        reserved: str,
    ) -> dict:
        result = self._insert('licenses', row)
        lid = result.get('id') if isinstance(result, dict) else None
        if lid:
            self._log_history(lid, 'created', created_by, {
                'plan': plan, 'key': key,
                'assigned_email': email or None,
                'reserved_device_id': reserved or None,
            })
        return result

    def assign_license(
        self,
        license_id: str,
        *,
        assigned_email: str | None = None,
        reserved_device_id: str | None = None,
        clear: bool = False,
        actor: str | None = None,
    ) -> tuple[bool, str, dict | None]:
        """Reserve a license for a customer email and/or hardware device id."""
        from urllib.parse import quote
        rows = self._rows('licenses', f'id=eq.{quote(license_id, safe="")}&select=*')
        if not rows:
            return False, 'License not found', None
        lic = rows[0]
        if lic.get('status') in ('revoked',):
            return False, 'Cannot assign a revoked license', None

        if clear:
            patch = {
                'assigned_email': None,
                'assigned_user_id': None,
                'reserved_device_id': None,
                'claim_status': 'unassigned',
                'assigned_at': None,
            }
            self._update('licenses', f'id=eq.{quote(license_id, safe="")}', patch)
            self._log_history(license_id, 'unassigned', actor, {})
            refreshed = self._rows('licenses', f'id=eq.{quote(license_id, safe="")}&select=*')
            return True, 'Assignment cleared', refreshed[0] if refreshed else lic

        email = (assigned_email if assigned_email is not None else lic.get('assigned_email') or '')
        email = str(email or '').strip().lower()
        reserved = (
            reserved_device_id if reserved_device_id is not None
            else lic.get('reserved_device_id') or ''
        )
        reserved = str(reserved or '').strip()
        if email and '@' not in email:
            return False, 'assigned_email must be a valid email address', None
        if not email and not reserved:
            return False, 'Provide an email and/or reserved device id', None

        already = self._find_active_activation(
            lic['id'],
            self._activation_device_ids(reserved, None),
        )
        if not already:
            already = self._find_active_activation(lic['id'], [reserved] if reserved else [])
        # Re-assigning email on an already-activated seat must not look unclaimed.
        has_seat = bool(already) or int(lic.get('activated_devices') or 0) > 0
        patch = {
            'assigned_email': email or None,
            'reserved_device_id': reserved or None,
            'claim_status': 'claimed' if has_seat else 'reserved',
            'assigned_at': _utc_stamp(),
        }
        self._update('licenses', f'id=eq.{quote(license_id, safe="")}', patch)
        self._log_history(license_id, 'assigned', actor, {
            'assigned_email': email or None,
            'reserved_device_id': reserved or None,
        })
        refreshed = self._rows('licenses', f'id=eq.{quote(license_id, safe="")}&select=*')
        return True, 'License assigned', refreshed[0] if refreshed else {**lic, **patch}

    def find_licenses_for_email(
        self,
        email: str,
        org_id: str | None = None,
        product_id: str | None = None,
    ) -> list[dict]:
        """Licenses reserved for this customer email (org/product-scoped when provided)."""
        from urllib.parse import quote
        em = (email or '').strip().lower()
        if not em:
            return []
        # Fetch by email first (works before product_id migration), then filter in Python.
        q = f'assigned_email=eq.{quote(em, safe="")}&select=*&order=created_at.desc'
        if org_id:
            q = f'org_id=eq.{quote(org_id, safe="")}&' + q
        rows = self._rows('licenses', q) or []
        pid = (product_id or '').strip()
        if not pid:
            return rows
        pid = normalize_product_id(pid)
        return [
            r for r in rows
            if normalize_product_id(r.get('product_id') or DEFAULT_PRODUCT_ID) == pid
        ]

    def _activation_device_ids(self, device_id: str, aliases: list | None) -> list[str]:
        ids: list[str] = []
        primary = str(device_id or '').strip()
        if primary:
            ids.append(primary)
        extra = 0
        for raw in (aliases or []):
            did = str(raw or '').strip()
            if not did or did in ids:
                continue
            if not _alias_format_ok(did) or extra >= MAX_DEVICE_ALIASES:
                continue
            ids.append(did)
            extra += 1
        return ids

    def _devices_linked(self, a: str, b: str, org_id: str = '') -> bool:
        """True when a devices row (in org_id, if given) pairs a and b."""
        from urllib.parse import quote
        if not a or not b:
            return False
        org_q = f'&org_id=eq.{quote(org_id, safe="")}' if org_id else ''
        for x, y in ((a, b), (b, a)):
            try:
                rows = self._rows(
                    'devices',
                    f'device_id=eq.{quote(x, safe="")}&hardware_fingerprint=eq.{quote(y, safe="")}'
                    f'{org_q}&select=device_id,hardware_fingerprint&limit=1',
                ) or []
            except Exception:
                rows = []
            if rows:
                return True
        return False

    def resolve_device_ids(self, lic: dict, device_id: str, aliases: list | None) -> list[str]:
        """Ids that may stand for the calling PC when matching an existing seat.

        The primary id is kept. A hardware-fingerprint alias is kept. An
        MBT-PC-* alias is kept only when the devices table links it to the
        primary id. The result is then expanded through devices rows in the
        licence's organisation only, so a devices row registered in another
        organisation cannot pull in someone else's seat (MBT-031).
        """
        org = str((lic or {}).get('org_id') or '').strip()
        ids = self._activation_device_ids(device_id, aliases)
        if not ids:
            return []
        primary = ids[0]
        trusted = [primary]
        for alias in ids[1:]:
            if _is_fingerprint(alias) or self._devices_linked(primary, alias, org):
                trusted.append(alias)
            else:
                logger.info('Ignoring unlinked device alias %s for %s', alias, primary)
        return self._expand_device_aliases(trusted, org_id=org)

    def _expand_device_aliases(self, device_ids: list[str], org_id: str = '') -> list[str]:
        """Include MBT-PC-* and hardware_fingerprint for the same physical PC."""
        from urllib.parse import quote
        out = list(device_ids)
        org_q = f'&org_id=eq.{quote(org_id, safe="")}' if org_id else ''
        for did in list(device_ids):
            if not did:
                continue
            for q in (
                f'device_id=eq.{quote(did, safe="")}{org_q}&select=device_id,hardware_fingerprint&limit=5',
                f'hardware_fingerprint=eq.{quote(did, safe="")}{org_q}&select=device_id,hardware_fingerprint&limit=5',
            ):
                try:
                    rows = self._rows('devices', q) or []
                except Exception:
                    rows = []
                for row in rows:
                    for key in ('device_id', 'hardware_fingerprint'):
                        val = str(row.get(key) or '').strip()
                        if val and val not in out:
                            out.append(val)
        return out

    def _pick_canonical_device_id(self, device_ids: list[str]) -> str:
        """Prefer stable MBT-PC-* over legacy hardware fingerprints."""
        for did in device_ids:
            val = str(did or '').strip()
            if val.startswith('MBT-PC-'):
                return val
        return str(device_ids[0] or '').strip() if device_ids else ''

    def _list_activations(self, license_id: str, *, active_only: bool | None = None) -> list[dict]:
        from urllib.parse import quote
        q = f'license_id=eq.{quote(str(license_id), safe="")}&select=*'
        if active_only is True:
            q += '&is_active=eq.true'
        elif active_only is False:
            q += '&is_active=eq.false'
        return self._rows('license_activations', q) or []

    def _count_active_seats(self, license_id: str) -> int:
        acts = self._list_activations(license_id, active_only=True)
        return len({
            str(a.get('device_id') or '').strip()
            for a in acts
            if str(a.get('device_id') or '').strip()
        })

    def _sync_activated_devices(self, license_id: str) -> int:
        count = self._count_active_seats(license_id)
        self._update('licenses', f'id=eq.{_pg_eq(license_id)}', {'activated_devices': count})
        return count

    def seats_available(self, lic: dict) -> bool:
        """True when the license has a free active seat (ignores stale counters)."""
        lid = str(lic.get('id') or '')
        max_dev = int(lic.get('max_devices') or 1)
        if lid:
            return self._count_active_seats(lid) < max_dev
        try:
            return int(lic.get('activated_devices') or 0) < max_dev
        except Exception:
            return True

    def _find_activation(
        self, license_id: str, device_ids: list[str], *, active_only: bool = True,
        expand: bool = True,
    ) -> dict | None:
        from urllib.parse import quote
        active_filter = '&is_active=eq.true' if active_only else ''
        candidates = self._expand_device_aliases(device_ids) if expand else list(device_ids)
        for did in candidates:
            if not did:
                continue
            rows = self._rows(
                'license_activations',
                f'license_id=eq.{quote(str(license_id), safe="")}'
                f'&device_id=eq.{quote(did, safe="")}'
                f'{active_filter}&select=*',
            )
            if rows:
                return rows[0]
        return None

    def _find_active_activation(self, license_id: str, device_ids: list[str],
                                *, expand: bool = True) -> dict | None:
        return self._find_activation(license_id, device_ids, active_only=True, expand=expand)

    def _new_seat_device_id(self, license_id: str, trusted: list[str], hinted: list[str],
                            fallback: str) -> str:
        """Id to store for a new seat. A client-hinted MBT-PC-* id is only used
        when no seat on this licence already carries it, so a new seat can
        never overwrite another PC's activation row."""
        pick = self._pick_canonical_device_id(trusted)
        if pick.startswith('MBT-PC-'):
            return pick
        for did in hinted:
            if did.startswith('MBT-PC-') and did not in trusted:
                if not self._find_activation(license_id, [did], active_only=False, expand=False):
                    return did
        return pick or fallback

    def _reactivate_seat(
        self,
        lic: dict,
        activation: dict,
        canonical_id: str,
        *,
        actor: str = '',
    ) -> tuple[bool, str, dict | None]:
        """Reuse an inactive seat for the same physical PC without consuming a new seat."""
        token_device = canonical_id or str(activation.get('device_id') or '')
        token = generate_activation_token(lic['license_key'], token_device)
        self._update('license_activations', f'id=eq.{_pg_eq(activation["id"])}', {
            'is_active': True,
            'activation_token': token,
            'device_id': token_device,
        })
        self._sync_activated_devices(lic['id'])
        patch: dict[str, Any] = {
            'status': 'active',
            'claim_status': 'claimed',
        }
        if not lic.get('claimed_at'):
            patch['claimed_at'] = _utc_stamp()
        if not lic.get('activated_at'):
            patch['activated_at'] = _utc_stamp()
        self._update('licenses', f'id=eq.{_pg_eq(lic["id"])}', patch)
        self._log_history(lic['id'], 'reactivated', actor or None, {
            'device_id': token_device,
        })
        return True, 'Already activated', {
            'token': token,
            'plan': lic['plan'],
            'expires_at': lic.get('expires_at'),
        }

    def activate(self, license_key: str, device_id: str, org_id: str,
                 *, actor_email: str = '', actor_is_admin: bool = False,
                 product_id: str | None = None,
                 device_aliases: list | None = None) -> tuple[bool, str, dict | None]:
        from urllib.parse import quote
        rows = self._rows('licenses', f'license_key=eq.{quote(license_key, safe="")}&select=*')
        if not rows:
            return False, 'License key not found', None
        lic = rows[0]
        if product_id:
            want = normalize_product_id(product_id)
            have = normalize_product_id(lic.get('product_id') or DEFAULT_PRODUCT_ID)
            if have != want:
                return False, (
                    f'This license is for product "{have}", not "{want}". '
                    'Issue or paste a key for the correct product.'
                ), None

        if lic['status'] in ('revoked', 'suspended'):
            return False, f'License is {lic["status"]}', None
        if lic.get('expires_at'):
            try:
                exp = datetime.fromisoformat(str(lic['expires_at']).replace('Z', '+00:00').replace('+00:00', ''))
                if exp.replace(tzinfo=None) < datetime.now():
                    return False, 'License expired', None
            except Exception:
                pass

        # Enforce email / device reservation (admins may bypass email check)
        assigned = str(lic.get('assigned_email') or '').strip().lower()
        reserved = str(lic.get('reserved_device_id') or '').strip()
        actor = (actor_email or '').strip().lower()
        if assigned and not actor_is_admin:
            if not actor:
                return False, (
                    f'This key is reserved for {assigned}. '
                    'Sign in with that MugoByte account, then activate.'
                ), None
            if actor != assigned:
                return False, (
                    f'This key is reserved for {assigned}, not {actor}.'
                ), None
        ids = self._activation_device_ids(device_id, device_aliases)
        expanded = self.resolve_device_ids(lic, device_id, device_aliases)
        if reserved and ids and reserved not in expanded:
            return False, (
                'This key is reserved for a different device. '
                'Ask your administrator to clear or update the device reservation.'
            ), None

        # Same physical PC (hardware id or persisted MBT-PC-*) must not consume
        # another seat or require a new key after restart / retry.
        existing = self._find_active_activation(lic['id'], expanded, expand=False)
        if existing:
            self._sync_activated_devices(lic['id'])
            token = existing.get('activation_token') or generate_activation_token(
                license_key, existing.get('device_id') or self._pick_canonical_device_id(expanded or ids),
            )
            return True, 'Already activated', {
                'token': token,
                'plan': lic['plan'],
                'expires_at': lic.get('expires_at'),
            }

        inactive = self._find_activation(lic['id'], expanded, active_only=False, expand=False)
        if inactive and not inactive.get('is_active', True):
            # Reuse a released seat only while one is free. A one-seat move
            # must not let the old computer turn itself back on beside the
            # computer that now holds the seat.
            max_dev = int(lic.get('max_devices') or 1)
            if self._count_active_seats(lic['id']) >= max_dev:
                return False, f'Device limit reached ({max_dev})', None
            canonical = self._pick_canonical_device_id(expanded or ids)
            return self._reactivate_seat(
                lic, inactive, canonical or str(inactive.get('device_id') or ''), actor=actor,
            )

        max_dev = int(lic.get('max_devices') or 1)
        reserved_here = str(lic.get('reserved_device_id') or '').strip()
        issued_for_this_computer = bool(reserved_here and reserved_here in set(expanded or ids))
        active_count = self._count_active_seats(lic['id'])
        if active_count >= max_dev and not issued_for_this_computer:
            # Heal inflated activated_devices counters before rejecting.
            synced = self._sync_activated_devices(lic['id'])
            if synced >= max_dev:
                return False, f'Device limit reached ({max_dev})', None

        canonical_id = self._new_seat_device_id(lic['id'], expanded, ids, device_id)
        token = generate_activation_token(license_key, canonical_id)
        self._insert('license_activations', {
            'license_id': lic['id'],
            'device_id': canonical_id,
            'org_id': org_id,
            'activation_token': token,
            'is_active': True,
        }, upsert=True, on_conflict='license_id,device_id')
        seat_count = self._sync_activated_devices(lic['id'])
        patch = {
            'activated_devices': seat_count,
            'activated_at': _utc_stamp(),
            'status': 'active',
            'claim_status': 'claimed',
            'claimed_at': _utc_stamp(),
        }
        self._update('licenses', f'id=eq.{_pg_eq(lic["id"])}', patch)
        self._log_history(lic['id'], 'activated', actor or None, {
            'device_id': device_id,
            'actor_email': actor or None,
        })
        payload = {'token': token, 'plan': lic['plan'], 'expires_at': lic.get('expires_at')}
        return True, 'Activated', _with_signed_lease(payload, lic, canonical_id or device_id)

    def validate(self, license_key: str, device_id: str,
                 device_aliases: list | None = None) -> tuple[bool, str, dict | None]:
        from urllib.parse import quote
        rows = self._rows('licenses', f'license_key=eq.{quote(license_key, safe="")}&select=*')
        if not rows:
            return False, 'Invalid license', None
        lic = rows[0]
        if lic['status'] != 'active':
            return False, f'License {lic["status"]}', None

        ids = self.resolve_device_ids(lic, device_id, device_aliases)
        found = self._find_active_activation(lic['id'], ids, expand=False)
        activations = [found] if found else []
        if not activations:
            return False, 'Device not activated', None

        try:
            self._update('license_activations', f'id=eq.{_pg_eq(activations[0]["id"])}', {
                'last_validated_at': _utc_stamp(),
            })
        except Exception as e:
            # Shop tills read with the owner's JWT; once tenant writes are
            # revoked (MBT-001 migration) this stamp is Portal-only.
            logger.debug('last_validated_at not stamped: %s', e)
        return True, 'Valid', {
            'plan': lic['plan'],
            'expires_at': lic.get('expires_at'),
            'max_devices': lic.get('max_devices'),
        }
        return True, 'Valid', _with_signed_lease(payload, lic, device_id)

    def lease_for_device(self, license_key: str, device_id: str,
                         device_aliases: list | None = None,
                         client_nonce: str = '') -> tuple[int, dict]:
        """Portal only: a signed lease for a seat that is active on the server.

        The till cannot mint or extend its own entitlement (MBT-033/MBT-001).
        Unknown keys and PCs without a seat get the same 403. A known seat on a
        revoked, suspended or expired licence gets a signed notice so the till
        locks even when its local cache says otherwise.
        """
        from urllib.parse import quote
        from backend.cloud import lease_signer
        if not lease_signer.signer_configured():
            return 503, {'error': 'Lease signing is not configured on this host'}
        denied = (403, {'error': 'No active seat for this key on this PC.'})
        rows = self._rows('licenses', f'license_key=eq.{quote(license_key, safe="")}&select=*')
        if not rows:
            return denied
        lic = rows[0]
        ids = self.resolve_device_ids(lic, device_id, device_aliases)
        seat = self._find_activation(lic['id'], ids, active_only=False, expand=False)
        if not seat:
            return denied
        seat_id = str(seat.get('device_id') or device_id)
        lease_ids = [i for i in ids if i][:6]
        status = str(lic.get('status') or '').lower()
        exp = lease_signer.iso_to_unix(lic.get('expires_at'))
        now = int(datetime.now().timestamp())
        if status in ('revoked', 'suspended'):
            out_status = status
        elif not seat.get('is_active', True):
            out_status = 'revoked'
        elif exp and exp < now:
            out_status = 'expired'
        elif status in ('active', 'trial'):
            out_status = 'active'
        else:
            out_status = 'revoked'
        token = lease_signer.issue(
            lic, device_id=seat_id, device_ids=lease_ids, status=out_status,
            client_nonce=client_nonce,
        )
        if out_status == 'active':
            try:
                self._update('license_activations', f'id=eq.{_pg_eq(seat["id"])}', {
                    'last_validated_at': _utc_stamp(),
                })
            except Exception as e:
                logger.debug('lease last_validated_at skipped: %s', e)
        return 200, {
            'ok': out_status == 'active',
            'status': out_status,
            'lease': token,
            'server_time': now,
        }

    def org_has_entitlement(self, org_id: str, device_id: str = '') -> tuple[bool, str]:
        """Server-side entitlement for gated cloud features (no client flags).

        The organisation needs at least one active, in-date licence. When the
        calling device holds a seat on one of the org's licences, that seat
        must still be active (a revoked or moved seat cannot keep using it).
        """
        from urllib.parse import quote
        if not org_id:
            return False, 'No organisation'
        lics = self._rows('licenses', f'org_id=eq.{quote(str(org_id), safe="")}&select=*') or []
        now = int(datetime.now().timestamp())
        from backend.cloud.lease_signer import iso_to_unix
        live = []
        for lic in lics:
            st = str(lic.get('status') or '').lower()
            exp = iso_to_unix(lic.get('expires_at'))
            if st in ('active', 'trial') and (not exp or exp >= now):
                live.append(lic)
        if not live:
            return False, 'This organisation has no active MBT POS licence.'
        did = str(device_id or '').strip()
        if did:
            seats = self._rows(
                'license_activations',
                f'org_id=eq.{quote(str(org_id), safe="")}&device_id=eq.{quote(did, safe="")}&select=*',
            ) or []
            live_ids = {str(l.get('id')) for l in live}
            if seats and not any(
                s.get('is_active', True) and str(s.get('license_id')) in live_ids for s in seats
            ):
                return False, 'This device no longer holds an active licence seat.'
        return True, 'Entitled'

    def suspend(self, license_id: str, actor: str | None = None) -> bool:
        self._update('licenses', f'id=eq.{_pg_eq(license_id)}', {
            'status': 'suspended',
            'activated_devices': 0,
        })
        # Stop activations immediately so validate() and re-activate cannot succeed.
        try:
            self._update('license_activations', f'license_id=eq.{_pg_eq(license_id)}', {'is_active': False})
        except Exception as e:
            logger.warning('suspend activations clear failed: %s', e)
        self._log_history(license_id, 'suspended', actor)
        return True

    def unsuspend(self, license_id: str, actor: str | None = None) -> bool:
        rows = self._rows('licenses', f'id=eq.{_pg_eq(license_id)}&select=status,expires_at')
        if not rows:
            return False
        if rows[0].get('status') != 'suspended':
            return False
        self._update('licenses', f'id=eq.{_pg_eq(license_id)}', {'status': 'active'})
        self._log_history(license_id, 'unsuspended', actor)
        return True

    def revoke(self, license_id: str, actor: str | None = None) -> bool:
        self._update('licenses', f'id=eq.{_pg_eq(license_id)}', {
            'status': 'revoked',
            'revoked_at': _utc_stamp(),
            'activated_devices': 0,
        })
        try:
            self._update('license_activations', f'license_id=eq.{_pg_eq(license_id)}', {'is_active': False})
        except Exception as e:
            logger.warning('revoke activations clear failed: %s', e)
        self._log_history(license_id, 'revoked', actor, {'reason': str(reason or '').strip()})
        return True

    def renew(self, license_id: str, days: int = 30, actor: str | None = None) -> bool:
        rows = self._rows('licenses', f'id=eq.{_pg_eq(license_id)}&select=expires_at')
        if not rows:
            return False, 'License not found'
        status = str(rows[0].get('status') or 'active').lower()
        if status == 'revoked':
            return False, 'A revoked licence cannot be extended. Issue a new licence.'
        if status == 'suspended':
            return False, 'Restore the suspended licence before extending it.'
        now = _licence_now_utc()
        current = rows[0].get('expires_at')
        try:
            base = _as_utc(current) if current else now
        except Exception:
            base = now
        if base < now:
            base = now
        new_expiry = base + timedelta(days=days)
        self._update('licenses', f'id=eq.{_pg_eq(license_id)}', {
            'expires_at': new_expiry.isoformat(),
            'status': 'active',
        })
        self._log_history(license_id, 'renewed', actor, {
            'days': days,
            'previous_expiry': str(current or ''),
            'new_expiry': new_expiry.replace(microsecond=0).isoformat(),
            'idempotency_key': key,
        })
        return True, new_expiry.replace(microsecond=0).isoformat()

    def transfer_device(self, license_id: str, old_device_id: str, new_device_id: str, actor: str | None = None) -> tuple[bool, str, bool]:
        from urllib.parse import quote
        from licensing.device_transfer import classify_device_transfer

        old_id = (old_device_id or '').strip()
        new_id = (new_device_id or '').strip()
        active_rows = self._rows(
            'license_activations',
            f'license_id=eq.{_pg_eq(license_id)}&is_active=eq.true&select=device_id',
        ) or []
        active_ids = {
            str(row.get('device_id') or '').strip()
            for row in active_rows
            if str(row.get('device_id') or '').strip()
        }
        ok, message, issue_revoke = classify_device_transfer(old_id, new_id, active_ids)
        if not ok:
            return False, message, False
        # A repeat of the same move must not mint a seat and must not queue
        # another revoke_license. The third value tells the caller to skip it.
        if not issue_revoke:
            self._update('licenses', f'id=eq.{_pg_eq(license_id)}', {'reserved_device_id': new_id})
            return True, message, False

        # MBT-001: a transfer moves an existing active seat. It must not
        # create a new one when old_device_id holds no seat.
        if not self._find_activation(license_id, [old_id], active_only=True, expand=False):
            return False, 'The old device has no active seat on this licence', False

        self._update(
            'license_activations',
            f'license_id=eq.{_pg_eq(license_id)}&device_id=eq.{quote(old_id, safe="")}',
            {'is_active': False},
        )
        token = generate_activation_token('', new_id)
        lic = self._rows('licenses', f'id=eq.{_pg_eq(license_id)}&select=org_id')
        org_id = (lic[0].get('org_id') if lic else '') or ''
        self._insert('license_activations', {
            'license_id': license_id,
            'device_id': new_id,
            'org_id': org_id,
            'activation_token': token,
            'is_active': True,
        }, upsert=True, on_conflict='license_id,device_id')
        self._update('licenses', f'id=eq.{_pg_eq(license_id)}', {'reserved_device_id': new_id})
        self._sync_activated_devices(license_id)
        self._log_history(license_id, 'transferred', actor, {'from': old_id, 'to': new_id})
        return True, message, True

    def validate_account_device(self, email: str, device_id: str, product_id: str | None = None) -> tuple[int, dict]:
        """Tell a signed-in computer whether it still holds this product."""
        from licensing.device_transfer import classify_seat_validation, validation_http

        pid = normalize_product_id(product_id) if product_id else None
        seats = self.find_licenses_for_email(email, product_id=pid) if email else []
        activations: dict[str, list[dict]] = {}
        for seat in seats:
            sid = str(seat.get("id") or "")
            if not sid:
                continue
            activations[sid] = self._rows(
                "license_activations",
                f"license_id=eq.{_pg_eq(sid)}&select=device_id,is_active",
            ) or []
        aliases = self._expand_device_aliases([device_id])
        outcome, message = classify_seat_validation(device_id, seats, activations, aliases)
        return validation_http(outcome, message)

    def list_licenses(self, org_id: str) -> list[dict]:
        return self._rows('licenses', f'org_id=eq.{_pg_eq(org_id)}&select=*&order=created_at.desc')

    def get_history(self, license_id: str) -> list[dict]:
        return self._rows('license_history', f'license_id=eq.{_pg_eq(license_id)}&select=*&order=created_at.desc')

    def _log_history(self, license_id: str, action: str, actor: str | None = None, details: dict | None = None):
        try:
            self._insert('license_history', {
                'license_id': license_id,
                'action': action,
                'actor_user_id': actor,
                'details': details or {},
            })
        except Exception as e:
            logger.debug('License history log skipped: %s', e)


_server: CloudLicenseServer | None = None


def get_license_server() -> CloudLicenseServer:
    global _server
    if _server is None:
        _server = CloudLicenseServer()
    return _server
