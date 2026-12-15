"""
Download encrypted snapshots from Supabase and restore/replace local DB.

Compatibility: refuses restore when backup schema_version > current, or when
backup mbt_version is newer than a hard min (current app too old).
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from typing import Callable, Optional

from mbt_paths import get_db_path

from backend.cloud_backup import SCHEMA_VERSION
from backend.cloud_backup.device_manager import get_or_create_device_id
from backend.cloud_backup.encryption import (
    MAGIC2,
    EncryptionError,
    decrypt_bytes,
    decrypt_bytes_v2,
    derive_candidate_key_groups,
    ensure_identity_key_material,
    read_v2_header,
)
from backend.cloud_backup.paths import load_identity, save_identity
from backend.cloud_backup.supabase_client import SupabaseClient, SupabaseError

logger = logging.getLogger('cloud_backup.restore')


class RestoreError(Exception):
    pass


class RestoreConfirmationRequired(RestoreError):
    """The restore is allowed only after the owner confirms it.

    reason is one of: legacy_format, rollback, foreign_shop.
    """

    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason


def decrypt_backup_blob(blob: bytes, ident: dict, password: str = '',
                        client=None, allow_legacy: bool = False) -> bytes:
    """Decrypt a downloaded backup. Raises RestoreError.

    v2 (random business key): the authenticated header must name this
    business. Old format: a backup that opens only with the id-derived key
    needs allow_legacy once this business has a random key, because such a
    backup can be made by anyone who knows the business and user ids.
    """
    if blob.startswith(MAGIC2):
        from backend.cloud_backup.backup_keys import key_for_restore
        try:
            hdr = read_v2_header(blob)
        except EncryptionError as exc:
            raise RestoreError('This backup file is damaged. Nothing was changed.') from exc
        biz = str(ident.get('business_id') or '')
        if biz and str(hdr.get('business_id') or '') != biz:
            raise RestoreError(
                'This backup belongs to a different business. Nothing was changed.')
        key = key_for_restore(ident, client, str(hdr.get('key_id') or ''))
        if not key:
            raise RestoreError(
                'The backup key for this business is not on this PC. Sign in '
                'to MugoByte Platform as the shop owner and try again.')
        try:
            return decrypt_bytes_v2(blob, key)
        except EncryptionError as exc:
            raise RestoreError(
                'This backup failed its security check (tampered or wrong key). '
                'Nothing was changed.') from exc

    pw_keys, acct_keys = derive_candidate_key_groups(ident, password=password)
    last_err: Optional[Exception] = None
    for cand in pw_keys:
        try:
            return decrypt_bytes(blob, cand)
        except EncryptionError as e:
            last_err = e
    for cand in acct_keys:
        try:
            plain = decrypt_bytes(blob, cand)
        except EncryptionError as e:
            last_err = e
            continue
        if not allow_legacy:
            from backend.cloud_backup.backup_keys import business_has_key
            if business_has_key(ident, client):
                raise RestoreConfirmationRequired(
                    'This backup uses the old key format, which anyone who knows '
                    'your business id could have made. Restore it only if you are '
                    'sure it is your own backup.', 'legacy_format')
        return plain
    if not pw_keys and not acct_keys:
        raise RestoreError('No decryption key material available for this account')
    raise RestoreError(
        'Decryption failed — wrong key/password for this account '
        f'({last_err})') from last_err


def sqlite_snapshot_ok(path: str) -> bool:
    """True only when the file is a readable SQLite database that passes its own check."""
    if not path or not os.path.isfile(path) or os.path.getsize(path) < 512:
        return False
    try:
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=5)
    except sqlite3.Error:
        return False
    try:
        row = conn.execute('PRAGMA integrity_check').fetchone()
        if not row or str(row[0]).lower() != 'ok':
            return False
        conn.execute('SELECT count(*) FROM sqlite_master').fetchone()
        return True
    except sqlite3.Error:
        return False
    finally:
        conn.close()


REQUIRED_SHOP_TABLES = ('users', 'products', 'sales', 'audit_log')


def _ro(path: str):
    return sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=5)


def _tables(conn) -> set:
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


def _one(conn, sql, default=None):
    try:
        row = conn.execute(sql).fetchone()
    except sqlite3.Error:
        return default
    return row[0] if row and row[0] is not None else default


# Records that a restore to an older copy would remove (3.1.116).
_ROLLBACK_TABLES = ('stock_receipts', 'supplier_payments', 'debt_payments', 'expense_entries')
_ROLLBACK_LABELS = {
    'stock_receipts': 'deliveries', 'supplier_payments': 'supplier payments',
    'debt_payments': 'debt payments', 'expense_entries': 'expenses',
}


def assess_snapshot(live: str, snapshot: str) -> dict:
    """Compare a snapshot with the shop database it would replace (MBT-027).

    shop_db: the live file is an MBT shop database (has users and sales).
    in_use: the live shop has recorded sales (not a fresh install).
    foreign: both carry a shop_instance_id and they differ.
    rollback_sales: live sales newer than the newest sale in the snapshot.
    """
    out = {'shop_db': False, 'in_use': False, 'missing_tables': [], 'foreign': False,
           'rollback_sales': 0, 'rollback_other': {}, 'live_shop': '', 'snapshot_shop': '',
           'snapshot_newest': '', 'live_newest': ''}
    if not os.path.isfile(live):
        return out
    try:
        lc = _ro(live)
    except sqlite3.Error:
        return out
    try:
        lt = _tables(lc)
        if not {'users', 'sales'} <= lt:
            return out
        out['shop_db'] = True
        out['in_use'] = bool(_one(lc, 'SELECT COUNT(*) FROM sales', 0))
        out['live_shop'] = str(_one(
            lc, "SELECT value FROM system_settings WHERE key='shop_instance_id'", '') or '')
        out['live_newest'] = str(_one(lc, 'SELECT MAX(created_at) FROM sales', '') or '')
        sc = _ro(snapshot)
        try:
            st = _tables(sc)
            out['missing_tables'] = [t for t in REQUIRED_SHOP_TABLES if t not in st]
            out['snapshot_shop'] = str(_one(
                sc, "SELECT value FROM system_settings WHERE key='shop_instance_id'", '') or '')
            out['snapshot_newest'] = str(_one(sc, 'SELECT MAX(created_at) FROM sales', '') or '')
            # 3.1.116: rows are compared by id too. A backdated sale carries an
            # older created_at, and deliveries, supplier payments, debt payments
            # and expenses were not compared at all, so a restore could drop
            # them with no warning.
            snap_max = {}
            for table in ('sales',) + _ROLLBACK_TABLES:
                if table in st:
                    snap_max[table] = int(_one(sc, f'SELECT MAX(id) FROM "{table}"', 0) or 0)
        finally:
            sc.close()
        out['foreign'] = bool(out['live_shop'] and out['snapshot_shop']
                              and out['live_shop'] != out['snapshot_shop'])
        if out['in_use']:
            newest = out['snapshot_newest']
            try:
                if newest:
                    out['rollback_sales'] = int(lc.execute(
                        'SELECT COUNT(*) FROM sales WHERE created_at > ? OR id > ?',
                        (newest, snap_max.get('sales', 0)),
                    ).fetchone()[0])
                else:
                    out['rollback_sales'] = int(_one(lc, 'SELECT COUNT(*) FROM sales', 0))
            except sqlite3.Error:
                out['rollback_sales'] = 0
            for table in _ROLLBACK_TABLES:
                if table not in lt or table not in snap_max:
                    continue
                try:
                    later = int(lc.execute(
                        f'SELECT COUNT(*) FROM "{table}" WHERE id > ?', (snap_max[table],)
                    ).fetchone()[0])
                except sqlite3.Error:
                    later = 0
                if later:
                    out['rollback_other'][table] = later
    finally:
        lc.close()
    return out


def install_verified_snapshot(live: str, snapshot: str, *, allow_rollback: bool = False,
                              allow_foreign_shop: bool = False) -> str:
    """Replace the shop database with a snapshot that has already been checked.

    A damaged or unreadable snapshot raises RestoreError and leaves the shop
    file where it was. The previous shop file is copied aside before the swap.

    When the live file is a shop database that is in use, the snapshot must
    be a shop database too, and replacing it with another shop's data or
    with an older copy (which brings back old users, passwords, prices and
    removes later sales and audit rows) needs allow_foreign_shop /
    allow_rollback, which the owner gives after a warning. The restore is
    written to the restored audit log (MBT-027).
    """
    if not sqlite_snapshot_ok(snapshot):
        raise RestoreError(
            'This backup is damaged and was not restored. The shop on this computer was not changed.'
        )
    facts = assess_snapshot(live, snapshot)
    if facts['shop_db'] and facts['missing_tables']:
        raise RestoreError(
            'This file is not an MBT POS shop database (missing: '
            + ', '.join(facts['missing_tables']) + '). Nothing was changed.')
    if facts['in_use'] and facts['foreign'] and not allow_foreign_shop:
        raise RestoreConfirmationRequired(
            'This backup is from a different shop database. Restoring it replaces '
            'every user, sale and setting on this till with that shop\'s data.',
            'foreign_shop')
    other = facts.get('rollback_other') or {}
    if facts['in_use'] and (facts['rollback_sales'] or other) and not allow_rollback:
        extra = ''.join(
            f", {count} {_ROLLBACK_LABELS.get(table, table)}" for table, count in other.items()
        )
        raise RestoreConfirmationRequired(
            f"This backup is older than the shop on this till. {facts['rollback_sales']} "
            f'sale(s){extra} recorded after it, and any later user, password, price and audit '
            'changes, will be removed from this till (a copy of the current database is kept).',
            'rollback')
    live = os.path.abspath(live)
    parent = os.path.dirname(live) or '.'
    os.makedirs(parent, exist_ok=True)
    incoming = live + '.incoming'
    shutil.copy2(snapshot, incoming)
    pre = ''
    try:
        if not sqlite_snapshot_ok(incoming):
            raise RestoreError(
                'This backup is damaged and was not restored. The shop on this computer was not changed.'
            )
        if os.path.isfile(live):
            try:
                conn = sqlite3.connect(live, timeout=5)
                try:
                    conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                finally:
                    conn.close()
            except sqlite3.Error as exc:
                raise RestoreError(
                    'The shop database is in use. Close it and try the restore again. Nothing was replaced.'
                ) from exc
            stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            pre = os.path.join(parent, f'mbt_pos.pre_restore_{stamp}.db')
            shutil.copy2(live, pre)
            for suffix in ('-wal', '-shm'):
                side = live + suffix
                if os.path.isfile(side):
                    shutil.copy2(side, pre + suffix)
        os.replace(incoming, live)
        incoming = ''
        for suffix in ('-wal', '-shm'):
            side = live + suffix
            if os.path.isfile(side):
                try:
                    os.remove(side)
                except OSError:
                    pass
        if facts['shop_db']:
            _record_restore(live, pre, facts)
        return pre
    except RestoreError:
        raise
    except Exception as exc:
        raise RestoreError(
            'The restore did not finish. The shop on this computer was not changed.'
        ) from exc
    finally:
        if incoming and os.path.isfile(incoming):
            try:
                os.remove(incoming)
            except OSError:
                pass


def _record_restore(live: str, pre: str, facts: dict) -> None:
    """Write the restore into the restored audit log and re-seal its chain."""
    details = (
        f"Database replaced from backup. Previous copy: {os.path.basename(pre) or '-'}. "
        f"Snapshot newest sale {facts.get('snapshot_newest') or '-'}, "
        f"live newest sale {facts.get('live_newest') or '-'}, "
        f"sales rolled back {facts.get('rollback_sales') or 0}, "
        f"other shop {'yes' if facts.get('foreign') else 'no'}."
    )
    try:
        conn = sqlite3.connect(live, timeout=5)
        try:
            from desktop.utils import audit_chain
            audit_chain.after_restore(conn, details)
        finally:
            conn.close()
    except Exception:
        logger.warning('restore was not written to the audit log', exc_info=True)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _parse_version(v: str) -> tuple:
    parts = []
    for p in str(v or '0').split('.'):
        try:
            parts.append(int(p))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:4])


def _app_version() -> str:
    try:
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        with open(os.path.join(root, 'version.json'), encoding='utf-8-sig') as f:
            return str(json.load(f).get('version') or '0')
    except Exception:
        return '0'


def check_compatibility(backup_meta: dict) -> tuple[bool, str]:
    """
    Returns (ok, message). Refuse if current app is too old for the backup.
    """
    bak_schema = int(backup_meta.get('schema_version') or 0)
    bak_ver = str(backup_meta.get('mbt_version') or '0')
    cur_ver = _app_version()

    if bak_schema > SCHEMA_VERSION:
        return False, (
            f'This backup requires schema v{bak_schema}, but this app supports '
            f'v{SCHEMA_VERSION}. Update MBT POS before restoring.'
        )
    # If backup was made with a much newer app (major.minor ahead), warn/refuse
    bv, cv = _parse_version(bak_ver), _parse_version(cur_ver)
    if bv[:2] > cv[:2]:
        return False, (
            f'This backup was created with MBT POS {bak_ver}. '
            f'You are running {cur_ver}. Update MBT POS before restoring.'
        )
    if bak_schema < SCHEMA_VERSION:
        return True, (
            f'Backup schema v{bak_schema} is older than current v{SCHEMA_VERSION}; '
            'restore will run local migrations after replace.'
        )
    return True, 'Compatible'


class RestoreManager:
    def __init__(self):
        self._progress_cb: Optional[Callable[[str, float], None]] = None

    def set_progress_callback(self, cb: Callable[[str, float], None] | None):
        self._progress_cb = cb

    def _emit(self, msg: str, pct: float = -1):
        if self._progress_cb:
            try:
                self._progress_cb(msg, pct)
            except Exception:
                pass

    def list_available_backups(self, limit: int = 30) -> list:
        ident = load_identity()
        biz = ident.get('business_id') or ''
        if not biz:
            return []
        client = SupabaseClient()
        return client.list_backups(biz, limit=limit)

    def latest_backup(self) -> dict | None:
        rows = self.list_available_backups(limit=30)
        if not rows:
            return None
        # Prefer a real snapshot over empty post-wipe backups that sort newer.
        # Tiny encrypted envelopes (~<50KB) are almost always empty DBs.
        substantial = [
            r for r in rows
            if int(r.get('size_bytes') or 0) >= 50_000
        ]
        pool = substantial or rows
        return max(pool, key=lambda r: str(r.get('created_at') or r.get('uploaded_at') or ''))

    def restore_from_meta(
        self,
        backup_row: dict,
        password: str = '',
        replace: bool = True,
        allow_legacy: bool = False,
        allow_rollback: bool = False,
        allow_foreign_shop: bool = False,
    ) -> dict:
        """
        Download → decrypt → unzip → replace live DB (with .pre_restore backup).
        """
        ok, msg = check_compatibility(backup_row)
        if not ok:
            raise RestoreError(msg)

        storage_path = backup_row.get('storage_path') or ''
        if not storage_path:
            raise RestoreError('Backup has no storage_path')

        tmp = tempfile.mkdtemp(prefix='mbt_cloud_restore_')
        try:
            enc_path = os.path.join(tmp, 'backup.mbtenc')
            self._emit('Downloading backup…', 15)
            client = SupabaseClient()
            client.download_file(storage_path, enc_path)

            ident = load_identity()
            _key, ident = ensure_identity_key_material(ident, password=password)
            save_identity(ident)

            zip_path = os.path.join(tmp, 'backup.zip')
            self._emit('Decrypting…', 40)
            with open(enc_path, 'rb') as f:
                blob = f.read()
            plain = decrypt_backup_blob(blob, ident, password=password,
                                        client=client, allow_legacy=allow_legacy)
            with open(zip_path, 'wb') as f:
                f.write(plain)

            self._emit('Extracting database…', 60)
            extract_dir = os.path.join(tmp, 'out')
            os.makedirs(extract_dir, exist_ok=True)
            with zipfile.ZipFile(zip_path, 'r') as zf:
                zf.extractall(extract_dir)
                # Prefer meta from zip if present
                if 'backup_meta.json' in zf.namelist():
                    try:
                        zip_meta = json.loads(zf.read('backup_meta.json'))
                        ok2, msg2 = check_compatibility({**backup_row, **zip_meta})
                        if not ok2:
                            raise RestoreError(msg2)
                    except RestoreError:
                        raise
                    except Exception:
                        pass

            snap = os.path.join(extract_dir, 'mbt_pos.db')
            if not os.path.isfile(snap):
                # search
                for root, _dirs, files in os.walk(extract_dir):
                    if 'mbt_pos.db' in files:
                        snap = os.path.join(root, 'mbt_pos.db')
                        break
            if not os.path.isfile(snap):
                raise RestoreError('Backup archive missing mbt_pos.db')

            live = get_db_path()
            if replace:
                self._emit('Replacing local database…', 80)
                install_verified_snapshot(live, snap, allow_rollback=allow_rollback,
                                          allow_foreign_shop=allow_foreign_shop)

            try:
                client.log_restore({
                    'business_id': backup_row.get('business_id') or load_identity().get('business_id'),
                    'device_id': get_or_create_device_id(),
                    'backup_id': backup_row.get('id'),
                    'status': 'ok',
                    'message': msg,
                    'restored_at': _utc_now(),
                })
            except Exception:
                pass

            self._emit('Restore complete — restart recommended', 100)
            return {
                'ok': True,
                'message': msg,
                'db_path': live,
                'compatibility': msg,
            }
        except (RestoreError, SupabaseError):
            raise
        except Exception as e:
            logger.exception('Restore failed')
            raise RestoreError(str(e)) from e
        finally:
            try:
                shutil.rmtree(tmp, ignore_errors=True)
            except Exception:
                pass

    def restore_latest(self, password: str = '', allow_legacy: bool = False,
                       allow_rollback: bool = False, allow_foreign_shop: bool = False) -> dict:
        latest = self.latest_backup()
        if not latest:
            raise RestoreError('No cloud backups found for this business')
        return self.restore_from_meta(latest, password=password,
                                      allow_legacy=allow_legacy,
                                      allow_rollback=allow_rollback,
                                      allow_foreign_shop=allow_foreign_shop)
