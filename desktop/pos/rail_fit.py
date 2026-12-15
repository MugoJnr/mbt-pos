"""Fit the Classic / Explorer checkout column to short screens.

The column is: Current Sale (cart) on top, a scrolling payment zone, and a pinned
foot with the totals, Amount Paid, Change and Complete Sale. Its minimum height
(about 570 px) is taller than the room it gets on a 768 px laptop, a 600 px
netbook or a laptop at 125 % or 150 % scaling. Qt then squeezes the pinned foot
below its own minimum and the totals, Amount Paid, Change and Complete Sale are
drawn on top of each other.

Three modes, picked from the height the column actually has:

* normal (tall column, 1080p and up, 1440x900): nothing is changed.
* compact: Clear / Hold / Resume / Preview / Reprint / Void / Returns move from
  the payment scroll into the pinned foot so they are always visible, Amount Paid
  and Change sit side by side when there is width, and the cart, payment zone,
  totals strip and Complete Sale use smaller minimum heights.
* tight (very short column): the cart moves into the payment scroll, so cart and
  payment scroll together, and the foot keeps only the totals, Amount Paid,
  Change and Complete Sale. Nothing overlaps; everything is reachable.

Checkout Pro is not touched (its own columns already fit). Every change is
undone when the column gets tall again, and the layout code that rebuilds the
column (switching layout) is left as it is; this runs after it.
"""
from __future__ import annotations

import logging

from PyQt5.QtCore import QEvent, QObject, QTimer
from PyQt5.QtWidgets import QHBoxLayout, QWidget

log = logging.getLogger(__name__)

NORMAL, COMPACT, TIGHT = 'normal', 'compact', 'tight'
COMPACT_BELOW = 600   # column height in px under which compact starts
TIGHT_BELOW = 420     # ... and tight
HYSTERESIS = 12

# Original values set by the layout code (shells.py / checkout_pro_chrome.py).
_NORMAL = {'cart_rows': 3, 'scroll_min': 110, 'host_min': 68, 'charge': (48, 52), 'paid': 48}
_COMPACT = {'cart_rows': 2, 'scroll_min': 64, 'host_min': 52, 'charge': (44, 48), 'paid': 40}
_TIGHT = {'cart_rows': 3, 'scroll_min': 0, 'host_min': 48, 'charge': (40, 44), 'paid': 38}


def _alive(obj) -> bool:
    if obj is None:
        return False
    try:
        obj.objectName()
        return True
    except RuntimeError:
        return False


def pick_mode(height: int, current: str = NORMAL) -> str:
    """Mode for a column of this height in px. A small band stops flip-flopping."""
    h = int(height or 0)
    up = HYSTERESIS if current in (COMPACT, TIGHT) else 0
    tight_up = HYSTERESIS if current == TIGHT else 0
    if h < TIGHT_BELOW + tight_up:
        return TIGHT
    if h < COMPACT_BELOW + up:
        return COMPACT
    return NORMAL


def _applies(tab) -> bool:
    lid = str(getattr(tab, '_checkout_layout', '') or '')
    return lid in ('retail_classic', 'product_explorer')


class _RailWatch(QObject):
    def __init__(self, tab):
        super().__init__(tab)
        self._tab = tab

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Resize, QEvent.Show):
            schedule(self._tab)
        return False


def install(tab) -> None:
    """Watch the current right column and fit it now. Safe to call repeatedly."""
    right = getattr(tab, '_right_panel', None)
    if not _alive(right):
        return
    watch = getattr(tab, '_rail_watch', None)
    if watch is None:
        watch = _RailWatch(tab)
        tab._rail_watch = watch
    if not right.property('mbtRailWatched'):
        right.installEventFilter(watch)
        right.setProperty('mbtRailWatched', True)
    schedule(tab)


def schedule(tab) -> None:
    timer = getattr(tab, '_rail_timer', None)
    if timer is None:
        timer = QTimer(tab)
        timer.setSingleShot(True)
        timer.setInterval(0)
        timer.timeout.connect(lambda t=tab: update(t))
        tab._rail_timer = timer
    timer.start()


