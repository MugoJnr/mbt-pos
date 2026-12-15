"""
MBT POS — Premium UI Component Library v3 (Lovable-aligned)
MugoByte Technologies | mugobyte.com

All components theme-aware: pick up C[] at paint time.
ThemeManager.apply() triggers a global stylesheet refresh —
no per-widget repaint needed.
"""
import re

from PyQt5.QtWidgets import *
from PyQt5.QtCore    import *
from PyQt5.QtGui     import *
from desktop.utils.theme import C, COLORS, MBT_STYLESHEET, RADIUS, PADDING, GAP, TOUCH_MIN, qss_alpha


# ── TYPOGRAPHY ────────────────────────────────────────────────────────────────

def H1(text, color=None):
    l = QLabel(text)
    l.setStyleSheet(
        f"color:{color or C['text']}; font-size:24px; font-weight:800; "
        f"background:transparent; border:none;")
    return l

def H2(text, color=None):
    l = QLabel(text)
    l.setObjectName('sectionTitle')
    l.setProperty('mbtTitleSize', 16)
    l.setStyleSheet(
        f"color:{color or C['text']}; font-size:16px; font-weight:700; "
        f"background:transparent; border:none;")
    return l

def H3(text):
    l = QLabel(text.upper())
    l.setStyleSheet(
        f"color:{C['muted']}; font-size:10px; font-weight:800; "
        f"letter-spacing:1.8px; background:transparent; border:none;")
    return l

def SectionTitle(text):
    """Lovable SectionTitle — 15px semibold page-section header."""
    return H2(text)

def Body(text, muted=False):
    l = QLabel(text)
    l.setStyleSheet(
        f"color:{C['text2'] if muted else C['text']}; font-size:14px; "
        f"background:transparent; border:none;")
    l.setWordWrap(True)
    return l

def Caption(text):
    l = QLabel(text)
    l.setStyleSheet(
        f"color:{C['text2']}; font-size:13px; font-weight:600; background:transparent; border:none;")
    return l


# ── CARDS ─────────────────────────────────────────────────────────────────────

class Card(QFrame):
    """Standard section card with optional accent top-bar (Lovable rounded-xl)."""
    def __init__(self, parent=None, accent=None, flat=False):
        super().__init__(parent)
        self.setObjectName('mbtCard')
        self._accent = accent
        self._flat = flat
        self.refresh_theme()

    def refresh_theme(self):
        # Scope to #mbtCard only — bare `QFrame { border }` bled onto child
        # frames and looked like a spreadsheet of nested boxes.
        r = RADIUS['xl']
        if self._flat:
            self.setStyleSheet(
                f"QFrame#mbtCard {{ background:{C['card2']}; border:none; "
                f"border-radius:{r}px; }}")
        elif self._accent:
            self.setStyleSheet(
                f"QFrame#mbtCard {{ background:{C['card']}; border:1px solid {C['border']}; "
                f"border-top:3px solid {self._accent}; border-radius:{r}px; }}")
        else:
            self.setStyleSheet(
                f"QFrame#mbtCard {{ background:{C['card']}; border:1px solid {C['border']}; "
                f"border-radius:{r}px; }}")

    def layout_v(self, margins=(20, 16, 20, 16), spacing=14):
        l = QVBoxLayout(self)
        l.setContentsMargins(*margins)
        l.setSpacing(spacing)
        return l

    def layout_h(self, margins=(20, 14, 20, 14), spacing=12):
        l = QHBoxLayout(self)
        l.setContentsMargins(*margins)
        l.setSpacing(spacing)
        return l


class KPICard(QFrame):
    """
    Premium KPI tile — painted icon circle + left accent border.
    Large value, readable label, optional sub-label.
    """
    def __init__(self, label, value='0', sub='', accent=None, icon=''):
        super().__init__()
        self._accent = accent or C['gold']
        self._icon_key = icon
        self.setMinimumHeight(100)

        root = QHBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # Icon circle — painted vector (no ASCII/emoji tofu)
        self._ic = None
        if icon:
            self._ic = QLabel()
            self._ic.setFixedSize(42, 42)
            self._ic.setAlignment(Qt.AlignCenter)
            root.addWidget(self._ic)

        # Text block
        col = QVBoxLayout()
        col.setSpacing(2)
        col.setContentsMargins(0, 0, 0, 0)

        self._lbl = QLabel(label.upper())
        self._val = QLabel(str(value))
        self._sub = QLabel(sub)

        col.addWidget(self._lbl)
        col.addWidget(self._val)
        col.addWidget(self._sub)
        root.addLayout(col, 1)
        self.refresh_theme()

    def refresh_theme(self):
        r = RADIUS['xl']
        self.setStyleSheet(
            f"QFrame {{ background:{C['card']}; border:1px solid {C['border']}; "
            f"border-left:3px solid {self._accent}; border-radius:{r}px; }}")
        if self._ic is not None:
            self._ic.setStyleSheet(
                f"background:{qss_alpha(self._accent, 0.12)}; border-radius:10px; "
                f"border:none;")
            try:
                from desktop.utils.nav_icons import kpi_pixmap
                self._ic.setPixmap(kpi_pixmap(self._icon_key, 22, accent=self._accent))
                self._ic.setText('')
            except Exception:
                pass
        self._lbl.setStyleSheet(
            f"color:{C['muted']}; font-size:10px; font-weight:700; "
            f"letter-spacing:1.2px; background:transparent; border:none;")
        self._val.setStyleSheet(
            f"color:{self._accent}; font-size:28px; font-weight:800; "
            f"background:transparent; border:none; line-height:1;")
        self._sub.setStyleSheet(
            f"color:{C['text2']}; font-size:12px; background:transparent; border:none;")

    def set_value(self, v, color=None):
        self._val.setText(str(v))
        c = color or self._accent
        self._val.setStyleSheet(
            f"color:{c}; font-size:28px; font-weight:800; "
            f"background:transparent; border:none; line-height:1;")
        # Tinted tile when value is negative or explicitly critical/warn.
        # warn = P&L / attention; err = cash deficit / overdue only.
        try:
            raw = str(v).replace(',', '').replace(' ', '')
            neg = '-' in raw and any(ch.isdigit() for ch in raw)
        except Exception:
            neg = False
        r = RADIUS['xl']
        is_err = bool(color and color == C.get('err'))
        is_warn = bool(color and color == C.get('warn')) or (neg and not is_err)
        if is_err:
            tone, dim = C['err'], C.get('err_dim', C['card'])
            tip = 'Critical — overdue or cash deficit'
        elif is_warn or neg:
            tone, dim = C['warn'], C.get('warn_dim', C['card'])
            tip = 'Needs attention — negative result or elevated risk'
        else:
            tone = dim = tip = None
        if tone:
            self._accent = tone
            self.setStyleSheet(
                f"QFrame {{ background:{dim}; "
                f"border:1px solid {qss_alpha(tone, 0.55)}; "
                f"border-left:4px solid {tone}; border-radius:{r}px; }}")
            self.setToolTip(tip)
        else:
            if color:
                self._accent = color
            self.setStyleSheet(
                f"QFrame {{ background:{C['card']}; border:1px solid {C['border']}; "
                f"border-left:3px solid {self._accent}; border-radius:{r}px; }}")
            self.setToolTip('')
        if self._ic is not None:
            try:
                from desktop.utils.nav_icons import kpi_pixmap
                self._ic.setStyleSheet(
                    f"background:{qss_alpha(self._accent, 0.12)}; border-radius:10px; "
                    f"border:none;")
                self._ic.setPixmap(kpi_pixmap(self._icon_key, 22, accent=self._accent))
            except Exception:
                pass

    def set_sub(self, s):
        self._sub.setText(str(s))


