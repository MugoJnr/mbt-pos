"""Failed sign-in counting that survives restarts (MBT-013).

Buckets (all counted on failures only, cleared per IP+account on success):
  ipuser:<ip>:<account>  - one visitor guessing one account
  ip:<ip>                - one visitor spraying many accounts
  acct:<account>         - many visitors on one account (distributed guessing)

Counts are kept in a small SQLite file next to the shop database. If that
file cannot be used the same counts are kept in memory, so the limit never
switches off.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time

_lock = threading.Lock()
_memory: dict[str, list[float]] = {}


def _int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, str(default))))
    except ValueError:
        return default


def limits() -> list[tuple[str, int, int]]:
    """(prefix, max failures, window seconds)."""
    window = _int_env('MBT_LOGIN_WINDOW_SECONDS', 300)
    return [
        ('ipuser', _int_env('MBT_LOGIN_MAX_ATTEMPTS', 10), window),
        ('ip', _int_env('MBT_LOGIN_IP_MAX_FAILURES', 30), window),
        ('acct', _int_env('MBT_LOGIN_ACCOUNT_MAX_FAILURES', 50), _int_env('MBT_LOGIN_ACCOUNT_WINDOW_SECONDS', 900)),
    ]


def bucket_keys(ip: str, account: str, scope: str = 'local') -> dict[str, str]:
    ip = (ip or 'unknown').lower()
    account = (account or '').strip().lower()
    return {
        'ipuser': f'{scope}:ipuser:{ip}:{account}',
        'ip': f'{scope}:ip:{ip}',
        'acct': f'{scope}:acct:{account}',
    }


def _connect(path: str):
    conn = sqlite3.connect(path, timeout=1.0)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS login_failures ("
        "bucket TEXT NOT NULL, failed_at REAL NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS ix_login_failures_bucket ON login_failures(bucket)")
    return conn


def check(path: str, keys: dict[str, str], rules: list | None = None) -> tuple[bool, int]:
    """Return (blocked, retry_after_seconds). Does not record anything.

    rules defaults to the sign-in limits; other endpoints pass their own
    (prefix, max failures, window seconds) list with matching keys.
    """
    now = time.time()
    rules = rules or limits()
    with _lock:
        stamps: dict[str, list[float]] = {}
        try:
            conn = _connect(path)
            try:
                conn.execute("DELETE FROM login_failures WHERE failed_at < ?", (now - 86400,))
                for prefix, _max, window in rules:
                    rows = conn.execute(
                        "SELECT failed_at FROM login_failures WHERE bucket=? AND failed_at>=? ORDER BY failed_at",
                        (keys[prefix], now - window),
                    ).fetchall()
                    stamps[prefix] = [float(r[0]) for r in rows]
                conn.commit()
            finally:
                conn.close()
        except Exception:
            for prefix, _max, window in rules:
                stamps[prefix] = [t for t in _memory.get(keys[prefix], []) if now - t < window]
        retry = 0
        for prefix, max_failures, window in rules:
            seen = stamps.get(prefix, [])
            if len(seen) >= max_failures:
                oldest = seen[len(seen) - max_failures]
                retry = max(retry, max(1, int(window - (now - oldest))))
        return (retry > 0), retry


def record_failure(path: str, keys: dict[str, str]) -> None:
    now = time.time()
    with _lock:
        try:
            conn = _connect(path)
            try:
                conn.executemany(
                    "INSERT INTO login_failures (bucket, failed_at) VALUES (?,?)",
                    [(k, now) for k in keys.values()],
                )
                conn.commit()
            finally:
                conn.close()
            return
        except Exception:
            pass
        for k in keys.values():
            _memory.setdefault(k, []).append(now)
            _memory[k] = _memory[k][-500:]


def clear_success(path: str, keys: dict[str, str]) -> None:
    """Success clears the first bucket only (that visitor + that account)."""
    with _lock:
        first = next(iter(keys.values()))
        _memory.pop(first, None)
        try:
            conn = _connect(path)
            try:
                conn.execute("DELETE FROM login_failures WHERE bucket=?", (first,))
                conn.commit()
            finally:
                conn.close()
        except Exception:
            pass


def reset_memory() -> None:
    with _lock:
        _memory.clear()
