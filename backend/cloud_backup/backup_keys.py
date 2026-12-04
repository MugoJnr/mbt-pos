"""Per-business random backup key (MBT-010).

The old default key was PBKDF2 over 'mbt-cloud|business_id|user_id', so
anyone who could read a backup object and knew the two UUIDs could decrypt
it, and could also make a backup the till would accept.

Now the first backup creates 32 random bytes. The key is kept on this PC
sealed with the identity cipher (keyed on the DPAPI-protected local secret)
and saved to the owner-only `backup_key_escrow` table so a new PC can
restore after the owner signs in. Until the escrow write succeeds, backups
stay in the old format: a backup that no other PC could ever open would be
worse than the old weakness.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import secrets
from typing import Optional

logger = logging.getLogger('cloud_backup.keys')

ESCROW_TABLE = 'backup_key_escrow'
KEY_LEN = 32


def key_id_for(key: bytes) -> str:
    return hashlib.sha256(b'mbt-backup-key-id|' + key).hexdigest()[:16]


def _b64(key: bytes) -> str:
    return base64.urlsafe_b64encode(key).decode('ascii')


def _unb64(text: str) -> Optional[bytes]:
    try:
        raw = base64.urlsafe_b64decode((text or '').encode('ascii'))
    except Exception:
        return None
    return raw if len(raw) == KEY_LEN else None


def _local_key(ident: dict) -> Optional[bytes]:
    from backend.cloud_backup.paths import _unprotect
    sealed = str(ident.get('backup_key_protected') or '')
    if not sealed:
        return None
    key = _unb64(_unprotect(sealed))
    if key and key_id_for(key) == ident.get('backup_key_id'):
        return key
    return None


def _store_local(ident: dict, key: bytes, escrowed: bool) -> dict:
    from backend.cloud_backup.paths import _protect
    ident = dict(ident)
    ident['backup_key_protected'] = _protect(_b64(key))
    ident['backup_key_id'] = key_id_for(key)
    ident['backup_key_escrowed'] = bool(escrowed)
    return ident


def _escrow_get(client, business_id: str) -> Optional[bytes]:
    from backend.cloud.pgrest import eq_value
    rows = client.rest_select(
        ESCROW_TABLE,
        f'business_id=eq.{eq_value(business_id)}&select=key_id,backup_key&limit=1',
    ) or []
    if not rows:
        return None
    row = rows[0]
    key = _unb64(str(row.get('backup_key') or ''))
    if key and key_id_for(key) == row.get('key_id'):
        return key
    raise ValueError('escrowed backup key is malformed')


def _escrow_put(client, business_id: str, key: bytes) -> None:
    client.rest_insert(ESCROW_TABLE, {
        'business_id': business_id,
        'key_id': key_id_for(key),
        'backup_key': _b64(key),
    })


def key_for_backup(ident: dict, client) -> tuple[Optional[bytes], dict]:
    """(key or None, identity). None means: keep the legacy format for now."""
    biz = str(ident.get('business_id') or '')
    if not biz:
        return None, ident
    key = _local_key(ident)
    if key and ident.get('backup_key_escrowed') and ident.get('backup_key_business') == biz:
        return key, ident
    try:
        remote = _escrow_get(client, biz)
    except Exception as exc:
        logger.warning('backup key escrow not readable, legacy format kept: %s', exc)
        return None, ident
    if remote:
        ident = _store_local(ident, remote, escrowed=True)
        ident['backup_key_business'] = biz
        return remote, ident
    key = key if (key and ident.get('backup_key_business') == biz) else secrets.token_bytes(KEY_LEN)
    ident = _store_local(ident, key, escrowed=False)
    ident['backup_key_business'] = biz
    try:
        _escrow_put(client, biz, key)
    except Exception as exc:
        logger.warning('backup key escrow write failed, legacy format kept: %s', exc)
        return None, ident
    ident['backup_key_escrowed'] = True
    return key, ident


def key_for_restore(ident: dict, client, key_id: str) -> Optional[bytes]:
    """The business key matching key_id, from this PC or the owner escrow."""
    key = _local_key(ident)
    if key and key_id_for(key) == key_id:
        return key
    biz = str(ident.get('business_id') or '')
    if not biz or client is None:
        return None
    try:
        remote = _escrow_get(client, biz)
    except Exception as exc:
        logger.warning('backup key escrow not readable: %s', exc)
        return None
    if remote and key_id_for(remote) == key_id:
        return remote
    return None


def business_has_key(ident: dict, client) -> bool:
    """True once this business uses the random key (old format is then suspect)."""
    if _local_key(ident) and ident.get('backup_key_escrowed'):
        return True
    biz = str(ident.get('business_id') or '')
    if not biz or client is None:
        return False
    try:
        return _escrow_get(client, biz) is not None
    except Exception:
        return False
