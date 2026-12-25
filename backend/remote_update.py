"""Remote till update requests shared by the dashboard and Main Till.

The dashboard asks. The till downloads, verifies SHA-256 and the RSA-3072
signature, waits until the cart is empty, then installs. Arbitrary URLs are
never accepted.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone

from mbt_paths import get_data_dir

REQUEST_NAME = 'remote_update_request.json'
IDLE_NAME = 'till_idle_state.json'
ADMIN_ROLES = frozenset({'admin', 'superadmin'})

STATES = (
    'idle',
    'requested',
    'downloading',
    'verifying',
    'waiting_idle',
    'installing',
    'restarting',
    'failed',
    'complete',
)


def _now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def request_path() -> str:
    return os.path.join(get_data_dir(), REQUEST_NAME)


def idle_path() -> str:
    return os.path.join(get_data_dir(), IDLE_NAME)


def _write_json(path: str, body: dict) -> dict:
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        'w', encoding='utf-8', dir=folder, delete=False, suffix='.tmp',
    )
    try:
        json.dump(body, handle)
        handle.close()
        os.replace(handle.name, path)
    finally:
        if os.path.isfile(handle.name):
            try:
                os.remove(handle.name)
            except OSError:
                pass
    return body


def _read_json(path: str) -> dict:
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def read_request() -> dict:
    return _read_json(request_path())


def write_request(body: dict) -> dict:
    payload = dict(body or {})
    payload['updated_at'] = _now()
    return _write_json(request_path(), payload)


def clear_request() -> None:
    path = request_path()
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def write_till_idle(*, idle: bool, reason: str = '', cart_items: int = 0,
                    processing_sale: bool = False) -> dict:
    return _write_json(idle_path(), {
        'idle': bool(idle),
        'reason': str(reason or ''),
        'cart_items': max(0, int(cart_items or 0)),
        'processing_sale': bool(processing_sale),
        'updated_at': _now(),
    })


def read_till_idle() -> dict:
    data = _read_json(idle_path())
    if not data:
        return {
            'idle': False,
            'reason': 'till_status_unknown',
            'cart_items': 0,
            'processing_sale': False,
        }
    return data


def actor_may_install(user: dict | None) -> bool:
    role = str((user or {}).get('role') or '').lower()
    return role in ADMIN_ROLES


def public_status(progress: dict | None = None) -> dict:
    request = read_request()
    idle = read_till_idle()
    progress = progress or {}
    progress_state = str(progress.get('state') or '')
    request_state = str(request.get('state') or '')
    if progress_state in STATES and progress_state != 'idle':
        state = progress_state
    elif request_state in STATES:
        state = request_state
    else:
        state = 'idle'
    waiting = (not idle.get('idle')) and state in (
        'requested', 'complete', 'waiting_idle', 'verifying',
    )
    if waiting and (idle.get('cart_items') or idle.get('processing_sale') or idle.get('reason')):
        state = 'waiting_idle'
    message = str(progress.get('message') or request.get('message') or '')
    if state == 'waiting_idle' and not message:
        if idle.get('processing_sale'):
            message = 'Waiting for the current sale to finish.'
        elif int(idle.get('cart_items') or 0) > 0:
            message = 'Waiting for the open cart to be cleared.'
        else:
            message = 'Waiting for the till to be idle.'
    return {
        'requested': bool(request),
        'request_id': request.get('request_id') or '',
        'requested_by': request.get('requested_by') or '',
        'from_version': request.get('from_version') or '',
        'to_version': request.get('to_version') or progress.get('version') or '',
        'state': state if state in STATES else 'idle',
        'percent': progress.get('percent'),
        'message': message,
        'till_idle': bool(idle.get('idle')),
        'cart_items': int(idle.get('cart_items') or 0),
        'processing_sale': bool(idle.get('processing_sale')),
        'idle_reason': idle.get('reason') or '',
    }


def begin_request(*, user: dict, from_version: str, to_version: str) -> dict:
    import uuid
    body = {
        'request_id': uuid.uuid4().hex,
        'requested_by': (user or {}).get('username') or (user or {}).get('full_name') or '',
        'requested_by_id': (user or {}).get('id'),
        'role': str((user or {}).get('role') or '').lower(),
        'from_version': str(from_version or ''),
        'to_version': str(to_version or ''),
        'state': 'requested',
        'message': 'The till will download, verify, and install when it is safe.',
        'created_at': _now(),
    }
    return write_request(body)


def set_request_state(state: str, message: str = '') -> dict:
    body = read_request()
    if not body:
        return {}
    body['state'] = state if state in STATES else body.get('state') or 'requested'
    if message:
        body['message'] = str(message)[:240]
    return write_request(body)
