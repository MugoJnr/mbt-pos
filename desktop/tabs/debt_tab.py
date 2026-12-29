"""
MBT POS ? Debt Management Tab
MugoByte Technologies | mugobyte.com

Full part-payment / credit-sale / debt-collection system:
? Customer management
? Invoice creation (credit sale, part payment)
? Debt collection with installments
? Payment receipts
? Aging report
? Customer ledger
? Export
"""
import logging
from datetime import date
from PyQt5.QtWidgets import *
from PyQt5.QtCore    import *
from PyQt5.QtGui     import *
from desktop.utils.theme   import C, qss_alpha, apply_themed_dialog
from desktop.utils.widgets import (
    KPICard, Card, H2, H3, Caption, PrimaryBtn, SecondaryBtn, DangerBtn,
    SearchBar, make_table, tbl_item, tbl_right, tbl_center, page_layout,
    lovable_tab_qss, GhostBtn, Badge, wrap_table_card, align_header_right,
)
from desktop.utils.ui_polish import EmptyState
from desktop.utils.option_lists import (
    DEBT_PAYMENT_METHODS, CUSTOMER_TYPES, INVOICE_STATUSES,
)
from desktop.utils.select_controls import Select, SearchableSelect
from desktop.utils.security import has_permission
from desktop.utils.money_text import parse_typed_amount

_log = logging.getLogger(__name__)


# ?????????????????????????????????????????????????????????????????????????????
# Helpers
# ?????????????????????????????????????????????????????????????????????????????

def _fmt(n, cur='KES'):
    try:
        return f"{cur} {float(n):,.2f}"
    except Exception:
        return f"{cur} 0.00"


def _due_display(inv) -> str:
    """Human due date; fall back to sale_date + 30d when DB due_date is null."""
    due = (inv.get('due_date') or '').strip()
    if due:
        return due[:10]
    base = (inv.get('sale_date') or inv.get('created_at') or '')[:10]
    if not base:
        return '\u2014'
    try:
        d = date.fromisoformat(base)
        from datetime import timedelta
        return (d + timedelta(days=30)).isoformat()
    except Exception:
        return '\u2014'


def _cell_tip(item, text: str):
    if item is not None and text:
        item.setToolTip(str(text))
    return item


def _status_color(s):
    return {
        'pending':   C['warn'],
        'partial':   C['info'],
        'paid':      C['ok'],
        'overdue':   C['err'],
        'cancelled': C['muted'],
    }.get(s, C['text2'])


def _status_label(s):
    return {
        'pending':   'Pending',
        'partial':   'Partial',
        'paid':      'Paid',
        'overdue':   'Overdue',
        'cancelled': 'Cancelled',
    }.get(s, s.title())


# ?????????????????????????????????????????????????????????????????????????????
# Main Tab
# ?????????????????????????????????????????????????????????????????????????????

class DebtTab(QWidget):
    def __init__(self, api, user, db_path, config_getter):
        super().__init__()
        self.api            = api
        self.user           = user
        self.db_path        = db_path
        self.config_getter  = config_getter
        self._currency      = 'KES'
        self._build()

    def _role(self):
        return (self.user.get('user') or self.user).get('role', 'cashier')

    def _cfg(self):
        try:
            return self.config_getter() or {}
        except Exception:
            return {}

    def _build(self):
        lay, _ = page_layout(self, margins=(0, 0, 0, 0), spacing=0)

        # Lovable segmented gold pill tabs
        self._tabs = QTabWidget()
        self._tabs.setDocumentMode(True)
        self._tabs.setProperty('mbtLovableTabs', True)
        self._tabs.setStyleSheet(lovable_tab_qss())

        self._overview_tab    = _OverviewTab(self)
        self._invoices_tab    = _InvoicesTab(self)
        self._customers_tab   = _CustomersTab(self)
        self._payments_tab    = _PaymentsTab(self)
        self._aging_tab       = _AgingTab(self)

        self._tabs.addTab(self._overview_tab,  'Overview')
        self._tabs.addTab(self._invoices_tab,  'Invoices')
        self._tabs.addTab(self._customers_tab, 'Customers')
        self._tabs.addTab(self._payments_tab,  'Payments')
        self._tabs.addTab(self._aging_tab,     'Aging Report')
        if has_permission(self.user, 'debt.view'):
            from desktop.tabs.supplier_debt_panel import SupplierDebtPanel
            self._supplier_tab = SupplierDebtPanel(self)
            self._tabs.addTab(self._supplier_tab, 'Supplier debts')

        self._tabs.currentChanged.connect(self._on_tab_change)
        lay.addWidget(self._tabs)

    def _on_tab_change(self, idx):
        w = self._tabs.widget(idx)
        if hasattr(w, 'refresh'):
            try:
                w.refresh()
            except Exception as e:
                _log.warning(f"DebtTab sub-refresh: {e}")

    def on_show(self):
        self._currency = self._cfg().get('currency_symbol', 'KES') or 'KES'
        self._overview_tab.refresh()

    def refresh(self):
        self.on_show()

    def _export_debt(self):
        """Export debt invoices, aging, and payments via shared formatter."""
        try:
            from backend.report_export_service import export_debt_report
            cfg = self._cfg() or {}
            shop = cfg.get('shop_name', 'My Shop')
            cur = cfg.get('currency_symbol', 'KES') or 'KES'
            user = self.user.get('user') or self.user
            who = user.get('full_name') or user.get('username') or 'admin'
            invoices = self.api.get_debt_invoices() or []
            payments = self.api.get_debt_payments() or []
            aging = self.api.get_aging_report() or {}
            summary = self.api.get_debt_summary() or {}
            path = export_debt_report(
                invoices=invoices,
                payments=payments,
                aging=aging,
                summary=summary,
                shop_name=shop,
                currency=cur,
                generated_by=who,
                filters='All open invoices - full payment history',
                period=f"As at {date.today().isoformat()}",
            )
            QMessageBox.information(
                self, 'Exported',
                f'Debt report saved:\n{path}\n\n'
                f'Sheets: Debt Invoices  - Aging  - Payments')
            try:
                import os
                os.startfile(path)
            except Exception:
                pass
        except Exception as e:
            _log.error('Debt export failed: %s', e, exc_info=True)
            QMessageBox.critical(self, 'Export Failed', str(e))


# ?????????????????????????????????????????????????????????????????????????????
# Overview sub-tab
# ?????????????????????????????????????????????????????????????????????????????

class _OverviewTab(QWidget):
    def __init__(self, parent_tab: DebtTab):
        super().__init__()
        self.p = parent_tab
        self._build()

    def _build(self):
        lay, _ = page_layout(self)

        # Header row
        hrow = QHBoxLayout()
        hrow.addWidget(H2('Debt Overview'))
        hrow.addStretch()
        exp_btn = SecondaryBtn('Export Excel', 40)
        exp_btn.setToolTip('Export invoices, aging bands, and payments to Excel')
        exp_btn.clicked.connect(self.p._export_debt)
        hrow.addWidget(exp_btn)
        col_btn = PrimaryBtn('+ Collect Payment', 40)
        col_btn.clicked.connect(lambda: self.p._invoices_tab._collect_payment_dialog())
        hrow.addWidget(col_btn)
        # Debts must originate from a completed POS sale ? no orphan create
        pos_hint = SecondaryBtn('Credit via POS', 40)
        pos_hint.setToolTip(
            'Create credit / part-payment sales on the POS tab. '
            'Debts cannot be created here without a sale.')
        pos_hint.clicked.connect(self._hint_use_pos)
        hrow.addWidget(pos_hint)
        lay.addLayout(hrow)

        # KPI row ? use em-dash placeholders (never leave literal "?")
        kr = QHBoxLayout(); kr.setSpacing(16)
        self._k_out   = KPICard('Outstanding Debt', '—',  'open invoices',    C['warn'], icon='debt')
        self._k_over  = KPICard('Overdue',          '—',  'past due date',    C['err'], icon='alert')
        self._k_col   = KPICard("Collected Today",  '—',  'payments today',   C['ok'], icon='collected')
        self._k_cust  = KPICard('Customers w/ Debt','0',  'active accounts',  C['warn'], icon='customers')
        for k in (self._k_out, self._k_over, self._k_col, self._k_cust):
            kr.addWidget(k)
        lay.addLayout(kr)

        # Body
        body = QHBoxLayout(); body.setSpacing(20)

        # Top debtors — hug content (no tall empty header zone)
        td = Card(); tdl = td.layout_v((14, 10, 14, 10), 4)
        tdl.addWidget(H3('Largest Debtors'))
        self._debtors_box = QWidget()
        self._debtors_lay = QVBoxLayout(self._debtors_box)
        self._debtors_lay.setContentsMargins(0, 0, 0, 0)
        self._debtors_lay.setSpacing(0)
        tdl.addWidget(self._debtors_box)
        self._debtors_empty = EmptyState(
            'debt', 'No outstanding debtors', 'Credit balances will appear here')
        self._debtors_empty.hide()
        tdl.addWidget(self._debtors_empty)
        tdl.addStretch(0)
        td.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        body.addWidget(td, 3)

        # Recent activity — match debtor card rhythm
        ra = Card(); ral = ra.layout_v((14, 10, 14, 10), 4)
        ral.addWidget(H3('Recent Payments'))
        self._recent_box = QWidget()
        self._recent_lay = QVBoxLayout(self._recent_box)
        self._recent_lay.setContentsMargins(0, 0, 0, 0)
        self._recent_lay.setSpacing(0)
        ral.addWidget(self._recent_box)
        self._recent_empty = EmptyState(
            'collected', 'No payments yet today', 'Collections will show up as they come in')
        self._recent_empty.hide()
        ral.addWidget(self._recent_empty)
        ra.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        body.addWidget(ra, 4)

        lay.addLayout(body)

        # Overdue list
        od = Card(); odl = od.layout_v((20, 16, 20, 16), 12)
        odl.addWidget(H3('Overdue Accounts'))
        self._overdue_tbl = make_table(
            ['Invoice', 'Customer', 'Phone', 'Balance', 'Due Date', 'Days Overdue'],
            stretch_col=1, row_height=38)
        for ci, w in [(0, 130), (2, 110), (3, 120), (4, 100), (5, 130)]:
            self._overdue_tbl.setColumnWidth(ci, w)
        align_header_right(self._overdue_tbl, 3)
        self._overdue_tbl.setMinimumHeight(180)
        odl.addWidget(self._overdue_tbl)
        self._overdue_empty = EmptyState(
            'alert', 'No overdue accounts', 'All balances are current')
        self._overdue_empty.hide()
        odl.addWidget(self._overdue_empty)
        lay.addWidget(od)

    @staticmethod
    def _hug_table(tbl, max_h=220, row_h=38):
        """Shrink table height to content so headers don't float over empty space."""
        try:
            n = max(1, tbl.rowCount())
            hdr = tbl.horizontalHeader().height() if tbl.horizontalHeader() else 28
            h = hdr + n * row_h + 6
            tbl.setFixedHeight(min(max_h, max(72, h)))
        except Exception:
            pass

    def _hint_use_pos(self):
        QMessageBox.information(
            self, 'Credit Sales via POS',
            'Credit and part-payment sales are created on the POS tab.\n\n'
            '1. Add items to the cart\n'
            '2. Choose Sale options: On account, or Part pay (Cash / M-Pesa / Split)\n'
            '3. Select or create a customer (stay on POS)\n'
            '4. Complete checkout — debt is linked to the sale automatically\n\n'
            'Debt Management is for collecting payments and viewing history only.')

    def refresh(self):
        cur = self.p._currency
        try:
            s = self.p.api.get_debt_summary()

            out   = s.get('outstanding', {})
            over  = s.get('overdue', {})
            today = s.get('today_collected', {})

            self._k_out.set_value(_fmt(out.get('total', 0), cur),
                                  C['warn'] if out.get('total', 0) > 0 else C['ok'])
            self._k_over.set_value(_fmt(over.get('total', 0), cur),
                                   C['err'] if over.get('total', 0) > 0 else C['ok'])
            self._k_col.set_value(_fmt(today.get('total', 0), cur))
            self._k_cust.set_value(str(s.get('customers_with_debt', 0)))

            # Top debtors
            while self._debtors_lay.count():
                it = self._debtors_lay.takeAt(0)
                w = it.widget()
                if w:
                    w.deleteLater()
            debtors = s.get('top_debtors', []) or []
            for d in debtors[:6]:
                row = QWidget()
                hl = QHBoxLayout(row)
                hl.setContentsMargins(2, 5, 2, 5)
                hl.setSpacing(8)
                name = QLabel(d.get('customer_name', '') or '—')
                name.setStyleSheet(
                    f"color:{C['text']}; font-size:13px; font-weight:600; background:transparent;")
                name.setToolTip(name.text())
                amt = QLabel(_fmt(d.get('total_balance', 0), cur))
                amt.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                amt.setStyleSheet(
                    f"color:{C['warn']}; font-size:13px; font-weight:800; background:transparent;")
                hl.addWidget(name, 1)
                hl.addWidget(amt, 0)
                self._debtors_lay.addWidget(row)
            has_d = len(debtors) > 0
            self._debtors_box.setVisible(has_d)
            self._debtors_empty.setVisible(not has_d)
        except Exception as e:
            _log.warning(f"Debt overview KPI: {e}")

        try:
            payments = self.p.api.get_debt_payments() or []
            while self._recent_lay.count():
                it = self._recent_lay.takeAt(0)
                w = it.widget()
                if w:
                    w.deleteLater()
            for p in payments[:6]:
                row = QWidget()
                hl = QHBoxLayout(row)
                hl.setContentsMargins(2, 5, 2, 5)
                hl.setSpacing(8)
                left = QVBoxLayout(); left.setSpacing(1); left.setContentsMargins(0, 0, 0, 0)
                cust = QLabel(p.get('customer_name', '') or '—')
                cust.setStyleSheet(
                    f"color:{C['text']}; font-size:13px; font-weight:600; background:transparent;")
                meta = QLabel(
                    f"{p.get('payment_receipt', '') or ''} · {(p.get('created_at', '') or '')[:16]}")
                meta.setStyleSheet(
                    f"color:{C['text2']}; font-size:11px; background:transparent;")
                left.addWidget(cust); left.addWidget(meta)
                amt = QLabel(_fmt(p.get('amount', 0), cur))
                amt.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                amt.setStyleSheet(
                    f"color:{C['ok']}; font-size:13px; font-weight:800; background:transparent;")
                hl.addLayout(left, 1)
                hl.addWidget(amt, 0)
                self._recent_lay.addWidget(row)
            has_p = len(payments) > 0
            self._recent_box.setVisible(has_p)
            self._recent_empty.setVisible(not has_p)
        except Exception as e:
            _log.warning(f"Debt overview recent payments: {e}")

        try:
            overdue = self.p.api.get_overdue_invoices() or []
            self._overdue_tbl.setRowCount(0)
            for i, inv in enumerate(overdue):
                self._overdue_tbl.insertRow(i)
                due = inv.get('due_date', '') or ''
                try:
                    delta = (date.today() - date.fromisoformat(due)).days if due else 0
                except Exception:
                    delta = 0
                self._overdue_tbl.setItem(i, 0, tbl_item(inv.get('invoice_number', '')))
                self._overdue_tbl.setItem(i, 1, tbl_item(inv.get('customer_name', '')))
                self._overdue_tbl.setItem(i, 2, tbl_item(inv.get('customer_phone', '') or ''))
                bal_item = tbl_right(_fmt(inv.get('balance', 0), cur), C['err'])
                self._overdue_tbl.setItem(i, 3, bal_item)
                self._overdue_tbl.setItem(i, 4, tbl_center(due))
                days_item = tbl_center(f"{delta}d", C['err'] if delta > 0 else C['warn'])
                self._overdue_tbl.setItem(i, 5, days_item)
            has = len(overdue) > 0
            self._overdue_tbl.setVisible(has)
            if getattr(self, '_overdue_empty', None):
                self._overdue_empty.setVisible(not has)
        except Exception as e:
            _log.warning(f"Debt overview overdue: {e}")
            if getattr(self, '_overdue_empty', None):
                self._overdue_empty.setVisible(True)
                self._overdue_tbl.setVisible(False)


