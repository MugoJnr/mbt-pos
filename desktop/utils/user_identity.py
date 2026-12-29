"""Human identity for shop accounts.

The user id is the identity. Names, usernames, and roles can change later.
A display name is built from the person's names. It is not a free-text
impersonation field, and a missing name is never turned into a guessed one.
"""
from __future__ import annotations

import json
import re

NAME_FORMATS = ('given_surname', 'surname_given', 'given_middle_surname')
_GENERIC = re.compile(
    r'^(super\s*admin|administrator(?:\s*\d+)?|cashier\s*\d+|admin(?:istrator)?\s*\d+)$',
    re.IGNORECASE,
)


def ensure(db) -> None:
    user_cols = {row[1] for row in db.execute('PRAGMA table_info(users)').fetchall()}
    additions = (
        ('first_name', 'TEXT'),
        ('middle_name', 'TEXT'),
        ('surname', 'TEXT'),
        ('display_name', 'TEXT'),
        ('name_format', "TEXT DEFAULT 'given_surname'"),
        ('phone', 'TEXT'),
        ('identity_status', "TEXT DEFAULT 'incomplete'"),
        ('account_kind', "TEXT DEFAULT 'human'"),
    )
    for name, ddl in additions:
        if name not in user_cols:
            db.execute(f'ALTER TABLE users ADD COLUMN {name} {ddl}')
    pending = db.execute(
        "SELECT 1 FROM users WHERE identity_status IS NULL OR TRIM(identity_status)='' "
        "OR account_kind IS NULL OR TRIM(account_kind)='' "
        "OR name_format IS NULL OR TRIM(name_format)='' LIMIT 1"
    ).fetchone()
    if pending:
        db.execute(
            "UPDATE users SET identity_status='incomplete' "
            "WHERE identity_status IS NULL OR TRIM(identity_status)=''"
        )
        db.execute(
            "UPDATE users SET account_kind='human' "
            "WHERE account_kind IS NULL OR TRIM(account_kind)=''"
        )
        db.execute(
            "UPDATE users SET name_format='given_surname' "
            "WHERE name_format IS NULL OR TRIM(name_format)=''"
        )
    audit_cols = {row[1] for row in db.execute('PRAGMA table_info(audit_log)').fetchall()}
    if audit_cols and 'actor_display_name' not in audit_cols:
        db.execute('ALTER TABLE audit_log ADD COLUMN actor_display_name TEXT')


def _clean(value) -> str:
    return re.sub(r'\s+', ' ', str(value or '').strip())


def compose_display_name(first: str, middle: str, surname: str, name_format: str) -> str:
    fmt = name_format if name_format in NAME_FORMATS else 'given_surname'
    if fmt == 'surname_given':
        parts = [surname, first, middle]
    elif fmt == 'given_middle_surname':
        parts = [first, middle, surname]
    else:
        parts = [first, surname]
    return ' '.join(part for part in parts if part)


def public_name(row: dict) -> str:
    """Safe label. An unfinished identity is never presented as a real person."""
    username = _clean((row or {}).get('username')) or 'unknown'
    kind = _clean((row or {}).get('account_kind')) or 'human'
    if kind == 'service':
        return f'Service account · {username}'
    status = _clean((row or {}).get('identity_status')) or 'incomplete'
    display = _clean((row or {}).get('display_name'))
    if status == 'complete' and display:
        return display
    return f'Incomplete identity · {username}'


def snapshot(db, user_id) -> str:
    ensure(db)
    if not user_id:
        return ''
    row = db.execute('SELECT * FROM users WHERE id=?', (int(user_id),)).fetchone()
    if not row:
        return ''
    return public_name(dict(row))


def _reject_generic(username: str, display: str):
    if _GENERIC.match(username) or (display and _GENERIC.match(display)):
        return {
            'error': 'Use the person\'s own name and username. Shared labels such as Super Admin or Cashier 2 are not accounts.',
        }
    return None


def prepare_create(data: dict) -> dict:
    """Return column values for a new account, or an error dict."""
    payload = dict(data or {})
    for forged in ('display_name', 'actor', 'actor_name', 'user_id', 'id'):
        payload.pop(forged, None)
    kind = _clean(payload.get('account_kind')) or 'human'
    if kind not in ('human', 'service'):
        return {'error': 'Account kind must be human or service.'}
    username = _clean(payload.get('username'))
    if not username:
        return {'error': 'Username is required.'}
    if kind == 'service':
        blocked = _reject_generic(username, '')
        if blocked:
            return blocked
        return {
            'account_kind': 'service',
            'identity_status': 'service',
            'first_name': '',
            'middle_name': '',
            'surname': '',
            'display_name': f'Service account · {username}',
            'name_format': 'given_surname',
            'phone': _clean(payload.get('phone')),
            'full_name': f'Service account · {username}',
            'email': _clean(payload.get('email')),
        }
    sent = any(key in payload for key in ('first_name', 'middle_name', 'surname'))
    first = _clean(payload.get('first_name'))
    middle = _clean(payload.get('middle_name'))
    surname = _clean(payload.get('surname'))
    if sent and (not first or not surname):
        return {'error': 'First name and surname are required.'}
    fmt = _clean(payload.get('name_format')) or 'given_surname'
    if fmt not in NAME_FORMATS:
        return {'error': 'Choose a display-name format.'}
    if first and surname:
        display = compose_display_name(first, middle, surname, fmt)
        blocked = _reject_generic(username, display)
        if blocked:
            return blocked
        return {
            'account_kind': 'human',
            'identity_status': 'complete',
            'first_name': first,
            'middle_name': middle,
            'surname': surname,
            'display_name': display,
            'name_format': fmt,
            'phone': _clean(payload.get('phone')),
            'full_name': display,
            'email': _clean(payload.get('email')),
        }
    blocked = _reject_generic(username, '')
    if blocked:
        return blocked
    return {
        'account_kind': 'human',
        'identity_status': 'incomplete',
        'first_name': '',
        'middle_name': '',
        'surname': '',
        'display_name': '',
        'name_format': fmt,
        'phone': _clean(payload.get('phone')),
        'full_name': _clean(payload.get('full_name')),
        'email': _clean(payload.get('email')),
    }