def _refresh_section_icon(lbl):
    gold = C['gold']
    lbl.setStyleSheet(
        f"QLabel {{ background-color: {qss_alpha(gold, 0.15)}; color: {gold}; "
        f"border-radius:8px; font-size:14px; font-weight:800; border:none; }}")


def _refresh_badge(lbl):
    tone = lbl.property('mbtBadgeTone') or 'ok'
    tone_map = {
        'ok': C['ok'], 'warn': C['warn'], 'err': C['err'],
        'info': C['info'], 'muted': C['text2'], 'gold': C['gold'],
    }
    color = tone_map.get(str(tone), C['ok'])
    r = RADIUS['md']
    lbl.setStyleSheet(
        f"QLabel {{ color:{color}; font-size:11px; font-weight:600; "
        f"background:{qss_alpha(color, 0.10)}; border:1px solid {qss_alpha(color, 0.28)}; "
        f"border-radius:{r}px; padding:2px 10px; }}")


def _refresh_primary_btn(btn):
    """PrimaryBtn bakes gold QSS at create — retint so light/dark gold_fg stays correct."""
    gold_fg = C.get('gold_fg', '#0A0F1A')
    # Disabled: desaturated + no gold glow — unambiguous vs active
    btn.setStyleSheet(
        f"QPushButton#primaryBtn {{ background:{C['gold']}; color:{gold_fg};"
        f" border:none; border-radius:{RADIUS['md']}px; font-weight:700;"
        f" font-size:14px; padding:8px 16px; }}"
        f"QPushButton#primaryBtn:hover {{ background:{C['gold_lt']}; color:{gold_fg}; }}"
        f"QPushButton#primaryBtn:pressed {{ background:{C['gold_dk']}; color:{gold_fg}; }}"
        f"QPushButton#primaryBtn:disabled {{ background:{C['panel']}; color:{C['muted']};"
        f" border:1px solid {C['border']}; font-weight:600; }}")


def refresh_themed_widgets(root):
    """Re-apply theme-bound inline styles after ThemeManager.apply (light/dark)."""
    if root is None:
        return
    # Guard: callers sometimes pass a dict (e.g. MainWindow._nav) by mistake
    if not hasattr(root, 'findChildren'):
        return
    for w in root.findChildren(Card):
        try:
            w.refresh_theme()
        except Exception:
            pass
    for w in root.findChildren(KPICard):
        try:
            w.refresh_theme()
        except Exception:
            pass
    for w in root.findChildren(QLabel):
        try:
            if w.objectName() == 'sectionTitle':
                # Inline H2/page_intro colors bake at build time — retint on theme change
                # so light mode never keeps dark-mode near-white text (invisible titles).
                fs = int(w.property('mbtTitleSize') or 15)
                weight = 700 if fs >= 20 else 600
                w.setStyleSheet(
                    f"color:{C['text']}; font-size:{fs}px; font-weight:{weight}; "
                    f"background:transparent; border:none;")
            elif w.objectName() == 'sectionSubtitle':
                w.setStyleSheet(
                    f"color:{C['text2']}; font-size:13px; background:transparent; border:none;")
            elif w.objectName() == 'formLabel':
                w.setStyleSheet(
                    f"color:{C['text2']}; font-size:13px; font-weight:600; "
                    f"background:transparent; border:none;")
            elif w.objectName() == 'invStatsCaption':
                # Inventory footer — must follow theme (no dark strip under light table)
                w.setStyleSheet(
                    f"color:{C['text2']}; font-size:13px; font-weight:600; "
                    f"background:transparent; padding:4px 2px;")
            elif w.property('mbtSectionIcon'):
                _refresh_section_icon(w)
            elif w.property('mbtBadgeTone'):
                _refresh_badge(w)
        except Exception:
            pass
    for w in root.findChildren(QLineEdit):
        try:
            if w.objectName() == 'mbtSearchBar':
                r = RADIUS['md']
                w.setStyleSheet(
                    f"QLineEdit {{ background:{C['input']}; color:{C['text']}; "
                    f"border:1px solid {C['border']}; border-radius:{r}px; "
                    f"padding:0 12px 0 14px; font-size:13px; }}"
                    f"QLineEdit:focus {{ border-color:{C['gold']}; }}")
        except Exception:
            pass
    for w in root.findChildren(QPushButton):
        try:
            if w.objectName() == 'primaryBtn':
                _refresh_primary_btn(w)
        except Exception:
            pass
    for w in root.findChildren(QTabWidget):
        try:
            if w.property('mbtLovableTabs'):
                w.setStyleSheet(lovable_tab_qss())
        except Exception:
            pass
    # Prefer named lookups — avoid walking every QWidget in large trees
    for w in root.findChildren(QWidget, 'mbtPageInner'):
        try:
            w.setStyleSheet(f"background:{C['surface']};")
        except Exception:
            pass
    for w in root.findChildren(QWidget, 'themeSwitchBar'):
        try:
            if hasattr(w, '_refresh_theme'):
                w._refresh_theme()
        except Exception:
            pass
    # QTableWidgetItem foregrounds are frozen RGB — retint tones / clear baked text
    for w in root.findChildren(QTableWidget):
        try:
            retint_table_items(w)
        except Exception:
            pass
    try:
        from desktop.utils.pos_components import refresh_pos_components
        refresh_pos_components(root)
    except Exception:
        pass
    try:
        from desktop.utils.select_controls import refresh_select_controls
        refresh_select_controls(root)
    except Exception:
        pass


