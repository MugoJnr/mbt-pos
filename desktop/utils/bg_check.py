"""Run a read-only till check off the Qt UI thread (3.1.125).

Dashboard and Finance used to run the books check on the UI thread. On a shop
with tens of thousands of sales that froze the till for seconds. A check now
runs on a worker, the result is applied with run_on_ui_thread, a second call
while one is running is coalesced, and a fresh result is reused only while the
shop revision and the signed-in user are unchanged.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)

# Longer than the dashboard's 60-second reload. A write bumps the shop
# revision, and that key change drops the cached result immediately.
DEFAULT_TTL_S = 180.0

# Delivered when a running check is invalidated before it can store a result.
CANCELLED = object()


class CachedCheck:
    def __init__(self, ttl_s: float = DEFAULT_TTL_S):
        self.ttl_s = float(ttl_s)
        self._lock = threading.Lock()
        self._inflight = False
        self._cached = None
        self._cached_at = 0.0
        self._cached_key = None
        self._has_cache = False
        self._generation = 0
        self._waiting: list[Callable] = []
        self._rerun = None

    def invalidate(self) -> None:
        """Drop the cached result. An in-flight check cannot store its old answer."""
        with self._lock:
            self._generation += 1
            self._has_cache = False
            self._cached = None
            self._cached_at = 0.0
            self._cached_key = None

    def request(self, work: Callable, apply: Callable, *, force: bool = False, key=None) -> None:
        """Start ``work`` unless a fresh result for this key can serve it."""
        now = time.monotonic()
        cached = None
        use_cache = False
        with self._lock:
            if (
                not force
                and self._has_cache
                and self._cached_key == key
                and (now - self._cached_at) < self.ttl_s
            ):
                cached = self._cached
                use_cache = True
            elif self._inflight:
                self._waiting.append(apply)
                if force or key != getattr(self, "_inflight_key", key):
                    self._rerun = (work, apply, key, force)
                return
            else:
                self._inflight = True
                self._inflight_key = key
                self._waiting.append(apply)
                generation = self._generation

        if use_cache:
            self._deliver(apply, cached)
            return

        self._start(work, key, generation)

    def _start(self, work: Callable, key, generation: int) -> None:
        def runner():
            result = None
            error = None
            try:
                result = work()
            except Exception as exc:
                error = exc
                log.exception("background till check failed")
            rerun = None
            with self._lock:
                self._inflight = False
                fresh = generation == self._generation
                if error is None and fresh:
                    self._cached = result
                    self._cached_at = time.monotonic()
                    self._cached_key = key
                    self._has_cache = True
                waiting = list(self._waiting)
                self._waiting.clear()
                if not fresh and self._rerun is not None:
                    rerun = self._rerun
                self._rerun = None
            if fresh:
                payload = error if error is not None else result
                for callback in waiting:
                    self._deliver(callback, payload)
            elif rerun is not None:
                work2, apply2, key2, force2 = rerun
                self.request(work2, apply2, force=force2, key=key2)
            else:
                # The shop changed while this check ran. Tell callers so a
                # button waiting on the result is not left stuck.
                for callback in waiting:
                    self._deliver(callback, CANCELLED)

        threading.Thread(target=runner, name="mbt-till-check", daemon=True).start()

    @staticmethod
    def _deliver(apply: Callable, payload) -> None:
        def run():
            try:
                apply(payload)
            except Exception:
                log.exception("background till check result could not be shown")

        try:
            from desktop.utils.qt_dispatch import run_on_ui_thread
            if run_on_ui_thread(run):
                return
        except Exception:
            log.exception("UI dispatch unavailable for till check")
        if threading.current_thread() is threading.main_thread():
            run()


class LatestLoad:
    """One background load at a time. A call while busy reruns with the latest request."""

    def __init__(self):
        self._busy = False
        self._again = None

    def start(self, work: Callable, apply: Callable) -> None:
        if self._busy:
            self._again = (work, apply)
            return
        self._busy = True

        def runner():
            try:
                result = work()
            except Exception as exc:
                result = exc
                log.exception("background till load failed")

            def done():
                self._busy = False
                try:
                    apply(result)
                except Exception:
                    log.exception("background till load could not be shown")
                if self._again is not None:
                    work2, apply2 = self._again
                    self._again = None
                    self.start(work2, apply2)

            try:
                from desktop.utils.qt_dispatch import run_on_ui_thread
                if run_on_ui_thread(done):
                    return
            except Exception:
                log.exception("UI dispatch unavailable for till load")
            self._busy = False
            if threading.current_thread() is threading.main_thread():
                done()

        threading.Thread(target=runner, name="mbt-till-load", daemon=True).start()


shop_health_check = CachedCheck()
books_offer_check = CachedCheck()
issues_scan_check = CachedCheck(ttl_s=60.0)


def invalidate_till_checks() -> None:
    """Forget cached till checks after a write, a sign-out, or a window close."""
    shop_health_check.invalidate()
    books_offer_check.invalidate()
    issues_scan_check.invalidate()


def till_check_key(api, user=None) -> tuple:
    """Cache key: signed-in user plus the shop revision used by /api/shop-revision."""
    source = user or {}
    if isinstance(source, dict) and isinstance(source.get("user"), dict):
        source = source.get("user") or source
    uid = ""
    if isinstance(source, dict):
        uid = str(source.get("id") or source.get("username") or "")
    revision = 0
    try:
        if api is not None and hasattr(api, "shop_revision"):
            revision = int((api.shop_revision() or {}).get("revision") or 0)
    except Exception:
        revision = -1
    return (uid, revision)
