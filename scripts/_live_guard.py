"""MBT-030: maintenance scripts that touch the live Portal/shop fail closed.

Every script that uses a Supabase service-role key or writes to the live
Portal/shop calls require_live_ok() before it does anything. It refuses to
run unless:

  1. MBT_ALLOW_LIVE_SCRIPTS=1 is set, and
  2. the target is clearly not production (localhost, 127.0.0.1, *.test,
     *.local, *.localhost, or a host containing "staging"/"qa"), OR
     MBT_CONFIRM_PRODUCTION is set to the exact production host name, so a
     blanket "yes" left in the shell does not count.

The target is MBT_LIVE_SCRIPT_TARGET, else MBT_SUPABASE_URL, else the
built-in production Portal URL (what load_cloud_config() falls back to).
Nothing here reads or prints a key.
"""
from __future__ import annotations

import os
import sys
from urllib.parse import urlparse

ALLOW_ENV = 'MBT_ALLOW_LIVE_SCRIPTS'
CONFIRM_ENV = 'MBT_CONFIRM_PRODUCTION'
TARGET_ENV = 'MBT_LIVE_SCRIPT_TARGET'
_SAFE_SUFFIXES = ('.test', '.local', '.localhost', '.invalid', '.example')
_SAFE_HOSTS = {'localhost', '127.0.0.1', '::1', '0.0.0.0'}
_SAFE_WORDS = ('staging', 'qa-', '-qa', '.qa.', 'sandbox')
DEFAULT_PRODUCTION_TARGET = 'https://portal.mugobyte.com'


def _default_target() -> str:
    try:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if root not in sys.path:
            sys.path.insert(0, root)
        from backend.cloud_backup.paths import production_cloud_defaults
        url = str(production_cloud_defaults().get('supabase_url') or '').strip()
        if url:
            return url
    except Exception:
        pass
    return DEFAULT_PRODUCTION_TARGET


def resolve_target(target: str | None = None) -> str:
    return (target or os.environ.get(TARGET_ENV) or os.environ.get('MBT_SUPABASE_URL')
            or _default_target()).strip()


def host_of(target: str) -> str:
    parsed = urlparse(target if '://' in target else f'https://{target}')
    return (parsed.hostname or '').lower()


def is_clearly_not_production(target: str) -> bool:
    host = host_of(target)
    if not host:
        return False
    if host in _SAFE_HOSTS or host.endswith(_SAFE_SUFFIXES):
        return True
    return any(w in host for w in _SAFE_WORDS)


def check_live_ok(script: str = '', target: str | None = None, env=None) -> tuple[bool, str]:
    """(allowed, reason). Pure: no exit, no network."""
    env = os.environ if env is None else env
    name = os.path.basename(script or 'this script')
    if env.get(ALLOW_ENV) != '1':
        return False, (f'{name} touches the live Portal/shop or uses a service-role key. '
                       f'Refusing to run. Set {ALLOW_ENV}=1 to allow it.')
    tgt = (target or env.get(TARGET_ENV) or env.get('MBT_SUPABASE_URL') or _default_target()).strip()
    if is_clearly_not_production(tgt):
        return True, f'target {host_of(tgt)} is not production'
    host = host_of(tgt)
    if (env.get(CONFIRM_ENV) or '').strip().lower() != host:
        return False, (f'{name} would run against production ({host or "unknown host"}). '
                       f'Set {CONFIRM_ENV}={host} to confirm, or point '
                       f'{TARGET_ENV}/MBT_SUPABASE_URL at a staging or local project.')
    return True, f'production run confirmed for {host}'


def require_live_ok(script: str = '', target: str | None = None) -> None:
    ok, why = check_live_ok(script, target)
    if not ok:
        print(why, file=sys.stderr)
        raise SystemExit(2)
    print(f'[live-guard] {why}', file=sys.stderr)