# ── BUTTONS ───────────────────────────────────────────────────────────────────

def PrimaryBtn(text, height=None):
    """Gold primary action — inline QSS so Fusion/transparent parents can't hide it."""
    if height is None:
        height = TOUCH_MIN
    b = QPushButton(text)
    b.setObjectName('primaryBtn')
    b.setMinimumHeight(height)
    b.setCursor(Qt.PointingHandCursor)
    _refresh_primary_btn(b)
    return b


def SecondaryBtn(text, height=36):
    """Outline — secondary action. Styled via global QSS (#outlineBtn)."""
    b = QPushButton(text)
    b.setObjectName('outlineBtn')
    b.setMinimumHeight(height)
    b.setCursor(Qt.PointingHandCursor)
    return b


def GhostBtn(text, height=36):
    """Transparent ghost — tertiary action (Lovable ghost)."""
    b = QPushButton(text)
    b.setObjectName('ghostBtn')
    b.setMinimumHeight(height)
    b.setCursor(Qt.PointingHandCursor)
    return b


def DangerBtn(text, height=36):
    """Red — destructive actions."""
    b = QPushButton(text)
    b.setObjectName('dangerBtn')
    b.setMinimumHeight(height)
    b.setCursor(Qt.PointingHandCursor)
    return b


def SuccessBtn(text, height=36):
    """Green — confirm / connect."""
    b = QPushButton(text)
    b.setObjectName('successBtn')
    b.setMinimumHeight(height)
    b.setCursor(Qt.PointingHandCursor)
    return b


def IconBtn(text, height=32, width=32):
    b = QPushButton(text)
    b.setFixedSize(width, height)
    b.setCursor(Qt.PointingHandCursor)
    r = RADIUS['md']
    b.setStyleSheet(
        f"QPushButton {{ background:{C['card']}; color:{C['text']}; "
        f"border:1px solid {C['border2']}; border-radius:{r}px; font-size:14px; font-weight:600; }}"
        f"QPushButton:hover {{ color:{C['gold']}; border-color:{C['gold']}; "
        f"background:{C['hover']}; }}")
    return b


# ── INPUTS ────────────────────────────────────────────────────────────────────

def Field(placeholder='', password=False, mono=False, height=40):
    f = QLineEdit()
    f.setPlaceholderText(placeholder)
    f.setMinimumHeight(height)
    if password:
        f.setEchoMode(QLineEdit.Password)
    if mono:
        f.setFont(QFont('Consolas', 12))
    return f


def SearchBar(placeholder='Search...'):
    """Lovable-style search input (rounded-md, not pill)."""
    f = QLineEdit()
    f.setObjectName('mbtSearchBar')
    f.setPlaceholderText(placeholder)
    f.setMinimumHeight(40)
    r = RADIUS['md']
    f.setStyleSheet(
        f"QLineEdit {{ background:{C['input']}; color:{C['text']}; "
        f"border:1px solid {C['border']}; border-radius:{r}px; "
        f"padding:0 12px 0 14px; font-size:13px; }}"
        f"QLineEdit:focus {{ border-color:{C['gold']}; }}")
    return f


def make_form(spacing=16):
    f = QFormLayout()
    f.setSpacing(spacing)
    f.setHorizontalSpacing(18)
    f.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
    f.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
    f.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
    return f


def FormRow(label_text, widget, form_layout):
    if label_text:
        lbl = QLabel(label_text)
        lbl.setObjectName('formLabel')
        lbl.setMinimumWidth(140)
        lbl.setStyleSheet(
            f"color:{C['text2']}; font-size:13px; font-weight:600; "
            f"background:transparent; border:none;")
        form_layout.addRow(lbl, widget)
    else:
        form_layout.addRow(widget)


# ── TABLES ────────────────────────────────────────────────────────────────────

# Palette key stored on items so theme toggles can retint without DB reload
TBL_TONE_ROLE = Qt.UserRole + 41
_TBL_TONE_KEYS = (
    'text', 'text2', 'muted', 'gold', 'warn', 'err', 'ok', 'info', 'success',
)


_MONEY_OR_DATE = re.compile(
    r'^(?:KES|USD|EUR|GBP|UGX|TZS)\s+-?[\d,]+(?:\.\d+)?$'
    r'|^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?$',
    re.IGNORECASE,
)
_WRAP_HEADER = re.compile(
    r'description|detail|notes|memo|reason|vendor|customer|product|comment|payee|name',
    re.IGNORECASE,
)


def _column_header(index) -> str:
    model = index.model()
    if model is None:
        return ''
    data = model.headerData(index.column(), Qt.Horizontal, Qt.DisplayRole)
    return str(data or '')


def _keep_one_line(text: str, header: str) -> bool:
    """Dates and money stay on one line. Prose columns may wrap."""
    sample = str(text or '').strip()
    if _MONEY_OR_DATE.match(sample):
        return True
    if _WRAP_HEADER.search(header or ''):
        return False
    return len(sample) <= 40