# ?????????????????????????????????????????????????????????????????????????????
# Invoices sub-tab
# ?????????????????????????????????????????????????????????????????????????????

class _InvoicesTab(QWidget):
    def __init__(self, parent_tab: DebtTab):
        super().__init__()
        self.p = parent_tab
        self._invoices = []
        self._build()

    def _build(self):
        lay, _ = page_layout(self)

        # Toolbar
        tb = QHBoxLayout(); tb.setSpacing(10)
        self._search = SearchBar('Search by customer, invoice, phone?')
        self._search.textChanged.connect(self._filter)
        tb.addWidget(self._search, 1)

        self._status_filter = Select()
        self._status_filter.set_items(
            [('All Statuses', '')] + [(s, s.lower()) for s in INVOICE_STATUSES])
        self._status_filter.setMinimumHeight(40)
        self._status_filter.currentTextChanged.connect(self._filter)
        tb.addWidget(self._status_filter)

        self._date_from = QDateEdit()
        self._date_from.setDate(QDate.currentDate().addDays(-30))
        self._date_from.setCalendarPopup(True)
        self._date_from.setMinimumHeight(40)
        self._date_from.dateChanged.connect(self.refresh)
        tb.addWidget(QLabel('From')); tb.addWidget(self._date_from)

        self._date_to = QDateEdit()
        self._date_to.setDate(QDate.currentDate())
        self._date_to.setCalendarPopup(True)
        self._date_to.setMinimumHeight(40)
        self._date_to.dateChanged.connect(self.refresh)
        tb.addWidget(QLabel('To')); tb.addWidget(self._date_to)

        new_btn = SecondaryBtn('Credit via POS ?', 42)
        new_btn.setToolTip(
            'Debts must link to a completed POS sale. '
            'Use Credit Sale / Part Payment on the POS tab.')
        new_btn.clicked.connect(self._blocked_orphan_create)
        tb.addWidget(new_btn)

        ref_btn = SecondaryBtn('?', 42)
        ref_btn.clicked.connect(self.refresh)
        tb.addWidget(ref_btn)
        lay.addLayout(tb)

        # Table: Invoice, Customer, Sale Date, Original, Paid, Balance, Status, Due, Actions
        self._tbl = make_table(
            ['Invoice', 'Customer', 'Sale Date', 'Original', 'Paid', 'Balance',
             'Status', 'Due Date', 'Actions'],
            stretch_col=1, row_height=52)
        for ci, w in [(0, 140), (2, 130), (3, 110), (4, 110), (5, 110),
                      (6, 110), (7, 110), (8, 460)]:
            self._tbl.setColumnWidth(ci, w)
        self._tbl.horizontalHeader().setMinimumSectionSize(72)
        self._tbl.cellClicked.connect(self._on_row_clicked)
        lay.addWidget(self._tbl)

        self._stats = Caption('')
        lay.addWidget(self._stats)

    def refresh(self):
        try:
            start = self._date_from.date().toString('yyyy-MM-dd')
            end   = self._date_to.date().toString('yyyy-MM-dd')
            self._invoices = self.p.api.get_debt_invoices(start=start, end=end) or []
        except Exception as e:
            _log.warning(f"Invoice refresh: {e}")
            self._invoices = []
        self._filter()

    def _filter(self):
        q = self._search.text().lower()
        sf = (self._status_filter.current_value() or '').lower()
        filtered = []
        for inv in self._invoices:
            if sf and inv.get('status', '') != sf:
                continue
            if q and not any(q in str(inv.get(k, '')).lower()
                             for k in ('invoice_number', 'customer_name', 'customer_phone', 'receipt_number')):
                continue
            filtered.append(inv)
        self._populate(filtered)

    def _populate(self, invs):
        cur = self.p._currency
        self._tbl.setRowCount(0)
        total_balance = 0.0
        for i, inv in enumerate(invs):
            self._tbl.insertRow(i)
            bal = float(inv.get('balance', 0))
            total_balance += bal
            status = inv.get('status', 'pending')

            due = inv.get('due_date', '') or ''
            due_disp = _due_display(inv)
            if status not in ('paid', 'cancelled') and due:
                try:
                    if date.fromisoformat(due[:10]) < date.today():
                        status = 'overdue'
                except Exception:
                    pass
            elif status not in ('paid', 'cancelled') and due_disp not in ('', '\u2014', '?'):
                try:
                    if date.fromisoformat(due_disp) < date.today():
                        status = 'overdue'
                except Exception:
                    pass

            sale_date = (inv.get('sale_date') or inv.get('created_at') or '')[:16] or '\u2014'
            inv_num = inv.get('invoice_number', '') or ''
            cust_name = inv.get('customer_name', '') or ''
            self._tbl.setItem(i, 0, _cell_tip(tbl_item(inv_num), inv_num))
            self._tbl.setItem(i, 1, _cell_tip(tbl_item(cust_name), cust_name))
            self._tbl.setItem(i, 2, tbl_center(sale_date))
            self._tbl.setItem(i, 3, tbl_right(_fmt(inv.get('total_amount', 0), cur)))
            self._tbl.setItem(i, 4, tbl_right(_fmt(inv.get('amount_paid', 0), cur), C['ok']))
            self._tbl.setItem(i, 5, tbl_right(_fmt(bal, cur),
                                              C['err'] if bal > 0 else C['ok']))
            status_txt = _status_label(status)
            s_item = tbl_center(status_txt, _status_color(status))
            _cell_tip(s_item, status_txt)
            self._tbl.setItem(i, 6, s_item)
            due_item = tbl_center(due_disp)
            _cell_tip(due_item, due_disp if due_disp not in ('\u2014', '?') else 'No due date set')
            self._tbl.setItem(i, 7, due_item)
            # Store invoice id on first column for row click
            self._tbl.item(i, 0).setData(Qt.UserRole, inv.get('id'))
            self._tbl.item(i, 0).setData(Qt.UserRole + 1, inv.get('sale_id'))
            self._tbl.item(i, 0).setData(Qt.UserRole + 2, inv.get('receipt_number'))

            # Actions
            cell = QWidget(); cell.setStyleSheet('background:transparent;')
            cell.setMinimumWidth(440)
            cl   = QHBoxLayout(cell); cl.setContentsMargins(4, 2, 4, 2); cl.setSpacing(6)

            if status not in ('paid', 'cancelled'):
                pay_btn = QPushButton('Collect')
                pay_btn.setMinimumHeight(40)
                pay_btn.setMinimumWidth(78)
                pay_btn.setCursor(Qt.PointingHandCursor)
                pay_btn.setToolTip('Collect payment on this invoice')
                pay_btn.setStyleSheet(
                    f"QPushButton{{background:{qss_alpha(C['ok'], 0.13)};color:{C['ok']};"
                    f"border:1px solid {qss_alpha(C['ok'], 0.40)};border-radius:6px;"
                    f"font-size:12px;font-weight:700;padding:4px 12px;}}"
                    f"QPushButton:hover{{background:{C['ok']};color:#fff;}}")
                pay_btn.clicked.connect(
                    lambda _, inv_id=inv['id'], inv_num=inv.get('invoice_number',''),
                    cname=inv.get('customer_name',''), b=bal:
                    self._collect_payment_dialog(inv_id, inv_num, cname, b))
                cl.addWidget(pay_btn)

            view_btn = QPushButton('History')
            view_btn.setMinimumHeight(40)
            view_btn.setMinimumWidth(78)
            view_btn.setCursor(Qt.PointingHandCursor)
            view_btn.setToolTip('View payment history')
            view_btn.setStyleSheet(
                f"QPushButton{{background:{qss_alpha(C['info'], 0.13)};color:{C['info']};"
                f"border:1px solid {qss_alpha(C['info'], 0.40)};border-radius:6px;"
                f"font-size:12px;font-weight:700;padding:4px 12px;}}"
                f"QPushButton:hover{{background:{C['info']};color:#fff;}}")
            view_btn.clicked.connect(
                lambda _, inv_id=inv['id']: self._view_history(inv_id))
            cl.addWidget(view_btn)
            from desktop.utils.security import has_permission as _has_permission
            if _has_permission(self.p.user, 'debt.cancel'):
                resolve_btn = QPushButton('Resolve')
                resolve_btn.setMinimumHeight(40)
                resolve_btn.setMinimumWidth(78)
                resolve_btn.setCursor(Qt.PointingHandCursor)
                resolve_btn.setToolTip('Reverse a repayment. The sale stays.')
                resolve_btn.clicked.connect(
                    lambda _, inv_id=inv['id']: self._resolve(inv_id))
                cl.addWidget(resolve_btn)

            # Delete / write-off for open debts with remaining balance (superadmin + PIN)
            bal_amt = float(inv.get('balance') or 0)
            paid_amt = float(inv.get('amount_paid') or 0)
            if (status not in ('paid', 'cancelled', 'written_off')
                    and bal_amt > 0.009
                    and self._can_delete_debt()):
                del_btn = QPushButton('Write Off' if paid_amt > 0.009 else 'Delete')
                del_btn.setMinimumHeight(40)
                del_btn.setMinimumWidth(70)
                del_btn.setCursor(Qt.PointingHandCursor)
                del_btn.setToolTip(
                    'Write off remaining balance (payments kept, no restock)'
                    if paid_amt > 0.009 else
                    'Delete unpaid debt and restock linked sale items'
                )
                del_btn.setStyleSheet(
                    f"QPushButton{{background:{qss_alpha(C['err'], 0.13)};color:{C['err']};"
                    f"border:1px solid {qss_alpha(C['err'], 0.40)};border-radius:6px;"
                    f"font-size:12px;font-weight:700;padding:4px 10px;}}"
                    f"QPushButton:hover{{background:{C['err']};color:#fff;}}")
                del_btn.clicked.connect(
                    lambda _, inv_row=inv: self._delete_debt(inv_row))
                cl.addWidget(del_btn)

            cl.addStretch()
            self._tbl.setCellWidget(i, 8, cell)

        n_out = sum(1 for inv in invs if inv.get('status') not in ('paid', 'cancelled'))
        self._stats.setText(
            f"  {len(invs)} invoices  ?  "
            f"{n_out} outstanding  ?  "
            f"Total balance: {_fmt(total_balance, cur)}"
            f"  ?  Click a row to open the original sale")

    def _blocked_orphan_create(self):
        QMessageBox.information(
            self, 'No Orphan Debts',
            'Debts must be created from a completed POS credit / part-payment sale.\n\n'
            'Go to POS — choose On account or Part pay — complete checkout.\n'
            'The debt is linked automatically to the sale invoice.')

    def _on_row_clicked(self, row, _col):
        item = self._tbl.item(row, 0)
        if not item:
            return
        inv_id = item.data(Qt.UserRole)
        sale_id = item.data(Qt.UserRole + 1)
        receipt = item.data(Qt.UserRole + 2) or ''
        if sale_id:
            dlg = _SaleDebtDetailDialog(self.p, sale_id=sale_id, invoice_id=inv_id)
            if dlg.exec_() == QDialog.Accepted:
                self.refresh()
                try:
                    self.p._overview_tab.refresh()
                except Exception:
                    pass
        elif inv_id:
            self._view_history(inv_id)
        else:
            QMessageBox.warning(
                self, 'No Linked Sale',
                f'This debt has no linked sale ({receipt or "no receipt"}). '
                'Orphan debts cannot be paid ? use POS for new credit sales.')

    def _new_invoice_dialog(self):
        # Legacy entry point ? blocked to prevent orphan debts
        self._blocked_orphan_create()

    def _collect_payment_dialog(self, invoice_id=None, inv_num='',
                                customer_name='', balance=0.0):
        dlg = _CollectPaymentDialog(self.p, self,
                                    invoice_id=invoice_id,
                                    invoice_number=inv_num,
                                    customer_name=customer_name,
                                    current_balance=balance)
        if dlg.exec_() == QDialog.Accepted:
            from desktop.utils.state_reset import StateResetManager
            StateResetManager.after_debt_payment(self.p)

    def _view_history(self, invoice_id):
        dlg = _InvoiceHistoryDialog(self.p, invoice_id)
        dlg.exec_()

    def _resolve(self, invoice_id):
        dlg = _DebtResolutionDialog(self.p, invoice_id)
        if dlg.exec_() == QDialog.Accepted:
            self.refresh()

    def _can_delete_debt(self) -> bool:
        try:
            from desktop.utils.security import can_delete_debt
            return can_delete_debt(self.p.user)
        except Exception:
            return False

    def _delete_debt(self, inv: dict):
        from desktop.utils.security import prompt_delete_debt
        ok = prompt_delete_debt(
            self.p.api, self,
            int(inv['id']),
            invoice_number=inv.get('invoice_number') or '',
            customer_name=inv.get('customer_name') or '',
            balance=float(inv.get('balance') or 0),
            amount_paid=float(inv.get('amount_paid') or 0),
            currency=self.p._currency,
            user=self.p.user,
        )
        if ok:
            self.refresh()
            try:
                self.p._overview_tab.refresh()
            except Exception:
                pass
            # Refresh inventory totals immediately when stock was restored
            try:
                mw = self.window()
                tabs = getattr(mw, '_tabs', None) or {}
                inv = tabs.get('inventory')
                if inv is not None and hasattr(inv, 'refresh'):
                    inv.refresh()
                elif inv is not None and hasattr(inv, '_load'):
                    inv._load()
                dash = tabs.get('dashboard')
                if dash is not None and hasattr(dash, '_load'):
                    dash._load()
            except Exception:
                pass


