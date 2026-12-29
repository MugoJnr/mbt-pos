"""Run a shop write off the Qt UI thread and report the result (3.1.124)."""
from __future__ import annotations

import threading
from typing import Callable

from desktop.utils.qt_dispatch import run_on_ui_thread
from desktop.utils.quiet_ui import action_fail, action_ok, set_busy


def run_shop_action(
    parent,
    work: Callable[[], dict | None],
    *,
    success: str,
    failure: str = "The change was not saved.",
    busy_widgets=(),
    on_success: Callable[[dict], None] | None = None,
    on_failure: Callable[[dict], None] | None = None,
    on_done: Callable[[], None] | None = None,
) -> None:
    """Keep the till responsive. Success is shown only after the write returns."""
    widgets = [widget for widget in busy_widgets if widget is not None]
    set_busy(parent, True, widgets)
    try:
        from desktop.utils.qt_dispatch import install_ui_dispatcher
        install_ui_dispatcher()
    except Exception:
        pass

    def _finish(result):
        try:
            payload = result if isinstance(result, dict) else {}
            failed = (not payload) or payload.get("error") or payload.get("success") is False
            partial = bool(payload.get("failed_count") or payload.get("failed"))
            if failed:
                reason = str(payload.get("error") or payload.get("message") or failure)
                action_fail(parent, reason)
                if on_failure:
                    on_failure(payload)
            elif partial:
                from desktop.utils.quiet_ui import action_partial
                approved = int(payload.get("approved_count") or payload.get("approved") or 0)
                total = int(payload.get("total") or 0)
                action_partial(parent, f"Approved {approved} of {total}. Some requests were not saved.")
                if on_success:
                    try:
                        on_success(payload)
                    except RuntimeError:
                        pass
            else:
                action_ok(parent, success)
                if on_success:
                    try:
                        on_success(payload)
                    except RuntimeError:
                        pass
        finally:
            set_busy(parent, False, widgets)
            if on_done:
                on_done()

    def _worker():
        try:
            result = work()
        except Exception as exc:
            result = {"error": str(exc) or failure, "success": False}
        run_on_ui_thread(lambda: _finish(result))

    threading.Thread(target=_worker, name="mbt-shop-action", daemon=True).start()