class ThemeTableDelegate(QStyledItemDelegate):
    """
    Paint BackgroundRole + ForegroundRole explicitly.

    Global QSS on QTableWidget/::item routinely ignores item roles (and can
    leave QPalette::Base white on half the zebra). This delegate is the
    reliable path for theme-correct contrast on every row.

    Dates and amounts are drawn in full. Longer notes wrap inside the cell
    instead of being cut off with an ellipsis.
    """

    # Sizing a long table measures every cell; the same text, header and font
    # always give the same size, so remember it (3.1.107 slow-PC fix).
    _SIZE_CACHE: dict = {}

    def sizeHint(self, option, index):
        text = str(index.data(Qt.DisplayRole) or '')
        header = _column_header(index)
        key = (text, header, option.font.key())
        cached = self._SIZE_CACHE.get(key)
        if cached is not None:
            return QSize(cached)
        fm = option.fontMetrics
        if _keep_one_line(text, header):
            size = QSize(fm.horizontalAdvance(text) + 36, max(44, fm.height() + 20))
        else:
            width = 240
            bounds = fm.boundingRect(QRect(0, 0, width - 28, 4000), int(Qt.TextWordWrap), text)
            size = QSize(width, max(44, bounds.height() + 18))
        if len(self._SIZE_CACHE) > 50000:
            self._SIZE_CACHE.clear()
        self._SIZE_CACHE[key] = QSize(size)
        return size

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)

        bg = index.data(Qt.BackgroundRole)
        fg = index.data(Qt.ForegroundRole)

        selected = bool(opt.state & QStyle.State_Selected)
        hovered = bool(opt.state & QStyle.State_MouseOver) and not selected

        painter.save()
        painter.setPen(Qt.NoPen)

        if selected:
            fill = QColor(C['selected'])
        elif hovered:
            fill = QColor(C['hover'])
        elif isinstance(bg, QBrush) and bg.style() != Qt.NoBrush:
            fill = bg.color()
        elif bg is not None:
            fill = QColor(bg)
        else:
            fill = QColor(
                table_row_bg_hex(index.row())
                if (opt.widget and opt.widget.property('mbtZebraViaRoles'))
                else C['card']
            )
        painter.setBrush(fill)
        painter.drawRect(opt.rect)

        # Bottom hairline
        painter.setPen(QPen(QColor(C['border']), 1))
        painter.drawLine(opt.rect.bottomLeft(), opt.rect.bottomRight())

        if isinstance(fg, QBrush):
            color = fg.color()
        elif fg is not None:
            color = QColor(fg)
        else:
            color = QColor(C['text'])

        text = opt.text or ''
        if text:
            painter.setPen(color)
            painter.setFont(opt.font)
            # Match former QSS padding ~10px 14px
            text_rect = opt.rect.adjusted(14, 4, -14, -4)
            align = opt.displayAlignment or (Qt.AlignLeft | Qt.AlignVCenter)
            header = _column_header(index)
            one_line = _keep_one_line(text, header)
            flags = int(align) | (Qt.TextSingleLine if one_line else Qt.TextWordWrap)
            painter.drawText(text_rect, flags, text)
        painter.restore()


class _BatchedHeader(QHeaderView):
    """Header that holds off ResizeToContents while a table is being filled.

    make_table() sizes columns and rows to their text (3.1.99) so dates and
    amounts show in full and notes wrap. With ResizeToContents on, Qt measures
    every row again after each insertRow/setItem, so a fill costs n x n delegate
    calls: 200 rows took about 20 s and a 4,000 product inventory several
    minutes on a fast PC (3.1.107 slow-PC fix).

    The first row change in an event-loop turn switches the header to Fixed;
    the next turn puts the saved modes back, and Qt sizes everything once.
    Modes the code sets during the fill are recorded and applied then, and
    sectionResizeMode() reports them, so callers see the same behaviour.
    """

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self._mbt_global = None      # last whole-header mode set from Python
        self._mbt_saved = None       # per-section modes while deferred
        self._mbt_wanted = {}        # modes requested while deferred
        self._mbt_wanted_global = None
        self._mbt_rtc = None         # cached "any section sizes to contents"

    def setSectionResizeMode(self, *args):
        self._mbt_rtc = None
        if len(args) == 1:
            self._mbt_global = args[0]
            if self._mbt_saved is not None:
                self._mbt_wanted_global = args[0]
                self._mbt_wanted.clear()
                return
        elif self._mbt_saved is not None:
            self._mbt_wanted[int(args[0])] = args[1]
            return
        super().setSectionResizeMode(*args)

    def sectionResizeMode(self, index):
        if self._mbt_saved is not None:
            if int(index) in self._mbt_wanted:
                return self._mbt_wanted[int(index)]
            if self._mbt_wanted_global is not None:
                return self._mbt_wanted_global
            if self.orientation() == Qt.Vertical and self._mbt_global is not None:
                return self._mbt_global
            if 0 <= int(index) < len(self._mbt_saved):
                return self._mbt_saved[int(index)]
        return super().sectionResizeMode(index)

    # Sizing every row to its contents measures every cell of every row. On a
    # table with thousands of rows (5,000 products, a year of sales) that froze
    # the till for 2 to 3 s each time it was filled. Past this many rows the
    # rows keep the table's normal row height instead; cells keep tooltips.
    BIG_TABLE_ROWS = 1000

    def _big_table_mode(self, mode):
        if (self.orientation() == Qt.Vertical and mode == QHeaderView.ResizeToContents
                and self.count() > self.BIG_TABLE_ROWS):
            return QHeaderView.Fixed
        return mode

    def mbt_begin_batch(self):
        if self._mbt_saved is not None:
            return
        uses_contents = self._mbt_rtc
        if uses_contents is None:
            if self.orientation() == Qt.Vertical:
                uses_contents = self._mbt_global == QHeaderView.ResizeToContents
            else:
                uses_contents = any(
                    super(_BatchedHeader, self).sectionResizeMode(i) == QHeaderView.ResizeToContents
                    for i in range(self.count()))
            self._mbt_rtc = uses_contents
        if not uses_contents:
            return
        self._mbt_saved = [super(_BatchedHeader, self).sectionResizeMode(i)
                           for i in range(self.count())]
        self._mbt_wanted = {}
        self._mbt_wanted_global = None
        super().setSectionResizeMode(QHeaderView.Fixed)
        QTimer.singleShot(0, self.mbt_end_batch)

    def mbt_end_batch(self):
        saved = self._mbt_saved
        if saved is None:
            return
        self._mbt_saved = None
        wanted, wanted_global = dict(self._mbt_wanted), self._mbt_wanted_global
        self._mbt_wanted, self._mbt_wanted_global = {}, None
        self._mbt_rtc = None
        try:
            if wanted_global is not None:
                super().setSectionResizeMode(self._big_table_mode(wanted_global))
            elif self.orientation() == Qt.Vertical:
                super().setSectionResizeMode(self._big_table_mode(self._mbt_global))
            else:
                for i, mode in enumerate(saved):
                    if i < self.count():
                        super().setSectionResizeMode(i, mode)
            for i, mode in wanted.items():
                if i < self.count():
                    super().setSectionResizeMode(i, mode)
        except RuntimeError:
            pass  # table already deleted


