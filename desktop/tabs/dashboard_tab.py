"""
MBT POS \u2014 Dashboard Tab v2  (Modern Redesign)
MugoByte Technologies | mugobyte.com

Full dark + light mode support.
Larger, readable KPI values. Debt summary. Top products mini-bar.
Recent sales with status badges. 2x2 quick action grid.
"""
import logging
from datetime import date, timedelta
from PyQt5.QtWidgets import *
from PyQt5.QtCore    import *
from PyQt5.QtGui     import *
from desktop.utils.theme   import C, ThemeManager, is_light_mode, qss_alpha
from desktop.utils.widgets import (PrimaryBtn, SecondaryBtn, make_table,
                                    tbl_item, tbl_right, tbl_center, page_layout)
from desktop.utils.charts import (
    GoldLineChart, PaymentBars, ChartCard, ChartDetailsDialog,
)
from desktop.utils.security import can_void_sales, can_request_void, prompt_void_sale
from desktop.utils.ui_polish import (
    AnimatedKPI, EmptyState, FloatingActionButton, ToastNotification,
    apply_card_shadow, time_greeting,
)
from desktop.utils.select_controls import DatePresetSelect
from desktop.utils.lifecycle import defer, is_alive
from desktop.utils.option_lists import date_range_for_preset

log = logging.getLogger(__name__)

def _palette(is_light=None):
    """Active global palette (C is mutated by ThemeManager)."""
    return C


def _qs(css): return css  # passthrough \u2014 just for readability


# ---
# KPI CARD  (redesigned - bigger value, icon accent, both modes)
# ---

class _KPI(AnimatedKPI):
    """Dashboard KPI \u2014 AnimatedKPI with theme apply_mode shim."""

    def __init__(self, label, icon, value='--', sub='', accent=None, is_light=False):
        super().__init__(label=label, icon=icon, value=value, sub=sub, accent=accent)
        self._is_light = is_light
        apply_card_shadow(self)

    def apply_mode(self, is_light):
        self._is_light = is_light
        self.refresh_theme()

    def refresh_theme(self):
        super().refresh_theme()
        self._val.setStyleSheet(
            f"color:{self._accent or C['gold']}; font-size:18px; font-weight:800; "
            f"background:transparent; border:none;"
        )
        self._sub.setStyleSheet(
            f"color:{C['text2']}; font-size:11px; background:transparent; border:none;"
        )


# ---
# SECTION CARD
# ---

class _Card(QFrame):
    def __init__(self, is_light=False):
        super().__init__()
        self._is_light = is_light
        self._apply()

    def _apply(self):
        p = _palette(self._is_light)
        r = 16
        self.setStyleSheet(
            f"QFrame {{ background:{p['card']}; border:1px solid {p['border']}; "
            f"border-radius:{r}px; }}")
        if not getattr(self, '_shadow_applied', False):
            apply_card_shadow(self)
            self._shadow_applied = True

    def apply_mode(self, is_light):
        self._is_light = is_light
        self._apply()

    def body(self, margins=(20,18,20,18), spacing=14):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(*margins)
        lay.setSpacing(spacing)
        return lay

    def header_row(self, title, is_light=False):
        p = _palette(is_light)
        row = QHBoxLayout()
        lbl = QLabel(title)
        lbl.setStyleSheet(
            f"color:{p['text']}; font-size:15px; font-weight:700; "
            f"background:transparent; border:none;")
        row.addWidget(lbl)
        row.addStretch()
        return row, lbl


# ---
# MINI BAR ROW  (top products)
# ---

class _BarRow(QWidget):
    def __init__(self, name, value_str, pct, accent, is_light=False):
        super().__init__()
        p = _palette(is_light)
        self.setStyleSheet("background:transparent;")
        # Name + value on one row; bar alone below — never overlaps truncated text
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 2, 0, 4)
        outer.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)

        nm = QLabel(name)
        nm.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        nm.setWordWrap(False)
        fm = nm.fontMetrics()
        nm.setText(fm.elidedText(name, Qt.ElideRight, 160))
        nm.setToolTip(name)
        nm.setStyleSheet(
            f"color:{p['text']}; font-size:13px; background:transparent; border:none;")

        val = QLabel(value_str)
        val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        val.setMinimumWidth(72)
        val.setStyleSheet(
            f"color:{accent}; font-size:12px; font-weight:700; "
            f"background:transparent; border:none;")

        top.addWidget(nm, 1)
        top.addWidget(val, 0)
        outer.addLayout(top)

        track = QProgressBar()
        track.setRange(0, 100)
        track.setValue(int(pct))
        track.setTextVisible(False)
        track.setFixedHeight(8)
        track.setStyleSheet(
            f"QProgressBar {{ background:{p['border']}; border-radius:4px; border:none; }}"
            f"QProgressBar::chunk {{ background:{accent}; border-radius:4px; }}")
        outer.addWidget(track)


# ---
# QUICK ACTION BUTTON
# ---

def _qa_btn(icon_key, label, accent, bg_dim, is_light=False):
    """Quick action with painted nav icon (no emoji / system tofu glyphs)."""
    p = _palette(is_light)
    btn = QPushButton(label)
    try:
        from desktop.utils.nav_icons import nav_icon
        btn.setIcon(nav_icon(icon_key, 18))
        btn.setIconSize(QSize(18, 18))
    except Exception:
        btn.setIcon(btn.style().standardIcon(QStyle.SP_ArrowRight))
        btn.setIconSize(QSize(18, 18))
    btn.setCursor(Qt.PointingHandCursor)
    btn.setFixedHeight(48)
    btn.setMinimumWidth(110)
    btn.setMinimumHeight(44)
    btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    btn.setAccessibleName(label)
    btn.setToolTip(f'Open {label}')
    btn.setStyleSheet(
        f"QPushButton {{ background:{bg_dim}; color:{p['text']}; "
        f"border:1px solid {qss_alpha(accent, 0.28)}; border-radius:12px; "
        f"font-size:13px; font-weight:700; padding:10px 12px; }}"
        f"QPushButton:hover {{ background:{qss_alpha(accent, 0.22)}; border:1px solid {accent}; "
        f"color:{accent}; }}"
        f"QPushButton:pressed {{ background:{qss_alpha(accent, 0.14)}; }}")
    return btn


# ---
# STATUS ROW
# ---

def printer_status_label(settings: dict | None) -> tuple:
    """(text, ok). A missing printer is not Ready."""
    cfg = settings or {}
    name = str(cfg.get('printer_name') or cfg.get('receipt_printer') or '').strip()
    if not name:
        return 'Not configured', False
    return 'Configured', True


def backup_status_label(last_success_at: str | None) -> tuple:
    """(text, ok). No successful backup is not OK."""
    if not str(last_success_at or '').strip():
        return 'No backup yet', False
    return 'OK', True


def _status_row(label, value, color, is_light=False):
    p = _palette(is_light)
    w = QWidget(); w.setStyleSheet("background:transparent;")
    row = QHBoxLayout(w); row.setContentsMargins(0, 4, 0, 4); row.setSpacing(8)

    dot = QLabel("*")
    dot.setStyleSheet(
        f"color:{color}; font-size:13px; background:transparent; border:none;")
    lbl = QLabel(label)
    lbl.setStyleSheet(
        f"color:{p['text2']}; font-size:13px; background:transparent; border:none;")
    val = QLabel(value)
    val.setStyleSheet(
        f"color:{p['text']}; font-size:13px; font-weight:600; "
        f"background:transparent; border:none;")
    row.addWidget(dot); row.addWidget(lbl); row.addStretch(); row.addWidget(val)
    return w, val, dot


# ---
# SEPARATOR
# ---

def _sep(is_light=False):
    p = _palette(is_light)
    f = QFrame(); f.setFrameShape(QFrame.HLine)
    f.setStyleSheet(f"border:none; border-top:1px solid {p['border']}; background:transparent;")
    return f


# ---
# DASHBOARD TAB
# ---