def update(tab) -> str:
    """Apply the mode that fits the column's current height. Returns the mode."""
    try:
        current = getattr(tab, '_rail_mode', NORMAL) or NORMAL
        if not _applies(tab):
            # Checkout Pro sets its own sizes; only take back what this module moved.
            if current != NORMAL:
                _place_cart(tab, in_scroll=False)
                _amount_change_row(tab, side_by_side=False)
                tab._rail_mode = NORMAL
            return NORMAL
        right = getattr(tab, '_right_panel', None)
        if not _alive(right) or not right.isVisible() or right.height() < 60:
            return current
        mode = pick_mode(right.height(), current)
        _apply(tab, mode)
        return mode
    except Exception:
        log.debug('rail fit skipped', exc_info=True)
        return getattr(tab, '_rail_mode', NORMAL) or NORMAL


def _apply(tab, mode: str) -> None:
    vals = {NORMAL: _NORMAL, COMPACT: _COMPACT, TIGHT: _TIGHT}[mode]
    if mode == NORMAL and not getattr(tab, '_rail_fit_touched', False):
        # Tall column and nothing was ever changed: leave the layout code's
        # result exactly as it is.
        tab._rail_mode = NORMAL
        return
    if mode != NORMAL and not getattr(tab, '_rail_fit_touched', False):
        tab._rail_fit_snap = None
        _snapshot(tab)
        tab._rail_fit_touched = True
    _place_cart(tab, in_scroll=(mode == TIGHT))
    _place_actions(tab, in_foot=(mode == COMPACT))
    _amount_change_row(tab, side_by_side=(mode != NORMAL))
    _mins(tab, vals, mode)
    tab._rail_mode = mode


def _place_cart(tab, in_scroll: bool) -> None:
    right = getattr(tab, '_right_panel', None)
    sale = getattr(tab, '_sale_panel', None)
    scroll = getattr(tab, '_checkout_scroll', None)
    hl = getattr(tab, '_explorer_scroll_lay', None)
    if not (_alive(right) and _alive(sale) and _alive(scroll) and _alive(hl)):
        return
    rl = right.layout()
    if rl is None:
        return
    if in_scroll and rl.indexOf(sale) >= 0 and rl.indexOf(scroll) >= 0:
        rl.removeWidget(sale)
        hl.insertWidget(0, sale, 0)
        rl.setStretchFactor(scroll, 1)
        sale.show()
    elif not in_scroll and hl.indexOf(sale) >= 0:
        hl.removeWidget(sale)
        rl.insertWidget(0, sale, 1)
        if rl.indexOf(scroll) >= 0:
            rl.setStretchFactor(scroll, 0)
        sale.show()


def _charge_index(fl, charge) -> int:
    for i in range(fl.count()):
        item = fl.itemAt(i)
        if item is not None and item.widget() is charge:
            prev = fl.itemAt(i - 1) if i > 0 else None
            if prev is not None and prev.spacerItem() is not None:
                return i - 1
            return i
    return fl.count()


def _place_actions(tab, in_foot: bool) -> None:
    grid = getattr(tab, '_checkout_sec_row', None)
    foot = getattr(tab, '_checkout_foot', None)
    body = getattr(tab, '_actions_body', None)
    if grid is None or not _alive(foot) or not _alive(body):
        return
    fl, bl = foot.layout(), body.layout()
    if fl is None or bl is None:
        return
    in_body = bool(getattr(tab, '_sec_actions_in_body', False))
    try:
        from desktop.pos.checkout_pro_chrome import (
            move_secondary_actions_to_scroll, reflow_secondary_actions,
        )
    except Exception:
        return
    if in_foot and in_body:
        bl.removeItem(grid)
        fl.insertLayout(_charge_index(fl, getattr(tab, '_charge_btn', None)), grid)
        tab._sec_actions_in_body = False
        tab._sec_action_cols = None
        m = fl.contentsMargins()
        reflow_secondary_actions(tab, max(0, foot.width() - m.left() - m.right()))
    elif not in_foot and not in_body:
        # Back to where the layout code keeps them (the payment scroll).
        move_secondary_actions_to_scroll(tab)