def install_batched_headers(table):
    """Give a QTableWidget headers that size to contents once per fill."""
    old_h, old_v = table.horizontalHeader(), table.verticalHeader()
    h = _BatchedHeader(Qt.Horizontal, table)
    v = _BatchedHeader(Qt.Vertical, table)
    for new, old in ((h, old_h), (v, old_v)):
        new.setSectionsClickable(old.sectionsClickable())
        new.setHighlightSections(old.highlightSections())
    table.setHorizontalHeader(h)
    table.setVerticalHeader(v)
    model = table.model()

    def _begin(*_args):
        try:
            h.mbt_begin_batch()
            v.mbt_begin_batch()
        except RuntimeError:
            pass
    for sig in (model.rowsAboutToBeInserted, model.rowsAboutToBeRemoved,
                model.dataChanged, model.modelAboutToBeReset,
                model.layoutAboutToBeChanged):
        sig.connect(_begin)
    table._mbt_flush_sizes = lambda: (h.mbt_end_batch(), v.mbt_end_batch())


def flush_table_sizes(table):
    """Apply deferred row/column sizing now (only needed before measuring)."""
    fn = getattr(table, '_mbt_flush_sizes', None)
    if callable(fn):
        fn()


def make_table(headers, stretch_col=0, row_height=44, alt=True):
    labels = [str(h) for h in headers]
    t = QTableWidget(0, len(labels))
    install_batched_headers(t)
    t.setHorizontalHeaderLabels(labels)
    # Zebra is painted via BackgroundRole + ThemeTableDelegate.
    # Qt QSS alternate-background-color overrides item roles and historically
    # leaked light-theme white rows under dark text.
    t.setAlternatingRowColors(False)
    t.setProperty('mbtZebraViaRoles', bool(alt))
    t.setItemDelegate(ThemeTableDelegate(t))
    t.verticalHeader().setVisible(False)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setShowGrid(False)
    t.setFrameShape(QFrame.NoFrame)
    t.setWordWrap(True)
    t.setTextElideMode(Qt.ElideNone)
    t.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    t.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    t.verticalHeader().setDefaultSectionSize(row_height)
    t.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.verticalHeader().setMinimumSectionSize(row_height)
    header = t.horizontalHeader()
    header.setHighlightSections(False)
    header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    header.setTextElideMode(Qt.ElideNone)
    header.setStretchLastSection(False)
    header.setMinimumSectionSize(72)
    header.setSectionResizeMode(QHeaderView.ResizeToContents)
    # stretch_col used to eat the row and leave dates and amounts at ~100px.
    # Prose columns wrap. Every other column sizes to its full text.
    for index, label in enumerate(labels):
        if _WRAP_HEADER.search(label):
            header.setSectionResizeMode(index, QHeaderView.Interactive)
            t.setColumnWidth(index, 220)
        elif index == stretch_col:
            header.setSectionResizeMode(index, QHeaderView.ResizeToContents)
    header_font = QFont(header.font())
    header_font.setPixelSize(11)
    header_font.setBold(True)
    metrics = QFontMetrics(header_font)
    for index, label in enumerate(labels):
        needed = metrics.horizontalAdvance(label.upper()) + 28
        if header.sectionResizeMode(index) != QHeaderView.Interactive:
            header.resizeSection(index, max(header.sectionSize(index), needed))
        elif header.sectionSize(index) < min(needed, 220):
            t.setColumnWidth(index, max(header.sectionSize(index), min(needed, 220)))
    t.setFocusPolicy(Qt.StrongFocus)
    return t


def table_row_bg_hex(row: int) -> str:
    """Theme-consistent zebra: even=card, odd=slightly lifted panel mix (scan-friendly)."""
    if int(row) % 2 == 0:
        return C['card']
    # Stronger odd-row lift than card2 so 600+ inventory rows stay scannable
    try:
        from PyQt5.QtGui import QColor
        a = QColor(C['card'])
        b = QColor(C.get('panel', C['card2']))
        return QColor(
            int(a.red() * 0.55 + b.red() * 0.45),
            int(a.green() * 0.55 + b.green() * 0.45),
            int(a.blue() * 0.55 + b.blue() * 0.45),
        ).name()
    except Exception:
        return C['card2']