class DashboardTab(QWidget):
    navigate = pyqtSignal(str)
    theme_changed = pyqtSignal(bool)

    def __init__(self, api, user, db_path, config_getter):
        super().__init__()
        self.api           = api
        self.user          = user
        self.db_path       = db_path
        self.config_getter = config_getter
        self._is_light     = bool(ThemeManager.is_light())
        self._currency     = 'KES'

        self._build()
        self._t = QTimer(self)
        self._t.timeout.connect(self.load_if_visible)
        self._t.start(60_000)

    # -- Build ---

    def _build(self):
        # Sticky header + primary KPIs stay visible; body scrolls underneath.
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._sticky = QWidget()
        self._sticky.setObjectName('mbtDashSticky')
        self._sticky.setStyleSheet('background:transparent;')
        self._sticky_lay = QVBoxLayout(self._sticky)
        self._sticky_lay.setContentsMargins(20, 14, 20, 8)
        self._sticky_lay.setSpacing(10)
        self._pending_banner = QLabel('')
        self._pending_banner.setWordWrap(True)
        self._pending_banner.setCursor(Qt.PointingHandCursor)
        self._pending_banner.mousePressEvent = self._open_pending_requests
        self._pending_banner.hide()
        self._sticky_lay.addWidget(self._pending_banner)
        outer.addWidget(self._sticky)

        self._page_scroll = QScrollArea()
        self._page_scroll.setObjectName('mbtPageScroll')
        self._page_scroll.setWidgetResizable(True)
        self._page_scroll.setFrameShape(QFrame.NoFrame)
        self._page_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._page_scroll.setStyleSheet('QScrollArea{border:none;background:transparent;}')
        try:
            from desktop.utils.no_wheel_small_scroll import mark_wheel_scroll
            mark_wheel_scroll(self._page_scroll, True)
        except Exception:
            pass
        self._page = QWidget()
        self._page.setStyleSheet('background:transparent;')
        self._root_lay = QVBoxLayout(self._page)
        # Bottom inset so charts clear the status bar when scrolled to end
        self._root_lay.setContentsMargins(20, 6, 20, 40)
        self._root_lay.setSpacing(12)
        self._page_scroll.setWidget(self._page)
        outer.addWidget(self._page_scroll, 1)
        self._build_content()
        # No overlay + FAB — Quick Actions already cover those launches; FAB
        # was clipping By Payment bars / last chart row under Copilot clearance.

    def _build_content(self):
        p = _palette(self._is_light)

        # -- HEADER ---
        hdr = QHBoxLayout(); hdr.setSpacing(0)
        left = QVBoxLayout(); left.setSpacing(3)

        self._date_lbl = QLabel()
        today = date.today()
        weekday = today.strftime('%A')
        rest = today.strftime('%B %d, %Y')
        self._date_lbl.setText(
            f'<span style="color:{p["gold"]};font-weight:600">{weekday}</span>'
            f'<span style="color:{p["muted"]}"> | </span>'
            f'<span style="color:{p["text2"]}">{rest}</span>')
        self._title_lbl = QLabel('Good Morning')
        self._title_lbl.setStyleSheet(
            f"color:{p['text']}; font-size:28px; font-weight:800; "
            f"background:transparent; border:none;")
        self._shop_lbl = QLabel("Here's what's happening today.")
        self._shop_lbl.setStyleSheet(
            f"color:{p['text2']}; font-size:14px; "
            f"background:transparent; border:none;")
        left.addWidget(self._title_lbl)
        left.addWidget(self._date_lbl)
        left.addWidget(self._shop_lbl)
        hdr.addLayout(left, 1)

        # Header right - period preset + New Sale (theme switch is topbar-only)
        right_row = QHBoxLayout(); right_row.setSpacing(10)

        self._theme_btn = None
        from desktop.utils.security import dashboard_locked_to_today
        if dashboard_locked_to_today(self.user):
            self._period = None
            self._period_key = 'today'
            day_btn = QPushButton('Choose a day')
            day_btn.setMinimumHeight(38)
            day_btn.setCursor(Qt.PointingHandCursor)
            day_btn.clicked.connect(self._cashier_pick_day)
            right_row.addWidget(day_btn)
        else:
            self._period = DatePresetSelect(include_last_month=True)
            self._period.setMinimumWidth(150)
            self._period.setFixedHeight(38)
            self._period.presetChanged.connect(self._on_period)
            right_row.addWidget(self._period)

        ns_btn = QPushButton('+  New Sale')
        ns_btn.setObjectName('primaryBtn')
        ns_btn.setMinimumHeight(38)
        ns_btn.setFixedWidth(130)
        ns_btn.setCursor(Qt.PointingHandCursor)
        self._ns_btn = ns_btn
        self._style_new_sale_btn()
        ns_btn.clicked.connect(lambda: self.navigate.emit('sales'))
        from desktop.utils.security import has_permission
        if has_permission(self.user, 'sales.create'):
            right_row.addWidget(ns_btn)

        hdr.addLayout(right_row)
        self._sticky_lay.addLayout(hdr)

        # -- KPI ROW 1 - Sales (sticky) ---
        # Accent semantics: gold=neutral, green=cash+, amber=attention, red=risk, blue=info
        kr1 = QHBoxLayout(); kr1.setSpacing(12)
        self._k_sales = _KPI("Today's Sales",   'count', '0',   'Transactions', p['gold'],   self._is_light)
        self._k_rev   = _KPI("Today's Revenue", 'revenue', '--',
                             'Gross sales (same as Reports)',  p['ok'],     self._is_light)
        self._k_avg   = _KPI("Avg Transaction", 'avg', '--',   'Per receipt',   p['gold'],   self._is_light)
        self._k_low   = _KPI("Low Stock",        'low_stock', '0',   'Items to restock', p['warn'], self._is_light)
        for k in (self._k_sales, self._k_rev, self._k_avg, self._k_low):
            kr1.addWidget(k)
        self._k_sales.set_actionable(True, 'Open Point of Sale', "Today's Sales")
        self._k_sales.clicked.connect(lambda: self.navigate.emit('sales'))
        from desktop.utils.security import dashboard_locked_to_today as _rev_locked
        if not _rev_locked(self.user):
            self._k_rev.set_actionable(True, 'Open sales reports', "Today's Revenue")
            self._k_rev.clicked.connect(lambda: self.navigate.emit('reports'))
            self._k_avg.set_actionable(True, 'Open sales reports', 'Average Transaction')
            self._k_avg.clicked.connect(lambda: self.navigate.emit('reports'))
        self._k_low.set_actionable(True, 'Open Inventory low-stock items', 'Low Stock')
        self._k_low.clicked.connect(lambda: self.navigate.emit('inventory'))
        self._sticky_lay.addLayout(kr1)

        self._kpi_legend = QLabel(
            'KPI accents · green cash in · gold neutral · amber attention · red risk · blue info')
        self._kpi_legend.setWordWrap(True)
        self._kpi_legend.setStyleSheet(
            f"color:{p['muted']}; font-size:10px; font-weight:600; "
            f"background:transparent; border:none; padding:0 4px 0 4px;")
        self._sticky_lay.addWidget(self._kpi_legend)
        health_row = QHBoxLayout()
        self._health_summary = QLabel('')
        self._health_summary.setWordWrap(True)
        self._health_summary.setStyleSheet(
            f"color:{p['text2']}; font-size:12px; background:transparent;")
        copy_btn = QPushButton('Copy WhatsApp Summary')
        copy_btn.clicked.connect(self._copy_whatsapp_summary)
        health_row.addWidget(self._health_summary, 1)
        health_row.addWidget(copy_btn)
        self._sticky_lay.addLayout(health_row)
        self._whatsapp_summary = ''

        # Collected revenue tender breakdown — chip strip (not a dense text line)
        self._rev_break_host = QWidget()
        self._rev_break_host.setObjectName('dashRevBreak')
        self._rev_break_lay = QHBoxLayout(self._rev_break_host)
        self._rev_break_lay.setContentsMargins(4, 0, 4, 2)
        self._rev_break_lay.setSpacing(8)
        self._rev_break_chips = []
        self._sticky_lay.addWidget(self._rev_break_host)
        # Compat alias for theme refresh paths that still touch _rev_break
        self._rev_break = self._rev_break_host

        # Sticky primary KPIs only — debt metrics live as compact chips (less card noise)
        self._debt_chip_host = QWidget()
        self._debt_chip_host.setObjectName('dashDebtChips')
        self._debt_chip_lay = QHBoxLayout(self._debt_chip_host)
        self._debt_chip_lay.setContentsMargins(4, 0, 4, 2)
        self._debt_chip_lay.setSpacing(8)
        self._root_lay.addWidget(self._debt_chip_host)

        # Keep KPI widgets for data binding, but hide full cards (chips carry the signal)
        kr2 = QHBoxLayout(); kr2.setSpacing(12)
        self._k_debt_out  = _KPI("Outstanding Debt",    'debt', '--',
                                 'open invoices (Debt tab)', p['warn'],  self._is_light)
        self._k_debt_col  = _KPI("Collected Today",     'collected', '--', 'debt payments', p['ok'],   self._is_light)
        self._k_customers = _KPI("Customers w/ Debt",   'customers', '0', 'accounts',      p['warn'], self._is_light)
        self._k_overdue   = _KPI("Overdue",             'alert', '0', 'past due date', p['err'],  self._is_light)
        self._k_credit_out = _KPI("Unpaid Credit (sales)", 'money', '--',
                                  'today credit not yet collected', p['warn'], self._is_light)
        for k in (self._k_debt_out, self._k_debt_col, self._k_customers,
                  self._k_overdue, self._k_credit_out):
            k.hide()
            kr2.addWidget(k)
        for k, tip in (
            (self._k_debt_out, 'Open Debt Management'),
            (self._k_debt_col, 'Open Debt collections'),
            (self._k_customers, 'Open Debt customers'),
            (self._k_overdue, 'Open Debt overdue invoices'),
            (self._k_credit_out, 'Open Debt credit sales'),
        ):
            k.set_actionable(True, tip, k._label)
            k.clicked.connect(lambda _=False, t='debt': self.navigate.emit(t))
        self._root_lay.addLayout(kr2)

        # Compact consumption strip (own row — avoids clipping a 6th KPI card)
        kr3 = QHBoxLayout(); kr3.setSpacing(12)
        self._k_cons = _KPI(
            'Internal Use Today', 'consumption', '0',
            'items | cost', p['info'], self._is_light)
        self._k_cons.set_actionable(
            True, 'Open Internal Consumption report', 'Internal Consumption Today')
        self._k_cons.clicked.connect(self._open_consumption_report)
        self._k_cons.hide()
        kr3.addWidget(self._k_cons, 1)
        kr3.addStretch(3)
        self._root_lay.addLayout(kr3)

        # -- CHARTS ROW (above Quick Actions so By Payment stays in fold) ---
        charts = QHBoxLayout(); charts.setSpacing(14)
        self._trend_chart = GoldLineChart(height=132)
        from desktop.utils.security import dashboard_locked_to_today as _locked_today
        _chart_span = 'Today' if _locked_today(self.user) else 'Last 7 Days'
        self._trend_card = ChartCard(
            f'Sales | {_chart_span}', self._trend_chart, expandable=True)
        self._trend_card.activated.connect(
            lambda: self._open_chart_detail('trend'))
        apply_card_shadow(self._trend_card)
        self._pay_chart = PaymentBars()
        self._pay_card = ChartCard(
            f'By Payment | {_chart_span}', self._pay_chart, expandable=True)
        self._pay_card.activated.connect(
            lambda: self._open_chart_detail('payment'))
        apply_card_shadow(self._pay_card)
        charts.addWidget(self._trend_card, 3)
        charts.addWidget(self._pay_card, 2)
        self._root_lay.addLayout(charts)

        # -- Quick Actions (compact strip under charts) ---
        self._qa_card = _Card(self._is_light)
        self._qa_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        qcl = self._qa_card.body(margins=(14, 8, 14, 8), spacing=6)
        self._qa_title = QLabel('Quick Actions')
        self._qa_title.setStyleSheet(
            f"color:{p['text']}; font-size:13px; font-weight:700; "
            f"background:transparent; border:none;")
        qcl.addWidget(self._qa_title)
        qa_row = QHBoxLayout(); qa_row.setSpacing(8)
        actions = [
            ('sales',     'New Sale',  'gold', 'sales'),
            ('inventory', 'Inventory', 'ok',   'inventory'),
            ('debt',      'Debt',      'info', 'debt'),
        ]
        from desktop.utils.security import dashboard_locked_to_today as _qa_locked, has_permission as _qa_can
        from roles import visible_tabs
        shown = set(visible_tabs((self.user or {}).get('role'), (self.user or {}).get('tab_permissions')))
        actions = [row for row in actions if row[3] in shown]
        actions = [row for row in actions if row[3] != 'sales' or _qa_can(self.user, 'sales.create')]
        if not _qa_locked(self.user):
            actions.append(('reports', 'Reports', 'warn', 'reports'))
        self._qa_btns = []
        for icon, lbl, acc_key, tid in actions:
            acc = p[acc_key]
            dim = p.get(f'{acc_key}_dim', p['card2'])
            btn = _qa_btn(icon, lbl, acc, dim, self._is_light)
            btn.setProperty('mbtQaAccent', acc_key)
            btn.setProperty('mbtQaIcon', icon)
            btn.setProperty('mbtQaLabel', lbl)
            btn.clicked.connect(lambda _, t=tid: self.navigate.emit(t))
            self._qa_btns.append(btn)
            qa_row.addWidget(btn)
        qcl.addLayout(qa_row)
        self._root_lay.addWidget(self._qa_card)

        # -- BODY ROW ---
        body = QHBoxLayout(); body.setSpacing(16)

        # Left: Recent Sales (60%)
        self._sales_card = _Card(self._is_light)
        scl = self._sales_card.body((0, 0, 0, 0), 0)

        # Card header
        sh = QHBoxLayout(); sh.setContentsMargins(20, 18, 16, 14); sh.setSpacing(8)
        self._sales_title = QLabel('Recent Sales')
        self._sales_title.setStyleSheet(
            f"color:{p['text']}; font-size:15px; font-weight:700; "
            f"background:transparent; border:none;")
        sh.addWidget(self._sales_title)
        sh.addStretch()

        if can_request_void(self.user):
            self._void_btn = QPushButton('Request Void')
            self._void_btn.setObjectName('mbtVoidSaleBtn')
            self._void_btn.setMinimumHeight(32)
            self._void_btn.setMinimumWidth(100)
            self._void_btn.setCursor(Qt.PointingHandCursor)
            self._void_btn.setToolTip(
                'Select a sale below, or click to enter a receipt number.\n'
                'Sends a void request. The sale stays completed until it is approved.')
            self._void_btn.setStyleSheet(
                f"QPushButton {{ background:{p['err_dim']}; color:{p['err']}; "
                f"border:1px solid {qss_alpha(p['err'], 0.45)}; border-radius:7px; "
                f"font-size:12px; font-weight:700; padding:0 12px; }}"
                f"QPushButton:hover {{ background:{p['err']}; color:{p.get('on_danger', '#FFFFFF')}; }}")
            self._void_btn.clicked.connect(self._void_sale_action)
            sh.addWidget(self._void_btn)
        else:
            self._void_btn = None

        ref_btn = QPushButton()
        ref_btn.setIcon(ref_btn.style().standardIcon(QStyle.SP_BrowserReload))
        ref_btn.setIconSize(QSize(17, 17))
        ref_btn.setAccessibleName('Refresh dashboard')
        ref_btn.setToolTip('Refresh dashboard')
        ref_btn.setFixedSize(40, 40)
        ref_btn.setCursor(Qt.PointingHandCursor)
        ref_btn.setStyleSheet(
            f"QPushButton {{ background:{p['card2']}; color:{p['text2']}; "
            f"border:1px solid {p['border']}; border-radius:9px; font-size:16px; }}"
            f"QPushButton:hover {{ color:{p['gold']}; border-color:{p['gold']}; }}")
        ref_btn.clicked.connect(self._load)
        sh.addWidget(ref_btn)
        scl.addLayout(sh)
        scl.addWidget(_sep(self._is_light))

        # Sales table
        self._tbl = make_table(
            ['Receipt', 'Time', 'Cashier', 'Total', 'Status'],
            stretch_col=0, row_height=44)
        for ci, w in [(1, 130), (2, 110), (3, 110), (4, 90)]:
            self._tbl.setColumnWidth(ci, w)
        self._tbl.setMinimumHeight(240)
        self._tbl.setAlternatingRowColors(False)
        self._tbl.setSortingEnabled(False)
        self._tbl.horizontalHeader().setStretchLastSection(True)
        self._tbl.setStyleSheet(
            f"QTableWidget {{ background:{p['card']}; "
            f"border:none; color:{p['text']}; font-size:13px; gridline-color:transparent; "
            f"outline:none; }}"
            f"QHeaderView::section {{ background:{p['card2']}; color:{p['text2']}; "
            f"font-size:11px; font-weight:700; letter-spacing:0.8px; "
            f"padding:10px 14px; border:none; border-bottom:1px solid {p['border']}; }}"
            f"QTableWidget::item:selected {{ background:{p['selected']}; color:{p['text']}; }}"
            f"QTableWidget::item:hover:!selected {{ background:{p['hover']}; }}")
        self._tbl.itemSelectionChanged.connect(self._on_sale_selected)
        self._tbl.cellDoubleClicked.connect(self._on_sale_double_click)
        scl.addWidget(self._tbl)

        self._sales_empty = EmptyState('sales', 'No sales today', 'Start your first sale from Point of Sale')
        self._sales_empty.hide()
        scl.addWidget(self._sales_empty)

        # Table footer
        self._tbl_footer = QLabel('')
        self._tbl_footer.setContentsMargins(20, 8, 20, 14)
        self._tbl_footer.setStyleSheet(
            f"color:{p['muted']}; font-size:11px; background:transparent; border:none;")
        scl.addWidget(self._tbl_footer)

        body.addWidget(self._sales_card, 6)

        # Right column (40%)
        rcol = QVBoxLayout(); rcol.setSpacing(14)

        # -- Top Products ---
        self._top_card = _Card(self._is_light)
        self._top_card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        tcl = self._top_card.body()
        self._top_title = QLabel('Top Products Today')
        self._top_title.setStyleSheet(
            f"color:{p['text']}; font-size:15px; font-weight:700; "
            f"background:transparent; border:none;")
        tcl.addWidget(self._top_title)
        self._top_container = QVBoxLayout()
        self._top_container.setSpacing(6)
        tcl.addLayout(self._top_container)
        self._no_top = QLabel('No sales yet today')
        self._no_top.setStyleSheet(
            f"color:{p['muted']}; font-size:13px; background:transparent; border:none;")
        self._no_top.setAlignment(Qt.AlignCenter)
        self._no_top.setMinimumHeight(60)
        self._top_container.addWidget(self._no_top)
        rcol.addWidget(self._top_card)

        # -- System Status (side rail only - Quick Actions moved full-width) ---
        self._st_card = _Card(self._is_light)
        self._st_card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        stcl = self._st_card.body(spacing=2)
        self._st_title = QLabel('System Status')
        self._st_title.setStyleSheet(
            f"color:{p['text']}; font-size:15px; font-weight:700; "
            f"background:transparent; border:none;")
        stcl.addWidget(self._st_title)
        stcl.addWidget(_sep(self._is_light))

        self._st_db_w,   self._st_db,   self._st_db_dot   = _status_row('Database',     'OK',      p['ok'],   self._is_light)
        self._st_api_w,  self._st_api,  self._st_api_dot  = _status_row('API',           'Online',  p['ok'],   self._is_light)
        self._st_prn_w,  self._st_prn,  self._st_prn_dot  = _status_row('Printer',       'Not configured', p['muted'], self._is_light)
        self._st_net_w,  self._st_net,  self._st_net_dot  = _status_row('Internet',      'Online',  p['ok'],   self._is_light)
        self._st_lic_w,  self._st_lic,  self._st_lic_dot  = _status_row('License',       'Active',  p['ok'],   self._is_light)
        self._st_bak_w,  self._st_bak,  self._st_bak_dot  = _status_row('Backup',        'No backup yet', p['muted'], self._is_light)
        self._st_sync_w, self._st_sync, self._st_sync_dot = _status_row('Cloud Sync',    '--',       p['muted'],self._is_light)
        self._st_ver_w,  self._st_ver,  self._st_ver_dot  = _status_row('Version',       'v2.3',    p['info'], self._is_light)
        for w in (self._st_db_w, self._st_api_w, self._st_prn_w, self._st_net_w,
                  self._st_lic_w, self._st_bak_w, self._st_sync_w, self._st_ver_w):
            stcl.addWidget(w)
        rcol.addWidget(self._st_card)

        # -- MBT AI Insights ---
        self._ai_card = _Card(self._is_light)
        ail = self._ai_card.body(margins=(18, 16, 18, 16), spacing=10)
        hdr_ai = QHBoxLayout()
        self._ai_title = QLabel('*  AI Insights')
        self._ai_title.setStyleSheet(
            f"color:{p['text']}; font-size:15px; font-weight:700; background:transparent; border:none;")
        self._ai_refresh = QPushButton()
        self._ai_refresh.setIcon(
            self._ai_refresh.style().standardIcon(QStyle.SP_BrowserReload))
        self._ai_refresh.setIconSize(QSize(16, 16))
        self._ai_refresh.setFixedSize(40, 40)
        self._ai_refresh.setCursor(Qt.PointingHandCursor)
        self._ai_refresh.setToolTip('Refresh AI insights')
        self._ai_refresh.setAccessibleName('Refresh AI insights')
        self._ai_refresh.clicked.connect(lambda: self._load_ai_insights(force=True))
        hdr_ai.addWidget(self._ai_title); hdr_ai.addStretch(); hdr_ai.addWidget(self._ai_refresh)
        ail.addLayout(hdr_ai)
        self._ai_banner = QLabel('')
        self._ai_banner.setWordWrap(True)
        self._ai_banner.hide()
        ail.addWidget(self._ai_banner)
        self._ai_summary = QLabel('Loading insights...')
        self._ai_summary.setWordWrap(True)
        self._ai_summary.setStyleSheet(
            f"color:{p['text2']}; font-size:12px; background:transparent; border:none;")
        ail.addWidget(self._ai_summary)
        self._ai_alerts = QLabel('')
        self._ai_alerts.setWordWrap(True)
        self._ai_alerts.setStyleSheet(
            f"color:{p['warn']}; font-size:12px; background:transparent; border:none;")
        ail.addWidget(self._ai_alerts)
        self._ai_recs = QLabel('')
        self._ai_recs.setWordWrap(True)
        self._ai_recs.setStyleSheet(
            f"color:{p['text2']}; font-size:12px; background:transparent; border:none;")
        ail.addWidget(self._ai_recs)
        open_ai = QPushButton('Open assistant')
        open_ai.setCursor(Qt.PointingHandCursor)
        open_ai.setStyleSheet(
            f"QPushButton {{ background:{p['card2']}; color:{p['gold']}; border:1px solid {p['border']};"
            f" border-radius:8px; padding:6px 10px; font-weight:700; font-size:12px; }}"
            f"QPushButton:hover {{ border-color:{p['gold']}; }}")
        open_ai.clicked.connect(self._open_floating_ai)
        ail.addWidget(open_ai)
        rcol.addWidget(self._ai_card)
        defer(self, 600, lambda: self._load_ai_insights(force=False))

        # -- Operational alerts (live data only — no placeholder checklists) ---
        self._tasks_card = _Card(self._is_light)
        tl = self._tasks_card.body(margins=(18, 16, 18, 16), spacing=8)
        self._tasks_title = QLabel('Needs attention')
        self._tasks_title.setStyleSheet(
            f"color:{p['text']}; font-size:15px; font-weight:700; background:transparent; border:none;")
        tl.addWidget(self._tasks_title)
        self._ops_list = QVBoxLayout()
        self._ops_list.setSpacing(6)
        tl.addLayout(self._ops_list)
        self._ops_empty = QLabel('No urgent items right now')
        self._ops_empty.setStyleSheet(
            f"color:{p['muted']}; font-size:12px; background:transparent; border:none;")
        self._ops_list.addWidget(self._ops_empty)
        rcol.addWidget(self._tasks_card)

        self._act_card = _Card(self._is_light)
        al = self._act_card.body(margins=(18, 16, 18, 16), spacing=8)
        at = QLabel('Recent Activity')
        at.setStyleSheet(
            f"color:{p['text']}; font-size:15px; font-weight:700; background:transparent; border:none;")
        al.addWidget(at)
        self._act_list = QVBoxLayout(); self._act_list.setSpacing(6)
        al.addLayout(self._act_list)
        self._act_placeholder = EmptyState('notes', 'No recent activity', 'Sales and system events appear here')
        self._act_list.addWidget(self._act_placeholder)
        rcol.addWidget(self._act_card)

        rcol.addStretch(1)

        rw = QWidget(); rw.setStyleSheet('background:transparent;')
        rw.setLayout(rcol)
        rw.setMinimumWidth(300)
        rw.setMaximumWidth(360)
        body.addWidget(rw, 4)
        self._root_lay.addLayout(body, 1)

        # Footer
        self._footer = QLabel('MBT POS | MugoByte Technologies | mugobyte.com')
        self._footer.setAlignment(Qt.AlignCenter)
        self._footer.setStyleSheet(
            f"color:{p['muted']}; font-size:11px; "
            f"background:transparent; border:none; padding:6px 0;")
        self._root_lay.addWidget(self._footer)

    # -- Theme toggle ---

    def _style_new_sale_btn(self):
        p = _palette()
        gold_fg = p.get('gold_fg', '#0A0F1A')
        gold_lt = p.get('gold_lt', p['gold'])
        self._ns_btn.setStyleSheet(
            f"QPushButton {{ background:{p['gold']}; color:{gold_fg}; "
            f"border:none; border-radius:8px; font-size:13px; font-weight:700; }}"
            f"QPushButton:hover {{ background:{gold_lt}; color:{gold_fg}; }}")

    def _style_void_btn(self):
        if not getattr(self, '_void_btn', None):
            return
        p = _palette()
        self._void_btn.setStyleSheet(
            f"QPushButton {{ background:{p['err_dim']}; color:{p['err']}; "
            f"border:1px solid {qss_alpha(p['err'], 0.45)}; border-radius:7px; "
            f"font-size:12px; font-weight:700; }}"
            f"QPushButton:hover {{ background:{p['err']}; color:{p.get('on_danger', '#FFFFFF')}; }}")

    def _style_qa_btns(self):
        p = _palette()
        for btn in getattr(self, '_qa_btns', []):
            key = btn.property('mbtQaAccent') or 'gold'
            icon = btn.property('mbtQaIcon') or ''
            lbl = btn.property('mbtQaLabel') or btn.text()
            acc = p.get(key, p['gold'])
            dim = p.get(f'{key}_dim', p['card2'])
            btn.setText(lbl)
            std_icons = {
                'sales': QStyle.SP_FileIcon,
                'inventory': QStyle.SP_DirIcon,
                'debt': QStyle.SP_DialogApplyButton,
                'reports': QStyle.SP_FileDialogDetailedView,
            }
            btn.setIcon(btn.style().standardIcon(
                std_icons.get(icon, QStyle.SP_ArrowRight)))
            btn.setIconSize(QSize(20, 20))
            btn.setStyleSheet(
                f"QPushButton {{ background:{dim}; color:{p['text']}; "
                f"border:1px solid {qss_alpha(acc, 0.28)}; border-radius:12px; "
                f"font-size:13px; font-weight:700; padding:10px 12px; }}"
                f"QPushButton:hover {{ background:{qss_alpha(acc, 0.22)}; border:1px solid {acc}; "
                f"color:{acc}; }}"
                f"QPushButton:pressed {{ background:{qss_alpha(acc, 0.14)}; }}")

    def _install_fab(self):
        from desktop.utils.security import has_permission
        items = []
        if has_permission(self.user, 'sales.create'):
            items.append(('$', 'New Sale', lambda: self.navigate.emit('sales')))
        items.extend([
            ('#', 'New Product', lambda: self.navigate.emit('inventory')),
            ('@', 'New Customer', lambda: self.navigate.emit('debt')),
            ('%', 'Open Reports', lambda: self.navigate.emit('reports')),
        ])
        self._fab = FloatingActionButton(items, parent=self)
        self._fab.raise_()
        self._position_fab()

    def resizeEvent(self, e):
        super().resizeEvent(e)

    def _position_fab(self):
        return

    def set_light_mode(self, is_light: bool):
        self._is_light = bool(is_light)
        self._apply_theme()

    def _on_theme_bar(self, want_light: bool):
        self.theme_changed.emit(bool(want_light))

    def _toggle_theme(self):
        self.theme_changed.emit(not ThemeManager.is_light())

    def _apply_theme(self):
        self._is_light = ThemeManager.is_light()
        p = _palette()

        # Root background - Lovable main column is surface, not app tint
        self.setStyleSheet(f"background:{p['surface']};")

        # Theme switch bar (topbar-only - may be None on this tab)
        tb = getattr(self, '_theme_btn', None)
        if tb is not None and hasattr(tb, '_refresh_theme'):
            tb._refresh_theme()

        self._style_new_sale_btn()
        self._style_void_btn()
        self._style_qa_btns()

        # Header labels
        today = date.today()
        weekday = today.strftime('%A')
        rest = today.strftime('%d %B %Y')
        self._date_lbl.setText(
            f'<span style="color:{p["gold"]};font-weight:600">{weekday}</span>'
            f'<span style="color:{p["muted"]}"> | </span>'
            f'<span style="color:{p["text2"]}">{rest}</span>')
        self._date_lbl.setStyleSheet("background:transparent; border:none;")
        self._title_lbl.setStyleSheet(
            f"color:{p['text']}; font-size:28px; font-weight:800; "
            f"background:transparent; border:none;")
        self._shop_lbl.setStyleSheet(
            f"color:{p['text2']}; font-size:14px; "
            f"background:transparent; border:none;")

        # KPI cards — semantic accents (must match __init__; never decorative shuffle)
        kpi_map = [
            (self._k_sales,      p['gold']),  # neutral count
            (self._k_rev,        p['ok']),    # cash-positive revenue
            (self._k_avg,        p['gold']),  # neutral average
            (self._k_low,        p['warn']),  # attention
            (self._k_debt_out,   p['warn']),  # outstanding = attention
            (self._k_debt_col,   p['ok']),    # cash in
            (self._k_customers,  p['warn']),  # attention
            (self._k_overdue,    p['err']),   # critical
            (self._k_credit_out, p['warn']),  # attention
            (self._k_cons,       p['info']),  # informational
        ]
        for kpi, acc in kpi_map:
            kpi._accent = acc
            kpi.apply_mode(self._is_light)
        if getattr(self, '_kpi_legend', None) is not None:
            self._kpi_legend.setStyleSheet(
                f"color:{p['muted']}; font-size:11px; font-weight:600; "
                f"background:transparent; border:none; padding:0 4px 2px 4px;")

        if getattr(self, '_rev_break_host', None) is not None:
            self._rev_break_host.setStyleSheet('background:transparent;border:none;')
        elif getattr(self, '_rev_break', None) is not None and isinstance(self._rev_break, QLabel):
            self._rev_break.setStyleSheet(
                f"color:{p['text2']};font-size:12px;background:transparent;border:none;"
                f"padding:0 4px 4px 4px;")

        # Cards
        for card in (self._sales_card, self._top_card, self._qa_card, self._st_card,
                     getattr(self, '_ai_card', None), getattr(self, '_tasks_card', None),
                     getattr(self, '_act_card', None)):
            if card is not None:
                card.apply_mode(self._is_light)

        for chart_card in (getattr(self, '_trend_card', None), getattr(self, '_pay_card', None)):
            if chart_card is not None:
                chart_card.refresh_theme()

        # Section titles
        for lbl in (self._sales_title, self._top_title, self._qa_title, self._st_title,
                    getattr(self, '_ai_title', None), getattr(self, '_tasks_title', None)):
            if lbl is not None:
                lbl.setStyleSheet(
                    f"color:{p['text']}; font-size:15px; font-weight:700; "
                    f"background:transparent; border:none;")
        if getattr(self, '_ai_summary', None):
            self._ai_summary.setStyleSheet(
                f"color:{p['text2']}; font-size:12px; background:transparent; border:none;")
        if getattr(self, '_ai_alerts', None):
            self._ai_alerts.setStyleSheet(
                f"color:{p['warn']}; font-size:12px; background:transparent; border:none;")
        if getattr(self, '_ai_recs', None):
            self._ai_recs.setStyleSheet(
                f"color:{p['text2']}; font-size:12px; background:transparent; border:none;")
        if getattr(self, '_ai_refresh', None):
            self._ai_refresh.setStyleSheet(
                f"QPushButton {{ background:{p['card2']}; color:{p['text2']}; "
                f"border:1px solid {p['border']}; border-radius:8px; }}"
                f"QPushButton:hover {{ color:{p['gold']}; border-color:{p['gold']}; }}")

        # Table
        self._tbl.setAlternatingRowColors(False)
        self._tbl.setStyleSheet(
            f"QTableWidget {{ background:{p['card']}; "
            f"border:none; color:{p['text']}; font-size:13px; gridline-color:transparent; "
            f"outline:none; }}"
            f"QHeaderView::section {{ background:{p['card2']}; color:{p['text2']}; "
            f"font-size:11px; font-weight:700; letter-spacing:0.8px; "
            f"padding:10px 14px; border:none; border-bottom:1px solid {p['border']}; }}"
            f"QTableWidget::item:selected {{ background:{p['selected']}; color:{p['text']}; }}"
            f"QTableWidget::item:hover:!selected {{ background:{p['hover']}; }}")

        self._tbl_footer.setStyleSheet(
            f"color:{p['text2']}; font-size:11px; background:transparent; border:none;")
        self._footer.setStyleSheet(
            f"color:{p['text2']}; font-size:11px; "
            f"background:transparent; border:none; padding:6px 0;")

        if getattr(self, '_sales_empty', None):
            self._sales_empty.refresh_theme()
        if getattr(self, '_fab', None):
            self._fab.refresh_theme()

        # Status rows - style only; do not reload product data during theme switch
        for w, val, dot in ((self._st_db_w, self._st_db, self._st_db_dot),
                             (self._st_api_w, self._st_api, self._st_api_dot)):
            w.setStyleSheet("background:transparent;")
        # Restyle existing top-product rows if present (no DB hit)
        try:
            self._restyle_top_products()
        except Exception:
            pass

    def _restyle_top_products(self):
        """Theme-only restyle for top products list (no API)."""
        p = _palette()
        if getattr(self, '_no_top', None):
            self._no_top.setStyleSheet(
                f"color:{p['muted']}; font-size:13px; background:transparent; border:none;")

    # -- Data loading ---

    def on_show(self):
        try:
            cfg  = self.config_getter() or {}
            u    = self.user.get('user', {})
            name = u.get('full_name') or u.get('username', 'Admin')
            if str(name).strip().lower() in ('system administrator', 'administrator', 'admin'):
                name = u.get('username') or name
            shop = cfg.get('shop_name', 'My Shop')
            self._currency = cfg.get('currency_symbol', 'KES')
            headline, sub = time_greeting(name)
            self._title_lbl.setText(headline)
            self._shop_lbl.setText(f'{shop} | {sub}')
        except Exception:
            pass
        defer(self, 0, self._load)

    def _open_consumption_report(self):
        """Dashboard KPI click -> Internal Consumption report."""
        mw = self.window()
        if mw is not None:
            setattr(mw, '_pending_consumption_report', True)
        self.navigate.emit('consumption')

    def _refresh_ops_alerts(self, *, low_stock=0, overdue=0, outstanding=0.0, currency='KES'):
        """Replace placeholder checklists with actionable live alerts."""
        lay = getattr(self, '_ops_list', None)
        if lay is None:
            return
        while lay.count():
            item = lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        p = _palette()
        alerts = []
        if int(low_stock or 0) > 0:
            alerts.append((
                f'{int(low_stock)} low-stock item(s) need restock',
                'inventory', p['warn'],
            ))
        if int(overdue or 0) > 0:
            alerts.append((
                f'{int(overdue)} overdue debt invoice(s)',
                'debt', p['warn'],
            ))
        if float(outstanding or 0) > 0.009:
            alerts.append((
                f'Outstanding debt {currency} {float(outstanding):,.0f}',
                'debt', p['err'],
            ))
        if not alerts:
            empty = QLabel('No urgent items right now')
            empty.setStyleSheet(
                f"color:{p['muted']}; font-size:12px; background:transparent; border:none;")
            lay.addWidget(empty)
            return
        for text, tid, color in alerts:
            btn = QPushButton(text)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setMinimumHeight(40)
            btn.setToolTip(f'Open {tid}')
            btn.setStyleSheet(
                f"QPushButton {{ text-align:left; padding:8px 10px; background:{p['card2']}; "
                f"color:{p['text']}; border:1px solid {p['border']}; border-radius:8px; "
                f"border-left:3px solid {color}; font-size:12px; font-weight:600; }}"
                f"QPushButton:hover {{ border-color:{color}; color:{color}; }}"
            )
            btn.clicked.connect(lambda _=False, t=tid: self.navigate.emit(t))
            lay.addWidget(btn)

    def _open_chart_detail(self, kind):
        """Open a native chart detail dialog with exact values."""
        if kind == 'trend':
            rows = self._trend_chart.data_rows()
            title = self._trend_card._title.text()
        else:
            rows = self._pay_chart.data_rows()
            title = self._pay_card._title.text()
        ChartDetailsDialog(
            kind, title, rows, currency=self._currency, parent=self).exec_()

    def _open_floating_ai(self):
        mw = self.window()
        panel = getattr(mw, '_ai_panel', None) if mw else None
        if panel is not None:
            try:
                panel.set_module('dashboard')
                panel.open_panel()
            except Exception:
                pass

    def _load_ai_insights(self, force: bool = False):
        """Load cached/local/AI dashboard insights into the insights card."""
        if not is_alive(self) or not is_alive(getattr(self, '_ai_summary', None)):
            return
        if not hasattr(self, '_ai_loader'):
            from desktop.utils.bg_check import LatestLoad
            self._ai_loader = LatestLoad()

        def work():
            try:
                from desktop.utils.ai.insights import get_dashboard_insights
                return get_dashboard_insights(self.api, self.user, force=force)
            except Exception as e:
                log.warning('AI insights: %s', e)
                return {
                    'summary': 'Insights unavailable.',
                    'alerts': [],
                    'recommendations': [],
                    'banner': str(e),
                }

        def apply(data):
            if isinstance(data, Exception) or not isinstance(data, dict):
                return
            self._paint_ai_insights(data)

        self._ai_loader.start(work, apply)

    def _paint_ai_insights(self, data):
        if not is_alive(self) or not is_alive(getattr(self, '_ai_summary', None)):
            return
        p = _palette()
        banner = data.get('banner')
        if banner:
            self._ai_banner.setText('!  ' + banner)
            self._ai_banner.setStyleSheet(
                f"color:{p['warn']}; font-size:11px; font-weight:600; background:transparent; border:none;")
            self._ai_banner.show()
        else:
            self._ai_banner.hide()
        self._ai_summary.setText(data.get('summary') or '')
        alerts = data.get('alerts') or []
        self._ai_alerts.setText(
            'Alerts:\n' + '\n'.join(f'* {a}' for a in alerts[:4]) if alerts else '')
        recs = data.get('recommendations') or []
        self._ai_recs.setText(
            'Recommendations:\n' + '\n'.join(f'* {r}' for r in recs[:4]) if recs else '')
        src = data.get('source') or ''
        self._ai_title.setText(f'*  AI Insights' + (f' | {src}' if src else ''))

    def refresh(self):
        self._load()

    def _ask_range(self, single: bool):
        """Pick one day, or a start and end. Cancel leaves the previous range."""
        from PyQt5.QtWidgets import QDialog, QDialogButtonBox, QLabel, QVBoxLayout
        from desktop.tabs.consumption_tab import DateField
        box = QDialog(self)
        box.setWindowTitle('Choose a day' if single else 'Choose dates')
        box.setModal(True)
        lay = QVBoxLayout(box)
        start_edit = DateField(parent=box)
        lay.addWidget(QLabel('Day' if single else 'From'))
        lay.addWidget(start_edit)
        end_edit = None
        if not single:
            end_edit = DateField(parent=box)
            lay.addWidget(QLabel('To'))
            lay.addWidget(end_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(box.accept)
        buttons.rejected.connect(box.reject)
        lay.addWidget(buttons)
        if box.exec_() != QDialog.Accepted:
            return None
        start = start_edit.date().toPyDate()
        end = start if end_edit is None else end_edit.date().toPyDate()
        if end < start:
            start, end = end, start
        return start, end

    def _cashier_pick_day(self):
        picked = self._ask_range(single=True)
        if not picked:
            return
        self._custom_start = self._custom_end = picked[0]
        self._period_key = 'day'
        self._load()

    def _on_period(self, key):
        from desktop.utils.security import dashboard_locked_to_today
        if dashboard_locked_to_today(self.user):
            self._period_key = 'today'
            self._load()
            return
        key = key or 'today'
        if key in ('day', 'custom'):
            picked = self._ask_range(single=(key == 'day'))
            if not picked:
                prev = getattr(self, '_period_key', None) or 'today'
                self._period.blockSignals(True)
                self._period.set_value(prev)
                self._period.blockSignals(False)
                return
            self._custom_start, self._custom_end = picked
        self._period_key = key
        self._load()

    def _open_pending_requests(self, _event):
        from desktop.tabs.requests_centre_dialog import RequestsCentreDialog
        RequestsCentreDialog(self.api, self.user, self).exec_()
        self._refresh_pending_banner()

    def _refresh_pending_banner(self):
        banner = getattr(self, '_pending_banner', None)
        if banner is None:
            return
        try:
            pending = int((self.api.pending_reviews() or {}).get('pending') or 0)
        except Exception:
            pending = 0
        if pending <= 0:
            banner.hide()
            return
        banner.setText(f'{pending} request{"s" if pending != 1 else ""} waiting. Open Request Centre.')
        banner.show()

    def load_if_visible(self):
        """Minute timer / sale-completed hook (3.1.107).

        A full dashboard reload is a set of report queries (0.4s on a fast PC
        with a 30k-sale shop, seconds on a slow one).  It used to run every
        minute and after every sale even while the cashier was on the Sales
        screen, freezing the till each time.  When the dashboard is not on
        screen we skip it; on_show() reloads it the moment it is opened, so
        what the owner sees is still fresh.
        """
        try:
            if not self.isVisible():
                return
        except RuntimeError:
            return
        self._load()

    def _copy_whatsapp_summary(self):
        text = getattr(self, '_whatsapp_summary', '') or ''
        if not text:
            return
        QApplication.clipboard().setText(text)

    def _refresh_shop_health(self):
        """Books and health check. Runs off the UI thread so the till stays usable."""
        from desktop.utils.bg_check import shop_health_check

        def apply(summary):
            if isinstance(summary, Exception):
                return
            if not is_alive(self) or not is_alive(getattr(self, '_health_summary', None)):
                return
            if not summary or summary.get('error'):
                return
            self._whatsapp_summary = summary.get('whatsapp_summary') or ''
            alerts = summary.get('alerts') or []
            alert_text = '; '.join(item.get('label') or '' for item in alerts) or 'No health alerts'
            self._health_summary.setText(
                f"Today {summary.get('receipt_count') or 0} receipts · "
                f"sales {summary.get('sales_total') or 0} · "
                f"cash {((summary.get('tenders') or {}).get('Cash') or 0)} · "
                f"{alert_text}"
            )

        from desktop.utils.bg_check import till_check_key
        shop_health_check.request(
            lambda: self.api.shop_health_summary(),
            apply,
            key=till_check_key(self.api, self.user),
        )

    def _load(self):
        """Reload the dashboard. Report queries run off the UI thread."""
        self._refresh_shop_health()
        if not is_alive(self) or not is_alive(getattr(self, '_k_sales', None)):
            return
        start, end, key, today, start_d, end_d = self._dashboard_range()
        self._paint_dashboard_chrome(start, end, today, start_d, end_d)
        if not hasattr(self, '_dash_loader'):
            from desktop.utils.bg_check import LatestLoad
            self._dash_loader = LatestLoad()

        def work():
            return self._fetch_dashboard(start, end)

        def apply(data):
            if isinstance(data, Exception) or not isinstance(data, dict):
                return
            if not is_alive(self):
                return
            self._paint_dashboard(data)

        self._dash_loader.start(work, apply)

    def _dashboard_range(self):
        from desktop.utils.security import dashboard_locked_to_today
        from desktop.utils.shop_time import shop_today
        if dashboard_locked_to_today(self.user):
            if getattr(self, '_period_key', 'today') == 'day' and getattr(self, '_custom_start', None):
                start_d = end_d = self._custom_start
            else:
                start_d = end_d = shop_today()
            key = 'today' if start_d == end_d == shop_today() else 'day'
        else:
            key = getattr(self, '_period_key', None) or (
                self._period.current_key() if getattr(self, '_period', None) else 'today')
            if key in ('day', 'custom'):
                start_d = getattr(self, '_custom_start', None) or date.today()
                end_d = getattr(self, '_custom_end', None) or start_d
            else:
                start_d, end_d = date_range_for_preset(key)
        try:
            from desktop.utils.shop_time import shop_today as _shop_today
            today = str(_shop_today())
        except Exception:
            today = str(date.today())
        return start_d.isoformat(), end_d.isoformat(), key, today, start_d, end_d

    def _paint_dashboard_chrome(self, start, end, today, start_d, end_d):
        span = start if start == end else f"{start} to {end}"
        self._period_span = span
        if getattr(self, '_pay_card', None):
            self._pay_card.set_title(f"By Payment | {span}")
        if getattr(self, '_top_title', None):
            self._top_title.setText(f"Top Products | {span}")
        if getattr(self, '_sales_empty', None):
            from desktop.utils.security import has_permission
            source = (self.user or {}).get('user') or self.user or {}
            if has_permission(source, 'sales.view_all'):
                self._sales_empty._title.setText(
                    'No sales today' if start == end == today else f'No sales for {span}')
                self._sales_empty._sub.setText('Start your first sale from Point of Sale')
            else:
                self._sales_empty._title.setText(f'No receipts of yours for {span}')
                self._sales_empty._sub.setText(
                    'This list is only your receipts. The shop total above counts every cashier.')

    def _fetch_dashboard(self, start, end):
        yday = str(date.today() - timedelta(days=1))
        data = {
            'start': start,
            'end': end,
            'summary': None,
            'yesterday': None,
            'products': [],
            'debt': None,
            'debt_all': None,
            'consumption': None,
            'sales': [],
            'trend': [],
            'pending': 0,
            'settings': {},
            'last_backup': '',
        }
        try:
            data['pending'] = int((self.api.pending_reviews() or {}).get('pending') or 0)
        except Exception:
            data['pending'] = 0
        try:
            data['summary'] = self.api.get_report_summary(start, end)
        except Exception as exc:
            data['summary_error'] = exc
        try:
            data['yesterday'] = self.api.get_report_summary(yday, yday) or {}
        except Exception as exc:
            data['yesterday_error'] = exc
        try:
            data['products'] = self.api.get_products() or []
        except Exception:
            data['products'] = []
        try:
            data['debt'] = self.api.get_debt_summary(start, end)
        except Exception as exc:
            data['debt_error'] = exc
        try:
            data['debt_all'] = self.api.get_debt_summary() or {}
        except Exception:
            data['debt_all'] = {}
        try:
            data['consumption'] = self.api.get_consumption_today_summary(start, end) or {}
        except Exception:
            data['consumption'] = {}
        try:
            data['sales'] = self.api.get_sales(start, end) or []
            data['sales_total'] = sum(
                float(s.get('total', 0) or 0)
                for s in data['sales']
                if (s.get('status') or '').lower() != 'voided'
            )
        except Exception as exc:
            data['sales_error'] = exc
            data['sales_total'] = 0
        try:
            data['trend'] = self.api.get_sales_trend(start=start, end=end) or []
        except Exception as exc:
            data['trend_error'] = exc
        try:
            data['settings'] = self.api.get_settings() if hasattr(self.api, 'get_settings') else {}
        except Exception:
            data['settings'] = {}
        try:
            from desktop.utils.api_client import _db as _open_db
            link = _open_db()
            try:
                row = link.execute(
                    "SELECT value FROM system_settings WHERE key='last_local_backup_at'"
                ).fetchone()
                data['last_backup'] = row[0] if row and row[0] else ''
            finally:
                link.close()
        except Exception:
            data['last_backup'] = ''
        return data

    def _paint_dashboard(self, data):
        start = data['start']
        end = data['end']
        start_d = date.fromisoformat(start)
        end_d = date.fromisoformat(end)
        from desktop.utils.security import dashboard_locked_to_today
        from desktop.utils.shop_time import shop_today
        if dashboard_locked_to_today(self.user):
            key = 'today' if start == end == str(shop_today()) else 'day'
        else:
            key = getattr(self, '_period_key', None) or (
                self._period.current_key() if getattr(self, '_period', None) else 'today')
        try:
            from desktop.utils.shop_time import shop_today as _shop_today
            today = str(_shop_today())
        except Exception:
            today = str(date.today())
        banner = getattr(self, '_pending_banner', None)
        if banner is not None:
            pending = int(data.get('pending') or 0)
            if pending <= 0:
                banner.hide()
            else:
                banner.setText(f'{pending} request{"s" if pending != 1 else ""} waiting. Open Request Centre.')
                banner.show()
        if not is_alive(self) or not is_alive(getattr(self, '_k_sales', None)):
            return
        p     = _palette(self._is_light)
        cur   = self._currency
        span = start if start == end else f"{start} to {end}"
        self._period_span = span
        if getattr(self, '_pay_card', None):
            self._pay_card.set_title(f"By Payment | {span}")
        if getattr(self, '_top_title', None):
            self._top_title.setText(f"Top Products | {span}")
        if getattr(self, '_sales_empty', None):
            from desktop.utils.security import has_permission
            source = (self.user or {}).get('user') or self.user or {}
            if has_permission(source, 'sales.view_all'):
                self._sales_empty._title.setText(
                    'No sales today' if start == end == today else f'No sales for {span}')
                self._sales_empty._sub.setText('Start your first sale from Point of Sale')
            else:
                self._sales_empty._title.setText(f'No receipts of yours for {span}')
                self._sales_empty._sub.setText(
                    'This list is only your receipts. The shop total above counts every cashier.')

        # -- Sales KPIs ---
        today_tx = 0
        today_rev = 0.0
        today_collected = 0.0
        try:
            d = data.get('summary')
            if data.get('summary_error'):
                raise data['summary_error']
            if d:
                s = d.get('summary', {})
                today_tx = int(s.get('total_transactions', 0))
                today_rev = float(s.get('total_revenue', 0) or 0)
                today_collected = float(
                    s.get('collected_revenue', s.get('collected_from_sales', 0)) or 0)
                from desktop.utils.financials import management_view
                source = (self.user or {}).get('user') or self.user or {}
                if management_view(source.get('role') or ''):
                    self._k_sales.set_label('Total sales')
                    self._k_sales.set_value(f"{cur} {today_rev:,.2f}")
                    self._k_sales.set_sub(f"Includes credit · {today_tx}")
                    self._k_rev.set_label('Paid sales')
                    self._k_rev.set_value(f"{cur} {float(s.get('paid_sales') or 0):,.2f}")
                    self._k_rev.set_sub('Credit excluded')
                    missing_lines = int(s.get('uncosted_lines') or 0)
                    self._k_avg.set_label(
                        'Verified gross profit' if missing_lines else 'Gross profit')
                    self._k_avg.set_value(f"{cur} {float(s.get('gross_profit') or 0):,.2f}")
                    self._k_avg.set_sub(
                        s.get('profit_note') or 'Sales minus recorded cost')
                    self._k_rev.show()
                    self._k_avg.show()
                else:
                    self._k_sales.set_label('Shop sales')
                    self._k_sales.set_value(f"{cur} {today_rev:,.2f}")
                    self._k_sales.set_sub(
                        f"Shop-wide · {today_tx} receipt"
                        f"{'' if today_tx == 1 else 's'}. The list below is yours.")
                    self._k_rev.hide()
                    self._k_avg.hide()
                if start_d == end_d:
                    period_lbl = start_d.strftime('%d %b %Y')
                else:
                    period_lbl = f"{start_d.strftime('%d %b %Y')} – {end_d.strftime('%d %b %Y')}"
                if hasattr(self, '_shop_lbl'):
                    self._shop_lbl.setText(f"Showing {period_lbl}.")
                cash_c = float(s.get('cash_sales_collected') or s.get('cash_received') or 0)
                mpesa_c = float(s.get('mpesa_collected') or 0)
                card_c = float(s.get('card_collected') or 0)
                bank_c = float(s.get('bank_collected') or 0)
                other_c = float(s.get('other_collected') or 0)
                debt_c = float(s.get('debt_repayments') or 0)
                credit_out = float(s.get('new_credit') or 0)
                if hasattr(self, '_k_credit_out'):
                    self._k_credit_out.set_value(f"{cur} {credit_out:,.2f}")
                    self._k_credit_out.set_sub('in revenue, not yet cash')
                if hasattr(self, '_rev_break_lay'):
                    while self._rev_break_lay.count():
                        item = self._rev_break_lay.takeAt(0)
                        w = item.widget()
                        if w is not None:
                            w.deleteLater()
                    chips = []
                    if management_view(source.get('role') or ''):
                        chips.extend([
                            ('Cost of goods', float(s.get('cogs') or 0), p.get('text2', C['text2'])),
                            ('Sales missing a cost', float(s.get('uncosted_sales') or 0), p.get('warn', C['warn'])),
                            ('Realized profit', float(s.get('realized_gross_profit') or 0), p.get('ok', C['ok'])),
                            ('Unrealized profit', float(s.get('unrealized_gross_profit') or 0), p.get('warn', C['warn'])),
                            ('New credit', credit_out, p.get('warn', C['warn'])),
                            ('Collected', today_collected, p.get('ok', C['ok'])),
                            ('Repayments', debt_c, p.get('info', C['info'])),
                        ])
                        if s.get('expenses') is not None:
                            chips.append(('Expenses', float(s.get('expenses') or 0), p.get('text2', C['text2'])))
                        if s.get('net_operating_result') is not None:
                            chips.append(('Net result', float(s.get('net_operating_result') or 0), p.get('ok', C['ok'])))
                        from desktop.utils.security import sees_product_cost
                        if sees_product_cost(source):
                            chips.append(('Inventory cost', float(s.get('inventory_cost_value') or 0), p.get('text2', C['text2'])))
                    if hasattr(self, '_rev_break_host'):
                        self._rev_break_host.setVisible(bool(chips))
                    if not hasattr(self, '_rev_break_lay2'):
                        host2 = QWidget()
                        host2.setObjectName('dashRevBreak2')
                        lay2 = QHBoxLayout(host2)
                        lay2.setContentsMargins(4, 0, 4, 2)
                        lay2.setSpacing(8)
                        self._rev_break_host2 = host2
                        self._rev_break_lay2 = lay2
                        index = self._sticky_lay.indexOf(self._rev_break_host)
                        self._sticky_lay.insertWidget(index + 1, host2)
                    while self._rev_break_lay2.count():
                        item = self._rev_break_lay2.takeAt(0)
                        w = item.widget()
                        if w is not None:
                            w.deleteLater()
                    self._rev_break_host2.setVisible(bool(chips))
                    rows = (chips[:4], chips[4:])
                    for lay, row in ((self._rev_break_lay, rows[0]), (self._rev_break_lay2, rows[1])):
                        for label, amt, tone in row:
                            chip = QLabel(f"{label}  {cur} {amt:,.0f}")
                            chip.setStyleSheet(
                                f"color:{tone}; font-size:11px; font-weight:700; "
                                f"background:{qss_alpha(tone, 0.12)}; border:1px solid {qss_alpha(tone, 0.28)}; "
                                f"border-radius:8px; padding:5px 10px;")
                            lay.addWidget(chip)
                        lay.addStretch(1)
                elif hasattr(self, '_rev_break') and isinstance(self._rev_break, QLabel):
                    self._rev_break.setText(
                        f"Cash {cur} {cash_c:,.0f}  ·  Mobile Money {cur} {mpesa_c:,.0f}  ·  "
                        f"Card {cur} {card_c:,.0f}  ·  Bank {cur} {bank_c:,.0f}  ·  "
                        f"Debt Collections {cur} {debt_c:,.0f}  ·  "
                        f"Credit Sales (Outstanding) {cur} {credit_out:,.0f}  ·  "
                        f"Total Sales {cur} {today_rev:,.0f}"
                    )
        except Exception as e:
            log.warning(f"Dashboard KPI: {e}")

        # Yesterday comparison trends (only meaningful for Today preset)
        try:
            if data.get('yesterday_error'):
                raise data['yesterday_error']
            yd = data.get('yesterday') or {}
            ys = (yd.get('summary') or {})
            y_tx = int(ys.get('total_transactions', 0) or 0)
            y_rev = float(ys.get('total_revenue', 0) or 0)
            y_collected = float(
                ys.get('collected_revenue', ys.get('collected_from_sales', 0)) or 0)

            def _pct(cur_v, prev_v):
                if prev_v <= 0:
                    return 100.0 if cur_v > 0 else 0.0
                return ((cur_v - prev_v) / prev_v) * 100.0

            if key == 'today':
                self._k_sales.set_trend(None)
                self._k_rev.set_trend(None)
        except Exception as e:
            log.warning(f"Dashboard trends: {e}")
        # -- Low stock, or outstanding debt for a manager ---
        try:
            from desktop.utils.financials import management_view
            source = (self.user or {}).get('user') or self.user or {}
            if management_view(source.get('role') or ''):
                summary = (d.get('summary') or {}) if d else {}
                owed = float(summary.get('outstanding_debt') or 0)
                supplier_owed = float(summary.get('supplier_outstanding') or 0)
                self._k_low.set_label('Customer outstanding')
                self._k_low.set_value(f"{cur} {owed:,.2f}", p['warn'] if owed > 0 else p['ok'])
                self._k_low.set_sub(f"Supplier outstanding {cur} {supplier_owed:,.2f}")
            else:
                prods = data.get('products') or []
                low   = sum(1 for p2 in prods if float(p2.get('stock', 0)) <= float(p2.get('min_stock', 5)))
                self._k_low.set_label('Low stock')
                self._k_low.set_value(str(low), p['warn'] if low > 0 else p['ok'])
                self._k_low.set_sub('Items to restock' if low else 'All stocked')
        except Exception as e:
            log.warning(f"Dashboard low stock: {e}")

        # -- Debt KPIs ---
        try:
            from desktop.utils.financials import management_view
            source = (self.user or {}).get('user') or self.user or {}
            if not management_view(source.get('role') or ''):
                if hasattr(self, '_debt_chip_host'):
                    self._debt_chip_host.hide()
                ds = None
            else:
                if hasattr(self, '_debt_chip_host'):
                    self._debt_chip_host.show()
                if data.get('debt_error'):
                    raise data['debt_error']
                ds = data.get('debt')
            if ds:
                out  = ds.get('outstanding', {})
                col  = ds.get('today_collected', {})
                over = ds.get('overdue', {})
                cust = ds.get('customers_with_debt', 0)
                out_tot = float(out.get('total', 0) or 0)
                col_tot = float(col.get('total', 0) or 0)
                over_n = int(over.get('count', 0) or 0)
                self._k_debt_out.set_value(
                    f"{cur} {out_tot:,.2f}",
                    p['warn'] if out_tot > 0 else p['ok'])
                self._k_debt_col.set_value(f"{cur} {col_tot:,.2f}")
                self._k_customers.set_value(str(cust))
                self._k_overdue.set_value(
                    str(over_n),
                    p['err'] if over_n > 0 else p['ok'])
                # Compact debt chip strip (replaces full second KPI card row)
                if hasattr(self, '_debt_chip_lay'):
                    while self._debt_chip_lay.count():
                        item = self._debt_chip_lay.takeAt(0)
                        w = item.widget()
                        if w is not None:
                            w.deleteLater()
                    debt_chips = [
                        ('Outstanding', f"{cur} {out_tot:,.2f}",
                         p['warn'] if out_tot > 0 else p['ok'], 'debt'),
                        ('Collected', f"{cur} {col_tot:,.2f}", p['ok'], 'debt'),
                        ('Customers', str(cust), p['warn'], 'debt'),
                        ('Overdue', str(over_n),
                         p['err'] if over_n > 0 else p['ok'], 'debt'),
                    ]
                    try:
                        cs = data.get('consumption') or {}
                        lines = int(cs.get('line_count') or 0)
                        cost = float(cs.get('total_cost') or 0)
                        debt_chips.append(
                            ('Internal use', f"{lines} · {cur} {cost:,.0f}",
                             p['info'], 'consumption'))
                    except Exception:
                        pass
                    for label, val, tone, dest in debt_chips:
                        chip = QPushButton(f"{label}  {val}")
                        chip.setCursor(Qt.PointingHandCursor)
                        chip.setStyleSheet(
                            f"QPushButton {{ color:{tone}; font-size:11px; font-weight:700; "
                            f"background:{qss_alpha(tone, 0.12)}; border:1px solid {qss_alpha(tone, 0.28)}; "
                            f"border-radius:8px; padding:6px 12px; text-align:left; }}"
                            f"QPushButton:hover {{ border-color:{tone}; }}")
                        if dest == 'consumption':
                            chip.clicked.connect(self._open_consumption_report)
                        else:
                            chip.clicked.connect(lambda _=False: self.navigate.emit('debt'))
                        self._debt_chip_lay.addWidget(chip)
                    self._debt_chip_lay.addStretch(1)
        except Exception as e:
            log.warning(f"Dashboard debt KPIs: {e}")

        # -- Internal consumption today ---
        try:
            cs = data.get('consumption') or {}
            lines = int(cs.get('line_count') or 0)
            qty = float(cs.get('item_qty') or 0)
            cost = float(cs.get('total_cost') or 0)
            # Prefer item count (lines); show qty in sub when useful
            from desktop.utils.quantities import format_quantity
            shown_qty = format_quantity(qty)
            self._k_cons.set_value(str(lines if lines else shown_qty))
            self._k_cons.set_sub(f"{cur} {cost:,.0f} used in range")
        except Exception as e:
            log.warning(f"Dashboard consumption KPI: {e}")

        # -- Recent sales table ---
        try:
            if data.get('sales_error'):
                raise data['sales_error']
            sales = data.get('sales') or []
            from desktop.utils.security import has_permission
            source = (self.user or {}).get('user') or self.user or {}
            own_list = not has_permission(source, 'sales.view_all')
            if own_list:
                uid = int(source.get('id') or 0)
                sales = [
                    row for row in sales
                    if int(row.get('cashier_id') or 0) == uid
                ]
            shown = sales[:500]
            self._tbl.setUpdatesEnabled(False)
            try:
                self._fill_recent_sales(shown, start, end, cur, p)
            finally:
                self._tbl.setUpdatesEnabled(True)

            n = len(sales)
            has = n > 0
            self._tbl.setVisible(has)
            if getattr(self, '_sales_empty', None):
                self._sales_empty.setVisible(not has)
            span = start if start == end else f"{start} to {end}"
            extra = ''
            if n > len(shown):
                extra = f" | showing {len(shown)} of {n}"
            if getattr(self, '_sales_title', None):
                self._sales_title.setText(
                    f'Your receipts · {n}' if own_list else 'Recent Sales')
            if own_list:
                self._tbl_footer.setText(
                    f"  {n} of your receipts · {span}. "
                    f"The shop card counts every cashier.")
            else:
                self._tbl_footer.setText(
                    f"  {n} transaction{'s' if n != 1 else ''} · {span}{extra}" +
                    (f" | Total: {cur} {float(data.get('sales_total') or 0):,.2f}" if n > 0 else ''))
            self._on_sale_selected()

            # Activity feed from recent sales
            self._refresh_activity(sales[:5], cur)
        except Exception as e:
            log.warning(f"Dashboard sales table: {e}")

        # -- Top products ---
        try:
            d = data.get('summary')
            top = (d.get('top_products') or [])[:5] if d else []
            self._top_data = top
            self._reload_top_products()
        except Exception as e:
            log.warning(f"Dashboard top products: {e}")

        # -- Charts (7-day trend + payment mix) ---
        try:
            if data.get('trend_error'):
                raise data['trend_error']
            trend = data.get('trend') or []
            self._trend_chart.set_data(
                [t.get('revenue', 0) for t in trend],
                [t.get('label', '') for t in trend],
            )
            total_7 = sum(float(t.get('revenue') or 0) for t in trend)
            self._trend_card.set_title(
                f"Sales | {start} to {end} | {cur} {total_7:,.0f}")
        except Exception as e:
            log.warning(f"Dashboard sales trend: {e}")

        try:
            from desktop.utils.payment_tenders import collection_by_method
            sales_for_pay = [
                s for s in (data.get('sales') or [])
                if (s.get('status') or 'completed') != 'voided'
            ]
            from desktop.utils.financials import management_view
            pay_source = (self.user or {}).get('user') or self.user or {}
            show_pay = management_view(pay_source.get('role') or '')
            if hasattr(self, '_pay_card'):
                self._pay_card.setVisible(show_pay)
            self._pay_chart.set_data([
                {'label': row['method'], 'value': row['collected']}
                for row in collection_by_method(sales_for_pay)
                if float(row.get('collected') or 0) > 0.009
            ] if show_pay else [])
            self._pay_card.set_title(f"Money collected | {span}")
        except Exception as e:
            log.warning(f"Dashboard payment chart: {e}")

        # -- Live operational alerts ---
        try:
            low_n = 0
            try:
                prods = data.get('products') or []
                low_n = sum(
                    1 for p2 in prods
                    if float(p2.get('stock', 0)) <= float(p2.get('min_stock', 5))
                )
            except Exception:
                low_n = 0
            overdue_n = 0
            outstanding = 0.0
            try:
                ds = data.get('debt_all') or {}
                overdue_n = int((ds.get('overdue') or {}).get('count', 0) or 0)
                outstanding = float((ds.get('outstanding') or {}).get('total', 0) or 0)
            except Exception:
                pass
            self._refresh_ops_alerts(
                low_stock=low_n, overdue=overdue_n, outstanding=outstanding, currency=cur)
        except Exception as e:
            log.warning(f"Dashboard ops alerts: {e}")

        # -- System status ---
        p2 = _palette(self._is_light)
        from datetime import datetime as _dt
        now_s = _dt.now().strftime('%H:%M')
        printer_text, printer_ok = printer_status_label(
            data.get('settings') or {})
        last_backup = data.get('last_backup') or ''
        backup_text, backup_ok = backup_status_label(last_backup)
        for lbl, text, color in (
            (self._st_db, 'OK | ' + now_s, p2['ok']),
            (self._st_api, 'Online | <40ms', p2['ok']),
            (self._st_prn, printer_text, p2['ok'] if printer_ok else p2['warn']),
            (self._st_net, 'Online', p2['ok']),
            (self._st_lic, 'Active', p2['ok']),
            (self._st_bak, backup_text, p2['ok'] if backup_ok else p2['warn']),
        ):
            lbl.setText(text)
            lbl.setStyleSheet(
                f"color:{color}; font-size:13px; font-weight:600; "
                f"background:transparent; border:none;")
        self._st_sync.setText(str(date.today()))
        try:
            from desktop.main import APP_VERSION
            self._st_ver.setText(f"v{APP_VERSION}")
        except Exception:
            pass

    def _fill_recent_sales(self, shown, start, end, cur, p):
        self._tbl.setRowCount(len(shown))
        for i, s in enumerate(shown):
            status = (s.get('status') or 'completed').lower()
            voided = status == 'voided'
            self._tbl.setItem(i, 0, tbl_item(s.get('receipt_number', '')))
            t = (s.get('created_at', '') or '')
            if start == end:
                when = t[11:16] if len(t) > 11 else t
            else:
                when = (t[:16].replace('T', ' ') if len(t) >= 16 else t)
            self._tbl.setItem(i, 1, tbl_item(when))
            self._tbl.setItem(i, 2, tbl_item(s.get('cashier_name', '')))
            total_col = p['muted'] if voided else p['ok']
            self._tbl.setItem(i, 3, tbl_right(
                f"{cur} {float(s.get('total', 0)):,.2f}", total_col))
            st_label = 'x Voided' if voided else '+ Done'
            st_color = p['err'] if voided else p['ok']
            self._tbl.setItem(i, 4, tbl_center(st_label, st_color))

    def _refresh_activity(self, sales, cur):
        lay = getattr(self, '_act_list', None)
        if lay is None:
            return
        while lay.count():
            item = lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        p = _palette()
        if not sales:
            empty = EmptyState('notes', 'No recent activity', 'Sales and system events appear here')
            lay.addWidget(empty)
            return
        for s in sales:
            who = s.get('cashier_name') or 'Cashier'
            rcpt = s.get('receipt_number') or ''
            total = float(s.get('total', 0) or 0)
            row = QLabel(f"+  {who} completed Sale {rcpt} | {cur} {total:,.0f}")
            row.setWordWrap(True)
            row.setStyleSheet(
                f"color:{p['text2']}; font-size:12px; background:transparent; border:none;")
            lay.addWidget(row)
        last_backup = ''
        try:
            from desktop.utils.api_client import _db as _open_db
            link = _open_db()
            try:
                row = link.execute(
                    "SELECT value FROM system_settings WHERE key='last_local_backup_at'"
                ).fetchone()
                last_backup = row[0] if row and row[0] else ''
            finally:
                link.close()
        except Exception:
            last_backup = ''
        if backup_status_label(last_backup)[1]:
            bak = QLabel('+  Database ready | Backup OK')
        else:
            bak = QLabel('+  Database ready | No successful backup yet')
        bak.setStyleSheet(
            f"color:{p['text2']}; font-size:12px; background:transparent; border:none;")
        lay.addWidget(bak)

    def _reload_top_products(self):
        # Clear existing bar rows
        while self._top_container.count():
            item = self._top_container.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        top = getattr(self, '_top_data', [])
        p   = _palette(self._is_light)
        cur = self._currency

        if not top:
            span = getattr(self, '_period_span', 'today')
            empty = EmptyState('box', f'No sales for {span}', 'Top products appear after a completed sale')
            self._no_top = empty
            self._top_container.addWidget(empty)
            return

        accents = [p['gold'], p['ok'], p['info'], p['warn'], p['err']]
        max_rev = max((float(t.get('revenue', 0)) for t in top), default=1)
        for i, t in enumerate(top):
            rev = float(t.get('revenue', 0))
            pct = int(rev / max_rev * 100) if max_rev > 0 else 0
            name = (t.get('product_name') or '').strip()
            val_str = f"{cur} {rev:,.0f}"
            bar = _BarRow(name, val_str, pct, accents[i % len(accents)], self._is_light)
            self._top_container.addWidget(bar)

    # -- Void helpers ---

    def _on_sale_selected(self):
        # Void stays enabled so users can always discover it (no selection - enter receipt).
        if self._void_btn:
            self._void_btn.setEnabled(True)

    def _selected_receipt(self):
        row = self._tbl.currentRow()
        if row < 0:
            return ''
        item = self._tbl.item(row, 0)
        return item.text().strip() if item else ''

    def _void_sale_prompt(self):
        if prompt_void_sale(self.api, self):
            self._load()

    def _void_sale_action(self):
        """Void selected sale, or open blank receipt dialog if none selected."""
        receipt = self._selected_receipt()
        if prompt_void_sale(self.api, self, receipt_prefill=receipt):
            ToastNotification.show_toast(self, 'Void request sent', tone='warn')
            self._load()

    def _void_selected_sale(self):
        self._void_sale_action()

    def _on_sale_double_click(self, row, _col):
        """Full receipt detail (line items) with Edit / Void for permitted roles."""
        if row < 0:
            return
        receipt = ''
        item = self._tbl.item(row, 0)
        if item:
            receipt = item.text().strip()
        if not receipt:
            return
        from desktop.dialogs.receipt_detail_dialog import open_receipt_detail
        cur = 'KES'
        try:
            cur = (self.api.get_setting('currency_symbol') if hasattr(self.api, 'get_setting')
                   else None) or getattr(self, '_currency', None) or 'KES'
        except Exception:
            cur = getattr(self, '_currency', 'KES') or 'KES'
        if open_receipt_detail(
            self.api, self, receipt=receipt, currency=cur, user=self.user,
        ):
            ToastNotification.show_toast(self, 'Sale updated', tone='ok')
            self._load()
