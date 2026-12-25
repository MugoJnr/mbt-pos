"""Build shared POS panels once — SalesTab owns business logic; panels are pure UI."""
from __future__ import annotations

from PyQt5.QtCore import Qt, QDate, QSize
from PyQt5.QtWidgets import (
    QAbstractSpinBox, QComboBox, QDateEdit, QDoubleSpinBox, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from desktop.utils.theme import C, RADIUS, PADDING, GAP, qss_alpha, biz_day_button_qss
from desktop.utils.widgets import H2, Caption, PrimaryBtn, SecondaryBtn, DangerBtn, IconBtn
from desktop.utils.pos_components import (
    ProductGrid, PaymentSegment, SummaryCard, CustomerCard, CartList, PosSearchBar,
)
from desktop.utils.option_lists import POS_PAYMENT_METHODS
from desktop.utils.select_controls import Select


class _ShrinkablePanel(QFrame):
    """POS column pane — splitter floor is minimumWidth(), not child sizeHints."""

    def minimumSizeHint(self):
        w = max(0, int(self.minimumWidth()))
        h = super().minimumSizeHint().height()
        return QSize(w, h)


class _KesEdit(QLineEdit):
    """KES amount field — select-all on focus so typing replaces without sip crashes."""

    def focusInEvent(self, e):
        super().focusInEvent(e)
        from PyQt5.QtCore import QTimer
        QTimer.singleShot(0, self.selectAll)


class _BizDayButton(QPushButton):
    """One bordered button — caption, date, chevron; opens a calendar dialog."""

    _CAPTION = 'Business day'

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('posBizDayBtn')
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self._date = None
        self._show_caption = True
        self.clicked.connect(self._pick_date)
        self.apply_style()
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setFixedSize(240, 34)

    def sizeHint(self):
        return QSize(240, 34)

    def minimumSizeHint(self):
        return QSize(240, 34)

    def apply_style(self, *, date_width: int | None = None, micro: bool = False) -> None:
        """Direct QSS on the button — survives global QPushButton/QFrame resets."""
        self.setStyleSheet(biz_day_button_qss(date_width=date_width, micro=micro))

    def bind_date(self, date_edit: QDateEdit) -> None:
        """Hidden QDateEdit keeps dateChanged / apply_shop_day_edit wiring."""
        self._date = date_edit
        date_edit.setObjectName('posBizDayDate')
        date_edit.setCalendarPopup(False)
        date_edit.hide()
        try:
            date_edit.dateChanged.disconnect(self._sync_label)
        except TypeError:
            pass
        date_edit.dateChanged.connect(self._sync_label)
        self._sync_label(date_edit.date())

    def set_show_caption(self, show: bool) -> None:
        self._show_caption = bool(show)
        self._sync_label()

    def _sync_label(self, qdate: QDate | None = None) -> None:
        if not self._date:
            return
        if qdate is None:
            qdate = self._date.date()
        from datetime import date as date_cls
        from desktop.utils.shop_time import sale_day_caption
        day = date_cls(qdate.year(), qdate.month(), qdate.day())
        text, tone = sale_day_caption(day)
        self.setText(f'{text}  ▼')
        self.setProperty('saleDayTone', tone)
        color = C.get('err', '#DC2626') if tone != 'today' else C.get('text', '#F8FAFC')
        border = C.get('err', '#DC2626') if tone != 'today' else C.get('border', '#334155')
        self.setStyleSheet(
            biz_day_button_qss(date_width=0)
            + f" QPushButton {{ color:{color}; border:1px solid {border}; font-weight:800; }}"
        )
        # The caption stays a fixed 240px. Growing it, or a word-wrapped
        # note beside it, makes the sale splitter resize forever.
        parent = self.parent()
        if parent is not None and not getattr(parent, '_applying', False):
            sync = getattr(parent, 'sync_today_action', None)
            if sync:
                sync()

    def set_editable(self, editable: bool) -> None:
        self.setEnabled(editable)
        self.setCursor(Qt.PointingHandCursor if editable else Qt.ArrowCursor)

    def _pick_date(self) -> None:
        if not self.isEnabled() or not self._date or not self._date.isEnabled():
            return
        from desktop.utils.date_controls import apply_shop_day_edit, pick_shop_day_dialog
        from desktop.utils.shop_time import shop_today
        today = shop_today()
        picked = pick_shop_day_dialog(
            self.window(),
            self._date.date(),
            title='Select business day',
            min_date=QDate(2000, 1, 1),
            max_date=QDate(today.year, today.month, today.day),
        )
        if picked is None:
            return
        # Must emit dateChanged so SalesTab._on_business_day_changed updates _business_day.
        apply_shop_day_edit(self._date, picked, today=today, block_signals=False)


class _BarNote(QLabel):
    """Backdate note whose size does not depend on the sentence length.

    A normal word-wrapped label reports the whole sentence as its width.
    Inside the sale splitter that width can never be satisfied, so Qt
    resizes the checkout until the till stops responding.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._full = ''
        self.setWordWrap(False)
        self.setFixedHeight(22)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)

    def hasHeightForWidth(self):
        return False

    def heightForWidth(self, width):
        return 22

    def sizeHint(self):
        return QSize(0, 22)

    def minimumSizeHint(self):
        return QSize(0, 0)

    def set_full_text(self, text: str) -> None:
        self._full = text or ''
        self.setToolTip(self._full)
        width = 360
        parent = self.parentWidget()
        if parent is not None and parent.width() > 80:
            width = parent.width() - 32
        shown = self.fontMetrics().elidedText(self._full, Qt.ElideRight, max(80, width))
        if self.text() != shown:
            self.setText(shown)


class BusinessDayBar(QFrame):
    """Business-day chrome that stays on one row whenever the labels fit.

    Date, View, and Copy share a row on a medium catalog (~500px). They stack
    only when the pane is too narrow for those labels, and the date stays the
    width of its text instead of stretching into an empty field.
    """

    #: Below this width: smallest date field + minimal button padding.
    MICRO_UNDER = 280

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('posBusinessDayBar')
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._mode = None  # (compact, stacked, micro) — force first apply
        self._tight = False
        self._date = None
        self._picker = _BizDayButton(self)
        self._warn = None
        self._buttons = ()
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(16, 8, 16, 8)
        self._root.setSpacing(4)
        self._row1 = QHBoxLayout()
        self._row1.setSpacing(8)
        self._row2 = QHBoxLayout()
        self._row2.setSpacing(6)
        self._row3 = QHBoxLayout()
        self._row3.setSpacing(6)
        self._root.addLayout(self._row1)
        self._root.addLayout(self._row2)
        self._root.addLayout(self._row3)
        self._note = _BarNote(self)
        self._note.hide()

    def minimumSizeHint(self):
        # The splitter must be allowed to keep this pane. Child captions
        # clip instead of demanding a wider checkout.
        return QSize(0, max(40, super().minimumSizeHint().height()))

    def setup(self, label, date_edit, buttons, warn_label):
        """Build rows and register widgets for responsive wide / compact / stacked."""
        del label  # caption lives inside _BizDayButton; kept for caller compat
        self._date = date_edit
        self._picker.bind_date(date_edit)
        self._warn = warn_label
        if warn_label is not None:
            warn_label.hide()
        self._buttons = tuple(buttons)
        for lay in (self._row1, self._row2):
            while lay.count():
                lay.takeAt(0)
        self._apply_layout(force=True)

    bind = setup  # alias for callers/tests

    def set_inline(self, enabled: bool) -> None:
        """One date row sized to its buttons, so the catalog bar can sit beside search."""
        self._inline = bool(enabled)
        if enabled:
            self._tight = True
        self._mode = None
        self._apply_layout(force=True)

    def preferred_inline_width(self) -> int:
        if self._date is None:
            return 460
        return max(300, min(430, int(self._row_need(short=False))))

    def set_tight(self, enabled: bool) -> None:
        """Checkout Pro: one short date row, no spare padding above the search."""
        self._tight = bool(enabled)
        self._mode = None
        self._apply_layout(force=True)

    def showEvent(self, event):
        super().showEvent(event)
        # Layout may have settled while hidden — refresh mode from final width.
        self._apply_layout(force=True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Rebuilding the row from resizeEvent changes the buttons' minimum
        # size, which resizes the checkout again. That loop freezes the till
        # when a past date makes the caption and "Back to today" wider.
        # Date changes and the first show request a layout instead.

    def _request_layout(self) -> None:
        if getattr(self, '_layout_queued', False):
            return
        self._layout_queued = True
        from PyQt5.QtCore import QTimer
        QTimer.singleShot(0, self._run_queued_layout)

    def _run_queued_layout(self) -> None:
        self._layout_queued = False
        if getattr(self, '_applying', False) or self._date is None:
            return
        self._apply_layout(force=True, width=self.width())

    def _clear_row(self, lay: QHBoxLayout) -> None:
        while lay.count():
            lay.takeAt(0)

    def _control_width(self, btn, text: str) -> int:
        if btn is None:
            return 0
        return int(btn.fontMetrics().horizontalAdvance(text or '') + 28)

    def _row_need(self, *, short: bool) -> int:
        """Width of date + visible actions on one row, including insets."""
        picker = self._control_width(self._picker, self._picker.text() or 'Today  ▼')
        gap = 6
        total = picker
        count = 1
        for i, (btn, s, wide) in enumerate(self._buttons):
            if i == 0 and not btn.isVisible():
                continue
            label = 'Back to today' if i == 0 else (s if short else wide)
            total += gap + self._control_width(btn, label)
            count += 1
        margins = 24 if short else 40
        # Slack for button padding the font metric does not include.
        return total + margins + 12

    def _reset_layout_passes(self) -> None:
        self._layout_passes = 0

    def _choose_mode(self, w: int) -> tuple:
        """Pick a row mode that stays put once the caption gets longer.

        A past date shows "Back to today" and a wider caption. Choosing the
        roomy row from a width that the tighter row itself just created made
        the two layouts replace each other until the till stopped responding.
        Stay tight until the wider row fits with slack. A zero width is a
        layout in progress, not a reason to jump back to the wide row.
        """
        if getattr(self, '_inline', False):
            return (False, False, False)
        micro = 0 < w < self.MICRO_UNDER
        prev = self._mode
        if w <= 0:
            if prev is not None:
                return prev
            return (False, False, False)
        need_wide = self._row_need(short=False)
        need_short = self._row_need(short=True)
        slack = 32
        if prev is not None:
            was_short, was_stacked, _was_micro = prev[:3]
            if was_stacked and w < need_short + slack:
                return (True, True, micro)
            if was_short and not was_stacked and w < need_wide + slack:
                return (True, False, micro)
            if not was_short and w >= need_wide:
                return (False, False, micro)
        if w >= need_wide:
            return (False, False, micro)
        if w >= need_short:
            return (True, False, micro)
        return (True, True, micro)

    def _apply_layout(self, force: bool = False, width: int | None = None) -> None:
        if self._date is None or getattr(self, '_applying', False):
            return
        passes = int(getattr(self, '_layout_passes', 0) or 0) + 1
        self._layout_passes = passes
        # Stop even if resize events keep arriving in the same turn.
        if passes > 6:
            return
        if passes == 1:
            from PyQt5.QtCore import QTimer
            QTimer.singleShot(0, self._reset_layout_passes)
        self._applying = True
        try:
            self._apply_layout_body(force=force, width=width)
        finally:
            self._applying = False

    def _apply_layout_body(self, force: bool = False, width: int | None = None) -> None:
        w = int(width if width is not None else self.width())
        if w <= 0 and self.parentWidget() is not None:
            w = self.parentWidget().width()
        # One tidy row whenever the labels fit. Stack only when they do not,
        # and never stretch the date into an empty field.
        self.sync_today_action()
        if w <= 0 and self._mode is None:
            return
        short, stacked, micro = self._choose_mode(w)
        warn_on = self._warn is not None and bool((self._warn.text() or '').strip())
        # Warning text is part of the mode. A past date fills it in, and the
        # row has to be rebuilt once so the note appears. Rebuilding again
        # for the same text is what let the layout chase its own width.
        mode = (short, stacked, micro, warn_on)
        if not force and mode == self._mode:
            return
        self._mode = mode

        if getattr(self, '_tight', False) and not stacked:
            margins = (6, 1, 6, 1)
        else:
            margins = (8, 4, 8, 4) if micro else ((10, 6, 10, 6) if short else (16, 8, 16, 8))
        self._root.setContentsMargins(*margins)
        gap = 4 if micro else (6 if short else 8)
        self._row1.setSpacing(gap)
        self._row2.setSpacing(gap)

        self._clear_row(self._row1)
        self._clear_row(self._row2)
        self._clear_row(self._row3)

        today_btn = self._buttons[0][0] if self._buttons else None
        view_btn = self._buttons[1][0] if len(self._buttons) > 1 else None
        copy_btn = self._buttons[2][0] if len(self._buttons) > 2 else None

        self._picker.set_show_caption(not short)
        self._picker.apply_style(date_width=0, micro=micro)
        if getattr(self, '_inline', False):
            date_w = 156
        elif stacked:
            date_w = 168
        elif w < 640:
            date_w = 200
        else:
            date_w = 240
        self._picker.setFixedSize(date_w, 30 if getattr(self, '_tight', False) else 34)
        # Re-apply the caption after the stylesheet reset. Do this while
        # _applying is set so the caption cannot ask for another layout.
        if hasattr(self._picker, '_sync_label'):
            self._picker._sync_label()

        btn_ss = (
            "QPushButton#outlineBtn{padding:3px 8px;font-size:11px;font-weight:600;}"
            if short else ''
        )
        for i, (btn, s, wide) in enumerate(self._buttons):
            if btn is today_btn:
                btn.setMinimumWidth(0)
                btn.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
                continue
            btn.setText(s if short else wide)
            if btn_ss:
                btn.setStyleSheet(btn_ss)
            btn.setMinimumWidth(0)
            btn.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
            btn.show()
        self.sync_today_action()

        actions = []
        if today_btn is not None:
            actions.append(today_btn)
        if view_btn is not None:
            actions.append(view_btn)
        if copy_btn is not None:
            actions.append(copy_btn)

        if stacked:
            self._row1.addWidget(self._picker, 0)
            self._row1.addStretch(1)
            for btn in actions:
                self._row2.addWidget(btn, 0)
            self._row2.addStretch(1)
        else:
            self._row1.addWidget(self._picker, 0)
            for btn in actions:
                self._row1.addWidget(btn, 0)
            self._row1.addStretch(1)
        # The note sits on its own row. A word-wrapped label in the button
        # row reports the whole sentence as its width, the splitter cannot
        # satisfy that, and the till stops responding.
        if warn_on:
            self._note.set_full_text(self._warn.text())
            self._note.setStyleSheet(self._warn.styleSheet())
            self._note.show()
            self._row3.addWidget(self._note, 1)
        else:
            self._note.hide()

        if getattr(self, '_inline', False) and not warn_on:
            self.setMinimumHeight(36)
            self.setMaximumHeight(36)
            self.setFixedWidth(self.preferred_inline_width())
        elif getattr(self, '_tight', False) and not stacked and not warn_on:
            self.setMinimumHeight(32)
            self.setMaximumHeight(34)
        else:
            self.setMaximumHeight(16777215)
            self.setMinimumHeight((64 if warn_on else 40) + (28 if stacked else 0))
        self.setMinimumWidth(0)
        self.setMaximumWidth(16777215)
        self.updateGeometry()

    def sync_today_action(self) -> None:
        """The reset control is an action, not a second date. Hide it on today."""
        if not self._buttons or self._date is None:
            return
        from datetime import date as date_cls
        from desktop.utils.shop_time import shop_today
        btn = self._buttons[0][0]
        qdate = self._date.date()
        day = date_cls(qdate.year(), qdate.month(), qdate.day())
        other_day = day != shop_today()
        if btn.text() != 'Back to today':
            btn.setText('Back to today')
        btn.setFixedWidth(132)
        if btn.isVisible() != other_day:
            btn.setVisible(other_day)
        btn.setToolTip('Return this sale to today')


class SearchToolbar(QFrame):
    """Responsive product filters that wrap instead of clipping narrow columns."""

    STACK_UNDER = 700

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('posSearchBarRow')
        self.setMinimumWidth(0)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(
            f"QFrame#posSearchBarRow{{background:transparent;"
            f"border-bottom:1px solid {C['border']};}}")
        self._mode = None
        self._widgets = ()
        self._single_row = False
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(16, 14, 16, 14)
        self._root.setSpacing(6)
        self._row1 = QHBoxLayout()
        self._row2 = QHBoxLayout()
        self._row3 = QHBoxLayout()
        self._root.addLayout(self._row1)
        self._root.addLayout(self._row2)
        self._root.addLayout(self._row3)

    def setup(self, search, category, layout, refresh, focus) -> None:
        self._widgets = (search, category, layout, refresh, focus)
        self._apply_layout(force=True)

    def set_single_row(self, enabled: bool) -> None:
        """Checkout Pro: search and the layout switch share one short row.

        The category, refresh, and focus controls are hidden there. Leaving
        the switch on its own row reserved a tall empty band above the products.
        """
        self._single_row = bool(enabled)
        self._mode = None
        self._apply_layout(force=True)

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_layout(force=True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, '_applying', False):
            return
        self._applying = True
        try:
            self._apply_layout(width=event.size().width())
        finally:
            self._applying = False

    @staticmethod
    def _clear(layout) -> None:
        while layout.count():
            layout.takeAt(0)

    def _apply_layout(self, force: bool = False, width: int | None = None) -> None:
        if getattr(self, '_yielded', False) or len(self._widgets) != 5:
            return
        w = int(width if width is not None else self.width())
        if w <= 0 and self.parentWidget() is not None:
            w = self.parentWidget().width()
        stacked = w < self.STACK_UNDER
        search, category, layout, refresh, focus = self._widgets
        if getattr(self, '_single_row', False):
            mode = ('single',)
            if not force and mode == self._mode:
                return
            self._mode = mode
            self._clear(self._row1)
            self._clear(self._row2)
            self._clear(self._row3)
            self._root.setSpacing(0)
            self._root.setContentsMargins(4, 0, 4, 0)
            self._row1.setSpacing(6)
            self._row2.setSpacing(0)
            self._row3.setSpacing(0)
            search.setMinimumWidth(0)
            search.setMinimumHeight(32)
            search.setMaximumHeight(32)
            search.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            layout.setFixedWidth(168)
            layout.setMinimumHeight(32)
            layout.setMaximumHeight(32)
            layout.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            sheet = layout.styleSheet() or ''
            if 'min-height:40px' in sheet or 'padding:6px 10px' in sheet:
                self._layout_sheet = sheet
                layout.setStyleSheet(
                    sheet.replace('min-height:40px', 'min-height:22px').replace(
                        'padding:6px 10px', 'padding:1px 8px'))
            self._row1.addWidget(search, 1)
            self._row1.addWidget(layout, 0, Qt.AlignVCenter)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            self.setFixedHeight(32)
            self.updateGeometry()
            return
        search.setMaximumHeight(16777215)
        search.setMinimumHeight(48)
        layout.setMaximumHeight(16777215)
        layout.setMinimumHeight(44)
        saved = getattr(self, '_layout_sheet', None)
        if saved:
            layout.setStyleSheet(saved)
            self._layout_sheet = None
        self._root.setSpacing(6)
        self.setMaximumHeight(16777215)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        combo_need = (
            int(category.sizeHint().width() or 0)
            + int(layout.sizeHint().width() or 0)
            + 12
        )
        inner = max(0, w - 20)
        split_combos = bool(stacked and combo_need > inner)
        mode = (stacked, split_combos)
        if not force and mode == self._mode:
            return
        self._mode = mode
        self._clear(self._row1)
        self._clear(self._row2)
        self._clear(self._row3)
        if stacked:
            self._root.setContentsMargins(10, 6, 10, 6)
            self._row1.setSpacing(6)
            self._row2.setSpacing(6)
            for combo in (category, layout):
                combo.setMinimumWidth(0)
                combo.setMaximumWidth(16777215)
                combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
                try:
                    combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
                    combo.setMinimumContentsLength(8)
                except Exception:
                    pass
            focus_w = max(56, focus.fontMetrics().horizontalAdvance(focus.text() or 'Focus') + 18)
            search.setMinimumWidth(0 if w < 360 else 80)
            focus.setMinimumWidth(focus_w)
            focus.setMaximumWidth(max(focus_w, 96))
            refresh.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            self._row1.addWidget(search, 1)
            self._row1.addWidget(refresh)
            self._row1.addWidget(focus)
            if split_combos:
                # Each combo on its own row so the closed label is not cut off.
                self._row2.addWidget(category, 1)
                self._row3.addWidget(layout, 1)
            else:
                self._row2.addWidget(category, 1)
                self._row2.addWidget(layout, 1)
        else:
            self._root.setContentsMargins(16, 14, 16, 14)
            self._row1.setSpacing(10)
            category.setFixedWidth(220)
            layout.setFixedWidth(168)
            focus.setMinimumWidth(96)
            focus.setMaximumWidth(16777215)
            self._row1.addWidget(search, 1)
            self._row1.addWidget(category)
            self._row1.addWidget(layout)
            self._row1.addWidget(refresh)
            self._row1.addWidget(focus)
        self._row2.setContentsMargins(0, 0, 0, 0)
        self._row3.setContentsMargins(0, 0, 0, 0)
        self.setMinimumWidth(0)
        self.setMinimumHeight(128 if split_combos else (92 if stacked else 72))
        self.updateGeometry()


class CatalogBar(QFrame):
    """Date, search and layout on one line. Categories sit on the next line, full width.

    Category names stay whole. They are not packed into the gap beside search.
    The product grid starts immediately under that category line.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('posCatalogBar')
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setStyleSheet(
            f"QFrame#posCatalogBar{{background:transparent;"
            f"border-bottom:1px solid {C['border']};}}")
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(6, 4, 6, 4)
        self._root.setSpacing(4)
        self._rows = []
        for _ in range(3):
            row = QHBoxLayout()
            row.setSpacing(8)
            row.setContentsMargins(0, 0, 0, 0)
            self._root.addLayout(row)
            self._rows.append(row)
        self._pieces = ()
        self._mode = None

    def bind(self, biz, search, category, layout, refresh, focus, chips, toolbar) -> None:
        self._pieces = (biz, search, category, layout, refresh, focus, chips)
        self._toolbar = toolbar
        if toolbar is not None:
            toolbar._yielded = True
            toolbar.hide()
        if biz is not None and hasattr(biz, 'set_inline'):
            biz.set_inline(True)
        if chips is not None and hasattr(chips, 'set_packed'):
            chips.set_packed(True)
        if category is not None:
            category.hide()
        self.relayout(force=True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, '_applying', False):
            return
        self.relayout()

    def _clear_rows(self) -> None:
        for row in self._rows:
            while row.count():
                row.takeAt(0)

    def relayout(self, force: bool = False) -> None:
        if len(self._pieces) != 7 or getattr(self, '_applying', False):
            return
        biz, search, category, layout, refresh, focus, chips = self._pieces
        w = int(self.width() or 0)
        if w < 80 and self.parentWidget() is not None:
            w = int(self.parentWidget().width() or 0)
        biz_w = int(biz.preferred_inline_width()) if biz is not None and hasattr(biz, 'preferred_inline_width') else 380
        extras = []
        extra_w = 0
        for widget, guess in ((refresh, 40), (focus, 88)):
            if widget is None:
                continue
            extras.append(widget)
            extra_w += int(widget.sizeHint().width() or guess) + 8
        search_min = 200
        layout_w = 156
        reserved = biz_w + search_min + layout_w + extra_w + 32
        # Categories take the full width of their own row. Packing them into
        # the leftover gap beside search crushed "Beauty" down to "Be".
        if chips is not None and hasattr(chips, 'pack_to'):
            self._applying = True
            try:
                chips.pack_to(max(320, w - 16) if w >= 80 else 640)
            finally:
                self._applying = False
        controls_need = biz_w + search_min + layout_w + extra_w + 24
        mode = 'bar' if (w < 80 or controls_need <= w) else 'stack'
        if not force and mode == self._mode:
            return
        self._applying = True
        self._mode = mode
        try:
            self._clear_rows()
            for widget, height in ((search, 36), (layout, 36), (refresh, 36), (focus, 36)):
                if widget is None:
                    continue
                widget.setMinimumHeight(height)
                widget.setMaximumHeight(height)
            if search is not None:
                search.setMinimumWidth(160)
            if layout is not None:
                layout.setFixedWidth(layout_w)
                sheet = layout.styleSheet() or ''
                if 'min-height:40px' in sheet:
                    layout.setStyleSheet(
                        sheet.replace('min-height:40px', 'min-height:24px').replace(
                            'padding:6px 10px', 'padding:2px 8px'))
            if category is not None:
                category.hide()
            if chips is not None:
                chips.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            row_h = 40
            chip_h = 36
            if mode == 'bar':
                self._place(0, biz, search, layout, *extras)
                self._place(1, chips)
                self.setFixedHeight(row_h + chip_h + 8)
            else:
                self._place(0, biz)
                self._place(1, search, layout, *extras)
                self._place(2, chips)
                self.setFixedHeight(row_h * 2 + chip_h + 12)
            self.updateGeometry()
            parent = self.parentWidget()
            if parent is not None and parent.layout() is not None:
                parent.layout().activate()
        finally:
            self._applying = False

    def _place(self, index: int, *widgets) -> None:
        row = self._rows[index]
        search = self._pieces[1] if len(self._pieces) > 1 else None
        chips = self._pieces[6] if len(self._pieces) > 6 else None
        for widget in widgets:
            if widget is None:
                continue
            widget.show()
            fill = widget is search or widget is chips
            row.addWidget(widget, 1 if fill else 0, Qt.AlignVCenter)


def build_shared_panels(tab) -> None:
    """Create product / sale / actions panels and attach widgets onto ``tab``."""
    # Park every new panel under an invisible stash from birth — never free HWND.
    stash = getattr(tab, '_layout_stash', None)
    if stash is None:
        stash = QWidget(tab)
        stash.hide()
        try:
            stash.setAttribute(Qt.WA_DontShowOnScreen, True)
        except Exception:
            pass
        tab._layout_stash = stash

    # ── Product browser ───────────────────────────────────────────────────────
    product = QFrame(stash)
    product.hide()
    try:
        product.setAttribute(Qt.WA_DontShowOnScreen, True)
    except Exception:
        pass
    product.setObjectName('posProductPanel')
    product.setAttribute(Qt.WA_StyledBackground, True)
    ll = QVBoxLayout(product)
    ll.setContentsMargins(0, 0, 0, 0)
    ll.setSpacing(0)

    # ── Business day bar (sale date) — visible on all checkout layouts ────────
    biz = BusinessDayBar(product)
    from desktop.utils.security import can_set_business_day, has_permission
    from desktop.utils.shop_time import shop_today
    from desktop.utils.date_controls import apply_shop_day_edit
    today = shop_today()
    tab._business_day = today
    tab._biz_date = QDateEdit()
    tab._biz_date.setCalendarPopup(False)
    tab._biz_date.setDisplayFormat('yyyy-MM-dd')
    tab._biz_date.setMinimumDate(QDate(2000, 1, 1))
    # Raise maximumDate before setDate (Qt clamps otherwise — stale year bug)
    tab._business_day = apply_shop_day_edit(tab._biz_date, today, today=today)
    can_biz = can_set_business_day(tab.user)
    can_request = has_permission(tab.user, 'sales.request_backdate')
    can_pick = can_biz or can_request
    tab._biz_date.setEnabled(can_pick)
    tab._biz_date.setToolTip(
        'Sale / reporting date. A past date is recorded on that business day.'
        if can_biz else
        'A past date is sent for approval. The sale is not recorded until it is approved.'
        if can_request else
        'Sales are recorded for today.'
    )
    biz._picker.setToolTip(tab._biz_date.toolTip())
    biz._picker.set_editable(can_pick)
    tab._biz_date.dateChanged.connect(tab._on_business_day_changed)
    tab._biz_today_btn = SecondaryBtn('Today', 32)
    tab._biz_today_btn.setEnabled(can_pick)
    tab._biz_today_btn.clicked.connect(tab._reset_business_day_today)
    tab._biz_view_btn = SecondaryBtn('View day', 32)
    tab._biz_view_btn.setToolTip('View / adjust / copy sales for the selected business day')
    tab._biz_view_btn.clicked.connect(tab._open_business_day_sales)
    tab._biz_copy_btn = SecondaryBtn('Copy sale…', 32)
    tab._biz_copy_btn.setToolTip(
        'Copy one or more receipts from this business day into the cart. '
        'Each line keeps its quantity, price and discount, and you can change them.')
    tab._biz_copy_btn.clicked.connect(tab._open_business_day_sales)
    tab._biz_warn = QLabel('')
    tab._biz_warn.setObjectName('posBizDayWarn')
    tab._biz_warn.setStyleSheet(
        f"color:{C.get('warn', '#D97706')};font-size:12px;font-weight:700;"
        f"background:transparent;")
    # Short/wide label pairs. The bar keeps them on one row when they fit.
    biz.setup(None, tab._biz_date, (
        (tab._biz_today_btn, 'Today', 'Today'),
        (tab._biz_view_btn, 'View', 'View day'),
        (tab._biz_copy_btn, 'Copy', 'Copy sale…'),
    ), tab._biz_warn)
    tab._business_day_bar = biz

    search_bar = SearchToolbar(product)
    tab._search = PosSearchBar()
    tab._search.textChanged.connect(tab._filter)
    tab._search.submitted.connect(tab._on_barcode_enter)
    tab._cat = QComboBox()
    tab._cat.setObjectName('posCatCombo')
    tab._cat.setMinimumHeight(44)
    tab._cat.setFixedWidth(220)
    from desktop.utils.pos_light_theme import style_cat_combo
    style_cat_combo(tab._cat, is_light=bool(getattr(tab, '_is_light', False)))
    tab._cat.addItem('All Categories')
    tab._cat.currentTextChanged.connect(tab._filter)
    # Checkout layout switcher — always visible (incl. Checkout Pro); also in Settings → Checkout
    from desktop.pos.layout_ids import CHECKOUT_LAYOUTS, normalize_layout_id
    tab._layout_combo = QComboBox()
    tab._layout_combo.setObjectName('posLayoutCombo')
    tab._layout_combo.setMinimumHeight(44)
    tab._layout_combo.setFixedWidth(168)
    tab._layout_combo.setToolTip(
        'POS checkout layout:\n'
        'Retail Classic — supermarket two-column + bottom payment\n'
        'Product Explorer — card grid + Current Sale (default)\n'
        'Checkout Pro — products | cart | actions\n'
        'Also available in Settings → Jump: Checkout')
    for key, label in CHECKOUT_LAYOUTS:
        tab._layout_combo.addItem(label, key)
    try:
        _lid = normalize_layout_id(
            (tab.api.get_settings() or {}).get('pos_checkout_layout'))
        _lidx = tab._layout_combo.findData(_lid)
        tab._layout_combo.setCurrentIndex(_lidx if _lidx >= 0 else 1)
    except Exception:
        tab._layout_combo.setCurrentIndex(1)
    try:
        from desktop.utils.pos_light_theme import style_cat_combo
        style_cat_combo(tab._layout_combo, is_light=bool(getattr(tab, '_is_light', False)))
    except Exception:
        pass
    tab._layout_combo.currentIndexChanged.connect(tab._on_layout_combo_changed)
    ref = IconBtn('', 40, 40)
    try:
        from desktop.utils.nav_icons import apply_button_icon
        apply_button_icon(ref, 'refresh', 18)
    except Exception:
        pass
    ref.setToolTip('Refresh products')
    ref.setAccessibleName('Refresh products')
    ref.clicked.connect(lambda: tab.refresh(force=True))
    tab._refresh_btn = ref
    tab._focus_btn = SecondaryBtn('Focus', 40)
    tab._focus_btn.setMinimumWidth(96)
    tab._focus_btn.setToolTip(
        'Maximize Point of Sale — hide sidebar and top bar. Esc or Restore to exit.')
    tab._focus_btn.clicked.connect(tab._toggle_focus_mode)
    search_bar.setup(
        tab._search, tab._cat, tab._layout_combo, ref, tab._focus_btn)
    tab._theme_btn = None
    tab._search_bar = search_bar
    search_bar.hide()

    from desktop.pos.checkout_pro_chrome import (
        CategoryChipBar, _on_chip_category, _on_view_all_categories,
    )
    chips = CategoryChipBar(stash)
    chips.hide()
    chips.categorySelected.connect(lambda name: _on_chip_category(tab, name))
    chips.viewAllClicked.connect(lambda: _on_view_all_categories(tab))
    tab._cat_chips = chips

    bar = CatalogBar(stash)
    bar.hide()
    bar.bind(
        biz, tab._search, tab._cat, tab._layout_combo,
        ref, tab._focus_btn, chips, search_bar,
    )
    tab._catalog_bar = bar

    scroll = QScrollArea(product)
    scroll.setObjectName('posProductScroll')
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setStyleSheet('QScrollArea{border:none;background:transparent;}')
    from desktop.utils.no_wheel_small_scroll import mark_wheel_scroll
    mark_wheel_scroll(scroll, True)
    tab._prod_grid = ProductGrid()
    tab._prod_grid.productClicked.connect(tab._add)
    tab._gw = tab._prod_grid
    tab._grid = tab._prod_grid._grid
    scroll.setWidget(tab._prod_grid)
    tab._prod_scroll = scroll
    ll.addWidget(scroll, 1)

    tab._empty = QLabel(product)
    tab._empty.setText('No products.\nAdd products in Inventory.')
    tab._empty.setAlignment(Qt.AlignCenter)
    tab._empty.setStyleSheet(
        f"color:{C['muted']};font-size:14px;background:transparent;")
    tab._empty.hide()
    tab._empty.setAttribute(Qt.WA_TransparentForMouseEvents, True)
    tab._product_panel = product
    tab._left_panel = product

    # ── Current Sale panel (cart + summary) ───────────────────────────────────
    sale = _ShrinkablePanel(stash)
    sale.hide()
    try:
        sale.setAttribute(Qt.WA_DontShowOnScreen, True)
    except Exception:
        pass
    sale.setObjectName('posSalePanel')
    sale.setAttribute(Qt.WA_StyledBackground, True)
    sl = QVBoxLayout(sale)
    sl.setContentsMargins(0, 0, 0, 0)
    sl.setSpacing(0)

    hdr = QWidget(sale)
    hdr.setObjectName('posSaleHdrRow')
    hdr.setAttribute(Qt.WA_StyledBackground, True)
    hdr.setStyleSheet(
        f"QWidget#posSaleHdrRow{{background:transparent;"
        f"border-bottom:1px solid {C['border']};}}")
    tab._cart_hdr = hdr
    ch = QHBoxLayout(hdr)
    ch.setContentsMargins(16, 14, 16, 14)
    tab._sale_hdr = H2('Current Sale')
    ch.addWidget(tab._sale_hdr)
    ch.addStretch()
    tab._cnt = Caption('0 items')
    ch.addWidget(tab._cnt)
    tab._cart_max_btn = SecondaryBtn('View Cart', 36)
    tab._cart_max_btn.setMinimumWidth(110)
    tab._cart_max_btn.setMinimumHeight(40)
    tab._cart_max_btn.setToolTip(
        'Enlarge the cart to review and edit many items. Esc or Restore to add products again.')
    tab._cart_max_btn.clicked.connect(tab._toggle_cart_maximized)
    ch.addWidget(tab._cart_max_btn)
    sl.addWidget(hdr)

    cart_scroll = QScrollArea(sale)
    cart_scroll.setObjectName('posSaleCartScroll')
    cart_scroll.setWidgetResizable(True)
    cart_scroll.setFrameShape(QFrame.NoFrame)
    cart_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    cart_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    cart_scroll.setStyleSheet('QScrollArea{border:none;background:transparent;}')
    mark_wheel_scroll(cart_scroll, True)
    cart_host = QWidget()
    cart_host.setObjectName('posSaleCartHost')
    cart_host.setStyleSheet('QWidget#posSaleCartHost{background:transparent;}')
    cbl = QVBoxLayout(cart_host)
    cbl.setContentsMargins(10, 8, 10, 8)
    cbl.setSpacing(8)

    tab._ctbl = None
    tab._cart_list = CartList()
    tab._cart_list.qtyChanged.connect(tab._qty)
    tab._cart_list.discChanged.connect(tab._set_line_disc)
    tab._cart_list.priceChanged.connect(tab._set_line_price)
    tab._cart_list.removeClicked.connect(tab._rm)
    tab._cart_list.chooseBatchClicked.connect(tab._choose_batch)
    tab._cart_select_idx = None
    cbl.addWidget(tab._cart_list, 1)
    cart_scroll.setWidget(cart_host)
    tab._sale_cart_scroll = cart_scroll

    # Pinned totals at bottom of sale panel
    sum_wrap = QWidget(sale)
    sum_wrap.setObjectName('posSaleSummaryWrap')
    sum_wrap.setAttribute(Qt.WA_StyledBackground, True)
    # Object-scoped: the unqualified form leaked a 1px rule onto every totals
    # label, drawing hairlines under Subtotal / Tax / Grand Total.
    sum_wrap.setStyleSheet(
        f"QWidget#posSaleSummaryWrap{{background:transparent;"
        f"border-top:1px solid {C['border']};}}")
    swl = QVBoxLayout(sum_wrap)
    swl.setContentsMargins(16, 10, 16, 12)
    swl.setSpacing(8)
    tab._summary = SummaryCard()
    tab._tot_frame = tab._summary
    tab._sub_lbl = tab._summary._sub_lbl
    tab._tax_lbl = tab._summary._tax_lbl
    tab._tot_lbl = tab._summary._tot_lbl
    tab._total_hdr = tab._summary._total_hdr
    tab._disc_lbl = tab._summary.disc_label

    disc_row = QHBoxLayout()
    disc_row.setContentsMargins(0, 0, 0, 0)
    tab._disc_lbl.setToolTip(
        'Cart-level discount in KES (whole sale). Per-item Disc is on each cart line.')
    tab._disc = _KesEdit()
    tab._disc.setObjectName('cartDisc')
    tab._disc.setText('0.00')
    tab._disc.setFixedWidth(150)
    tab._disc.setMinimumHeight(38)
    tab._disc.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    tab._disc.setPlaceholderText('0')
    tab._disc.setToolTip(
        'Cart discount (KES). Type amount and press Enter. '
        'Per-item Disc is editable on each cart line.')
    tab._disc.setStyleSheet(
        f"QLineEdit#cartDisc{{"
        f"background:{C['input']};color:{C['text']};"
        f"border:1.5px solid {C['border2']};border-radius:8px;"
        f"padding:4px 8px;font-size:14px;font-weight:700;}}"
        f"QLineEdit#cartDisc:focus{{border-color:{C['gold']};}}"
    )
    tab._disc.setReadOnly(False)
    tab._disc.editingFinished.connect(tab._commit_cart_disc)
    tab._disc.returnPressed.connect(tab._commit_cart_disc)
    tab._summary.disc_edit = tab._disc
    # Prefer clear "Discount (KES)" label from SummaryCard
    try:
        tab._disc_lbl.setText('Discount (KES)')
    except Exception:
        pass
    disc_row.addWidget(tab._disc_lbl)
    disc_row.addStretch()
    disc_row.addWidget(tab._disc)
    tab._summary._disc_row = disc_row
    tab._summary._body.insertLayout(2, disc_row)
    swl.addWidget(tab._summary)
    tab._sale_summary_wrap = sum_wrap

    # Cart list vs order-summary/totals: user-draggable so a busy cart (many
    # lines) or a detailed summary (discount + savings + tax) can claim more
    # height — same drag-to-resize philosophy as the column splitter.
    from desktop.pos.layouts import splitters
    cart_split = splitters.ensure_cart_splitter(tab)
    cart_split.addWidget(cart_scroll)
    cart_split.addWidget(sum_wrap)
    sl.addWidget(cart_split, 1)
    try:
        from desktop.utils.quiet_ui import safe_show
        # Parent is sale (not free) — clear birth DontShow so first paint works
        # even before the first install_cart settle timer.
        cart_split.setAttribute(Qt.WA_DontShowOnScreen, False)
        safe_show(cart_split)
        safe_show(cart_scroll)
        safe_show(sum_wrap)
    except Exception:
        pass
    tab._sale_panel = sale

    # ── Actions panel body (customer + payment) + sticky foot ─────────────────
    actions = QFrame(stash)
    actions.hide()
    try:
        actions.setAttribute(Qt.WA_DontShowOnScreen, True)
    except Exception:
        pass
    actions.setObjectName('posActionsPanel')
    actions.setAttribute(Qt.WA_StyledBackground, True)
    al = QVBoxLayout(actions)
    al.setContentsMargins(0, 0, 0, 0)
    al.setSpacing(0)

    body = QWidget(actions)
    body.setStyleSheet('background:transparent;')
    bl = QVBoxLayout(body)
    bl.setContentsMargins(16, 8, 16, 8)
    bl.setSpacing(6)

    tab._cust_card = CustomerCard()
    tab._cust_card.set_api(tab.api)
    tab._customer = tab._cust_card.selector
    tab._customer.currentIndexChanged.connect(tab._on_customer_changed)
    tab._cust_lbl = None
    bl.addWidget(tab._cust_card)

    tab._credit_frame = QFrame()
    tab._credit_frame.setStyleSheet(
        f"QFrame{{background:{C['card2']};border:1px solid {C['border2']};border-radius:8px;}}")
    cfl = QHBoxLayout(tab._credit_frame)
    cfl.setContentsMargins(10, 8, 10, 8)
    cfl.setSpacing(8)
    tab._credit_info = QLabel('Store credit: —')
    tab._credit_info.setStyleSheet(
        f"color:{C['ok']};font-size:12px;font-weight:600;background:transparent;")
    tab._credit_spin = QDoubleSpinBox()
    tab._credit_spin.setRange(0, 99999999)
    tab._credit_spin.setDecimals(2)
    tab._credit_spin.setMinimumHeight(36)
    tab._credit_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
    tab._credit_spin.setPrefix('Apply ')
    tab._credit_spin.valueChanged.connect(tab._on_credit_apply_changed)
    tab._apply_all_credit_btn = SecondaryBtn('Use All', 36)
    tab._apply_all_credit_btn.setFixedWidth(80)
    tab._apply_all_credit_btn.clicked.connect(tab._apply_all_credit)
    cfl.addWidget(tab._credit_info, 1)
    cfl.addWidget(tab._credit_spin)
    cfl.addWidget(tab._apply_all_credit_btn)
    tab._credit_frame.hide()
    bl.addWidget(tab._credit_frame)

    pay_hdr = QLabel('Payment Method')
    pay_hdr.setObjectName('posPayHdr')
    pay_hdr.setMinimumHeight(18)
    pay_hdr.setStyleSheet(
        f"color:{C['text2']};font-size:12px;font-weight:800;letter-spacing:0.3px;"
        f"background:transparent;")
    tab._pay_hdr = pay_hdr
    bl.addWidget(pay_hdr)
    tab._pay_seg = PaymentSegment()
    tab._pay_seg.methodChanged.connect(tab._select_pay_method)
    tab._pay_btns = tab._pay_seg._btns
    bl.addWidget(tab._pay_seg)

    pay = QHBoxLayout()
    pay.setSpacing(8)
    tab._pay_lbl = QLabel('Method')
    tab._pay_lbl.setStyleSheet(
        f"color:{C['text2']};font-size:13px;background:transparent;")
    tab._pay = Select()
    tab._pay.set_items(list(POS_PAYMENT_METHODS))
    tab._pay.setMinimumHeight(44)
    tab._pay.setMinimumWidth(140)
    tab._pay.currentTextChanged.connect(tab._on_payment_changed)
    # Legacy label kept for payment-method handlers; chrome hides it in favor of Amount Paid
    tab._cash_paid_lbl = QLabel('Cash Paid')
    tab._cash_paid_lbl.setStyleSheet(
        f"color:{C['text2']};font-size:12px;background:transparent;")
    tab._cash_paid_lbl.hide()
    pay.addWidget(tab._pay_lbl)
    pay.addWidget(tab._pay, 1)
    pay.addWidget(tab._cash_paid_lbl)
    bl.addLayout(pay)

    # Amount Paid — labeled high-contrast input (shared by all checkout layouts)
    amt_block = QWidget()
    amt_block.setObjectName('posAmountPaidBlock')
    abl = QVBoxLayout(amt_block)
    abl.setContentsMargins(0, 0, 0, 0)
    abl.setSpacing(4)
    tab._amount_paid_cap = QLabel('Amount Paid')
    tab._amount_paid_cap.setObjectName('posAmountCap')
    tab._amount_paid_cap.setStyleSheet(
        f"color:{C['text2']};font-size:12px;font-weight:800;letter-spacing:0.3px;"
        f"background:transparent;")
    tab._paid = QDoubleSpinBox()
    tab._paid.setObjectName('posAmountPaid')
    tab._paid.setRange(0, 99999999)
    tab._paid.setDecimals(2)
    tab._paid.setMinimumHeight(48)
    tab._paid.setButtonSymbols(QAbstractSpinBox.NoButtons)
    tab._paid.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    tab._paid.setToolTip('Amount Paid')
    tab._paid.valueChanged.connect(tab._on_paid_changed)
    tab._paid.setStyleSheet(
        f"QDoubleSpinBox#posAmountPaid{{"
        f"background:{C['card']};color:{C['text']};"
        f"border:2.5px solid {C['text2']};border-radius:10px;"
        f"padding:8px 12px;font-size:18px;font-weight:800;"
        f"selection-background-color:{qss_alpha(C['gold'], 0.22)};"
        f"selection-color:{C['text']};}}"
        f"QDoubleSpinBox#posAmountPaid:focus{{border-color:{C['gold']};"
        f"background:{C['input']};}}"
        f"QDoubleSpinBox#posAmountPaid:hover{{border-color:{C['gold']};}}"
        f"QDoubleSpinBox#posAmountPaid:disabled{{color:{C['muted']};"
        f"border-color:{C['border']};}}"
        f"QDoubleSpinBox#posAmountPaid::up-button,QDoubleSpinBox#posAmountPaid::down-button{{"
        f"width:0;border:none;}}")
    # Keep KES quick tender on the Amount Paid caption row so checkout_pro
    # at 1024x768 / 125% still shows Bank and Split without scrolling.
    tender_row = QHBoxLayout()
    tender_row.setContentsMargins(0, 0, 0, 0)
    tender_row.setSpacing(2)
    tender_row.addWidget(tab._amount_paid_cap)
    tender_row.addStretch(1)
    tab._cash_tender_btns = []
    tender_qss = (
        f"QPushButton{{background:{C['card2']};color:{C['text']};"
        f"border:1px solid {C['border']};border-radius:4px;"
        f"padding:0 2px;font-size:10px;font-weight:700;min-height:18px;max-height:18px;}}"
        f"QPushButton:hover{{border-color:{C['gold']};}}"
    )
    def _set_paid(value):
        tab._paid.setValue(float(value))
    def _tender_btn(label, name):
        btn = QPushButton(label)
        btn.setObjectName(name)
        btn.setFixedHeight(18)
        btn.setMinimumWidth(32 if label == 'Exact' else 26)
        btn.setStyleSheet(tender_qss)
        btn.setCursor(Qt.PointingHandCursor)
        return btn
    exact_btn = _tender_btn('Exact', 'posCashExact')
    exact_btn.clicked.connect(lambda: _set_paid(tab._cash_due_amount() if hasattr(tab, '_cash_due_amount') else tab._total()))
    tender_row.addWidget(exact_btn)
    tab._cash_tender_btns.append(exact_btn)
    for amount in (50, 100, 200, 500, 1000, 2000):
        btn = _tender_btn(str(amount), f'posCash{amount}')
        btn.clicked.connect(lambda _checked=False, n=amount: _set_paid(n))
        tender_row.addWidget(btn)
        tab._cash_tender_btns.append(btn)
    abl.setContentsMargins(0, 0, 0, 0)
    abl.setSpacing(2)
    abl.addLayout(tender_row)
    abl.addWidget(tab._paid)
    bl.addWidget(amt_block)
    tab._amount_paid_block = amt_block
    tab._amount_block = amt_block
    tab._amount_block_lay = abl

    tab._var_frame = QFrame()
    tab._var_frame.setStyleSheet(
        f"QFrame{{background:{C['card2']};border:1px solid {C['border2']};border-radius:8px;}}")
    vfl = QVBoxLayout(tab._var_frame)
    vfl.setContentsMargins(12, 8, 12, 8)
    vfl.setSpacing(4)
    tab._expected_lbl = QLabel('Expected: —')
    tab._received_lbl = QLabel('Received: —')
    tab._diff_lbl = QLabel('Difference: —')
    for w in (tab._expected_lbl, tab._received_lbl, tab._diff_lbl):
        w.setStyleSheet(
            f"color:{C['text2']};font-size:12px;font-weight:600;background:transparent;")
        vfl.addWidget(w)
    tab._var_frame.hide()
    bl.addWidget(tab._var_frame)

    tab._round_frame = QFrame()
    tab._round_frame.setObjectName('posRoundFrame')
    tab._round_frame.setStyleSheet(
        f"QFrame#posRoundFrame{{background:{C['card2']};border:1px solid {C['border2']};border-radius:8px;}}")
    rfl = QVBoxLayout(tab._round_frame)
    rfl.setContentsMargins(12, 8, 12, 8)
    rfl.setSpacing(4)
    tab._round_badge = QLabel('Cash Rounding Applied')
    tab._round_badge.setStyleSheet(
        f"color:{C['gold']};font-size:11px;font-weight:800;background:transparent;")
    tab._orig_due_lbl = QLabel('Original: —')
    tab._round_adj_lbl = QLabel('Cash Rounding: —')
    tab._amount_due_lbl = QLabel('Amount Due: —')
    for w in (tab._orig_due_lbl, tab._round_adj_lbl, tab._amount_due_lbl):
        w.setStyleSheet(
            f"color:{C['text2']};font-size:12px;font-weight:600;background:transparent;")
    tab._amount_due_lbl.setStyleSheet(
        f"color:{C['text']};font-size:13px;font-weight:800;background:transparent;")
    rfl.addWidget(tab._round_badge)
    rfl.addWidget(tab._orig_due_lbl)
    rfl.addWidget(tab._round_adj_lbl)
    rfl.addWidget(tab._amount_due_lbl)
    tab._round_frame.hide()
    bl.addWidget(tab._round_frame)

    tab._split_frame = QFrame()
    tab._split_frame.setObjectName('posSplitFrame')
    tab._split_frame.setStyleSheet(
        f"QFrame#posSplitFrame{{background:{C['card2']};border:1px solid {C['border2']};border-radius:8px;}}")
    sfl = QVBoxLayout(tab._split_frame)
    sfl.setContentsMargins(12, 8, 12, 8)
    sfl.setSpacing(6)
    tab._split_hdr = QLabel('Split Pay')
    tab._split_hdr.setStyleSheet(
        f"color:{C['text2']};font-size:11px;font-weight:700;background:transparent;")
    sfl.addWidget(tab._split_hdr)
    erow = QHBoxLayout()
    erow.setSpacing(8)
    tab._elec_method = Select()
    tab._elec_method.set_items(['M-Pesa', 'Card', 'Bank Transfer', 'Airtel Money'])
    tab._elec_method.setMinimumHeight(34)
    tab._elec_method.setMinimumWidth(120)
    tab._elec_lbl = QLabel('Electronic')
    tab._elec_lbl.setStyleSheet(
        f"color:{C['text2']};font-size:12px;background:transparent;")
    tab._elec_paid = QDoubleSpinBox()
    tab._elec_paid.setRange(0, 99999999)
    tab._elec_paid.setDecimals(2)
    tab._elec_paid.setMinimumHeight(34)
    tab._elec_paid.setButtonSymbols(QAbstractSpinBox.NoButtons)
    tab._elec_paid.setToolTip(
        'Amount paid electronically (M-Pesa / Card / Bank). '
        'Cash portion below is rounded separately.')
    tab._elec_paid.valueChanged.connect(tab._on_elec_paid_changed)
    try:
        tab._elec_method.currentTextChanged.connect(
            lambda *_: tab._update_rounding_ui())
    except Exception:
        pass
    erow.addWidget(tab._elec_lbl)
    erow.addWidget(tab._elec_method, 1)
    erow.addWidget(tab._elec_paid, 1)
    sfl.addLayout(erow)
    tab._split_summary = QLabel('')
    tab._split_summary.setWordWrap(True)
    tab._split_summary.setStyleSheet(
        f"color:{C['text']};font-size:12px;font-weight:700;background:transparent;")
    sfl.addWidget(tab._split_summary)
    from desktop.pos.tender_lines import TenderLines
    tab._tender_lines = TenderLines(tab)
    tab._tender_lines.changed.connect(tab._on_tender_lines_changed)
    sfl.addWidget(tab._tender_lines)
    tab._elec_lbl.hide()
    tab._elec_method.hide()
    tab._elec_paid.hide()
    tab._split_frame.hide()
    bl.addWidget(tab._split_frame)

    tab._chg_frame = QFrame()
    tab._chg_frame.setObjectName('posChangeDue')
    tab._chg_frame.setStyleSheet(
        f"QFrame#posChangeDue{{background:{qss_alpha(C['ok'], 0.10)};"
        f"border:1px solid {qss_alpha(C['ok'], 0.28)};border-radius:12px;}}")
    chg = QHBoxLayout(tab._chg_frame)
    chg.setContentsMargins(14, 12, 14, 12)
    tab._chg_lbl = QLabel('Change Due')
    tab._chg_lbl.setStyleSheet(
        f"color:{C['text2']};font-size:13px;font-weight:700;background:transparent;")
    tab._chg = QLabel('KES 0.00')
    tab._chg.setStyleSheet(
        f"color:{C['ok']};font-size:22px;font-weight:900;background:transparent;")
    chg.addWidget(tab._chg_lbl)
    chg.addStretch()
    chg.addWidget(tab._chg)
    bl.addWidget(tab._chg_frame)

    tab._mpesa_frame = QFrame()
    tab._mpesa_frame.setStyleSheet(
        f"QFrame{{background:{C['card2']};border:1px solid {C['border2']};border-radius:8px;}}")
    mfl = QVBoxLayout(tab._mpesa_frame)
    mfl.setContentsMargins(12, 10, 12, 10)
    mfl.setSpacing(6)
    tab._mpesa_info = QLabel('Pay to Till: —')
    tab._mpesa_info.setWordWrap(True)
    tab._mpesa_info.setStyleSheet(
        f"color:{C['gold']};font-size:12px;font-weight:600;background:transparent;")
    tab._mpesa_ref = QLineEdit()
    tab._mpesa_ref.setPlaceholderText('M-Pesa confirmation code (optional)')
    tab._mpesa_ref.setMinimumHeight(40)
    mfl.addWidget(tab._mpesa_info)
    mfl.addWidget(tab._mpesa_ref)
    tab._mpesa_frame.hide()
    bl.addWidget(tab._mpesa_frame)

    tab._note = QLineEdit()
    tab._note.setPlaceholderText('Note (optional)…')
    tab._note.setMinimumHeight(40)
    bl.addWidget(tab._note)
    bl.addStretch(0)

    tab._actions_body = body

    body_scroll = QScrollArea(actions)
    body_scroll.setObjectName('posActionsBodyScroll')
    body_scroll.setWidgetResizable(True)
    body_scroll.setFrameShape(QFrame.NoFrame)
    body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    body_scroll.setStyleSheet('QScrollArea{border:none;background:transparent;}')
    mark_wheel_scroll(body_scroll, True)
    body_scroll.setWidget(body)
    tab._actions_body_scroll = body_scroll

    foot = QWidget(stash)
    foot.hide()
    try:
        foot.setAttribute(Qt.WA_DontShowOnScreen, True)
    except Exception:
        pass
    foot.setObjectName('posCheckoutFoot')
    foot.setAttribute(Qt.WA_StyledBackground, True)
    foot.setStyleSheet(
        f"QWidget#posCheckoutFoot {{ background:{C['card']}; "
        f"border-top:1px solid {C['border']}; }}")
    tab._checkout_foot = foot
    fl = QVBoxLayout(foot)
    fl.setContentsMargins(12, 8, 12, 12)
    fl.setSpacing(8)

    # Secondary actions row — quieter than Complete Sale (styled by layout chrome)
    br = QHBoxLayout()
    br.setSpacing(6)
    br.setContentsMargins(0, 0, 0, 0)
    # Touch targets ≥40 (U04). Label Clear (was "X") — still DangerBtn height 40.
    tab._clr_btn = DangerBtn('Clear', 40)
    tab._clr_btn.setMinimumWidth(52)
    tab._clr_btn.setMaximumWidth(88)
    tab._clr_btn.setToolTip('Clear cart')
    tab._clr_btn.clicked.connect(tab._clear)
    tab._hold_btn = SecondaryBtn('Hold', 40)
    tab._hold_btn.setToolTip('Park current cart (in-memory; cleared on exit)')
    tab._hold_btn.clicked.connect(tab._hold_sale)
    tab._resume_btn = SecondaryBtn('Resume', 40)
    tab._resume_btn.setToolTip('Restore held cart')
    tab._resume_btn.clicked.connect(tab._resume_held)
    tab._resume_btn.setEnabled(False)
    tab._prv_btn = SecondaryBtn('Preview', 40)
    tab._prv_btn.clicked.connect(tab._preview)
    tab._reprint_btn = SecondaryBtn('Reprint', 40)
    tab._reprint_btn.setToolTip('Reprint a completed receipt')
    tab._reprint_btn.clicked.connect(tab._reprint_receipt)
    br.addWidget(tab._clr_btn)
    br.addWidget(tab._hold_btn)
    br.addWidget(tab._resume_btn)
    br.addWidget(tab._prv_btn, 1)
    br.addWidget(tab._reprint_btn)
    from desktop.utils.security import can_request_void
    if can_request_void(tab.user):
        tab._void_btn = DangerBtn('Request Void', 40)
        tab._void_btn.setToolTip(
            'Ask for a void. The sale stays completed until a manager approves it.')
        tab._void_btn.clicked.connect(tab._void_sale)
        br.addWidget(tab._void_btn)
    else:
        tab._void_btn = None
    from desktop.utils.security import has_permission
    person = (tab.user or {}).get('user') or tab.user or {}
    if has_permission(tab.user, 'sales.create') and str(person.get('role') or '').lower() in ('cashier', 'manager'):
        tab._price_request_btn = SecondaryBtn('Request price correction', 40)
        tab._price_request_btn.setToolTip(
            'Ask for a discount or a price correction. The permanent product price is not changed.')
        tab._price_request_btn.clicked.connect(tab._request_price_correction)
        br.addWidget(tab._price_request_btn)
    tab._returns_help_btn = SecondaryBtn('Return / Exchange', 40)
    tab._returns_help_btn.setToolTip(
        'Return items from a completed receipt (restock + refund record)')
    tab._returns_help_btn.clicked.connect(tab._open_return_sale)
    br.addWidget(tab._returns_help_btn)
    tab._checkout_sec_row = br
    fl.addLayout(br)

    # Breathing room between secondary row and primary Complete Sale
    fl.addSpacing(10)

    tab._charge_btn = PrimaryBtn('$  Complete Sale', 56)
    tab._charge_btn.setMinimumHeight(56)
    tab._charge_btn.setMinimumWidth(0)
    tab._charge_btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    tab._charge_btn.clicked.connect(tab._process)
    fl.addWidget(tab._charge_btn)

    al.addWidget(body_scroll, 1)
    al.addWidget(foot, 0)
    tab._actions_panel = actions

    # Classic bottom payment bar host (filled by shell assembler)
    tab._payment_footer_bar = QFrame(stash)
    tab._payment_footer_bar.setObjectName('posPaymentFooter')
    try:
        tab._payment_footer_bar.setAttribute(Qt.WA_DontShowOnScreen, True)
    except Exception:
        pass
    tab._payment_footer_bar.hide()