def apply_table_row_backgrounds(table, row=None):
    """
    Paint BackgroundRole on every data cell so zebra matches the live palette.

    Critical: setForeground() makes Qt use QPalette::Base (often white) for
    non-alternate rows, so QSS alternate-background-color alone leaves
    white-on-white / white-on-light zebra failures. Explicit BackgroundRole
    keeps every row on-theme with contrasting ForegroundRole tones.
    """
    if table is None or not hasattr(table, 'rowCount'):
        return
    rows = [int(row)] if row is not None else range(table.rowCount())
    for r in rows:
        if r < 0 or r >= table.rowCount():
            continue
        bg = QColor(table_row_bg_hex(r))
        for c in range(table.columnCount()):
            item = table.item(r, c)
            if item is not None:
                item.setBackground(bg)
            w = table.cellWidget(r, c) if hasattr(table, 'cellWidget') else None
            if w is not None:
                w.setAutoFillBackground(True)
                pal = w.palette()
                pal.setColor(QPalette.Window, bg)
                pal.setColor(QPalette.Base, bg)
                w.setPalette(pal)
                prev = (w.styleSheet() or '')
                if 'QPushButton' not in prev:
                    w.setStyleSheet(f"background:{bg.name()}; border:none;")


def _tone_from_color(color):
    """Map a live palette hex back to its key (for retint after theme toggle)."""
    if not color:
        return None
    if isinstance(color, str) and color in _TBL_TONE_KEYS:
        return color
    hex_c = str(color).upper()
    for k in _TBL_TONE_KEYS:
        v = C.get(k)
        if v and str(v).upper() == hex_c:
            return k
    return None


def tbl_item(text, align=Qt.AlignLeft | Qt.AlignVCenter, color=None, tone=None):
    """
    Table cell. Prefer no color for primary text (inherits live QSS).
    Pass tone='gold'|'warn'|… or color=C['gold'] — both retint on theme change.
    """
    item = QTableWidgetItem(str(text))
    item.setTextAlignment(align)
    key = tone or _tone_from_color(color)
    if key:
        item.setData(TBL_TONE_ROLE, key)
        hex_c = C.get(key) or color
        if hex_c:
            item.setForeground(QColor(hex_c))
    elif color:
        item.setForeground(QColor(color))
    return item

def tbl_right(text, color=None, tone=None):
    return tbl_item(text, Qt.AlignRight | Qt.AlignVCenter, color, tone)

def tbl_center(text, color=None, tone=None):
    return tbl_item(text, Qt.AlignCenter, color, tone)


def align_header_right(table, *cols):
    """Right-align numeric column headers to match cell alignment."""
    if table is None:
        return
    hdr = table.horizontalHeader()
    for c in cols:
        try:
            item = table.horizontalHeaderItem(int(c))
            if item is not None:
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            # Also tip the header view section alignment where supported
            if hdr is not None:
                hdr.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        except Exception:
            pass


# Severity language (Finance / Dashboard / Inventory / Debt):
#   ok   = healthy / success
#   warn = attention (negative P&L, low stock, outstanding credit)
#   err  = critical only (OUT of stock, overdue, cash deficit)
#   gold = neutral informational
SEVERITY_OK = 'ok'
SEVERITY_WARN = 'warn'
SEVERITY_ERR = 'err'
SEVERITY_INFO = 'gold'


def severity_hex(kind: str) -> str:
    """Resolve live palette hex for a severity token."""
    key = (kind or SEVERITY_INFO).lower()
    if key in ('ok', 'success'):
        return C['ok']
    if key in ('warn', 'warning', 'attention'):
        return C['warn']
    if key in ('err', 'error', 'danger', 'critical'):
        return C['err']
    return C.get('gold', C['text'])


def retint_table_items(table):
    """Re-apply palette tones + zebra backgrounds after ThemeManager.apply."""
    if table is None or not hasattr(table, 'rowCount'):
        return
    from desktop.utils.theme import DARK, LIGHT
    # Accents that may still be frozen from the opposite palette
    accent_hex = {}
    for pal in (DARK, LIGHT):
        for k in ('gold', 'warn', 'err', 'ok', 'info', 'success', 'text2', 'muted'):
            v = pal.get(k)
            if v:
                accent_hex[str(v).lower()] = k
    text_hex = {str(DARK.get('text', '')).lower(), str(LIGHT.get('text', '')).lower()}

    for r in range(table.rowCount()):
        bg = QColor(table_row_bg_hex(r))
        for c in range(table.columnCount()):
            item = table.item(r, c)
            if item is None:
                continue
            item.setBackground(bg)
            key = item.data(TBL_TONE_ROLE)
            if key:
                hex_c = C.get(key)
                if hex_c:
                    item.setForeground(QColor(hex_c))
                continue
            # Legacy: baked ForegroundRole without tone marker
            if item.data(Qt.ForegroundRole) is None:
                # Ensure primary text still contrasts with zebra bg
                item.setData(TBL_TONE_ROLE, 'text')
                item.setForeground(QColor(C['text']))
                continue
            fg = item.foreground().color().name().lower()
            mapped = accent_hex.get(fg)
            if mapped:
                item.setData(TBL_TONE_ROLE, mapped)
                item.setForeground(QColor(C[mapped]))
            elif fg in text_hex:
                # Primary text baked from wrong theme — bind to live 'text' tone
                item.setData(TBL_TONE_ROLE, 'text')
                item.setForeground(QColor(C['text']))
        # Retint cell-widget chrome to the same zebra (action columns, etc.)
        for c in range(table.columnCount()):
            w = table.cellWidget(r, c) if hasattr(table, 'cellWidget') else None
            if w is None:
                continue
            w.setAutoFillBackground(True)
            pal = w.palette()
            pal.setColor(QPalette.Window, bg)
            pal.setColor(QPalette.Base, bg)
            w.setPalette(pal)
            # Don't clobber shells that embed QPushButton rules; palette is enough.
            prev = (w.styleSheet() or '')
            if 'QPushButton' not in prev:
                w.setStyleSheet(f"background:{bg.name()}; border:none;")


# ── PAGE LAYOUT ───────────────────────────────────────────────────────────────