def _amount_change_row(tab, side_by_side: bool) -> None:
    foot = getattr(tab, '_checkout_foot', None)
    amt = getattr(tab, '_amount_paid_block', None) or getattr(tab, '_amount_block', None)
    chg = getattr(tab, '_chg_frame', None)
    if not (_alive(foot) and _alive(amt) and _alive(chg)):
        return
    fl = foot.layout()
    if fl is None:
        return
    row = getattr(tab, '_rail_amt_row', None)
    if not _alive(row):
        row = QWidget(foot)
        row.setObjectName('posAmountChangeRow')
        row.setStyleSheet('QWidget#posAmountChangeRow{background:transparent;}')
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        row.hide()
        tab._rail_amt_row = row
    rlay = row.layout()
    m = fl.contentsMargins()
    room = foot.width() - m.left() - m.right()
    need = amt.minimumSizeHint().width() + chg.minimumSizeHint().width() + rlay.spacing()
    want = side_by_side and room >= need
    in_row = rlay.indexOf(amt) >= 0 and rlay.indexOf(chg) >= 0
    if want and not in_row:
        if fl.indexOf(amt) < 0 or fl.indexOf(chg) < 0:
            return
        idx = fl.indexOf(amt)
        fl.removeWidget(amt)
        fl.removeWidget(chg)
        if fl.indexOf(row) >= 0:
            fl.removeWidget(row)
        fl.insertWidget(idx, row)
        rlay.addWidget(amt, 1)
        rlay.addWidget(chg, 1)
        row.show()
        amt.show()
        chg.show()
    elif not want:
        if in_row:
            idx = fl.indexOf(row)
            rlay.removeWidget(amt)
            rlay.removeWidget(chg)
            idx = idx if idx >= 0 else 0
            fl.insertWidget(idx, amt)
            fl.insertWidget(idx + 1, chg)
            amt.show()
            chg.show()
        if fl.indexOf(row) >= 0:
            fl.removeWidget(row)
        row.hide()


def _mins_targets(tab):
    host = getattr(tab, '_sale_summary_wrap', None)
    if not _alive(host):
        host = getattr(tab, '_summary', None)
    if not getattr(tab, '_totals_pinned', False):
        host = None
    return {
        'sale': getattr(tab, '_sale_panel', None),
        'scroll': getattr(tab, '_checkout_scroll', None),
        'host': host,
        'charge': getattr(tab, '_charge_btn', None),
        'paid': getattr(tab, '_paid', None),
    }


def _snapshot(tab) -> dict:
    """Remember the sizes the shell gave these widgets, once per layout build.

    Normal mode puts exactly these back, so tall screens (1080p and up) look
    the same as before this module existed.
    """
    snap = getattr(tab, '_rail_fit_snap', None)
    targets = _mins_targets(tab)
    ids = tuple(id(w) for w in targets.values())
    if snap is not None and snap.get('_ids') == ids:
        return snap
    snap = {'_ids': ids}
    for key, w in targets.items():
        if _alive(w):
            snap[key] = (w.minimumHeight(), w.maximumHeight())
    tab._rail_fit_snap = snap
    return snap


def _mins(tab, vals: dict, mode: str) -> None:
    snap = _snapshot(tab)
    targets = _mins_targets(tab)
    if mode == NORMAL:
        for key, w in targets.items():
            if _alive(w) and key in snap:
                lo, hi = snap[key]
                w.setMinimumHeight(lo)
                w.setMaximumHeight(hi)
        tab._rail_fit_touched = False
        return
    sale = targets['sale']
    if _alive(sale):
        try:
            from desktop.utils.pos_components import cart_viewport_px
            sale.setMinimumHeight(cart_viewport_px(vals['cart_rows'], include_header=True))
        except Exception:
            pass
    scroll = targets['scroll']
    if _alive(scroll):
        scroll.setMinimumHeight(vals['scroll_min'])
    host = targets['host']
    if _alive(host):
        host.setMinimumHeight(vals['host_min'])
    charge = targets['charge']
    if _alive(charge):
        lo, hi = vals['charge']
        charge.setMinimumHeight(lo)
        charge.setMaximumHeight(hi)
    paid = targets['paid']
    if _alive(paid):
        paid.setMinimumHeight(vals['paid'])
