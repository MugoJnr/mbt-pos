"""HMAC hash chain over audit_log (MBT-017).

The insert-only triggers live in the same file they protect, so anyone who
can open mbt_pos.db can DROP TRIGGER and rewrite history. This adds:

  * audit_chain(audit_id, prev_mac, mac): one row per audit_log row,
    mac = HMAC(key, prev_mac + the row's fields). The key is a separate
    local secret (DPAPI-sealed on Windows), not stored in the database.
  * an anchor file next to the database with the last verified id/mac,
    itself HMAC-signed, so cutting rows off the end is noticed too.
  * verify_chain() at start-up: an edited, deleted or inserted row, or a
    missing tail, is reported and written to the audit log as
    AUDIT_CHAIN_BROKEN (once per distinct problem).

Rows from before this change are sealed as they are on first start; the
chain proves nothing about edits made before that point.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import sqlite3
import threading

logger = logging.getLogger(__name__)

GENESIS = '0' * 64
FIELDS = ('id', 'user_id', 'username', 'action', 'module', 'details',
          'ip_address', 'created_at', 'role_at_event', 'source', 'outcome')
_KEYS: dict[str, bytes] = {}
_LOCK = threading.Lock()


class AuditChainError(Exception):
    pass


def _key() -> bytes:
    from runtime_security import _secret_file, get_audit_chain_secret
    try:
        where = str(_secret_file('.audit_chain_key'))
    except Exception:
        where = ''
    if os.environ.get('MBT_AUDIT_CHAIN_KEY'):
        where = 'env'
    with _LOCK:
        key = _KEYS.get(where)
        if key is None:
            secret = get_audit_chain_secret()
            key = hashlib.sha256(('mbt-audit-chain-v1:' + secret).encode()).digest()
            _KEYS[where] = key
        return key


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS audit_chain ("
        " audit_id INTEGER PRIMARY KEY,"
        " prev_mac TEXT NOT NULL,"
        " mac TEXT NOT NULL,"
        " sealed_at TEXT DEFAULT CURRENT_TIMESTAMP)"
    )
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS audit_chain_no_update "
        "BEFORE UPDATE ON audit_chain BEGIN "
        "SELECT RAISE(ABORT, 'audit chain cannot be changed'); END"
    )
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS audit_chain_no_delete "
        "BEFORE DELETE ON audit_chain BEGIN "
        "SELECT RAISE(ABORT, 'audit chain cannot be deleted'); END"
    )


def _columns(conn) -> list[str]:
    have = {r[1] for r in conn.execute("PRAGMA table_info(audit_log)").fetchall()}
    return [f for f in FIELDS if f in have]


def _row_mac(key: bytes, prev: str, cols: list[str], row) -> str:
    body = json.dumps(
        {c: (None if row[i] is None else str(row[i])) for i, c in enumerate(cols)},
        sort_keys=True, separators=(',', ':'))
    return hmac.new(key, (prev + '|' + body).encode('utf-8'), hashlib.sha256).hexdigest()


def seal_pending(conn: sqlite3.Connection) -> int:
    """Chain every audit row not yet sealed. Runs in the caller's transaction."""
    ensure_schema(conn)
    key = _key()
    cols = _columns(conn)
    last = conn.execute(
        "SELECT audit_id, mac FROM audit_chain ORDER BY audit_id DESC LIMIT 1").fetchone()
    last_id, prev = (int(last[0]), str(last[1])) if last else (0, GENESIS)
    rows = conn.execute(
        f"SELECT {','.join(cols)} FROM audit_log WHERE id > ? ORDER BY id", (last_id,)
    ).fetchall()
    n = 0
    for row in rows:
        mac = _row_mac(key, prev, cols, row)
        conn.execute(
            "INSERT OR IGNORE INTO audit_chain (audit_id, prev_mac, mac) VALUES (?,?,?)",
            (int(row[0]), prev, mac))
        prev = mac
        n += 1
    return n


def _db_file(conn) -> str:
    try:
        for row in conn.execute("PRAGMA database_list").fetchall():
            if row[1] == 'main':
                return row[2] or ''
    except sqlite3.Error:
        pass
    return ''


def anchor_path(conn) -> str:
    f = _db_file(conn)
    return f + '.audit_anchor' if f else ''


def _anchor_sig(key: bytes, last_id: int, mac: str) -> str:
    return hmac.new(key, f'anchor|{last_id}|{mac}'.encode(), hashlib.sha256).hexdigest()


def _read_anchor(conn, key: bytes):
    path = anchor_path(conn)
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        last_id, mac = int(data['last_id']), str(data['mac'])
        ok = hmac.compare_digest(str(data.get('sig') or ''), _anchor_sig(key, last_id, mac))
    except Exception:
        return {'bad': True}
    return {'last_id': last_id, 'mac': mac, 'bad': not ok}