# ?????????????????????????????????????????????????????????????????????????????
# Customers sub-tab
# ?????????????????????????????????????????????????????????????????????????????

class _CustomersTab(QWidget):
    def __init__(self, parent_tab: DebtTab):
        super().__init__()
        self.p = parent_tab
        self._customers = []
        self._build()

    def _build(self):
        lay, _ = page_layout(self)

        tb = QHBoxLayout(); tb.setSpacing(10)
        self._search = SearchBar('Search customers')
        self._search.textChanged.connect(self._filter)
        tb.addWidget(self._search, 1)
        add_btn = PrimaryBtn('+ New Customer', 42)
        add_btn.clicked.connect(self._add_customer)
        tb.addWidget(add_btn)
        ref_btn = SecondaryBtn('Refresh', 42)
        ref_btn.clicked.connect(self.refresh)
        tb.addWidget(ref_btn)
        lay.addLayout(tb)

        self._tbl = make_table(
            ['Name', 'Outstanding', 'Open', 'Phone', 'Actions'],
            stretch_col=0, row_height=52)
        for ci, w in [(1, 130), (2, 70), (3, 130), (4, 250)]:
            self._tbl.setColumnWidth(ci, w)
        self._tbl.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        lay.addWidget(self._tbl)

    def refresh(self):
        try:
            self._customers = self.p.api.get_customers() or []
        except Exception as e:
            _log.warning(f"Customers refresh: {e}")
            self._customers = []
        self._filter()

    def _filter(self):
        q = self._search.text().lower()
        filtered = [c for c in self._customers
                    if not q or q in c.get('name', '').lower()
                    or q in (c.get('phone') or '').lower()]
        self._populate(filtered)

    # Each customer row carries a widget with 2-3 styled buttons.  Building
    # them for every customer made the Customers list take over a second per
    # fill (and per search keystroke) on a 2,000-customer shop.  Rows get their
    # buttons when they scroll into view (3.1.107), same as Inventory.
    _EAGER_WIDGET_ROWS = 40
    _WIDGET_ROW_MARGIN = 25

    def _populate(self, custs):
        cur = self.p._currency
        self._tbl.setRowCount(0)
        # Asked once per fill, not once per customer: has_permission opens the
        # database each time (3.1.107 slow-PC fix).
        can_collect = has_permission(self.p.user, 'debt.collect')
        self._can_collect_now = can_collect
        self._rows_custs = list(custs)
        self._rows_built = set()
        self._tbl.setRowCount(len(custs))
        for i, c in enumerate(custs):
            self._tbl.setItem(i, 0, tbl_item(c.get('name', '')))
            bal = float(c.get('total_outstanding', 0))
            self._tbl.setItem(i, 1, tbl_right(_fmt(bal, cur),
                                               C['err'] if bal > 0 else C['text']))
            self._tbl.setItem(i, 2, tbl_center(str(c.get('open_invoices', 0))))
            self._tbl.setItem(i, 3, tbl_item(c.get('phone', '') or ''))
            if i < self._EAGER_WIDGET_ROWS:
                self._build_row_widget(i, c, can_collect)
        self._schedule_visible_row_widgets()

    def _schedule_visible_row_widgets(self, *_args):
        t = getattr(self, '_row_widget_timer', None)
        if t is None:
            from PyQt5.QtCore import QTimer
            t = QTimer(self)
            t.setSingleShot(True)
            t.setInterval(30)
            t.timeout.connect(self._build_visible_row_widgets)
            self._row_widget_timer = t
            try:
                self._tbl.verticalScrollBar().valueChanged.connect(
                    self._schedule_visible_row_widgets)
            except Exception:
                pass
        t.start()

    def _build_visible_row_widgets(self):
        custs = getattr(self, '_rows_custs', None) or []
        n = min(len(custs), self._tbl.rowCount())
        if not n:
            return
        vp = self._tbl.viewport()
        first = self._tbl.rowAt(0)
        last = self._tbl.rowAt(max(0, vp.height() - 1))
        first = 0 if first < 0 else first
        last = n - 1 if last < 0 else last
        lo = max(0, first - self._WIDGET_ROW_MARGIN)
        hi = min(n - 1, last + self._WIDGET_ROW_MARGIN)
        can_collect = getattr(self, '_can_collect_now', False)
        for i in range(lo, hi + 1):
            if i not in self._rows_built:
                self._build_row_widget(i, custs[i], can_collect)

    def showEvent(self, event):
        super().showEvent(event)
        self._schedule_visible_row_widgets()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._schedule_visible_row_widgets()

    def _build_row_widget(self, i, c, can_collect):
        built = getattr(self, '_rows_built', None)
        if built is None:
            built = self._rows_built = set()
        if i in built:
            return
        built.add(i)
        if True:
            # Actions
            cell = QWidget(); cell.setStyleSheet('background:transparent;')
            cl   = QHBoxLayout(cell); cl.setContentsMargins(4, 2, 4, 2); cl.setSpacing(6)

            ledger_btn = QPushButton('Ledger')
            ledger_btn.setMinimumHeight(34)
            ledger_btn.setMinimumWidth(78)
            ledger_btn.setCursor(Qt.PointingHandCursor)
            ledger_btn.setToolTip('Open customer ledger')
            ledger_btn.setStyleSheet(
                f"QPushButton{{background:{qss_alpha(C['info'], 0.13)};color:{C['info']};"
                f"border:1px solid {qss_alpha(C['info'], 0.40)};border-radius:6px;"
                f"font-size:12px;font-weight:700;padding:4px 12px;}}"
                f"QPushButton:hover{{background:{C['info']};color:#fff;}}")
            ledger_btn.clicked.connect(
                lambda _, cid=c['id']: self._open_ledger(cid))
            cl.addWidget(ledger_btn)

            if float(c.get('total_outstanding') or 0) > 0.009 and can_collect:
                pay_btn = QPushButton('Receive')
                pay_btn.setMinimumHeight(34)
                pay_btn.setMinimumWidth(78)
                pay_btn.setCursor(Qt.PointingHandCursor)
                pay_btn.setToolTip('Receive one payment across this customer\'s open debts')
                pay_btn.setStyleSheet(
                    f"QPushButton{{background:{C['gold']};color:#1a1408;"
                    f"border:none;border-radius:6px;font-size:12px;font-weight:700;padding:4px 12px;}}"
                    f"QPushButton:hover{{background:{C['gold_lt']};}}")
                pay_btn.clicked.connect(lambda _, cid=c['id'], name=c.get('name', ''): self._receive(cid, name))
                cl.addWidget(pay_btn)

            edit_btn = QPushButton('Edit')
            edit_btn.setMinimumHeight(34)
            edit_btn.setMinimumWidth(64)
            edit_btn.setCursor(Qt.PointingHandCursor)
            edit_btn.setToolTip('Edit customer')
            edit_btn.setStyleSheet(
                f"QPushButton{{background:{C['card2']};color:{C['text']};"
                f"border:1px solid {C['border2']};border-radius:6px;"
                f"font-size:12px;font-weight:700;padding:4px 12px;}}"
                f"QPushButton:hover{{background:{C['hover']};color:{C['gold']};}}")
            edit_btn.clicked.connect(
                lambda _, cid=c['id']: self._edit_customer(cid))
            cl.addWidget(edit_btn)

            cl.addStretch()
            self._tbl.setCellWidget(i, 4, cell)

    def _add_customer(self):
        dlg = _CustomerDialog(self.p, self)
        if dlg.exec_() == QDialog.Accepted:
            from desktop.utils.state_reset import StateResetManager
            StateResetManager.clear_search(getattr(self, '_search', None))
            self.refresh()

    def _edit_customer(self, cid):
        cust = next((c for c in self._customers if c['id'] == cid), None)
        if not cust:
            return
        dlg = _CustomerDialog(self.p, self, cust)
        if dlg.exec_() == QDialog.Accepted:
            self.refresh()

    def _open_ledger(self, cid):
        dlg = _CustomerLedgerDialog(self.p, cid)
        dlg.exec_()

    def _receive(self, cid, name):
        dlg = _CustomerCollectDialog(self.p, self, cid, name)
        if dlg.exec_() == QDialog.Accepted:
            self.refresh()


