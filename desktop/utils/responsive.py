"""Small helpers that keep windows usable on small screens and keep hidden screens idle.

* ScreenFit: a dialog that opens bigger than the screen it is on is made to fit
  and moved fully into view. Dialogs that already fit are left alone.
* refresh_when_visible: a hidden tab is not rebuilt after every sale. Tabs that
  use it reload themselves in on_show(), so what the user sees stays fresh.
"""
import logging

from PyQt5.QtCore import QEvent, QObject
from PyQt5.QtWidgets import QApplication, QDialog

logger = logging.getLogger(__name__)

# What a window frame (title bar and borders) takes from the screen. Used only when
# the frame size is not known yet, i.e. before the first show.
FRAME_W = 16
FRAME_H = 48


def _screen_for(widget):
    try:
        screen = widget.screen()
        if screen is not None:
            return screen
    except Exception:
        pass
    return QApplication.primaryScreen()


def fit_window_to_screen(win) -> bool:
    """Shrink a top-level window that is larger than the screen and move it into view.

    Returns True when something was changed. Minimum sizes are lowered only as far
    as needed, so a window the screen can hold keeps its own minimum.
    """
    screen = _screen_for(win)
    if screen is None:
        return False
    avail = screen.availableGeometry()
    if avail.width() <= 0 or avail.height() <= 0:
        return False
    frame = win.frameGeometry()
    extra_w = max(frame.width() - win.width(), 0)
    extra_h = max(frame.height() - win.height(), 0)
    if extra_w < 2:
        extra_w = FRAME_W
    if extra_h < 8:
        extra_h = FRAME_H
    max_w = max(avail.width() - extra_w, 240)
    max_h = max(avail.height() - extra_h, 200)
    changed = False
    fixed = win.minimumSize() == win.maximumSize()
    if win.minimumWidth() > max_w:
        win.setMinimumWidth(max_w)
        changed = True
    if win.minimumHeight() > max_h:
        win.setMinimumHeight(max_h)
        changed = True
    new_w = min(win.width(), max_w)
    new_h = min(win.height(), max_h)
    if (new_w, new_h) != (win.width(), win.height()):
        if fixed:
            win.setFixedSize(new_w, new_h)   # a fixed-size window stays fixed, just smaller
        else:
            win.resize(new_w, new_h)
        changed = True
    frame = win.frameGeometry()
    x = min(max(frame.left(), avail.left()), max(avail.right() - frame.width() + 1, avail.left()))
    y = min(max(frame.top(), avail.top()), max(avail.bottom() - frame.height() + 1, avail.top()))
    if (x, y) != (frame.left(), frame.top()):
        win.move(x + (win.x() - frame.left()), y + (win.y() - frame.top()))
        changed = True
    return changed


class ScreenFit(QObject):
    """Application-wide: fit every dialog that opens larger than its screen."""

    def eventFilter(self, obj, event):
        try:
            if event.type() == QEvent.Show and isinstance(obj, QDialog) and obj.isWindow():
                fit_window_to_screen(obj)
        except Exception:
            logger.debug('screen fit skipped', exc_info=True)
        return False


_FILTER = None


def install_screen_fit(app=None):
    """Install the filter once. Safe to call again."""
    global _FILTER
    app = app or QApplication.instance()
    if app is None or _FILTER is not None:
        return _FILTER
    _FILTER = ScreenFit(app)
    app.installEventFilter(_FILTER)
    return _FILTER


def refresh_when_visible(widget, method='refresh'):
    """A slot that calls widget.<method>() only while the widget is on screen."""
    def _slot(*_args):
        try:
            if not widget.isVisible():
                return
        except RuntimeError:       # the widget was already deleted
            return
        getattr(widget, method)()
    return _slot