def prepare_update(current: dict, data: dict) -> dict:
    """Return changed identity columns, or an error. Ignores a client display name."""
    payload = dict(data or {})
    for forged in ('display_name', 'actor', 'actor_name', 'user_id', 'id', 'public_name'):
        payload.pop(forged, None)
    current = dict(current or {})
    if not any(key in payload for key in (
        'first_name', 'middle_name', 'surname', 'name_format', 'phone', 'email', 'account_kind',
    )):
        return {'changes': {}, 'before': {}, 'after': {}}
    kind = _clean(payload.get('account_kind') or current.get('account_kind')) or 'human'
    if kind not in ('human', 'service'):
        return {'error': 'Account kind must be human or service.'}
    first = _clean(payload['first_name']) if 'first_name' in payload else _clean(current.get('first_name'))
    middle = _clean(payload['middle_name']) if 'middle_name' in payload else _clean(current.get('middle_name'))
    surname = _clean(payload['surname']) if 'surname' in payload else _clean(current.get('surname'))
    fmt = _clean(payload.get('name_format') or current.get('name_format')) or 'given_surname'
    if fmt not in NAME_FORMATS:
        return {'error': 'Choose a display-name format.'}
    if kind == 'human' and any(key in payload for key in ('first_name', 'middle_name', 'surname', 'name_format')):
        if not first or not surname:
            return {'error': 'First name and surname are required.'}
    username = _clean(current.get('username'))
    if kind == 'service':
        display = f'Service account · {username}'
        status = 'service'
    elif first and surname:
        display = compose_display_name(first, middle, surname, fmt)
        status = 'complete'
    else:
        display = ''
        status = 'incomplete'
    blocked = _reject_generic(username, display if status == 'complete' else '')
    if blocked:
        return blocked
    changes = {
        'first_name': first,
        'middle_name': middle,
        'surname': surname,
        'display_name': display,
        'name_format': fmt,
        'identity_status': status,
        'account_kind': kind,
        'full_name': display or _clean(current.get('full_name')),
        'phone': _clean(payload['phone']) if 'phone' in payload else _clean(current.get('phone')),
        'email': _clean(payload['email']) if 'email' in payload else _clean(current.get('email')),
    }
    before = {key: _clean(current.get(key)) for key in changes}
    after = {key: changes[key] for key in changes}
    diff_before = {key: before[key] for key in changes if before[key] != after[key]}
    diff_after = {key: after[key] for key in diff_before}
    return {'changes': changes, 'before': diff_before, 'after': diff_after}


def needs_reauth(current: dict, data: dict) -> bool:
    """A Super Admin role or status change must be confirmed with the actor's password."""
    old = _clean((current or {}).get('role')).lower()
    new = _clean((data or {}).get('role') or old).lower()
    if 'role' in (data or {}) and new != old and (new == 'superadmin' or old == 'superadmin'):
        return True
    if old == 'superadmin' and 'is_active' in (data or {}):
        return True
    if _clean((data or {}).get('role')).lower() == 'superadmin' and 'role' not in (current or {}):
        return True
    return False


def email_taken(db, email: str, except_id=None) -> bool:
    email = _clean(email).lower()
    if not email:
        return False
    ensure(db)
    row = db.execute(
        "SELECT id FROM users WHERE LOWER(COALESCE(email,''))=LOWER(?) AND id!=?",
        (email, int(except_id or 0)),
    ).fetchone()
    return row is not None


def username_taken(db, username: str, except_id=None) -> bool:
    username = _clean(username).lower()
    if not username:
        return False
    row = db.execute(
        "SELECT id FROM users WHERE LOWER(username)=LOWER(?) AND id!=?",
        (username, int(except_id or 0)),
    ).fetchone()
    return row is not None


def identity_change_note(username: str, before: dict, after: dict, source: str) -> str:
    return json.dumps({
        'account': username,
        'before': before,
        'after': after,
        'source': source,
    }, sort_keys=True)