# ?????????????????????????????????????????????????????????????????????????????
# Payments sub-tab
# ?????????????????????????????????????????????????????????????????????????????

class _PaymentsTab(QWidget):
    def __init__(self, parent_tab: DebtTab):
        super().__init__()
        self.p = parent_tab
        self._build()

    def _build(self):
        lay, _ = page_layout(self)

        tb = QHBoxLayout(); tb.setSpacing(10)
        self._search = SearchBar('Search by receipt, customer?')
        self._search.textChanged.connect(self._filter)
        tb.addWidget(self._search, 1)

        self._date_from = QDateEdit()
        self._date_from.setDate(QDate.currentDate().addDays(-30))
        self._date_from.setCalendarPopup(True)
        self._date_from.setMinimumHeight(40)
        self._date_from.dateChanged.connect(self.refresh)
        tb.addWidget(QLabel('From')); tb.addWidget(self._date_from)

        self._date_to = QDateEdit()
        self._date_to.setDate(QDate.currentDate())
        self._date_to.setCalendarPopup(True)
        self._date_to.setMinimumHeight(40)
        self._date_to.dateChanged.connect(self.refresh)
        tb.addWidget(QLabel('To')); tb.addWidget(self._date_to)

        ref_btn = SecondaryBtn('?', 42)
        ref_btn.clicked.connect(self.refresh)
        tb.addWidget(ref_btn)
        lay.addLayout(tb)

        self._tbl = make_table(
            ['Payment Receipt', 'Invoice #', 'Customer', 'Amount', 'Method',
             'Balance After', 'Cashier', 'Date / Time'],
            stretch_col=2, row_height=44)
        for ci, w in [(0, 170), (1, 160), (3, 120), (4, 90), (5, 120), (6, 110), (7, 160)]:
            self._tbl.setColumnWidth(ci, w)
        lay.addWidget(self._tbl)
        self._stats = Caption('')
        lay.addWidget(self._stats)
        self._payments = []

    def refresh(self):
        try:
            start = self._date_from.date().toString('yyyy-MM-dd')
            end   = self._date_to.date().toString('yyyy-MM-dd')
            self._payments = self.p.api.get_debt_payments(start=start, end=end) or []
        except Exception as e:
            _log.warning(f"Payments refresh: {e}")
            self._payments = []
        self._filter()

    def _filter(self):
        q = self._search.text().lower()
        filtered = [p for p in self._payments
                    if not q or q in p.get('payment_receipt', '').lower()
                    or q in p.get('customer_name', '').lower()
                    or q in p.get('invoice_number', '').lower()]
        self._populate(filtered)

    def _populate(self, payments):
        cur = self.p._currency
        self._tbl.setRowCount(0)
        total = 0.0
        for i, p in enumerate(payments):
            self._tbl.insertRow(i)
            amt = float(p.get('amount', 0)); total += amt
            receipt = p.get('payment_receipt', '') or ''
            inv_n = p.get('invoice_number', '') or ''
            cust = p.get('customer_name', '') or ''
            when = (p.get('created_at', '') or '')[:19]
            self._tbl.setItem(i, 0, _cell_tip(tbl_item(receipt), receipt))
            self._tbl.setItem(i, 1, _cell_tip(tbl_item(inv_n), inv_n))
            self._tbl.setItem(i, 2, _cell_tip(tbl_item(cust), cust))
            self._tbl.setItem(i, 3, tbl_right(_fmt(amt, cur), C['ok']))
            self._tbl.setItem(i, 4, tbl_center(p.get('payment_method', 'cash').title()))
            self._tbl.setItem(i, 5, tbl_right(_fmt(p.get('balance_after', 0), cur)))
            self._tbl.setItem(i, 6, tbl_item(p.get('cashier_name', '') or ''))
            self._tbl.setItem(i, 7, _cell_tip(tbl_item(when), when))
        self._stats.setText(
            f"  {len(payments)} payments  ?  Total collected: {_fmt(total, cur)}")


# ?????????????????????????????????????????????????????????????????????????????
# Aging Report sub-tab
# ?????????????????????????????????????????????????????????????????????????????

class _AgingTab(QWidget):
    def __init__(self, parent_tab: DebtTab):
        super().__init__()
        self.p = parent_tab
        self._build()

    def _build(self):
        lay, _ = page_layout(self)
        lay.addWidget(H2('Debt Aging Report'))

        # Band cards
        self._bands = QHBoxLayout(); self._bands.setSpacing(16)
        self._b_cur  = KPICard('Current (Not Due)',  '?', 'amount',  C['ok'])
        self._b_30   = KPICard('1?30 Days Overdue',  '?', 'amount',  C['warn'])
        self._b_60   = KPICard('31?60 Days Overdue', '?', 'amount',  C['warn'])
        self._b_90   = KPICard('61?90 Days Overdue', '?', 'amount',  C['err'])
        self._b_over = KPICard('Over 90 Days',       '?', 'amount',  C['err'])
        for b in (self._b_cur, self._b_30, self._b_60, self._b_90, self._b_over):
            self._bands.addWidget(b)
        lay.addLayout(self._bands)

        # Detailed table
        self._tbl = make_table(
            ['Invoice #', 'Customer', 'Phone', 'Total', 'Balance', 'Due Date', 'Days Overdue'],
            stretch_col=1, row_height=40)
        for ci, w in [(0, 130), (2, 110), (3, 110), (4, 110), (5, 100), (6, 110)]:
            self._tbl.setColumnWidth(ci, w)
        lay.addWidget(self._tbl)

        ref_btn = SecondaryBtn('Refresh', 40)
        ref_btn.clicked.connect(self.refresh)
        lay.addWidget(ref_btn)

    def refresh(self):
        cur = self.p._currency
        try:
            aging = self.p.api.get_aging_report()
            self._b_cur.set_value(_fmt(aging.get('current', {}).get('total', 0), cur))
            self._b_30.set_value(_fmt(aging.get('1_30', {}).get('total', 0), cur))
            self._b_60.set_value(_fmt(aging.get('31_60', {}).get('total', 0), cur))
            self._b_90.set_value(_fmt(aging.get('61_90', {}).get('total', 0), cur))
            self._b_over.set_value(_fmt(aging.get('over_90', {}).get('total', 0), cur))
        except Exception as e:
            _log.warning(f"Aging report bands: {e}")

        try:
            all_inv = self.p.api.get_debt_invoices() or []
            # Show all non-paid invoices
            pending = [i for i in all_inv if i.get('status') not in ('paid', 'cancelled')]
            self._tbl.setRowCount(0)
            for i, inv in enumerate(pending):
                self._tbl.insertRow(i)
                due = inv.get('due_date', '') or ''
                try:
                    delta = (date.today() - date.fromisoformat(due)).days if due else 0
                except Exception:
                    delta = 0
                self._tbl.setItem(i, 0, tbl_item(inv.get('invoice_number', '')))
                self._tbl.setItem(i, 1, tbl_item(inv.get('customer_name', '')))
                self._tbl.setItem(i, 2, tbl_item(inv.get('customer_phone', '') or ''))
                self._tbl.setItem(i, 3, tbl_right(_fmt(inv.get('total_amount', 0), cur)))
                self._tbl.setItem(i, 4, tbl_right(
                    _fmt(inv.get('balance', 0), cur), C['err']))
                self._tbl.setItem(i, 5, tbl_center(_due_display(inv)))
                color = C['err'] if delta > 30 else (C['warn'] if delta > 0 else C['ok'])
                self._tbl.setItem(i, 6, tbl_center(
                    f"{delta}d overdue" if delta > 0 else 'On time', color))
        except Exception as e:
            _log.warning(f"Aging table: {e}")


# ?????????????????????????????????????????????????????????????????????????????
# Dialogs
# ?????????????????????????????????????????????????????????????????????????????

