"""Developer test sign-in for disposable QA runs only (MBT-023).

One gate for every place that honours MBT_RECOVERY_TEST_TOKEN. It is dead
in release (frozen) builds and with MBT_ENV=production, needs both test
variables and a 32+ character token, and only answers a caller on this PC
that did not come through the Cloudflare tunnel or another proxy (behind the
tunnel every visitor's remote_addr is loopback, so loopback alone is not
enough).
"""
from __future__ import annotations

import os
import secrets
import sys

from backend.request_ip import is_direct_local


def test_auth_build_allowed() -> bool:
    """True only for a source-tree run with both test variables set."""
    if getattr(sys, 'frozen', False):
        return False
    if (os.environ.get('MBT_ENV') or '').strip().lower() in ('prod', 'production'):
        return False
    return (
        os.environ.get('MBT_TEST_INSTANCE') == '1'
        and os.environ.get('MBT_RECOVERY_TEST_AUTH') == '1'
    )


def test_developer_request_ok(req) -> bool:
    if not test_auth_build_allowed():
        return False
    if not is_direct_local(req):
        return False
    expected = os.environ.get('MBT_RECOVERY_TEST_TOKEN') or ''
    if len(expected) < 32:
        return False
    supplied = (req.headers.get('Authorization') or '').replace('Bearer ', '', 1).strip()
    return bool(supplied) and secrets.compare_digest(supplied, expected)