def page_layout(parent=None, margins=None, spacing=None):
    """
    Standard scrollable page shell.
    Default rhythm: margins PADDING/GAP-ish (20, 18, 20, 18), spacing GAP (16).
    """
    if margins is None:
        margins = (PADDING, 18, PADDING, 18)
    if spacing is None:
        spacing = GAP
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setFrameShape(QFrame.NoFrame)
    # Visible thin scrollbar so long Settings/pages have clear scroll affordance
    scroll.setStyleSheet(
        "QScrollArea{border:none;background:transparent;}"
        "QScrollBar:vertical{background:transparent;width:10px;margin:2px;}"
        "QScrollBar::handle:vertical{"
        f"background:{C.get('border2', C['border'])};min-height:32px;"
        "border-radius:5px;}"
        f"QScrollBar::handle:vertical:hover{{background:{C['gold']};}}"
        "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}"
        "QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{background:transparent;}"
    )
    inner = QWidget()
    inner.setObjectName('mbtPageInner')
    inner.setStyleSheet(f"background:{C['surface']};")
    lay = QVBoxLayout(inner)
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    scroll.setWidget(inner)
    if parent is not None:
        outer = QVBoxLayout(parent)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
    return lay, scroll


def PageChrome(title, subtitle='', action_widget=None):
    """
    Consistent page title row (title + optional subtitle + optional right action).
    Returns (widget, title_label) — drop into any tab layout without rewriting.
    """
    w = QWidget()
    w.setObjectName('mbtPageChrome')
    root = QVBoxLayout(w)
    root.setContentsMargins(0, 0, 0, 4)
    root.setSpacing(0)
    row, title_lbl = page_intro(title, subtitle, action_widget)
    root.addLayout(row)
    return w, title_lbl


def ToolbarRow(*widgets, stretch_index=0):
    """
    Horizontal filter / action bar with consistent spacing.
    stretch_index: which child gets stretch (default first = search).
    Returns (QWidget, QHBoxLayout).
    """
    bar = QWidget()
    bar.setObjectName('mbtToolbar')
    lay = QHBoxLayout(bar)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(10)
    for i, w in enumerate(widgets):
        if w is None:
            continue
        if i == stretch_index:
            lay.addWidget(w, 1)
        else:
            lay.addWidget(w)
    return bar, lay


# ── BADGES ────────────────────────────────────────────────────────────────────

def Badge(text, color=None, tone=None):
    """
    Status badge (Lovable Badge).
    tone: 'ok' | 'warn' | 'err' | 'info' | 'muted' | 'gold'
    """
    tone_map = {
        'ok': C['ok'], 'warn': C['warn'], 'err': C['err'],
        'info': C['info'], 'muted': C['text2'], 'gold': C['gold'],
    }
    color = color or tone_map.get(tone, C['ok'])
    l = QLabel(str(text))
    l.setProperty('mbtBadgeTone', tone or 'ok')
    l.setAlignment(Qt.AlignCenter)
    r = RADIUS['md']
    l.setStyleSheet(
        f"QLabel {{ color:{color}; font-size:11px; font-weight:600; "
        f"background:{qss_alpha(color, 0.10)}; border:1px solid {qss_alpha(color, 0.28)}; "
        f"border-radius:{r}px; padding:2px 10px; }}")
    return l


# ── SEPARATOR ─────────────────────────────────────────────────────────────────

def HSep():
    f = QFrame()
    f.setFrameShape(QFrame.HLine)
    f.setStyleSheet(
        f"border:none; border-top:1px solid {C['border']}; background:transparent;")
    return f


# ── THEME TOGGLE BUTTON ───────────────────────────────────────────────────────

def ThemeToggleBtn(on_toggle=None):
    """Legacy single button — prefer ThemeSwitchBar for clearer Light/Dark UX."""
    return ThemeSwitchBar(on_toggle=on_toggle)


class ThemeSwitchBar(QWidget):
    """
    Always-visible Dark | Light segmented switch.
    Active side is gold-filled; click the other side to switch.
    Painted moon/sun icons — no Unicode tofu glyphs.
    """

    def __init__(self, on_toggle=None, parent=None):
        super().__init__(parent)
        self._on_toggle = on_toggle
        self.setObjectName('themeSwitchBar')
        self.setFixedHeight(36)
        self.setMinimumWidth(168)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self._dark_btn = QPushButton(' Dark')
        self._light_btn = QPushButton(' Light')
        for b in (self._dark_btn, self._light_btn):
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumHeight(34)
            b.setMinimumWidth(84)
            b.setCheckable(True)
            b.setAutoExclusive(True)
        self._dark_btn.clicked.connect(lambda: self._pick(False))
        self._light_btn.clicked.connect(lambda: self._pick(True))
        lay.addWidget(self._dark_btn)
        lay.addWidget(self._light_btn)
        self._refresh_theme()

    def _pick(self, want_light: bool):
        from desktop.utils.theme import ThemeManager
        if want_light == ThemeManager.is_light():
            self._refresh_theme()
            return
        if self._on_toggle:
            self._on_toggle(want_light)
        else:
            ThemeManager.apply(want_light)
        self._refresh_theme()

    def _refresh_theme(self):
        from desktop.utils.theme import ThemeManager, C as _C, RADIUS as _R, qss_alpha
        from desktop.utils.nav_icons import action_icon
        from PyQt5.QtCore import QSize
        is_light = ThemeManager.is_light()
        self._dark_btn.setText(' Dark')
        self._light_btn.setText(' Light')
        # Active segment uses dark ink on gold; idle uses muted stroke
        active_ink = _C.get('gold_fg', '#0B1120')
        idle_ink = _C['text2']
        self._dark_btn.setIcon(action_icon('moon', 14, accent=active_ink if not is_light else idle_ink))
        self._light_btn.setIcon(action_icon('sun', 14, accent=active_ink if is_light else idle_ink))
        for b in (self._dark_btn, self._light_btn):
            b.setIconSize(QSize(14, 14))
        self._dark_btn.setChecked(not is_light)
        self._light_btn.setChecked(is_light)
        r = _R['md']
        # Outer shell
        self.setStyleSheet(
            f"QWidget#themeSwitchBar {{ background:{_C['card2']}; border:1px solid {_C['border2']}; "
            f"border-radius:{r}px; }}"
        )
        active = (
            f"background:{_C['gold']}; color:{_C.get('gold_fg', '#0B1120')}; "
            f"border:none; font-size:12px; font-weight:700; padding:4px 10px;"
        )
        idle = (
            f"background:transparent; color:{_C['text2']}; border:none; "
            f"font-size:12px; font-weight:600; padding:4px 10px;"
        )
        hover = f"color:{_C['gold']};"
        # Left dark segment
        self._dark_btn.setStyleSheet(
            f"QPushButton {{ {active if not is_light else idle} "
            f"border-top-left-radius:{r}px; border-bottom-left-radius:{r}px; "
            f"border-top-right-radius:0; border-bottom-right-radius:0; }}"
            f"QPushButton:hover {{ {hover if is_light else ''} }}"
        )
        # Right light segment
        self._light_btn.setStyleSheet(
            f"QPushButton {{ {active if is_light else idle} "
            f"border-top-right-radius:{r}px; border-bottom-right-radius:{r}px; "
            f"border-top-left-radius:0; border-bottom-left-radius:0; }}"
            f"QPushButton:hover {{ {hover if not is_light else ''} }}"
        )

    # Compat with MainWindow refresh hooks
    def setText(self, _text):
        self._refresh_theme()