class _CustomerDialog(QDialog):
    def __init__(self, parent_tab: DebtTab, parent_widget, customer=None):
        super().__init__(parent_widget)
        self.p      = parent_tab
        self._cust  = customer
        self.setWindowTitle('Edit Customer' if customer else 'New Customer')
        self.setMinimumWidth(460)
        apply_themed_dialog(self)
        self._build()
        from desktop.utils.state_reset import StateResetManager
        if not customer:
            StateResetManager.clear_modal_on_close(
                self, wipe=lambda: StateResetManager.reset_customer_form(self))
        else:
            StateResetManager.clear_modal_on_close(self)

    def _build(self):
        lay = QFormLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)

        def lbl(t):
            l = QLabel(t)
            l.setStyleSheet(f"color:{C['text']};font-size:14px;font-weight:600;")
            return l

        def fld(ph=''):
            f = QLineEdit(); f.setMinimumHeight(40); f.setPlaceholderText(ph)
            return f

        self.name  = fld('Full name *')
        self.phone = fld('Phone (optional)  e.g. 0712345678')
        self.email = fld('customer@email.com')
        self.cust_type = Select(items=list(CUSTOMER_TYPES))
        self.cust_type.setMinimumHeight(40)
        self.addr  = fld('Physical address')
        self.nid   = fld('National ID')
        self.limit = QDoubleSpinBox()
        self.limit.setRange(0, 9999999); self.limit.setDecimals(2)
        self.limit.setMinimumHeight(40)
        self.notes = QLineEdit(); self.notes.setMinimumHeight(40)

        if self._cust:
            self.name.setText(self._cust.get('name', ''))
            self.phone.setText(self._cust.get('phone', '') or '')
            self.email.setText(self._cust.get('email', '') or '')
            self.addr.setText(self._cust.get('address', '') or '')
            self.nid.setText(self._cust.get('national_id', '') or '')
            self.limit.setValue(float(self._cust.get('credit_limit', 0) or 0))
            self.notes.setText(self._cust.get('notes', '') or '')
            ctype = self._cust.get('customer_type') or self._cust.get('type') or 'Retail'
            self.cust_type.set_value(ctype)
        lay.addRow(lbl('Name *'), self.name)
        lay.addRow(lbl('Phone'), self.phone)
        lay.addRow(lbl('Email'), self.email)
        lay.addRow(lbl('Customer Type'), self.cust_type)
        lay.addRow(lbl('Address'), self.addr)
        lay.addRow(lbl('National ID'), self.nid)
        lay.addRow(lbl('Credit Limit'), self.limit)
        lay.addRow(lbl('Notes'), self.notes)

        sep = QFrame(); sep.setFrameShape(QFrame.HLine)
        lay.addRow(sep)

        br = QHBoxLayout()
        cancel = SecondaryBtn('Cancel', 42); cancel.clicked.connect(self.reject)
        save   = PrimaryBtn('Save Customer', 42); save.clicked.connect(self._save)
        br.addWidget(cancel, 1); br.addWidget(save, 1)
        lay.addRow(br)

    def _save(self):
        if not self.name.text().strip():
            QMessageBox.warning(self, 'Required', 'Name is required.')
            return
        phone = self.phone.text().strip()
        from desktop.utils.auto_fill import AutoFillService, phone_format_ok
        if phone and not phone_format_ok(phone):
            QMessageBox.warning(
                self, 'Invalid Phone',
                'Enter a valid phone number (e.g. 0712345678) or leave it blank.')
            return
        data = {
            'name':         self.name.text().strip(),
            'phone':        phone,
            'email':        self.email.text().strip(),
            'address':      self.addr.text().strip(),
            'national_id':  self.nid.text().strip(),
            'credit_limit': self.limit.value(),
            'notes':        self.notes.text().strip(),
            'customer_type': self.cust_type.current_label(),
        }
        try:
            if self._cust:
                res = self.p.api.update_customer(self._cust['id'], data)
            else:
                if phone:
                    existing = AutoFillService.prompt_use_existing_customer(
                        self, self.p.api, phone)
                    if existing == -1:
                        return
                    if existing is not None:
                        self.accept()
                        return
                res = self.p.api.create_customer(data)
            if res and res.get('success'):
                self.accept()
            else:
                QMessageBox.critical(self, 'Error', (res or {}).get('error', 'Failed.'))
        except Exception as e:
            QMessageBox.critical(self, 'Error', str(e))


class _NewInvoiceDialog(QDialog):
    """
    Hard-disabled orphan create path.
    Debts are created only from POS Credit Sale / Part Payment checkout.
    """

    def __init__(self, parent_tab: DebtTab, parent_widget,
                 prefill_total=0.0, prefill_paid=0.0,
                 prefill_sale_id=None, prefill_receipt=''):
        super().__init__(parent_widget)
        self.p = parent_tab
        self.setWindowTitle('Credit Sales via POS')
        self.setMinimumWidth(480)
        apply_themed_dialog(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)
        lay.addWidget(H2('Use POS for Credit Sales'))
        msg = QLabel(
            'Manual Create Invoice / Credit Sale / Part Payment from Debt '
            'Management is disabled.\n\n'
            'Debts must come from a completed POS sale:\n'
            '1. Go to the POS tab\n'
            '2. Add items and choose On account or Part pay (optionally Split)\n'
            '3. Select a customer and complete checkout\n\n'
            'Debt Management is for collecting payments and viewing history only.')
        msg.setWordWrap(True)
        msg.setStyleSheet(
            f"color:{C['text']};font-size:14px;background:transparent;")
        lay.addWidget(msg)
        close = PrimaryBtn('OK', 42)
        close.clicked.connect(self.reject)
        lay.addWidget(close)

    def _save(self):
        self.reject()


class _CollectPaymentDialog(QDialog):
    def __init__(self, parent_tab: DebtTab, parent_widget,
                 invoice_id=None, invoice_number='',
                 customer_name='', current_balance=0.0):
        super().__init__(parent_widget)
        self.p                = parent_tab
        self._invoice_id      = invoice_id
        self._invoice_number  = invoice_number
        self._customer_name   = customer_name
        self._current_balance = current_balance
        self.setWindowTitle('Collect Debt Payment')
        self.setMinimumWidth(480)
        apply_themed_dialog(self)
        self._invoices = []
        self._build()
        if not invoice_id:
            self._load_invoices()

    def _build(self):
        lay = QFormLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)

        def lbl(t):
            l = QLabel(t)
            l.setStyleSheet(f"color:{C['text']};font-size:14px;font-weight:600;")
            return l

        cur = self.p._currency

        if self._invoice_id:
            # Pre-selected invoice
            info = QLabel(
                f"<b>{self._customer_name}</b><br>"
                f"Invoice: {self._invoice_number}<br>"
                f"Outstanding: <span style='color:{C['err']};font-size:16px;font-weight:800;'>"
                f"{_fmt(self._current_balance, cur)}</span>")
            info.setTextFormat(Qt.RichText)
            info.setStyleSheet(
                f"color:{C['text']};font-size:14px;"
                f"background:{C['card']};border:1px solid {C['border']};"
                f"border-radius:8px;padding:12px;")
            lay.addRow(info)
        else:
            # Must select invoice
            self.inv_combo = QComboBox()
            self.inv_combo.setMinimumHeight(42)
            self.inv_combo.currentIndexChanged.connect(self._on_invoice_selected)
            lay.addRow(lbl('Invoice *'), self.inv_combo)

            self._balance_info = QLabel('?')
            self._balance_info.setStyleSheet(
                f"color:{C['err']};font-size:16px;font-weight:800;background:transparent;")
            lay.addRow(lbl('Outstanding'), self._balance_info)

        self.amount = QDoubleSpinBox()
        self.amount.setRange(0.01, 9999999); self.amount.setDecimals(2)
        self.amount.setMinimumHeight(42); self.amount.setPrefix(f'{cur} ')
        if self._invoice_id:
            self.amount.setValue(self._current_balance)
        lay.addRow(lbl('Payment Amount *'), self.amount)

        self.method = Select(items=list(DEBT_PAYMENT_METHODS))
        self.method.setMinimumHeight(40)
        lay.addRow(lbl('Payment Method'), self.method)

        self.reference = QLineEdit()
        self.reference.setMinimumHeight(40)
        self.reference.setPlaceholderText('M-Pesa code / cheque # / bank ref?')
        lay.addRow(lbl('Reference'), self.reference)

        self.notes = QLineEdit()
        self.notes.setMinimumHeight(40)
        self.notes.setPlaceholderText('Optional notes?')
        lay.addRow(lbl('Notes'), self.notes)

        sep = QFrame(); sep.setFrameShape(QFrame.HLine)
        lay.addRow(sep)

        br = QHBoxLayout()
        cancel = SecondaryBtn('Cancel', 42); cancel.clicked.connect(self.reject)
        collect = PrimaryBtn('Collect Payment', 42); collect.clicked.connect(self._collect)
        br.addWidget(cancel, 1); br.addWidget(collect, 1)
        lay.addRow(br)

    def _load_invoices(self):
        try:
            self._invoices = self.p.api.get_debt_invoices(
                status=['pending', 'partial']) or []
        except Exception:
            self._invoices = []
        if hasattr(self, 'inv_combo'):
            self.inv_combo.clear()
            for inv in self._invoices:
                label = (f"{inv.get('invoice_number','')}  ?  "
                         f"{inv.get('customer_name','')}  ?  "
                         f"{_fmt(inv.get('balance',0), self.p._currency)} due")
                self.inv_combo.addItem(label, inv['id'])
            self._on_invoice_selected(0)

    def _on_invoice_selected(self, idx):
        if idx < 0 or idx >= len(self._invoices):
            return
        inv = self._invoices[idx]
        bal = float(inv.get('balance', 0))
        self._current_balance = bal
        self._invoice_id      = inv['id']
        if hasattr(self, '_balance_info'):
            self._balance_info.setText(_fmt(bal, self.p._currency))
        self.amount.setValue(bal)

    def _collect(self):
        if not self._invoice_id:
            QMessageBox.warning(self, 'Required', 'Select an invoice.')
            return
        amt = self.amount.value()
        if amt <= 0:
            QMessageBox.warning(self, 'Invalid', 'Amount must be greater than zero.')
            return
        try:
            res = self.p.api.record_debt_payment(
                self._invoice_id,
                amt,
                self.method.currentText().lower(),
                self.notes.text().strip(),
                payment_reference=(self.reference.text().strip()
                                   if hasattr(self, 'reference') else ''),
            )
            if res and res.get('success'):
                cur = self.p._currency
                bal_after = res.get('balance_after', 0)
                receipt   = res.get('payment_receipt', '')
                status    = res.get('status', '')
                msg = (f"Payment Receipt: {receipt}\n"
                       f"This is a payment on an existing sale, not a new sale.\n"
                       f"Previous outstanding: {_fmt(res.get('balance_before', 0), cur)}\n"
                       f"Amount Paid: {_fmt(amt, cur)}\n"
                       f"Balance After: {_fmt(bal_after, cur)}\n\n"
                       f"{'PAID IN FULL' if status == 'paid' else f'Remaining: {_fmt(bal_after, cur)}'}")
                from desktop.utils.quiet_ui import action_ok, stable_toast_host
                host = stable_toast_host(self.parent() or self.p)
                try:
                    from desktop.utils.state_reset import StateResetManager
                    StateResetManager.reset_debt_payment(self)
                except Exception:
                    pass
                self.accept()
                action_ok(host, msg)
            else:
                QMessageBox.critical(self, 'Error', res.get('error', 'Failed.'))
        except Exception as e:
            QMessageBox.critical(self, 'Error', str(e))


