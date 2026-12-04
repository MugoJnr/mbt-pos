"""Who is really calling: the visitor's address behind the local Cloudflare tunnel.

cloudflared runs on this PC and connects to Flask over loopback, so
request.remote_addr is 127.0.0.1 for every internet visitor. Cloudflare sets
CF-Connecting-IP at its edge (a value sent by the visitor is replaced), so it
is trusted only when the request arrived from loopback. A request from any
other address uses that address and ignores forwarding headers (MBT-013).
"""
from __future__ import annotations

import ipaddress

_LOOPBACK = {'127.0.0.1', '::1', '::ffff:127.0.0.1'}
_FORWARD_HEADERS = ('CF-Connecting-IP', 'CF-Ray', 'X-Forwarded-For', 'X-Real-IP', 'Forwarded')


def _valid_ip(value: str) -> str:
    value = (value or '').strip()
    if not value:
        return ''
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return ''


def remote_is_loopback(req) -> bool:
    return (getattr(req, 'remote_addr', '') or '') in _LOOPBACK


def is_forwarded(req) -> bool:
    """True when a loopback request carries proxy/tunnel headers."""
    headers = getattr(req, 'headers', None) or {}
    return any(headers.get(name) for name in _FORWARD_HEADERS)


def is_direct_local(req) -> bool:
    """Loopback caller that did not come through the tunnel or another proxy."""
    return remote_is_loopback(req) and not is_forwarded(req)


def client_ip(req) -> str:
    remote = (getattr(req, 'remote_addr', '') or '').strip()
    if remote in _LOOPBACK:
        cf_ip = _valid_ip(req.headers.get('CF-Connecting-IP', ''))
        if cf_ip:
            return cf_ip
        if is_forwarded(req):
            # Through a proxy that did not say who the visitor is: one shared
            # bucket for those, separate from genuine local use.
            return 'forwarded-unknown'
    return remote or 'unknown'
