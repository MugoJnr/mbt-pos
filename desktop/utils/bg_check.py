"""Run a read-only till check off the Qt UI thread (3.1.125).

Dashboard and Finance used to run the books check on the UI thread. On a shop
with tens of thousands of sales that froze the till for seconds. A check now
runs on a worker, the result is applied with run_on_ui_thread, a second call
while one is running is coalesced, and a fresh result is reused instead of
being recomputed on every 60-second reload.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)

# Longer than the dashboard's 60-second reload, short enough that a books
# repair shows up on the next owner visit.
DEFAULT_TTL_S = 180.0


class CachedCheck:
    def __init__(self, ttl_s: float = DEFAULT_TTL_S):
        self.ttl_s = float(ttl_s)
        self._lock = threading.Lock()
        self._inflight = False
        self._cached = None
        self._cached_at = 0.0
        self._has_cache = False
        self._waiting: list[Callable] = []

    def invalidate(self) -> None:
        with self._lock:
            self._has_cache = False
            self._cached = None
            self._cached_at = 0.0

    def request(self, work: Callable, apply: Callable, *, force: bool = False) -> None:
        """Start ``work`` unless a fresh result or an in-flight run can serve it."""
        now = time.monotonic()
        cached = None
        use_cache = False
        with self._lock:
            if (
                not force
                and self._has_cache
                and (now - self._cached_at) < self.ttl_s
            ):
                cached = self._cached
                use_cache = True
            elif self._inflight:
                self._waiting.append(apply)
                return
            else:
                self._inflight = True
                self._waiting.append(apply)

        if use_cache:
            self._deliver(apply, cached)
            return

        def runner():
            result = None
            error = None
            try:
                result = work()
            except Exception as exc:
                error = exc
                log.exception("background till check failed")
            with self._lock:
                self._inflight = False
                if error is None:
                    self._cached = result
                    self._cached_at = time.monotonic()
                    self._has_cache = True
                waiting = list(self._waiting)
                self._waiting.clear()
            payload = error if error is not None else result
            for callback in waiting:
                self._deliver(callback, payload)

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
            # The worker cannot install the Qt dispatcher. Ask the UI thread
            # again on the next event-loop turn if a dispatcher appears later.
            self._busy = False
            if threading.current_thread() is threading.main_thread():
                done()

        threading.Thread(target=runner, name="mbt-till-load", daemon=True).start()


shop_health_check = CachedCheck()
books_offer_check = CachedCheck()
issues_scan_check = CachedCheck(ttl_s=60.0)