class _InvoiceHistoryDialog(QDialog):
    def __init__(self, parent_tab: DebtTab, invoice_id: int):
        super().__init__()
        self.p          = parent_tab
        self.invoice_id = invoice_id
        self.setWindowTitle('Payment History')
        self.setMinimumSize(680, 460)
        apply_themed_dialog(self)
        self._build()
        self._load()

    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18); lay.setSpacing(14)
        lay.addWidget(H2('Invoice Payment History'))
        self._info = QLabel()
        self._info.setStyleSheet(
            f"color:{C['text']};font-size:13px;background:{C['card']};"
            f"border:1px solid {C['border']};border-radius:8px;padding:12px;")
        lay.addWidget(self._info)
        self._tbl = make_table(
            ['Date', 'Amount', 'Method', 'Reference', 'Received By', 'Balance After'],
            stretch_col=3, row_height=38)
        for ci, w in [(0, 140), (1, 110), (2, 90), (4, 110), (5, 120)]:
            self._tbl.setColumnWidth(ci, w)
        lay.addWidget(self._tbl)
        close = SecondaryBtn('Close', 40); close.clicked.connect(self.close)
        lay.addWidget(close)

    def _load(self):
        cur = self.p._currency
        try:
            payments = self.p.api.get_debt_payments(invoice_id=self.invoice_id) or []
            inv = {}
            if hasattr(self.p.api, 'get_debt_invoice'):
                inv = self.p.api.get_debt_invoice(self.invoice_id) or {}
            if not inv:
                inv_list = self.p.api.get_debt_invoices() or []
                inv = next((i for i in inv_list if i['id'] == self.invoice_id), None) or {}
            if inv:
                self._info.setText(
                    f"Invoice: <b>{inv.get('invoice_number','')}</b>    "
                    f"Receipt: <b>{inv.get('receipt_number','') or '?'}</b>    "
                    f"Customer: <b>{inv.get('customer_name','')}</b>    "
                    f"Original: <b>{_fmt(inv.get('total_amount',0), cur)}</b>    "
                    f"Paid: <b>{_fmt(inv.get('amount_paid',0), cur)}</b>    "
                    f"Balance: <b style='color:{C['err']};'>{_fmt(inv.get('balance',0), cur)}</b>    "
                    f"Status: <b>{_status_label(inv.get('status',''))}</b>")
            self._tbl.setRowCount(0)
            for i, p in enumerate(payments):
                self._tbl.insertRow(i)
                self._tbl.setItem(i, 0, tbl_item((p.get('created_at', '') or '')[:16]))
                self._tbl.setItem(i, 1, tbl_right(_fmt(p.get('amount', 0), cur), C['ok']))
                self._tbl.setItem(i, 2, tbl_center((p.get('payment_method') or '').title()))
                self._tbl.setItem(i, 3, tbl_item(p.get('payment_reference') or p.get('payment_receipt') or '?'))
                self._tbl.setItem(i, 4, tbl_item(p.get('cashier_name', '') or ''))
                self._tbl.setItem(i, 5, tbl_right(_fmt(p.get('balance_after', 0), cur)))
        except Exception as e:
            _log.warning(f"InvoiceHistory: {e}")


def _money(widget) -> float:
    text = str(widget.text() if hasattr(widget, 'text') else widget.value()).replace(',', '').strip()
    try:
        return round(float(text or 0), 2)
    except ValueError:
        return 0.0


class _CustomerCollectDialog(QDialog):
    """One payment, allocated across the customer's open receipts."""

    def __init__(self, parent_tab, parent_widget, customer_id, customer_name):
        super().__init__(parent_widget)
        self.p = parent_tab
        self.customer_id = int(customer_id)
        self.customer_name = customer_name or 'Customer'
        self.setWindowTitle(f'Receive payment — {self.customer_name}')
        self.setMinimumSize(920, 640)
        apply_themed_dialog(self)
        self._lines = []
        self._spins = []
        self._busy = False
        self._token = f"till-{int(customer_id)}-{QDateTime.currentMSecsSinceEpoch()}"
        self._build()
        self._reload()

    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        cur = self.p._currency
        self._summary = QLabel(self.customer_name)
        self._summary.setWordWrap(True)
        self._summary.setStyleSheet(
            f"color:{C['text']};font-size:14px;background:{C['card']};"
            f"border:1px solid {C['border']};border-radius:8px;padding:12px;")
        lay.addWidget(self._summary)

        controls = QHBoxLayout()
        self.amount = QDoubleSpinBox()
        self.amount.setRange(0.01, 9999999)
        self.amount.setDecimals(2)
        self.amount.setPrefix(f'{cur} ')
        self.amount.setMinimumHeight(40)
        self.amount.setMinimumWidth(160)
        self.amount.valueChanged.connect(lambda *_: self._preview())
        self.mode = QComboBox()
        self.mode.addItem('Oldest debt first', 'auto')
        self.mode.addItem('Choose receipts', 'manual')
        self.mode.setMinimumHeight(40)
        self.mode.currentIndexChanged.connect(self._on_mode)
        self.method = QComboBox()
        for name in DEBT_PAYMENT_METHODS:
            if name != 'Mixed':
                self.method.addItem(name)
        self.method.setMinimumHeight(40)
        self.method2 = QComboBox()
        self.method2.addItem('No second method')
        for name in DEBT_PAYMENT_METHODS:
            if name != 'Mixed':
                self.method2.addItem(name)
        self.method2.setMinimumHeight(40)
        self.method2_amount = QDoubleSpinBox()
        self.method2_amount.setRange(0, 9999999)
        self.method2_amount.setDecimals(2)
        self.method2_amount.setPrefix(f'{cur} ')
        self.method2_amount.setMinimumHeight(40)
        self.method2_amount.valueChanged.connect(lambda *_: self._preview())
        controls.addWidget(QLabel('Amount'))
        controls.addWidget(self.amount)
        controls.addWidget(self.mode)
        controls.addWidget(self.method)
        controls.addWidget(self.method2)
        controls.addWidget(self.method2_amount)
        lay.addLayout(controls)

        self._tbl = make_table(
            ['Receipt', 'Date', 'Original', 'Paid', 'Owed', 'Allocate', 'After'],
            stretch_col=0, row_height=52)
        for col, width in ((1, 118), (2, 100), (3, 100), (4, 110), (5, 110), (6, 100)):
            self._tbl.setColumnWidth(col, width)
        self._tbl.setMinimumHeight(240)
        lay.addWidget(self._tbl, 1)

        self._preview_lbl = QLabel('Enter the amount received.')
        self._preview_lbl.setWordWrap(True)
        self._preview_lbl.setStyleSheet(f"color:{C['gold']};font-size:14px;font-weight:700;")
        lay.addWidget(self._preview_lbl)

        buttons = QHBoxLayout()
        cancel = SecondaryBtn('Cancel', 40)
        cancel.clicked.connect(self.reject)
        self._save = PrimaryBtn('Record payment', 40)
        self._save.clicked.connect(self._save_payment)
        buttons.addWidget(cancel)
        buttons.addWidget(self._save)
        lay.addLayout(buttons)

    def _reload(self):
        customer = self.p.api.get_customer(self.customer_id) or {}
        cur = self.p._currency
        invoices = [
            inv for inv in (customer.get('invoices') or [])
            if inv.get('status') not in ('paid', 'cancelled') and float(inv.get('balance') or 0) > 0.009
        ]
        invoices.sort(key=lambda inv: (str(inv.get('created_at') or ''), int(inv.get('id') or 0)))
        self._lines = invoices
        outstanding = float(customer.get('total_outstanding') or 0)
        self.amount.setValue(outstanding if outstanding > 0 else 0.01)
        self._summary.setText(
            f"{customer.get('name') or self.customer_name}"
            f"    {customer.get('phone') or ''}\n"
            f"Outstanding {_fmt(outstanding, cur)}"
            f"    Paid {_fmt(customer.get('total_paid') or 0, cur)}"
            f"    Customer credit {_fmt(customer.get('unapplied_credit') or 0, cur)}"
            f"    {len(invoices)} open receipt(s)"
        )
        self._tbl.setRowCount(0)
        self._spins = []
        for row, inv in enumerate(invoices):
            self._tbl.insertRow(row)
            self._tbl.setItem(row, 0, tbl_item(
                f"{inv.get('receipt_number') or ''}\n{inv.get('invoice_number') or ''}"))
            self._tbl.setItem(row, 1, tbl_item(str(inv.get('created_at') or '')[:16]))
            self._tbl.setItem(row, 2, tbl_right(_fmt(inv.get('total_amount') or 0, cur)))
            self._tbl.setItem(row, 3, tbl_right(_fmt(inv.get('amount_paid') or 0, cur)))
            self._tbl.setItem(row, 4, tbl_right(_fmt(inv.get('balance') or 0, cur)))
            edit = QLineEdit('0.00')
            edit.setAlignment(Qt.AlignRight)
            edit.setMinimumHeight(32)
            edit.setStyleSheet(
                f"QLineEdit{{background:{C['input']};color:{C['text']};border:1px solid {C['border']};"
                f"border-radius:6px;padding:4px 8px;font-size:13px;}}")
            edit.textChanged.connect(lambda *_: self._preview())
            self._tbl.setCellWidget(row, 5, edit)
            self._spins.append(edit)
            self._tbl.setItem(row, 6, tbl_right(_fmt(inv.get('balance') or 0, cur)))
        self._on_mode()

    def _on_mode(self):
        manual = self.mode.currentData() == 'manual'
        for spin in self._spins:
            spin.setEnabled(manual)
        self._preview()

    def _methods(self):
        amount = round(float(self.amount.value()), 2)
        second = round(float(self.method2_amount.value()), 2)
        first_name = self.method.currentText().strip().lower()
        if second > 0.009 and self.method2.currentIndex() > 0:
            if second > amount + 0.009:
                return None
            return [
                {'method': first_name, 'amount': round(amount - second, 2)},
                {'method': self.method2.currentText().strip().lower(), 'amount': second},
            ]
        return [{'method': first_name, 'amount': amount}]

    def _preview(self):
        if not self._lines:
            self._preview_lbl.setText('This customer has no open debts.')
            return
        methods = self._methods()
        if methods is None:
            self._preview_lbl.setText('The second method cannot be more than the amount received.')
            return
        mode = self.mode.currentData() or 'auto'
        allocations = []
        if mode == 'manual':
            allocations = [
                {'invoice_id': inv['id'], 'amount': _money(spin)}
                for inv, spin in zip(self._lines, self._spins)
                if _money(spin) > 0
            ]
        try:
            preview = self.p.api.preview_customer_payment(
                self.customer_id, float(self.amount.value()), mode, allocations, methods,
            ) or {}
        except Exception as exc:
            self._preview_lbl.setText(str(exc))
            return
        if preview.get('error'):
            self._preview_lbl.setText(preview['error'])
            return
        cur = self.p._currency
        by_id = {int(line['invoice_id']): line for line in preview.get('lines') or []}
        if mode == 'auto':
            for inv, spin in zip(self._lines, self._spins):
                line = by_id.get(int(inv['id'])) or {}
                spin.blockSignals(True)
                spin.setText(f"{float(line.get('allocate') or 0):.2f}")
                spin.blockSignals(False)
        for row, inv in enumerate(self._lines):
            line = by_id.get(int(inv['id'])) or {}
            self._tbl.setItem(row, 6, tbl_right(_fmt(line.get('remaining', inv.get('balance')), cur)))
        parts = ' + '.join(f"{item['method']} {_fmt(item['amount'], cur)}" for item in methods)
        self._preview_lbl.setText(
            f"Receive {_fmt(preview.get('amount'), cur)} ({parts}). "
            f"Allocated {_fmt(preview.get('allocated'), cur)}. "
            f"Still owed {_fmt(preview.get('outstanding_after'), cur)}. "
            f"Customer credit from this payment {_fmt(preview.get('unapplied'), cur)}."
        )

    def _save_payment(self):
        if self._busy:
            return
        methods = self._methods()
        if methods is None:
            QMessageBox.warning(self, 'Payment', 'The second method cannot be more than the amount received.')
            return
        mode = self.mode.currentData() or 'auto'
        allocations = []
        if mode == 'manual':
            allocations = [
                {'invoice_id': inv['id'], 'amount': _money(spin)}
                for inv, spin in zip(self._lines, self._spins)
                if _money(spin) > 0
            ]
        self._busy = True
        self._save.setEnabled(False)
        try:
            result = self.p.api.collect_customer_payment(
                self.customer_id,
                float(self.amount.value()),
                mode=mode,
                allocations=allocations,
                methods=methods,
                client_token=self._token,
            ) or {}
        except Exception as exc:
            result = {'error': str(exc)}
        self._busy = False
        self._save.setEnabled(True)
        if result.get('error'):
            from desktop.utils.quiet_ui import action_fail
            action_fail(self, result['error'])
            return
        from desktop.utils.quiet_ui import action_ok
        cur = self.p._currency
        lines = [
            f"{item.get('invoice_number')} {_fmt(item.get('amount'), cur)} remaining {_fmt(item.get('balance_after'), cur)}"
            for item in (result.get('allocations') or [])
        ]
        detail = " · ".join(lines[:4])
        receipt = result.get('collection_receipt') or ''
        from desktop.utils.quiet_ui import stable_toast_host
        host = stable_toast_host(self.parent() or self.p)
        self.accept()
        action_ok(host, f"Payment recorded {receipt}. {detail}".strip())