def write_anchor(conn) -> None:
    path = anchor_path(conn)
    if not path:
        return
    last = conn.execute(
        "SELECT audit_id, mac FROM audit_chain ORDER BY audit_id DESC LIMIT 1").fetchone()
    if not last:
        return
    key = _key()
    data = {'last_id': int(last[0]), 'mac': str(last[1]),
            'sig': _anchor_sig(key, int(last[0]), str(last[1]))}
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    os.replace(tmp, path)


def verify_chain(conn: sqlite3.Connection) -> dict:
    """{'ok', 'checked', 'pending', 'problems': [str]}. Read-only."""
    ensure_schema(conn)
    key = _key()
    cols = _columns(conn)
    problems: list[str] = []
    chain = conn.execute(
        "SELECT audit_id, prev_mac, mac FROM audit_chain ORDER BY audit_id").fetchall()
    rows = {int(r[0]): r for r in conn.execute(
        f"SELECT {','.join(cols)} FROM audit_log ORDER BY id").fetchall()}
    prev = GENESIS
    last_sealed = 0
    for audit_id, prev_mac, mac in chain:
        audit_id = int(audit_id)
        if prev_mac != prev:
            problems.append(f'chain broken before audit row {audit_id}')
        row = rows.get(audit_id)
        if row is None:
            problems.append(f'audit row {audit_id} was deleted')
        elif not hmac.compare_digest(_row_mac(key, prev_mac, cols, row), mac):
            problems.append(f'audit row {audit_id} was changed')
        prev = mac
        last_sealed = audit_id
    sealed_ids = {int(c[0]) for c in chain}
    for rid in rows:
        if rid <= last_sealed and rid not in sealed_ids:
            problems.append(f'audit row {rid} was inserted out of order')
    anchor = _read_anchor(conn, key)
    if anchor:
        if anchor.get('bad'):
            problems.append('audit anchor file was changed')
        else:
            got = next((c for c in chain if int(c[0]) == anchor['last_id']), None)
            if got is None or got[2] != anchor['mac']:
                problems.append(f"audit rows up to {anchor['last_id']} are missing or changed")
    pending = sum(1 for rid in rows if rid > last_sealed)
    return {'ok': not problems, 'checked': len(chain), 'pending': pending,
            'problems': problems[:50]}


def startup_check(conn: sqlite3.Connection) -> dict:
    """Verify, record any break once, seal new rows and move the anchor."""
    try:
        result = verify_chain(conn)
    except Exception as exc:
        logger.warning('audit chain check could not run: %s', exc)
        return {'ok': False, 'problems': [f'check failed: {exc}'], 'error': True}
    if not result['ok']:
        sig = hashlib.sha256('\n'.join(result['problems']).encode()).hexdigest()[:16]
        logger.critical('Audit history was changed outside MBT POS: %s', result['problems'][:5])
        seen = conn.execute(
            "SELECT 1 FROM audit_log WHERE action='AUDIT_CHAIN_BROKEN' AND details LIKE ? LIMIT 1",
            (f'%[{sig}]%',)).fetchone()
        if not seen:
            conn.execute(
                "INSERT INTO audit_log (user_id, username, action, module, details) "
                "VALUES (NULL, 'system', 'AUDIT_CHAIN_BROKEN', 'security', ?)",
                (f'[{sig}] ' + '; '.join(result['problems'][:10]),))
    try:
        seal_pending(conn)
        conn.commit()
        write_anchor(conn)
    except Exception as exc:
        logger.warning('audit chain seal failed: %s', exc)
    return result


def after_restore(conn: sqlite3.Connection, details: str) -> None:
    """Re-seal a database that was just restored and record the restore.

    A backup made on another PC (or before a reinstall) was chained with a
    different key, so its chain is kept aside as audit_chain_before_restore_*
    and a new chain starts here. The old anchor file belonged to the replaced
    database and is rewritten.
    """
    import time
    ensure_schema(conn)
    try:
        ok = verify_chain_ignoring_anchor(conn)
    except Exception:
        ok = False
    if not ok:
        stamp = time.strftime('%Y%m%d%H%M%S')
        conn.execute('DROP TRIGGER IF EXISTS audit_chain_no_update')
        conn.execute('DROP TRIGGER IF EXISTS audit_chain_no_delete')
        conn.execute(f'ALTER TABLE audit_chain RENAME TO audit_chain_before_restore_{stamp}')
        ensure_schema(conn)
        details += f' | previous chain kept as audit_chain_before_restore_{stamp}'
    conn.execute(
        "INSERT INTO audit_log (user_id, username, action, module, details) "
        "VALUES (NULL, 'system', 'DATABASE_RESTORED', 'security', ?)", (details[:2000],))
    seal_pending(conn)
    conn.commit()
    write_anchor(conn)


def verify_chain_ignoring_anchor(conn: sqlite3.Connection) -> bool:
    result = verify_chain(conn)
    rest = [p for p in result['problems'] if 'anchor' not in p and 'missing or changed' not in p]
    return not rest