# ── LOVABLE CHROME HELPERS ────────────────────────────────────────────────────

def page_intro(title, subtitle='', action_widget=None):
    """
    Top row used on Lovable screens: title/subtitle left, primary action right.
    Returns (layout, title_label).
    """
    row = QHBoxLayout(); row.setSpacing(12)
    col = QVBoxLayout(); col.setSpacing(2); col.setContentsMargins(0, 0, 0, 0)
    t = QLabel(title)
    t.setObjectName('sectionTitle')
    t.setProperty('mbtTitleSize', 20)
    t.setStyleSheet(
        f"color:{C['text']}; font-size:20px; font-weight:700; "
        f"background:transparent; border:none;")
    col.addWidget(t)
    if subtitle:
        s = QLabel(subtitle)
        s.setObjectName('sectionSubtitle')
        s.setWordWrap(True)
        s.setStyleSheet(
            f"color:{C['text2']}; font-size:13px; background:transparent; border:none;")
        col.addWidget(s)
    row.addLayout(col, 1)
    if action_widget is not None:
        row.addWidget(action_widget)
    return row, t


def lovable_tab_qss():
    """Gold underline / pill tab chrome matching Lovable segmented controls."""
    gold_fg = C.get('gold_fg', '#0A0F1A')
    r = RADIUS['md']
    return f"""
    QTabWidget::pane {{
        background: {C['card']};
        border: 1px solid {C['border']};
        border-radius: {RADIUS['lg']}px;
        top: -1px;
    }}
    QTabBar {{ background: transparent; }}
    QTabBar::tab {{
        background: transparent;
        color: {C['text2']};
        border: none;
        padding: 8px 16px;
        margin: 4px 2px;
        font-size: 12px; font-weight: 600;
        border-radius: {r}px;
        min-height: 28px;
    }}
    QTabBar::tab:selected {{
        background: {C['gold']};
        color: {gold_fg};
    }}
    QTabBar::tab:hover:!selected {{
        color: {C['text']};
        background: {C['hover']};
    }}
    """


def section_card(icon_text, title, desc=''):
    """
    Lovable Settings-style section card with gold icon tile + title.
    Returns (Card, body_layout) — put fields into body_layout.
    Uses painted vector icons (icon_text kept for call-site compat only).
    """
    card = Card()
    root = card.layout_v(margins=(22, 18, 22, 18), spacing=16)
    hdr = QHBoxLayout(); hdr.setSpacing(12)
    ic = QLabel()
    ic.setFixedSize(40, 40)
    ic.setAlignment(Qt.AlignCenter)
    gold = C['gold']
    ic.setStyleSheet(
        f"QLabel {{ background-color: {qss_alpha(gold, 0.15)}; color: {gold}; "
        f"border-radius:8px; border:none; }}")
    ic.setProperty('mbtSectionIcon', True)
    try:
        from desktop.utils.nav_icons import section_icon_for_title
        ic.setPixmap(section_icon_for_title(title, 22).pixmap(22, 22))
    except Exception:
        ic.setText('◆')
        ic.setStyleSheet(
            f"QLabel {{ background-color: {qss_alpha(gold, 0.15)}; color: {gold}; "
            f"border-radius:8px; font-size:14px; font-weight:800; border:none; }}")
    hdr.addWidget(ic)
    tcol = QVBoxLayout(); tcol.setSpacing(1); tcol.setContentsMargins(0, 0, 0, 0)
    eye = QLabel('SECTION')
    eye.setStyleSheet(
        f"color:{C['gold']}; font-size:10px; font-weight:700; "
        f"letter-spacing:2px; background:transparent; border:none;")
    ttl = QLabel(title)
    ttl.setStyleSheet(
        f"color:{C['text']}; font-size:16px; font-weight:700; "
        f"background:transparent; border:none;")
    tcol.addWidget(eye); tcol.addWidget(ttl)
    if desc:
        d = QLabel(desc)
        d.setStyleSheet(
            f"color:{C['text2']}; font-size:12px; background:transparent; border:none;")
        tcol.addWidget(d)
    hdr.addLayout(tcol, 1)
    root.addLayout(hdr)
    body = QVBoxLayout(); body.setSpacing(12); body.setContentsMargins(0, 0, 0, 0)
    root.addLayout(body)
    return card, body


def wrap_table_card(table, title=None):
    """Put a QTableWidget inside a Card with optional section title."""
    card = Card()
    lay = card.layout_v(margins=(0, 0, 0, 0), spacing=0)
    if title:
        hdr = QWidget()
        hdr.setObjectName('mbtTableCardHdr')
        hdr.setStyleSheet(
            f"QWidget#mbtTableCardHdr {{ background:transparent; "
            f"border:none; border-bottom:1px solid {C['border']}; }}")
        hl = QHBoxLayout(hdr); hl.setContentsMargins(16, 14, 16, 14)
        hl.addWidget(H2(title)); hl.addStretch()
        lay.addWidget(hdr)
    lay.addWidget(table, 1)
    return card