class _CustomerLedgerDialog(QDialog):
    def __init__(self, parent_tab: DebtTab, customer_id: int):
        super().__init__()
        self.p   = parent_tab
        self.cid = customer_id
        self.setWindowTitle('Customer Ledger')
        self.setMinimumSize(800, 560)
        apply_themed_dialog(self)
        self._build()
        self._load()

    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18); lay.setSpacing(14)
        self._header = QLabel()
        self._header.setStyleSheet(
            f"color:{C['text']};font-size:13px;background:{C['card']};"
            f"border:1px solid {C['border']};border-radius:8px;padding:14px;")
        self._header.setTextFormat(Qt.RichText)
        lay.addWidget(self._header)

        self._tabs = QTabWidget()
        self._tabs.setDocumentMode(True)

        self._inv_tbl = make_table(
            ['Invoice #', 'Sale Receipt', 'Total', 'Paid', 'Balance', 'Status', 'Created'],
            stretch_col=1, row_height=38)
        for ci, w in [(0, 130), (2, 110), (3, 110), (4, 110), (5, 100), (6, 130)]:
            self._inv_tbl.setColumnWidth(ci, w)

        self._pay_tbl = make_table(
            ['Payment Receipt', 'Invoice', 'Amount', 'Method', 'Balance After', 'Date'],
            stretch_col=0, row_height=38)
        for ci, w in [(1, 130), (2, 110), (3, 90), (4, 120), (5, 140)]:
            self._pay_tbl.setColumnWidth(ci, w)

        self._tabs.addTab(self._inv_tbl, 'Invoices')
        self._tabs.addTab(self._pay_tbl, 'Payments')
        lay.addWidget(self._tabs)
        close = SecondaryBtn('Close', 40); close.clicked.connect(self.close)
        lay.addWidget(close)

    def _load(self):
        cur = self.p._currency
        try:
            c = self.p.api.get_customer(self.cid)
            if c:
                self._header.setText(
                    f"<b>{c.get('name','')}</b> &nbsp; "
                    f"Phone: {c.get('phone','') or '—'} &nbsp; "
                    f"Email: {c.get('email','') or '—'}<br>"
                    f"Outstanding: <b style='color:{C['err']};'>{_fmt(c.get('total_outstanding',0), cur)}</b>   "
                    f"Total Paid: <b style='color:{C['ok']};'>{_fmt(c.get('total_paid',0), cur)}</b>   "
                    f"Customer credit: <b>{_fmt(c.get('unapplied_credit',0), cur)}</b>   "
                    f"Open Invoices: <b>{len([i for i in (c.get('invoices') or []) if i.get('status') not in ('paid','cancelled')])}</b>")

                # Invoices
                self._inv_tbl.setRowCount(0)
                for i, inv in enumerate(c.get('invoices', [])):
                    self._inv_tbl.insertRow(i)
                    self._inv_tbl.setItem(i, 0, tbl_item(inv.get('invoice_number', '')))
                    self._inv_tbl.setItem(i, 1, tbl_item(inv.get('receipt_number', '') or ''))
                    self._inv_tbl.setItem(i, 2, tbl_right(_fmt(inv.get('total_amount', 0), cur)))
                    self._inv_tbl.setItem(i, 3, tbl_right(_fmt(inv.get('amount_paid', 0), cur), C['ok']))
                    bal = float(inv.get('balance', 0))
                    self._inv_tbl.setItem(i, 4, tbl_right(
                        _fmt(bal, cur), C['err'] if bal > 0 else C['ok']))
                    self._inv_tbl.setItem(i, 5, tbl_center(
                        _status_label(inv.get('status', '')),
                        _status_color(inv.get('status', ''))))
                    self._inv_tbl.setItem(i, 6, tbl_item(
                        (inv.get('created_at', '') or '')[:16]))

                # Payments
                self._pay_tbl.setRowCount(0)
                for i, p in enumerate(c.get('payments', [])):
                    self._pay_tbl.insertRow(i)
                    self._pay_tbl.setItem(i, 0, tbl_item(p.get('payment_receipt', '')))
                    self._pay_tbl.setItem(i, 1, tbl_item(p.get('invoice_number', '') or ''))
                    self._pay_tbl.setItem(i, 2, tbl_right(_fmt(p.get('amount', 0), cur), C['ok']))
                    self._pay_tbl.setItem(i, 3, tbl_center(p.get('payment_method', '').title()))
                    self._pay_tbl.setItem(i, 4, tbl_right(_fmt(p.get('balance_after', 0), cur)))
                    self._pay_tbl.setItem(i, 5, tbl_item((p.get('created_at', '') or '')[:16]))
        except Exception as e:
            _log.warning(f"CustomerLedger: {e}")

class _SaleDebtDetailDialog(QDialog):
    """Sale details for credit: method, customer, original, paid, outstanding + debt history."""

    def __init__(self, parent_tab: DebtTab, sale_id=None, invoice_id=None):
        super().__init__()
        self.p = parent_tab
        self.sale_id = sale_id
        self.invoice_id = invoice_id
        self.setWindowTitle("Sale / Debt Details")
        self.setMinimumSize(640, 420)
        apply_themed_dialog(self)
        self._build()
        self._load()

    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)
        lay.addWidget(H2("Credit Sale Details"))
        self._info = QLabel()
        self._info.setWordWrap(True)
        self._info.setTextFormat(Qt.RichText)
        self._info.setStyleSheet(
            f"color:{C['text']};font-size:13px;background:{C['card']};"
            f"border:1px solid {C['border']};border-radius:8px;padding:14px;")
        lay.addWidget(self._info)

        self._items_tbl = QTableWidget(0, 4)
        self._items_tbl.setHorizontalHeaderLabels(['Product', 'Qty', 'Price', 'Total'])
        self._items_tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self._items_tbl.verticalHeader().setVisible(False)
        self._items_tbl.setEditTriggers(QTableWidget.NoEditTriggers)
        self._items_tbl.setMaximumHeight(180)
        lay.addWidget(self._items_tbl)

        br = QHBoxLayout()
        hist = PrimaryBtn("View Debt History", 42)
        hist.clicked.connect(self._open_history)
        br.addWidget(hist, 1)

        view_sale = SecondaryBtn("View Receipt", 42)
        view_sale.clicked.connect(self._view_receipt)
        br.addWidget(view_sale, 1)

        self._edit_sale_btn = PrimaryBtn("Edit Sale…", 42)
        self._edit_sale_btn.setToolTip(
            "Super Admin — edit the linked sale (or reinstate if voided)")
        self._edit_sale_btn.clicked.connect(self._edit_sale)
        self._edit_sale_btn.setVisible(False)
        br.addWidget(self._edit_sale_btn, 1)

        self._del_btn = DangerBtn("Delete Debt…", 42)
        self._del_btn.setToolTip(
            "Delete unpaid debt (restocks linked sale). Super-Admin PIN required.")
        self._del_btn.clicked.connect(self._delete_debt)
        self._del_btn.setVisible(False)
        br.addWidget(self._del_btn, 1)

        close = SecondaryBtn("Close", 42)
        close.clicked.connect(self.close)
        br.addWidget(close, 1)
        lay.addLayout(br)

    def _load(self):
        cur = self.p._currency
        sale = {}
        try:
            if self.sale_id:
                sale = self.p.api.get_sale(int(self.sale_id)) or {}
        except Exception as e:
            _log.warning(f"SaleDebtDetail: {e}")
        debt = sale.get("debt") or {}
        if not debt and self.invoice_id:
            try:
                debt = self.p.api.get_debt_invoice(int(self.invoice_id)) or {}
            except Exception:
                debt = {}
        if debt and not self.invoice_id:
            self.invoice_id = debt.get("id")
        self._debt = debt
        method = (sale.get("payment_method") or "credit").replace("_", " ").title()
        cust = sale.get("customer_name") or debt.get("customer_name") or "?"
        original = float(sale.get("debt_original") or debt.get("total_amount") or sale.get("total") or 0)
        paid = float(sale.get("debt_paid") or debt.get("amount_paid") or 0)
        bal = float(sale.get("debt_outstanding") or debt.get("balance") or 0)
        rn = sale.get("receipt_number") or debt.get("receipt_number") or "?"
        inv = debt.get("invoice_number") or sale.get("debt_invoice_number") or "?"
        status = debt.get("status") or sale.get("debt_status") or sale.get("status") or "?"
        self._info.setText(
            f"<b>Receipt:</b> {rn}<br>"
            f"<b>Debt Invoice:</b> {inv}<br>"
            f"<b>Payment Method:</b> {method}<br>"
            f"<b>Customer:</b> {cust}<br>"
            f"<b>Sale Date:</b> {(sale.get('created_at') or debt.get('sale_date') or '')[:16] or '?'}<br>"
            f"<b>Sale status:</b> {(sale.get('status') or '—')}<br>"
            f"<b>Original:</b> {_fmt(original, cur)} &nbsp; "
            f"<b>Paid:</b> {_fmt(paid, cur)} &nbsp; "
            f"<b style='color:{C['err']};'>Outstanding:</b> {_fmt(bal, cur)}<br>"
            f"<b>Status:</b> {_status_label(status)}"
        )

        items = sale.get('items') or []
        self._items_tbl.setRowCount(0)
        for i, it in enumerate(items):
            self._items_tbl.insertRow(i)
            vals = [
                it.get('product_name') or '—',
                f"{float(it.get('quantity') or 0):g}",
                f"{float(it.get('unit_price') or 0):,.2f}",
                f"{float(it.get('total') or 0):,.2f}",
            ]
            for j, v in enumerate(vals):
                self._items_tbl.setItem(i, j, QTableWidgetItem(v))
        if not items:
            self._items_tbl.insertRow(0)
            empty = QTableWidgetItem('No line items (sale may be missing)')
            empty.setFlags(Qt.ItemIsEnabled)
            self._items_tbl.setItem(0, 0, empty)
            self._items_tbl.setSpan(0, 0, 1, 4)

        # Superadmin can edit / reinstate the linked sale
        try:
            role = (self.p.user.get('role') or '').lower()
            self._edit_sale_btn.setVisible(bool(self.sale_id) and role == 'superadmin')
            if (sale.get('status') or '').lower() in ('void', 'voided'):
                self._edit_sale_btn.setText('Reinstate & Edit Sale…')
            else:
                self._edit_sale_btn.setText('Edit Sale…')
        except Exception:
            self._edit_sale_btn.setVisible(False)

        # Show delete/write-off for open debts with remaining balance (superadmin)
        try:
            from desktop.utils.security import can_delete_debt
            st = (status or '').lower()
            show_del = (
                bool(self.invoice_id)
                and can_delete_debt(self.p.user)
                and st not in ('paid', 'cancelled', 'written_off')
                and bal > 0.009
            )
            self._del_btn.setVisible(show_del)
            if show_del:
                self._del_btn.setText(
                    'Write Off Debt…' if paid > 0.009 else 'Delete Debt…')
        except Exception:
            self._del_btn.setVisible(False)

    def _view_receipt(self):
        if not self.sale_id:
            QMessageBox.information(self, "No Sale", "No linked sale for this debt.")
            return
        from desktop.dialogs.receipt_detail_dialog import open_receipt_detail
        if open_receipt_detail(
            self.p.api, self, sale_id=int(self.sale_id),
            currency=self.p._currency, user=self.p.user,
        ):
            self._load()

    def _edit_sale(self):
        if not self.sale_id:
            return
        from desktop.dialogs.edit_sale_dialog import prompt_edit_sale
        sale = {}
        try:
            sale = self.p.api.get_sale(int(self.sale_id)) or {}
        except Exception:
            sale = {}
        rn = sale.get('receipt_number') or ''
        if not rn:
            QMessageBox.warning(self, "Missing", "Could not resolve receipt number.")
            return
        if prompt_edit_sale(
            self.p.api, self, receipt_prefill=rn,
            currency=self.p._currency, user=self.p.user, allow_voided=True,
        ):
            self._load()

    def _open_history(self):
        if not self.invoice_id:
            QMessageBox.information(self, "No Debt", "No linked debt invoice for this sale.")
            return
        dlg = _InvoiceHistoryDialog(self.p, int(self.invoice_id))
        dlg.exec_()

    def _delete_debt(self):
        if not self.invoice_id:
            return
        debt = getattr(self, '_debt', None) or {}
        from desktop.utils.security import prompt_delete_debt
        ok = prompt_delete_debt(
            self.p.api, self,
            int(self.invoice_id),
            invoice_number=debt.get('invoice_number') or '',
            customer_name=debt.get('customer_name') or '',
            balance=float(debt.get('balance') or 0),
            amount_paid=float(debt.get('amount_paid') or 0),
            currency=self.p._currency,
            user=self.p.user,
        )
        if ok:
            self.accept()
            try:
                mw = self.window()
                tabs = getattr(mw, '_tabs', None) or {}
                inv = tabs.get('inventory')
                if inv is not None and hasattr(inv, 'refresh'):
                    inv.refresh()
                dash = tabs.get('dashboard')
                if dash is not None and hasattr(dash, '_load'):
                    dash._load()
            except Exception:
                pass


