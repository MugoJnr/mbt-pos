"""Isolated licence store for a disposable QA portal.

Used only when both MBT_QA_ROOT and MBT_LICENSE_QA_DB are set and the database
file is inside that root. Production processes leave both unset and never
reach this module's tables. A configured path that falls outside the root
raises, so the caller cannot fall through to the production database.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

_LOCK = threading.Lock()
_LIVE_PROGRAMDATA = os.path.normcase(r'C:\ProgramData')


def qa_db_path() -> str | None:
    """Absolute database path, or None when QA mode is not configured.

    Raises if the variables are set but the path is not an isolated file.
    """
    # A release build or a production process never uses the QA store, so a
    # local user cannot point a shop till at a licence database they control.
    import sys
    if getattr(sys, 'frozen', False):
        return None
    if (os.environ.get('MBT_ENV') or '').strip().lower() in ('prod', 'production'):
        return None
    raw = os.environ.get('MBT_LICENSE_QA_DB', '').strip()
    if not raw:
        return None
    root = os.environ.get('MBT_QA_ROOT', '').strip()
    if not root:
        raise RuntimeError('MBT_LICENSE_QA_DB is set without MBT_QA_ROOT')
    path = os.path.abspath(raw)
    root_abs = os.path.abspath(root)
    if _is_live_location(path) or _is_live_location(root_abs):
        raise RuntimeError('QA licence store refused a live shop or ProgramData path')
    prefix = os.path.normcase(root_abs)
    target = os.path.normcase(path)
    if target != prefix and not target.startswith(prefix + os.sep):
        raise RuntimeError('QA licence store is outside MBT_QA_ROOT')
    if os.path.splitext(path)[1].lower() not in ('.db', '.sqlite', '.sqlite3'):
        raise RuntimeError('QA licence store must be a sqlite database file')
    return path


def _is_live_location(path: str) -> bool:
    norm = os.path.normcase(os.path.abspath(path))
    if norm == _LIVE_PROGRAMDATA or norm.startswith(_LIVE_PROGRAMDATA + os.sep):
        return True
    profile = os.environ.get('USERPROFILE') or ''
    if profile:
        live_shop = os.path.normcase(os.path.join(
            profile, 'AppData', 'Local', 'MugoByte',
        ))
        if norm == live_shop or norm.startswith(live_shop + os.sep):
            return True
    return False


def _connect(path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.execute(
        'CREATE TABLE IF NOT EXISTS qa_documents ('
        'table_name TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL, '
        'PRIMARY KEY (table_name, id))'
    )
    return conn


def _load(path: str, table: str) -> list[dict]:
    with _LOCK:
        conn = _connect(path)
        try:
            rows = conn.execute(
                'SELECT payload FROM qa_documents WHERE table_name=?',
                (table,),
            ).fetchall()
        finally:
            conn.close()
    out = []
    for (payload,) in rows:
        try:
            item = json.loads(payload)
        except Exception:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def _save(path: str, table: str, row: dict) -> dict:
    stored = dict(row)
    if not str(stored.get('id') or '').strip():
        stored['id'] = str(uuid.uuid4())
    blob = json.dumps(stored, default=str)
    with _LOCK:
        conn = _connect(path)
        try:
            conn.execute(
                'INSERT INTO qa_documents (table_name, id, payload) VALUES (?, ?, ?) '
                'ON CONFLICT(table_name, id) DO UPDATE SET payload=excluded.payload',
                (table, str(stored['id']), blob),
            )
            conn.commit()
        finally:
            conn.close()
    return stored


def _parse_query(query: str) -> tuple[list[tuple[str, str]], str, bool, int]:
    filters: list[tuple[str, str]] = []
    order = ''
    descending = False
    limit = 0
    for part in (query or '').split('&'):
        if not part or part.startswith('select='):
            continue
        if part.startswith('order='):
            order = part.split('=', 1)[1]
            descending = order.endswith('.desc')
            order = order.replace('.desc', '').replace('.asc', '')
            continue
        if part.startswith('limit='):
            try:
                limit = int(part.split('=', 1)[1])
            except ValueError:
                limit = 0
            continue
        if '=' not in part:
            continue
        key, value = part.split('=', 1)
        if value.startswith('eq.'):
            filters.append((key, unquote(value[3:])))
    return filters, order, descending, limit


def _value_matches(actual, expected: str) -> bool:
    if expected in ('true', 'false'):
        flag = expected == 'true'
        if isinstance(actual, str):
            return actual.strip().lower() in ('1', 'true', 'yes') if flag else actual.strip().lower() in ('0', 'false', 'no', '')
        return bool(actual) is flag
    return str(actual) == expected


def qa_select(path: str, table: str, query: str = '') -> list[dict]:
    filters, order, descending, limit = _parse_query(query)
    rows = []
    for row in _load(path, table):
        if all(_value_matches(row.get(key), expected) for key, expected in filters):
            rows.append(dict(row))
    if order:
        rows.sort(key=lambda item: str(item.get(order) or ''), reverse=descending)
    if limit > 0:
        rows = rows[:limit]
    return rows


def qa_insert(path: str, table: str, row: dict, upsert: bool = False, on_conflict: str = '') -> dict:
    data = dict(row or {})
    if upsert and on_conflict:
        keys = [part.strip() for part in on_conflict.split(',') if part.strip()]
        if keys:
            for existing in _load(path, table):
                if all(str(existing.get(key)) == str(data.get(key)) for key in keys):
                    merged = dict(existing)
                    merged.update(data)
                    merged['id'] = existing.get('id')
                    return _save(path, table, merged)
    if not data.get('created_at'):
        data['created_at'] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    return _save(path, table, data)


def qa_update(path: str, table: str, query: str, patch: dict) -> list[dict]:
    filters, _, _, _ = _parse_query(query)
    updated = []
    for row in _load(path, table):
        if filters and not all(_value_matches(row.get(key), expected) for key, expected in filters):
            continue
        merged = dict(row)
        merged.update(patch or {})
        updated.append(_save(path, table, merged))
    return updated


def qa_organizations(path: str) -> list[dict]:
    rows = qa_select(path, 'organizations', 'select=*&order=name.asc')
    return [
        {
            'id': row.get('id'),
            'name': row.get('name') or 'Organization',
            'slug': row.get('slug') or '',
            'role': 'owner',
            'is_primary': index == 0,
            'plan': row.get('plan') or '',
            'status': row.get('status') or 'active',
        }
        for index, row in enumerate(rows)
    ]


def seed_tenant(path: str, owner_user_id: str = '1') -> list[dict]:
    """Create the disposable customers once. Does not alter rows that already exist."""
    existing = _load(path, 'organizations')
    if existing:
        return existing
    created = []
    for org_id, name, slug in (
        ('org-qa-a', 'QA Customer A — Shop A', 'qa-customer-a'),
        ('org-qa-b', 'QA Customer B — Shop B', 'qa-customer-b'),
    ):
        created.append(qa_insert(path, 'organizations', {
            'id': org_id,
            'name': name,
            'slug': slug,
            'owner_user_id': str(owner_user_id),
            'status': 'active',
            'plan': 'qa',
        }))
    return created


def qa_clock_utc() -> datetime | None:
    """UTC now plus the QA offset file. None when this process is not a QA portal."""
    path = qa_db_path()
    if not path:
        return None
    return datetime.now(timezone.utc) + timedelta(seconds=_clock_offset(path))


def observed_unix_now() -> int:
    """Wall clock, shifted only for an isolated QA process with an offset file."""
    now = int(time.time())
    if not os.environ.get('MBT_LICENSE_QA_DB'):
        return now
    try:
        path = qa_db_path()
    except Exception:
        return now
    if not path:
        return now
    return now + _clock_offset(path)


def qa_forced_offline() -> bool:
    if not os.environ.get('MBT_LICENSE_QA_DB'):
        return False
    try:
        path = qa_db_path()
    except Exception:
        return True
    if not path:
        return False
    return os.path.isfile(os.path.join(os.path.dirname(path), 'offline.flag'))


def _clock_offset(path: str) -> int:
    flag = os.path.join(os.path.dirname(path), 'clock-offset.txt')
    if not os.path.isfile(flag):
        return 0
    try:
        with open(flag, encoding='utf-8') as handle:
            return int(handle.read().strip() or '0')
    except Exception:
        return 0