class _DebtResolutionDialog(QDialog):
    """Reverse one repayment. The original sale is not cancelled."""

    def __init__(self, parent_tab, invoice_id):
        super().__init__(parent_tab)
        self.p = parent_tab
        self.invoice_id = int(invoice_id)
        self.setWindowTitle('Debt Resolution Centre')
        self.setMinimumWidth(560)
        self._detail = {}
        apply_themed_dialog(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(10)
        lay.addWidget(H2('Debt Resolution Centre'))
        self._operation = QComboBox()
        self._operation.addItem('Reverse Payment / Restore Debt', 'reverse')
        self._operation.addItem('Cancel Sale & Reverse Debt', 'cancel')
        self._operation.addItem('Debt Adjustment / Write-Off', 'writeoff')
        self._operation.setMinimumHeight(36)
        self._operation.currentIndexChanged.connect(self._show_preview)
        lay.addWidget(self._operation)
        self._summary = QLabel('Loading…')
        self._summary.setWordWrap(True)
        lay.addWidget(self._summary)
        self._payments = QComboBox()
        self._payments.setMinimumHeight(36)
        lay.addWidget(self._payments)
        self._reason = QLineEdit()
        self._reason.setPlaceholderText('Why this payment is being reversed')
        self._reason.setMinimumHeight(36)
        lay.addWidget(self._reason)
        self._outcome = QComboBox()
        self._outcome.addItem('Money was never received', 'never_received')
        self._outcome.addItem('Money was received and has been refunded', 'refunded')
        self._outcome.setMinimumHeight(36)
        lay.addWidget(self._outcome)
        self._amount = QLineEdit()
        self._amount.setPlaceholderText('Amount to write off')
        self._amount.setMinimumHeight(36)
        lay.addWidget(self._amount)
        self._pin = QLineEdit()
        self._pin.setEchoMode(QLineEdit.Password)
        self._pin.setPlaceholderText('Super Admin PIN')
        self._pin.setMinimumHeight(36)
        lay.addWidget(self._pin)
        self._preview = QLabel('')
        self._preview.setWordWrap(True)
        lay.addWidget(self._preview)
        row = QHBoxLayout()
        cancel = SecondaryBtn('Close', 40)
        cancel.clicked.connect(self.reject)
        self._go = PrimaryBtn('Reverse payment', 40)
        self._go.clicked.connect(self._reverse)
        row.addWidget(cancel)
        row.addWidget(self._go)
        lay.addLayout(row)
        self._load()
        self._payments.currentIndexChanged.connect(self._show_preview)

    def _load(self):
        detail = self.p.api.debt_resolution_preview(self.invoice_id) or {}
        self._detail = detail
        if detail.get('error'):
            self._summary.setText(detail['error'])
            return
        inv = detail.get('invoice') or {}
        sale = detail.get('sale') or {}
        self._summary.setText(
            f"{inv.get('customer_name') or 'Customer'} · {inv.get('invoice_number')}\n"
            f"Outstanding {_fmt(detail.get('outstanding') or 0, self.p._currency)}. "
            f"Sale {sale.get('receipt_number') or '—'} stays {sale.get('status') or 'unchanged'}. "
            f"Stock is not restored."
        )
        self._payments.clear()
        for pay in detail.get('payments') or []:
            if int(pay.get('reversed') or 0) == 1:
                continue
            self._payments.addItem(
                f"{pay.get('payment_receipt')} · {_fmt(pay.get('amount') or 0, self.p._currency)}",
                pay,
            )
        self._show_preview()

    def _show_preview(self):
        op = str(self._operation.currentData() or 'reverse')
        self._payments.setVisible(op == 'reverse')
        self._outcome.setVisible(op == 'reverse')
        self._amount.setVisible(op == 'writeoff')
        self._pin.setVisible(op == 'writeoff')
        labels = {
            'reverse': 'Reverse payment',
            'cancel': 'Cancel sale',
            'writeoff': 'Write off',
        }
        self._go.setText(labels[op])
        detail = self._detail or {}
        now = float(detail.get('outstanding') or 0)
        money = float(detail.get('money_received') or 0)
        if op == 'cancel':
            lines = detail.get('lines') or []
            stock = ', '.join(
                f"{line.get('product_name')} {line.get('eligible')}" for line in lines
            ) or 'no stock lines'
            self._preview.setText(
                f"Outstanding {_fmt(now, self.p._currency)} will be cleared. "
                f"Money received {_fmt(money, self.p._currency)}. "
                f"Eligible stock: {stock}."
            )
            return
        if op == 'writeoff':
            self._preview.setText(
                f"Current debt {_fmt(now, self.p._currency)}. "
                f"The sale stays valid. Stock is not restored. A write-off is not a repayment."
            )
            return
        pay = self._payments.currentData()
        if not pay:
            self._preview.setText('There is no repayment to reverse.')
            return
        nxt = round(now + float(pay.get('amount') or 0), 2)
        self._preview.setText(
            f"Current debt {_fmt(now, self.p._currency)}. "
            f"This reversal {_fmt(pay.get('amount') or 0, self.p._currency)}. "
            f"New debt {_fmt(nxt, self.p._currency)}."
        )

    def _reverse(self):
        op = str(self._operation.currentData() or 'reverse')
        if op == 'cancel':
            self._cancel()
            return
        if op == 'writeoff':
            self._write_off()
            return
        pay = self._payments.currentData()
        reason = self._reason.text().strip()
        if not pay:
            QMessageBox.warning(self, 'Resolution', 'Choose a repayment.')
            return
        if len(reason) < 3:
            QMessageBox.warning(self, 'Resolution', 'Enter why this payment is being reversed.')
            return
        if QMessageBox.question(
            self, 'Reverse payment',
            self._preview.text() + '\n\nThe original sale stays valid.',
        ) != QMessageBox.Yes:
            return
        result = self.p.api.reverse_debt_payment(
            int(pay['id']), reason,
            money_outcome=str(self._outcome.currentData() or 'never_received'),
        )
        if result.get('error'):
            QMessageBox.warning(self, 'Resolution', result['error'])
            return
        QMessageBox.information(
            self, 'Reversed',
            f"Outstanding is now {_fmt(result.get('balance') or 0, self.p._currency)}. "
            f"The sale was not cancelled.",
        )
        self.accept()

    def _cancel(self):
        reason = self._reason.text().strip()
        if len(reason) < 3:
            QMessageBox.warning(self, 'Resolution', 'Enter why this sale is being cancelled.')
            return
        detail = self._detail or {}
        money = float(detail.get('money_received') or 0)
        refund_status = 'pending' if money > 0.009 else 'none'
        restore = [
            {'product_id': line.get('product_id'), 'quantity': line.get('eligible') or 0}
            for line in (detail.get('lines') or []) if line.get('product_id')
        ]
        if QMessageBox.question(
            self, 'Cancel sale',
            self._preview.text() + '\n\nThis cancels the original sale. It does not invent a cash refund.',
        ) != QMessageBox.Yes:
            return
        result = self.p.api.cancel_sale_resolve_debt(
            self.invoice_id, reason,
            refund_status=refund_status,
            restore=restore,
        )
        if result.get('error'):
            QMessageBox.warning(self, 'Resolution', result['error'])
            return
        QMessageBox.information(
            self, 'Sale cancelled',
            f"The debt is cleared. Refund status: {result.get('refund_status')}.",
        )
        self.accept()

    def _write_off(self):
        reason = self._reason.text().strip()
        text = self._amount.text().strip()
        parsed = parse_typed_amount(text)
        if text and parsed is None:
            QMessageBox.warning(self, 'Resolution', 'Type the amount as a number, for example 1500 or 1,500.')
            return
        amount = round(parsed or 0, 2)
        if amount <= 0:
            QMessageBox.warning(self, 'Resolution', 'Enter the amount to write off.')
            return
        if len(reason) < 3:
            QMessageBox.warning(self, 'Resolution', 'Enter why this balance is being reduced.')
            return
        if QMessageBox.question(
            self, 'Write off',
            self._preview.text() + f"\n\nWrite off {_fmt(amount, self.p._currency)}.",
        ) != QMessageBox.Yes:
            return
        result = self.p.api.write_off_debt(
            self.invoice_id, amount, reason, pin=self._pin.text().strip(),
        )
        if result.get('error'):
            QMessageBox.warning(self, 'Resolution', result['error'])
            return
        QMessageBox.information(
            self, 'Written off',
            f"Outstanding is now {_fmt(result.get('balance') or 0, self.p._currency)}. "
            f"The sale was not cancelled.",
        )
        self.accept()
