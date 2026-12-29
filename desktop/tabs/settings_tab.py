"""MBT POS - Settings | MugoByte Technologies"""
import sys, os, threading, time
from PyQt5.QtWidgets import *
from PyQt5.QtCore    import *
from PyQt5.QtGui     import *
from desktop.utils.theme   import C, MBT_STYLESHEET, qss_alpha
from desktop.utils.widgets import (Card, H2, Caption, PrimaryBtn, SecondaryBtn,
                                    DangerBtn, make_form, FormRow, Field, page_layout,
                                    section_card, page_intro, GhostBtn)

_PR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class SettingsTab(QWidget):
    def __init__(self, api, user, db_path, config_getter):
        super().__init__()
        self.api = api; self.user = user
        self.db_path = db_path; self.config_getter = config_getter
        self._config_version = 0
        self._dirty = False
        self._suspend_dirty = False
        self._polling = False
        self._cf_setup_running = False
        self._jump_scroll_lock = False
        self._build()

    def _open_my_password(self):
        win = self.window()
        opener = getattr(win, '_change_my_password', None)
        if opener is not None:
            opener()

    def _jump_section(self, key: str):
        w = (getattr(self, '_section_anchors', {}) or {}).get(key)
        scroll = getattr(self, '_scroll', None)
        if not w or not scroll:
            return
        self._jump_scroll_lock = True
        try:
            # Ensure geometry is current, then scroll so section sits near top
            target = w.mapTo(scroll.widget(), w.rect().topLeft())
            scroll.verticalScrollBar().setValue(max(0, target.y() - 12))
        except Exception:
            pass
        self._set_jump_active(key)
        QTimer.singleShot(120, lambda: setattr(self, '_jump_scroll_lock', False))

    def _set_jump_active(self, key: str):
        for k, b in (getattr(self, '_jump_btns', {}) or {}).items():
            b.blockSignals(True)
            b.setChecked(k == key)
            b.blockSignals(False)
        self._paint_jump_nav()

    def _on_jump_scroll(self, _value=None):
        """Scroll-spy: highlight Jump pill for the section nearest the viewport top."""
        if getattr(self, '_jump_scroll_lock', False):
            return
        scroll = getattr(self, '_scroll', None)
        anchors = getattr(self, '_section_anchors', None) or {}
        if not scroll or not anchors:
            return
        try:
            view_top = int(scroll.verticalScrollBar().value())
            # Prefer the last section whose top has scrolled past the sticky offset
            best_key = None
            best_y = -10**9
            for key, w in anchors.items():
                if w is None:
                    continue
                top = int(w.mapTo(scroll.widget(), w.rect().topLeft()).y())
                if top <= view_top + 48 and top >= best_y:
                    best_y = top
                    best_key = key
            if best_key is None:
                # Above first section — first jump key
                best_key = next(iter(anchors.keys()), None)
            if best_key:
                active = None
                for k, b in (self._jump_btns or {}).items():
                    if b.isChecked():
                        active = k
                        break
                if active != best_key:
                    self._set_jump_active(best_key)
        except Exception:
            pass

    def _update_settings_fold_cue(self, *_args):
        cue = getattr(self, '_fold_cue', None)
        scroll = getattr(self, '_scroll', None)
        if cue is None or scroll is None:
            return
        try:
            bar = scroll.verticalScrollBar()
            remaining = bar.maximum() - bar.value()
            cue.setVisible(bar.maximum() > 24 and remaining > 40)
        except Exception:
            cue.setVisible(False)

    def _paint_jump_nav(self):
        from desktop.utils.theme import qss_alpha, RADIUS
        r = RADIUS['md']
        for k, b in (getattr(self, '_jump_btns', {}) or {}).items():
            if b.isChecked():
                b.setStyleSheet(
                    f"QPushButton{{background:{qss_alpha(C['gold'], 0.22)}; color:{C['gold']}; "
                    f"border:1px solid {qss_alpha(C['gold'], 0.45)}; border-radius:{r}px; "
                    f"font-size:12px; font-weight:700; padding:4px 10px;}}"
                )
            else:
                b.setStyleSheet(
                    f"QPushButton{{background:transparent; color:{C['text2']}; "
                    f"border:1px solid {C['border']}; border-radius:{r}px; "
                    f"font-size:12px; font-weight:600; padding:4px 10px;}}"
                    f"QPushButton:hover{{color:{C['gold']}; border-color:{C['gold']};}}"
                )

    # ── Build UI ──────────────────────────────────────────────────────────────

    def _build(self):
        # Sticky chrome (intro + Jump) above scroll so scroll-spy stays visible
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        head = QWidget()
        head.setObjectName('settingsStickyHead')
        head.setStyleSheet(f"QWidget#settingsStickyHead {{ background:{C['surface']}; }}")
        head_lay = QVBoxLayout(head)
        head_lay.setContentsMargins(20, 18, 20, 8)
        head_lay.setSpacing(10)

        self._section_anchors = {}

        save_top = PrimaryBtn('Save Changes', 40)
        try:
            from desktop.utils.nav_icons import apply_button_icon
            apply_button_icon(save_top, 'save', 16)
        except Exception:
            pass
        save_top.clicked.connect(self._save)
        intro, _ = page_intro(
            'Settings',
            'Configure your shop, receipts, sync and integrations.',
            save_top)
        head_lay.addLayout(intro)

        jump = QWidget()
        jump.setObjectName('settingsJumpNav')
        jl = QHBoxLayout(jump)
        jl.setContentsMargins(0, 0, 0, 4)
        jl.setSpacing(6)
        jl.addWidget(QLabel('Jump:'))
        self._jump_btns = {}
        for key, label in (
            ('shop', 'Shop'),
            ('receipts', 'Receipts'),
            ('mpesa', 'M-Pesa'),
            ('sync', 'Sync'),
            ('workflow', 'Checkout'),
            ('cloud', 'Cloud'),
        ):
            b = GhostBtn(label, 28)
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._jump_section(k))
            self._jump_btns[key] = b
            jl.addWidget(b)
        jl.addStretch(1)
        if self._jump_btns.get('shop'):
            self._jump_btns['shop'].setChecked(True)
        self._paint_jump_nav()
        head_lay.addWidget(jump)
        self._save_status = QLabel('Loading saved settings…')
        self._save_status.setWordWrap(True)
        self._save_status.setStyleSheet(
            f"color:{C['text2']}; font-size:12px; background:transparent;")
        head_lay.addWidget(self._save_status)
        outer.addWidget(head)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setStyleSheet(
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
        lay.setContentsMargins(20, 8, 20, 24)
        lay.setSpacing(16)
        self._scroll.setWidget(inner)
        outer.addWidget(self._scroll, 1)
        try:
            self._scroll.verticalScrollBar().valueChanged.connect(self._on_jump_scroll)
            self._scroll.verticalScrollBar().valueChanged.connect(self._update_settings_fold_cue)
            self._scroll.verticalScrollBar().rangeChanged.connect(
                lambda *_: self._update_settings_fold_cue())
        except Exception:
            pass

        self._fold_cue = QLabel('↓  More settings below — scroll to continue')
        self._fold_cue.setAlignment(Qt.AlignCenter)
        self._fold_cue.setStyleSheet(
            f"color:{C['gold']}; font-size:11px; font-weight:700; "
            f"background:{qss_alpha(C['gold'], 0.12)}; border:1px solid {qss_alpha(C['gold'], 0.35)}; "
            f"border-radius:8px; padding:8px 12px; margin:0 20px 10px 20px;")
        outer.addWidget(self._fold_cue)
        QTimer.singleShot(0, self._update_settings_fold_cue)

        # ── Shop information (Lovable section card) ───────────────────────────
        sg, sf_body = section_card('*', 'Shop Information', 'Shown on receipts & reports')
        self._section_anchors['shop'] = sg
        sf = make_form(); sf_w = QWidget(); sf_w.setLayout(sf)
        self.shop_name    = Field('Required — shown on receipts & reports')
        self.shop_address = Field('Street or area (optional)')
        self.shop_phone   = Field('+254 700 000 000')
        self.currency     = QComboBox(); self.currency.setMinimumHeight(40)
        for c in ['KES','USD','EUR','GBP','TZS','UGX','ZAR']: self.currency.addItem(c)
        self.tax_rate = QDoubleSpinBox()
        self.tax_rate.setRange(0, 100); self.tax_rate.setDecimals(1)
        self.tax_rate.setSuffix(' %'); self.tax_rate.setMinimumHeight(40)
        # Hide stepper arrows — avoids clipped control next to "%" affix
        self.tax_rate.setButtonSymbols(QDoubleSpinBox.NoButtons)
        for lbl, w in [('Shop Name *', self.shop_name), ('Address', self.shop_address),
                       ('Phone', self.shop_phone)]:
            FormRow(lbl, w, sf)
        self.currency.hide()
        self.tax_rate.hide()
        sf_body.addWidget(sf_w)
        lay.addWidget(sg)

        # ── Receipt & printing ────────────────────────────────────────────────
        pg, pf_body = section_card('=', 'Receipt Printing', 'Thermal printer and receipt layout')
        self._section_anchors['receipts'] = pg
        pf = make_form(); pf_w = QWidget(); pf_w.setLayout(pf)
        self.receipt_footer = Field('Thank you for shopping with us!')
        self.auto_print = QCheckBox('Print automatically after each sale')
        self.auto_print.setMinimumHeight(36)
        self.printer_port = Field('USB, COM3, or /dev/usb/lp0')
        self.printer_name = Field('Windows printer name, if one is installed')
        self.printer_connection = QComboBox()
        self.printer_connection.setMinimumHeight(40)
        for label in ('USB', 'LAN', 'Windows'):
            self.printer_connection.addItem(label, label)
        self.printer_host = Field('LAN address, for example 192.168.1.50')
        self.paper_size = QComboBox()
        self.paper_size.setMinimumHeight(40)
        self.paper_size.addItem('80mm', '80')
        self.paper_size.addItem('58mm', '58')
        self.printer_language = QComboBox()
        self.printer_language.setMinimumHeight(40)
        self.printer_language.addItem('ESC/POS thermal', 'escpos')
        self.printer_language.addItem('Windows driver', 'driver')
        self.document_policy = QComboBox()
        self.document_policy.setMinimumHeight(40)
        from printing.sale_documents import POLICY_CHOICES
        for code, label, _text in POLICY_CHOICES:
            self.document_policy.addItem(f'{code} · {label}', code)
        self.document_policy.currentIndexChanged.connect(self._sync_policy_help)
        self.document_policy_help = QLabel('')
        self.document_policy_help.setWordWrap(True)
        self.print_customer_copy = QCheckBox('Print a customer copy')
        self.print_duplicate_copy = QCheckBox('Print a duplicate copy when this is turned on')
        self.show_document_preview = QCheckBox('Show the document before printing')
        self.allow_cashier_doc_override = QCheckBox('Allow an authorised cashier to change the document')
        self.allow_reprint = QCheckBox('Allow later reprinting')
        self.allow_reprint.setChecked(True)
        self.allow_reprint.setEnabled(False)
        for box in (
            self.print_customer_copy, self.print_duplicate_copy,
            self.show_document_preview, self.allow_cashier_doc_override, self.allow_reprint,
        ):
            box.setMinimumHeight(32)
        for lbl, w in [
            ('Receipt footer', self.receipt_footer),
            ('Document', self.document_policy),
            ('', self.document_policy_help),
            ('Printer name', self.printer_name),
            ('Connection', self.printer_connection),
            ('LAN address', self.printer_host),
            ('Paper', self.paper_size),
            ('Printer language', self.printer_language),
            ('Printer port', self.printer_port),
            ('', self.auto_print),
            ('', self.print_customer_copy),
            ('', self.print_duplicate_copy),
            ('', self.show_document_preview),
            ('', self.allow_cashier_doc_override),
            ('', self.allow_reprint),
        ]:
            FormRow(lbl, w, pf)
        self._sync_policy_help()
        test_btn = SecondaryBtn('Print Test Page', 40)
        test_btn.setFixedWidth(180); test_btn.clicked.connect(self._test_print)
        pf.addRow(QLabel(''), test_btn)
        pf_body.addWidget(pf_w)
        lay.addWidget(pg)

        # ── M-Pesa (per shop — no customer accounts) ───────────────────────────
        mg, mf_body = section_card('$', 'M-Pesa Payments', 'Till / Paybill shown on receipts')
        self._section_anchors['mpesa'] = mg
        mf = make_form(); mf_w = QWidget(); mf_w.setLayout(mf)
        # Receipt numbers for manual M-Pesa. Phone prompts are set up in the M-Pesa setup dialog.
        self.mpesa_mode = QComboBox()
        self.mpesa_mode.addItems(['Manual (Till / Paybill on receipt)'])
        self.mpesa_mode.hide()
        self.mpesa_till = Field('e.g. 123456')
        self.mpesa_paybill = Field('e.g. 400200')
        self.mpesa_business = Field('Name shown on receipt')
        mpesa_hint = QLabel(
            'Manual M-Pesa always works: the customer pays this Till/Paybill and the cashier types the code. '
            'To send the PIN prompt to the customer\'s phone, open M-Pesa Setup & Profiles below. '
            'A prompt is only paid once Safaricom confirms it. Do not type a customer PIN into this till.')
        mpesa_hint.setWordWrap(True)
        mpesa_hint.setStyleSheet(f"color:{C['text2']}; font-size:12px; background:transparent;")
        for lbl, w in [('Till Number', self.mpesa_till),
                       ('Paybill (optional)', self.mpesa_paybill), ('Business Name', self.mpesa_business)]:
            FormRow(lbl, w, mf)
        mf.addRow(mpesa_hint)
        from desktop.pos.mpesa_setup_dialog import MpesaStatusPanel
        self.mpesa_status_panel = MpesaStatusPanel(self.user, self, on_open=self._open_mpesa_setup)
        mf.addRow(self.mpesa_status_panel)
        self.daraja_gateway_url = Field('Leave empty')
        self.daraja_env = QComboBox()
        self.daraja_env.addItem('Set per profile in M-Pesa Setup')
        self.daraja_env.hide()  # the environment lives on each M-Pesa profile now
        self.daraja_status = QLabel('')
        self.daraja_status.setWordWrap(True)
        self.daraja_status.setStyleSheet(f"color:{C['text2']}; font-size:12px; background:transparent;")
        self.mpesa_advanced_toggle = QCheckBox('Show advanced (legacy payment gateway)')
        mf.addRow(self.mpesa_advanced_toggle)
        self.mpesa_advanced = QWidget()
        adv = make_form(); self.mpesa_advanced.setLayout(adv)
        FormRow('Advanced: legacy gateway URL', self.daraja_gateway_url, adv)
        test_gateway = SecondaryBtn('Test gateway health', 40)
        test_gateway.setFixedWidth(200)
        test_gateway.clicked.connect(self._test_daraja_gateway)
        adv.addRow(QLabel(''), test_gateway)
        adv.addRow(self.daraja_status)
        self.mpesa_advanced.setVisible(False)
        self.mpesa_advanced_toggle.toggled.connect(self.mpesa_advanced.setVisible)
        mf.addRow(self.mpesa_advanced)
        self.daraja_gateway_url.textChanged.connect(lambda _t: self._refresh_daraja_readiness())
        self._refresh_daraja_readiness()
        mf_body.addWidget(mf_w)
        lay.addWidget(mg)

        # ── Payment Variance (M-Pesa / Till excess) ───────────────────────────
        vg, vf_body = section_card('=', 'Payment Variance', 'Excess M-Pesa / Till payment handling')
        vf = make_form(); vf_w = QWidget(); vf_w.setLayout(vf)
        self.variance_enabled = QCheckBox('Enable payment variance handling on Till / M-Pesa')
        self.variance_enabled.setMinimumHeight(36)
        self.variance_enable_deposits = QCheckBox('Allow Customer Deposit / Advance (store credit)')
        self.variance_enable_deposits.setMinimumHeight(36)
        self.variance_enable_tips = QCheckBox('Allow Tip allocation')
        self.variance_enable_tips.setMinimumHeight(36)
        self.variance_enable_transport = QCheckBox('Allow Transport / Delivery Fee allocation')
        self.variance_enable_transport.setMinimumHeight(36)
        self.variance_require_customer = QCheckBox('Require customer for deposits and advances')
        self.variance_require_customer.setMinimumHeight(36)
        # Hidden until a real post-finalize refund path exists (avoid UI-only setting).
        self.variance_allow_refund = QCheckBox('Allow refunding excess after sale is finalized')
        self.variance_allow_refund.hide()
        self.variance_max_cashier = QDoubleSpinBox()
        self.variance_max_cashier.setRange(0, 99999999)
        self.variance_max_cashier.setDecimals(2)
        self.variance_max_cashier.setMinimumHeight(40)
        self.variance_max_cashier.setPrefix('KES ')
        var_hint = QLabel(
            'When Received Amount exceeds the sale total, cashiers must choose how to allocate '
            'the excess (change, deposit, tip, transport, advance, or miscellaneous). '
            'Amounts above the max below require manager / super-admin PIN approval. '
            'Tips and transport are separate revenue — they do not inflate product sales. '
            'Voiding a sale always reverses deposits/credit for accounting integrity.')
        var_hint.setWordWrap(True)
        var_hint.setStyleSheet(f"color:{C['text2']}; font-size:12px; background:transparent;")
        FormRow('', self.variance_enabled, vf)
        FormRow('', self.variance_enable_deposits, vf)
        FormRow('', self.variance_enable_tips, vf)
        FormRow('', self.variance_enable_transport, vf)
        FormRow('', self.variance_require_customer, vf)
        FormRow('Max cashier-approvable variance', self.variance_max_cashier, vf)
        vf.addRow(var_hint)
        vf_body.addWidget(vf_w)
        lay.addWidget(vg)

        # ── Cash Rounding (Sales) ─────────────────────────────────────────────
        from desktop.utils.cash_rounding_service import MODE_LABELS
        cg, cf_body = section_card('$', 'Cash Rounding', 'Sales — round final cash amount only')
        cf = make_form(); cf_w = QWidget(); cf_w.setLayout(cf)
        self.cash_rounding_enabled = QCheckBox('Enable cash rounding')
        self.cash_rounding_enabled.setMinimumHeight(36)
        self.cash_rounding_apply_cash = QCheckBox('Apply to Cash')
        self.cash_rounding_apply_cash.setMinimumHeight(36)
        self.cash_rounding_apply_mpesa = QCheckBox('Apply to M-Pesa (not recommended)')
        self.cash_rounding_apply_mpesa.setMinimumHeight(36)
        self.cash_rounding_apply_card = QCheckBox('Apply to Card')
        self.cash_rounding_apply_card.setMinimumHeight(36)
        self.cash_rounding_apply_bank = QCheckBox('Apply to Bank / Cheque / Transfer')
        self.cash_rounding_apply_bank.setMinimumHeight(36)
        self.cash_rounding_mode = QComboBox()
        self.cash_rounding_mode.setMinimumHeight(42)
        self.cash_rounding_mode.setMinimumWidth(280)
        for key, label in MODE_LABELS:
            self.cash_rounding_mode.addItem(label, key)
        self.cash_rounding_value = QDoubleSpinBox()
        self.cash_rounding_value.setRange(1, 1000)
        self.cash_rounding_value.setDecimals(0)
        self.cash_rounding_value.setMinimumHeight(40)
        self.cash_rounding_value.setPrefix('KSh ')
        self.cash_rounding_value.setValue(5)
        round_hint = QLabel(
            'Rounds the final amount due only — product prices never change. '
            'Default: nearest KSh 5 for Cash. M-Pesa, Card, Bank and other electronic '
            'methods stay exact unless you enable them above. '
            'Mixed payments round the cash portion only '
            '(e.g. 137.50 with 100 M-Pesa → cash 37.50 rounds to 40). '
            'Refunds/voids reverse the rounding adjustment and refund the rounded amount paid.')
        round_hint.setWordWrap(True)
        round_hint.setStyleSheet(f"color:{C['text2']}; font-size:12px; background:transparent;")
        FormRow('', self.cash_rounding_enabled, cf)
        FormRow('', self.cash_rounding_apply_cash, cf)
        FormRow('', self.cash_rounding_apply_mpesa, cf)
        FormRow('', self.cash_rounding_apply_card, cf)
        FormRow('', self.cash_rounding_apply_bank, cf)
        FormRow('Rounding Mode', self.cash_rounding_mode, cf)
        FormRow('Rounding Value', self.cash_rounding_value, cf)
        cf.addRow(round_hint)
        cf_body.addWidget(cf_w)
        lay.addWidget(cg)

        # ── Finance (canonical finance config) ────────────────────────────────
        fg, ff_body = section_card(
            '\u2395', 'Finance',
            'Currency, tax, fiscal year, accounts, and profit rules')
        ff = make_form(); ff_w = QWidget(); ff_w.setLayout(ff)
        self.fin_currency = QComboBox(); self.fin_currency.setMinimumHeight(40)
        for c in ['KES', 'USD', 'EUR', 'GBP', 'TZS', 'UGX', 'ZAR']:
            self.fin_currency.addItem(c)
        self.fin_tax_rate = QDoubleSpinBox()
        self.fin_tax_rate.setRange(0, 100)
        self.fin_tax_rate.setDecimals(1)
        self.fin_tax_rate.setSuffix(' %')
        self.fin_tax_rate.setMinimumHeight(40)
        self.fin_tax_rate.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self.fin_receipt_tax = QCheckBox('Show tax line on receipts')
        self.fin_receipt_tax.setMinimumHeight(36)
        self.fin_fy_month = QComboBox(); self.fin_fy_month.setMinimumHeight(40)
        for i, name in enumerate(
            ['January', 'February', 'March', 'April', 'May', 'June',
             'July', 'August', 'September', 'October', 'November', 'December'],
            start=1):
            self.fin_fy_month.addItem(name, str(i))
        self.fin_method = QComboBox(); self.fin_method.setMinimumHeight(40)
        self.fin_method.addItem('Accrual (recommended for inventory shops)', 'accrual')
        self.fin_method.addItem('Cash basis', 'cash')
        self.fin_costing = QComboBox(); self.fin_costing.setMinimumHeight(40)
        self.fin_costing.addItem('Weighted average cost', 'weighted_avg')
        self.fin_costing.addItem('FIFO (first in, first out)', 'fifo')
        self.fin_cash_acct = Field('1000')
        self.fin_mpesa_acct = Field('1010')
        self.fin_bank_acct = Field('1020')
        self.fin_expense_cats = Field('6000,6100,6900 — expense account codes')
        self.fin_opening_note = Field('Optional note for opening balances / capital')
        self.fin_profit_cogs = QCheckBox('Gross profit uses inventory COGS from sales')
        self.fin_profit_cogs.setMinimumHeight(36)
        self.fin_profit_tips = QCheckBox('Include tips / transport in net profit reports')
        self.fin_profit_tips.setMinimumHeight(36)
        self.fin_round_off = QCheckBox('Use cash round-off rules (see Cash Rounding above)')
        self.fin_round_off.setMinimumHeight(36)
        for lbl, w in [
            ('Currency', self.fin_currency),
            ('Tax rate', self.fin_tax_rate),
            ('', self.fin_receipt_tax),
            ('Fiscal year starts', self.fin_fy_month),
            ('Accounting method', self.fin_method),
            ('Inventory costing', self.fin_costing),
            ('Default Cash account', self.fin_cash_acct),
            ('Default M-Pesa account', self.fin_mpesa_acct),
            ('Default Bank account', self.fin_bank_acct),
            ('Expense categories (codes)', self.fin_expense_cats),
            ('Opening balances note', self.fin_opening_note),
            ('', self.fin_profit_cogs),
            ('', self.fin_profit_tips),
            ('', self.fin_round_off),
        ]:
            FormRow(lbl, w, ff)
        fin_hint = QLabel(
            'These values persist in system settings and survive restart. '
            'Default Cash / M-Pesa / Bank codes must match Chart of Accounts. '
            'Cash Rounding (above) controls till round-off behaviour.')
        fin_hint.setWordWrap(True)
        fin_hint.setStyleSheet(f"color:{C['text2']}; font-size:12px; background:transparent;")
        ff.addRow(fin_hint)
        open_fin = SecondaryBtn('Open Finance Module', 40)
        open_fin.setFixedWidth(200)
        open_fin.clicked.connect(self._open_finance_module)
        ff.addRow(QLabel(''), open_fin)
        ff_body.addWidget(ff_w)
        lay.addWidget(fg)

        # ── Category Visual Settings ───────────────────────────────────────────
        cvg, cv_body = section_card(
            '*', 'Category Visual Settings',
            'Offline icons & tiles for POS and inventory')
        cvf = make_form(); cv_w = QWidget(); cv_w.setLayout(cvf)
        from desktop.utils.category_visuals import load_visual_prefs
        _cvp = load_visual_prefs()
        self.cv_tile_size = QSpinBox()
        self.cv_tile_size.setRange(32, 128)
        self.cv_tile_size.setValue(int(_cvp.get('tile_size', 48)))
        self.cv_tile_size.setMinimumHeight(40)
        self.cv_corner = QSpinBox()
        self.cv_corner.setRange(0, 32)
        self.cv_corner.setValue(int(_cvp.get('corner_radius', 12)))
        self.cv_corner.setMinimumHeight(40)
        self.cv_fit = QComboBox()
        self.cv_fit.setMinimumHeight(40)
        self.cv_fit.addItem('Cover (crop to fill)', 'cover')
        self.cv_fit.addItem('Contain (fit inside)', 'contain')
        fi = self.cv_fit.findData(_cvp.get('image_fit', 'cover'))
        if fi >= 0:
            self.cv_fit.setCurrentIndex(fi)
        self.cv_show_labels = QCheckBox('Show labels under tiles')
        self.cv_show_labels.setChecked(bool(_cvp.get('show_labels', True)))
        self.cv_show_accent = QCheckBox('Show accent color ring')
        self.cv_show_accent.setChecked(bool(_cvp.get('show_accent', True)))
        self.cv_compact = QCheckBox('Compact mode (no labels)')
        self.cv_compact.setChecked(bool(_cvp.get('compact_mode', False)))
        self.cv_placeholder = Field('generic/_placeholder.svg')
        self.cv_placeholder.setText(_cvp.get('default_placeholder') or 'generic/_placeholder.svg')
        for lbl, w in [
            ('Tile size (px)', self.cv_tile_size),
            ('Corner radius', self.cv_corner),
            ('Image fit', self.cv_fit),
            ('', self.cv_show_labels),
            ('', self.cv_show_accent),
            ('', self.cv_compact),
            ('Default placeholder', self.cv_placeholder),
        ]:
            FormRow(lbl, w, cvf)
        manage_cats = SecondaryBtn('Shop categories', 40)
        manage_cats.clicked.connect(self._open_category_manager)
        cvf.addRow(QLabel(''), manage_cats)
        cv_hint = QLabel(
            'Icons ship with the app (offline). Custom images are stored under AppData uploads/categories/.')
        cv_hint.setWordWrap(True)
        cv_hint.setStyleSheet(f"color:{C['text2']}; font-size:12px; background:transparent;")
        cvf.addRow(cv_hint)
        cv_body.addWidget(cv_w)
        lay.addWidget(cvg)

        # ── POS Checkout (layout + after-sale defaults) ───────────────────────
        wg, wf_body = section_card(
            '>', 'POS Checkout',
            'Checkout Layout + after-sale defaults (also on POS toolbar)')
        self._section_anchors['workflow'] = wg
        wform = make_form(); wf_w = QWidget(); wf_w.setLayout(wform)
        self.after_sale_default_customer = QComboBox()
        self.after_sale_default_customer.setMinimumHeight(42)
        self.after_sale_default_customer.addItem('Walk-in Customer', 'walk_in')
        self.after_sale_default_payment = QComboBox()
        self.after_sale_default_payment.setMinimumHeight(42)
        from desktop.utils.option_lists import POS_PAYMENT_METHODS
        self.after_sale_default_payment.addItems(list(POS_PAYMENT_METHODS))
        self.after_sale_focus_barcode = QCheckBox('Focus barcode / search after each sale')
        self.after_sale_focus_barcode.setMinimumHeight(36)
        self.after_sale_auto_clear_cart = QCheckBox('Auto-clear cart after successful sale')
        self.after_sale_auto_clear_cart.setMinimumHeight(36)
        self.after_sale_reset_discounts = QCheckBox('Reset discounts after sale')
        self.after_sale_reset_discounts.setMinimumHeight(36)
        self.after_sale_reset_notes = QCheckBox('Reset notes after sale')
        self.after_sale_reset_notes.setMinimumHeight(36)
        self.autofill_cash_paid = QCheckBox(
            'Auto-fill Cash Paid = Amount Due (after discount / tax / rounding)')
        self.autofill_cash_paid.setMinimumHeight(36)
        self.autofill_product_defaults = QCheckBox(
            'Product create defaults (unit, min stock alert, Active)')
        self.autofill_product_defaults.setMinimumHeight(36)
        self.autofill_reports_today = QCheckBox('Reports default date range: Today')
        self.autofill_reports_today.setMinimumHeight(36)
        self.autofill_clear_search_on_leave = QCheckBox(
            'Clear module search when leaving a tab')
        self.autofill_clear_search_on_leave.setMinimumHeight(36)
        self.autofill_credit_customer_info = QCheckBox(
            'Show credit customer balance / limit when selected')
        self.autofill_credit_customer_info.setMinimumHeight(36)
        # Checkout layout — visual arrangement only; same sales backend for all.
        from desktop.pos.layout_ids import CHECKOUT_LAYOUTS
        self.pos_checkout_layout = QComboBox()
        self.pos_checkout_layout.setMinimumHeight(42)
        for key, label in CHECKOUT_LAYOUTS:
            self.pos_checkout_layout.addItem(label, key)
        self.pos_checkout_layout.setToolTip(
            'Retail Classic: supermarket two-column + bottom payment.\n'
            'Product Explorer: card grid + Current Sale (default).\n'
            'Checkout Pro: three columns — products | cart | actions.\n'
            'Cart, customer, and payment state are preserved when switching.')
        wf_hint = QLabel(
            'After every successful sale (Cash, M-Pesa, Credit, split), POS restores these '
            'defaults. Customer always returns to Walk-in so a credit sale for John Kamau '
            'never leaves John selected on the next ticket. '
            'Cash Paid re-fills on the next sale until the cashier edits it; switching '
            'back to Cash resets that lock. Notes, void/consumption reasons, and '
            'discretionary discounts are never auto-filled. '
            'Checkout Layout changes apply immediately on Save — no restart required.')
        wf_hint.setWordWrap(True)
        wf_hint.setStyleSheet(f"color:{C['text2']}; font-size:12px; background:transparent;")
        self.wheel_scroll_interval = QSpinBox()
        self.wheel_scroll_interval.setRange(1, 10)
        self.wheel_scroll_interval.setValue(3)
        self.wheel_scroll_interval.setMinimumHeight(42)
        self.wheel_scroll_interval.setToolTip(
            'How far one mouse-wheel notch scrolls lists, tables, and pages. '
            '1 is the smallest movement and 10 is the fastest. '
            'Touchpad scrolling is left unchanged. Quantity steps stay in their own settings.')
        FormRow('Checkout Layout', self.pos_checkout_layout, wform)
        FormRow('Mouse Wheel Scroll Interval', self.wheel_scroll_interval, wform)
        FormRow('Default customer', self.after_sale_default_customer, wform)
        FormRow('Default payment', self.after_sale_default_payment, wform)
        FormRow('', self.after_sale_focus_barcode, wform)
        FormRow('', self.after_sale_auto_clear_cart, wform)
        FormRow('', self.after_sale_reset_discounts, wform)
        FormRow('', self.after_sale_reset_notes, wform)
        FormRow('', self.autofill_cash_paid, wform)
        FormRow('', self.autofill_product_defaults, wform)
        FormRow('', self.autofill_reports_today, wform)
        FormRow('', self.autofill_clear_search_on_leave, wform)
        FormRow('', self.autofill_credit_customer_info, wform)
        wform.addRow(wf_hint)
        wf_body.addWidget(wf_w)
        lay.addWidget(wg)

        account_card, account_body = section_card('*', 'Account', 'Password for the person signed in now')
        change_password = SecondaryBtn('Change my password')
        change_password.setMinimumHeight(42)
        change_password.setToolTip('Change the password for the signed-in account')
        change_password.clicked.connect(self._open_my_password)
        account_body.addWidget(change_password)
        lay.addWidget(account_card)

        # ── Automatic reports ─────────────────────────────────────────────────
        rg, rf_body = section_card('*', 'Automatic Reports & Backups', 'Auto-schedule via MugoByte Platform notification center')
        rf = make_form(); rf_w = QWidget(); rf_w.setLayout(rf)
        self.auto_report_daily = QCheckBox('Send daily sales report to notification center')
        self.auto_report_daily.setMinimumHeight(36)
        self.auto_report_weekly = QCheckBox('Also send weekly summary (last 7 days)')
        self.auto_report_weekly.setMinimumHeight(36)
        self.auto_db_backup = QCheckBox(
            'Automatic database backup to MugoByte Platform (disaster recovery)')
        self.auto_db_backup.setMinimumHeight(36)
        rep_hint = QLabel(
            'Reports and backups are delivered to the MugoByte Platform notification center '
            'and dashboard. Configure cloud login in the Cloud Backup section below.')
        rep_hint.setWordWrap(True)
        rep_hint.setStyleSheet(f"color:{C['text2']}; font-size:12px; background:transparent;")
        FormRow('', self.auto_report_daily, rf)
        FormRow('', self.auto_report_weekly, rf)
        FormRow('', self.auto_db_backup, rf)
        try:
            from backend.local_db_backup import local_backup_status, get_local_backup_dir
            st = local_backup_status()
            self._local_bak_lbl = QLabel(
                f"Local auto-backup: {st.get('last_at') or 'pending'} · {get_local_backup_dir()}")
            self._local_bak_lbl.setWordWrap(True)
            self._local_bak_lbl.setStyleSheet(f"color:{C['text2']};font-size:12px;background:transparent;")
            FormRow('', self._local_bak_lbl, rf)
        except Exception:
            pass

        rf.addRow(rep_hint)
        self._send_report_now_btn = SecondaryBtn('Send Today\'s Report Now', 40)
        self._send_report_now_btn.clicked.connect(self._send_report_now)
        rf.addRow(QLabel(''), self._send_report_now_btn)
        self._send_backup_now_btn = SecondaryBtn('Send Database Backup Now', 40)
        self._send_backup_now_btn.clicked.connect(self._send_backup_now)
        rf.addRow(QLabel(''), self._send_backup_now_btn)
        rf_body.addWidget(rf_w)
        lay.addWidget(rg)

        # ── Cloud Notifications ────────────────────────────────────────────────
        tg, tg_body = section_card('*', 'Cloud Notifications', 'MugoByte Platform notification center')
        self._section_anchors['sync'] = tg
        _tg_lay = QVBoxLayout(); _tg_lay.setContentsMargins(0, 0, 0, 0); _tg_lay.setSpacing(14)

        self._tg_status_row = QFrame()
        self._tg_status_row.setStyleSheet(
            f"QFrame{{background:{C['card2']};border:1px solid {C['border2']};"
            f"border-radius:10px;padding:0;}}")
        sr = QHBoxLayout(self._tg_status_row)
        sr.setContentsMargins(16, 12, 16, 12); sr.setSpacing(12)
        self._tg_icon  = QLabel('✓')
        self._tg_icon.setStyleSheet(f"font-size:22px; color:{C['ok']}; background:transparent;")
        self._tg_title = QLabel('MugoByte Platform Notification Center')
        self._tg_title.setStyleSheet(
            f"color:{C['text']}; font-size:14px; font-weight:700; background:transparent;")
        self._tg_sub   = QLabel('Reports, backups, and alerts are delivered to your cloud dashboard.')
        self._tg_sub.setStyleSheet(
            f"color:{C['text2']}; font-size:12px; background:transparent;")
        sc = QVBoxLayout(); sc.setSpacing(2)
        sc.addWidget(self._tg_title); sc.addWidget(self._tg_sub)
        sr.addWidget(self._tg_icon); sr.addLayout(sc, 1)
        _tg_lay.addWidget(self._tg_status_row)

        # Hidden legacy fields (kept for backward compat, not shown)
        self.tg_chat     = QLineEdit(); self.tg_chat.hide()
        self.dev_chat    = QLineEdit(); self.dev_chat.hide()
        self.tg_token    = QLineEdit(); self.tg_token.hide()
        self.sync_interval = QSpinBox(); self.sync_interval.hide()
        self._connect_btn = SecondaryBtn('', 1); self._connect_btn.hide()
        self._disconnect_btn = SecondaryBtn('', 1); self._disconnect_btn.hide()
        self._test_tg_btn = SecondaryBtn('', 1); self._test_tg_btn.hide()
        self._tg_progress = QLabel(''); self._tg_progress.hide()
        _tg_lay.addWidget(self.tg_chat)
        _tg_lay.addWidget(self.dev_chat)
        _tg_lay.addWidget(self.tg_token)
        _tg_lay.addWidget(self.sync_interval)
        tg_body.addLayout(_tg_lay)
        lay.addWidget(tg)

        # ── Remote web dashboard (Cloudflare) ─────────────────────────────────
        wg, wg_body = section_card('*', 'Live Dashboard', 'Sync sales and inventory to the cloud')
        self._section_anchors['cloud'] = wg
        _wg_lay = QVBoxLayout(); _wg_lay.setContentsMargins(0, 0, 0, 0); _wg_lay.setSpacing(14)

        self._cf_status_row = QFrame()
        self._cf_status_row.setStyleSheet(
            f"QFrame{{background:{C['card2']};border:1px solid {C['border2']};"
            f"border-radius:10px;}}")
        csr = QHBoxLayout(self._cf_status_row)
        csr.setContentsMargins(16, 12, 16, 12)
        self._cf_icon = QLabel('○')
        self._cf_icon.setStyleSheet("font-size:22px; background:transparent;")
        self._cf_title = QLabel('Remote dashboard not configured')
        self._cf_title.setStyleSheet(
            f"color:{C['text']}; font-size:14px; font-weight:700; background:transparent;")
        self._cf_sub = QLabel(
            'View sales and inventory from anywhere via your mugobyte.com link.')
        self._cf_sub.setStyleSheet(
            f"color:{C['text2']}; font-size:12px; background:transparent;")
        self._cf_sub.setWordWrap(True)
        csc = QVBoxLayout()
        csc.addWidget(self._cf_title)
        csc.addWidget(self._cf_sub)
        csr.addWidget(self._cf_icon)
        csr.addLayout(csc, 1)
        _wg_lay.addWidget(self._cf_status_row)

        hint = QLabel(
            'Local access on the same Wi‑Fi works without setup: '
            '<b>http://&lt;shop-pc-ip&gt;:5050</b><br>'
            'Remote URL is set once at install from the <b>shop name</b> '
            '(e.g. “Edmus” → <b>edmus.mugobyte.com</b>). Do not change after go-live.')
        hint.setTextFormat(Qt.RichText)
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{C['text2']}; font-size:12px; background:transparent;")
        _wg_lay.addWidget(hint)

        self._cf_mode_lan = QRadioButton('LAN only — no Cloudflare setup needed')
        self._cf_mode_remote = QRadioButton('Remote access — https://<shop>.mugobyte.com')
        self._cf_mode_lan.setChecked(True)
        for rb in (self._cf_mode_lan, self._cf_mode_remote):
            rb.setStyleSheet(f"color:{C['text']}; font-size:14px;")
            _wg_lay.addWidget(rb)

        remote_box = QFrame()
        remote_box.setStyleSheet(
            f"QFrame{{background:{C['card']};border:1px solid {C['border2']};border-radius:10px;}}")
        rbl = QVBoxLayout(remote_box)
        rbl.setContentsMargins(16, 14, 16, 14)
        rbl.setSpacing(10)

        sub_form = QFormLayout()
        sub_form.setSpacing(10)
        self._cf_subdomain = QLabel('—')
        self._cf_subdomain.setStyleSheet(
            f"color:{C['text']}; font-size:14px; font-weight:600; background:transparent;")
        sub_lbl = QLabel('Remote URL (from shop name)')
        sub_lbl.setStyleSheet(f"color:{C['text2']}; font-size:14px;")
        sub_form.addRow(sub_lbl, self._cf_subdomain)
        prod_note = QLabel(
            'Set during first install. Each shop gets one permanent link. '
            'MBT POS sets fast DNS on this PC automatically during Cloudflare setup.')
        prod_note.setWordWrap(True)
        prod_note.setStyleSheet(f"color:{C['muted']}; font-size:11px; background:transparent;")
        rbl.addWidget(prod_note)
        rbl.addLayout(sub_form)

        self._cf_preview = QLabel('https://….mugobyte.com')
        self._cf_preview.setStyleSheet(
            f"color:{C['gold']}; font-size:15px; font-weight:700; font-family:Consolas;")
        rbl.addWidget(self._cf_preview)

        self.shop_name.textChanged.connect(self._update_cf_preview)

        cf_btn_row = QHBoxLayout()
        self._cf_setup_btn = PrimaryBtn('Set Up Cloudflare', 40)
        self._cf_setup_btn.clicked.connect(self._cf_setup_or_fix)
        self._cf_test_btn = SecondaryBtn('Test Connection', 40)
        self._cf_test_btn.clicked.connect(self._test_cloudflare)
        self._cf_repair_btn = SecondaryBtn('Repair', 40)
        self._cf_repair_btn.setToolTip(
            'Reconcile DNS/ingress, re-check HTTPS, drain retry queue. No browser login.')
        self._cf_repair_btn.clicked.connect(self._repair_cloudflare)
        self._cf_relogin_btn = SecondaryBtn('Vendor recovery', 40)
        self._cf_relogin_btn.setToolTip(
            'Emergency only — browser login to Cloudflare. '
            'Normal shops use the central API token automatically.')
        self._cf_relogin_btn.clicked.connect(lambda: self._run_cloudflare_setup(True))
        cf_btn_row.addWidget(self._cf_setup_btn)
        cf_btn_row.addWidget(self._cf_test_btn)
        cf_btn_row.addWidget(self._cf_repair_btn)
        cf_btn_row.addWidget(self._cf_relogin_btn)
        cf_btn_row.addStretch()
        rbl.addLayout(cf_btn_row)

        self._cf_health = QLabel('')
        self._cf_health.setWordWrap(True)
        self._cf_health.setStyleSheet(
            f"color:{C['muted']}; font-size:11px; font-family:Consolas; background:transparent;")
        rbl.addWidget(self._cf_health)

        self._cf_status = QLabel(
            'Remote access auto-provisions on launch when the vendor API token is installed.')
        self._cf_status.setWordWrap(True)
        self._cf_status.setStyleSheet(f"color:{C['text2']}; font-size:13px;")
        rbl.addWidget(self._cf_status)

        self._cf_log = QTextEdit()
        self._cf_log.setReadOnly(True)
        self._cf_log.setMinimumHeight(100)
        self._cf_log.setPlaceholderText('Setup log appears here…')
        self._cf_log.setStyleSheet(
            f"background:{C['surface']}; color:{C['text2']}; font-family:Consolas; font-size:11px;")
        rbl.addWidget(self._cf_log)

        _wg_lay.addWidget(remote_box)
        self._cf_remote_box = remote_box
        self._cf_mode_lan.toggled.connect(self._toggle_cf_remote_box)
        self._cf_mode_remote.toggled.connect(self._toggle_cf_remote_box)
        wg_body.addLayout(_wg_lay)
        lay.addWidget(wg)

        # ── Cloud Backup (Supabase encrypted snapshots) ───────────────────
        try:
            from desktop.tabs.cloud_backup_panel import CloudBackupPanel
            self._cloud_panel = CloudBackupPanel(self)
            lay.addWidget(self._cloud_panel)
        except Exception as _ce:
            self._cloud_panel = None

        # ── Audio Experience (offline themes + collision modes) ───────────────
        try:
            from desktop.tabs.audio_settings_panel import AudioSettingsPanel
            self._audio_panel = AudioSettingsPanel(self)
            lay.addWidget(self._audio_panel)
        except Exception as _ae:
            self._audio_panel = None

        role = self.user.get('user', {}).get('role', '')
        if role in ('admin', 'superadmin'):
            lay.addWidget(SecuritySettingsTab(self.api, self.user, self.config_getter))
            vg, vg_body = section_card('X', 'Request a void', 'Send a completed sale for approval')
            vinfo = QLabel(
                'This does not void the sale. A manager approves it from Approvals '
                'with the Super-Admin PIN, and stock is restored once.\n'
                'Also available from Point of Sale and Dashboard → Recent Sales.')
            vinfo.setWordWrap(True)
            vinfo.setStyleSheet(
                f"color:{C['text2']}; font-size:13px; background:transparent;")
            vg_body.addWidget(vinfo)
            vrow = QHBoxLayout()
            self._void_receipt = Field('Receipt number  e.g. RCP-20260605-0089')
            self._void_receipt.setMinimumHeight(42)
            void_btn = DangerBtn('Request Void', 42)
            void_btn.clicked.connect(self._void_sale)
            vrow.addWidget(self._void_receipt, 1)
            vrow.addWidget(void_btn)
            vg_body.addLayout(vrow)
            lay.addWidget(vg)

        # ── Save ──────────────────────────────────────────────────────────────
        save = PrimaryBtn('Save All Settings', 50)
        save.clicked.connect(self._save); lay.addWidget(save)
        history_btn = SecondaryBtn('Settings change history', 40)
        history_btn.clicked.connect(self._show_history)
        lay.addWidget(history_btn)
        self._arm_dirty_watch()

        rst = QPushButton('Reset Setup Wizard')
        rst.setStyleSheet(
            f"background:transparent; color:{C['text']}; "
            f"border:1px solid {C['border2']}; border-radius:8px; "
            f"padding:10px 18px; font-size:13px; font-weight:600;")
        rst.setCursor(Qt.PointingHandCursor); rst.clicked.connect(self._reset_wiz)
        lay.addWidget(rst)

        foot = Caption('MBT POS  ·  Powered by MugoByte Technologies  ·  mugobyte.com')
        foot.setAlignment(Qt.AlignCenter); lay.addWidget(foot)
        lay.addSpacing(20)
        lay.addStretch(1)

    # ── Data ──────────────────────────────────────────────────────────────────

    def on_show(self): self.refresh()

    def has_unsaved(self) -> bool:
        return bool(getattr(self, '_dirty', False))

    def _mark_dirty(self, *_args):
        if getattr(self, '_suspend_dirty', False):
            return
        self._dirty = True
        self._paint_save_status()

    def _arm_dirty_watch(self):
        if getattr(self, '_dirty_armed', False):
            return
        self._dirty_armed = True

        def _independent(widget) -> bool:
            parent = widget
            while parent is not None:
                name = parent.__class__.__name__
                if name in ('SecuritySettingsTab', 'CloudBackupPanel', 'AudioSettingsPanel'):
                    return True
                parent = parent.parent()
            return False

        for widget in self.findChildren((QLineEdit, QComboBox, QCheckBox, QSpinBox, QDoubleSpinBox, QRadioButton)):
            if _independent(widget):
                continue
            if isinstance(widget, QLineEdit):
                widget.textChanged.connect(self._mark_dirty)
            elif isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self._mark_dirty)
            elif isinstance(widget, (QCheckBox, QRadioButton)):
                widget.toggled.connect(self._mark_dirty)
            else:
                widget.valueChanged.connect(self._mark_dirty)

    def _paint_save_status(self, meta=None):
        label = getattr(self, '_save_status', None)
        if label is None:
            return
        meta = meta or {}
        when = meta.get('updated_at') or 'not saved yet'
        who = meta.get('updated_by') or ''
        version = meta.get('config_version', getattr(self, '_config_version', 0))
        dirty = 'Unsaved changes. ' if self.has_unsaved() else ''
        who_bit = f' by {who}' if who else ''
        label.setText(f'{dirty}Version {version}. Last saved {when}{who_bit}.')

    def _show_history(self):
        rows = []
        try:
            rows = self.api.get('/api/settings/history') or []
        except Exception as exc:
            QMessageBox.warning(self, 'History', str(exc))
            return
        if isinstance(rows, dict):
            QMessageBox.warning(self, 'History', rows.get('error') or 'History is not available.')
            return
        dlg = QDialog(self)
        dlg.setWindowTitle('Settings change history')
        dlg.resize(760, 420)
        layout = QVBoxLayout(dlg)
        table = QTableWidget(0, 6)
        table.setHorizontalHeaderLabels(['When', 'Setting', 'From', 'To', 'User', 'Result'])
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        for item in rows:
            row = table.rowCount()
            table.insertRow(row)
            values = [
                str(item.get('created_at') or ''),
                str(item.get('setting_key') or ''),
                str(item.get('old_value') or ''),
                str(item.get('new_value') or ''),
                str(item.get('username') or ''),
                str(item.get('result') or ''),
            ]
            for col, text in enumerate(values):
                table.setItem(row, col, QTableWidgetItem(text))
        layout.addWidget(table)
        close = SecondaryBtn('Close', 36)
        close.clicked.connect(dlg.accept)
        layout.addWidget(close)
        dlg.exec_()

    def _sync_policy_help(self, *_args):
        from printing.sale_documents import policy_text
        code = self.document_policy.currentData() if hasattr(self, 'document_policy') else 'C'
        if hasattr(self, 'document_policy_help'):
            self.document_policy_help.setText(policy_text(code or 'C'))

    def refresh(self):
        self._suspend_dirty = True
        cfg = self.api.get_settings() or {}
        self._loaded_settings = {
            key: '' if value is None else str(value) for key, value in cfg.items()
        }
        try:
            from config.deploy import load_deploy_config
            load_deploy_config()
        except Exception:
            pass
        self.shop_name.setText(cfg.get('shop_name', ''))
        self.shop_address.setText(cfg.get('shop_address', ''))
        self.shop_phone.setText(cfg.get('shop_phone', ''))
        idx = self.currency.findText(cfg.get('currency_symbol', 'KES'))
        if idx >= 0: self.currency.setCurrentIndex(idx)
        self.tax_rate.setValue(float(cfg.get('tax_rate', 0) or 0))
        self.receipt_footer.setText(cfg.get('receipt_footer', 'Thank you for shopping with us!'))
        self.auto_print.setChecked(cfg.get('auto_print', '1') == '1')
        self.printer_port.setText(cfg.get('printer_port', ''))
        self.printer_name.setText(cfg.get('printer_name', '') or '')
        self.printer_host.setText(cfg.get('printer_host', '') or '')
        connection = cfg.get('printer_connection') or 'USB'
        found = self.printer_connection.findData(connection)
        self.printer_connection.setCurrentIndex(found if found >= 0 else 0)
        paper = str(cfg.get('paper_size') or '80')
        paper_idx = self.paper_size.findData(paper)
        self.paper_size.setCurrentIndex(paper_idx if paper_idx >= 0 else 0)
        language = str(cfg.get('printer_language') or '')
        if language not in ('escpos', 'driver'):
            language = 'driver' if str(connection).lower() == 'windows' else 'escpos'
        language_idx = self.printer_language.findData(language)
        self.printer_language.setCurrentIndex(language_idx if language_idx >= 0 else 0)
        policy = str(cfg.get('document_policy') or 'C').upper()[:1]
        policy_idx = self.document_policy.findData(policy)
        self.document_policy.setCurrentIndex(policy_idx if policy_idx >= 0 else 2)
        self.print_customer_copy.setChecked(cfg.get('print_customer_copy', '1') == '1')
        self.print_duplicate_copy.setChecked(cfg.get('print_duplicate_copy', '0') == '1')
        self.show_document_preview.setChecked(cfg.get('show_document_preview', '0') == '1')
        self.allow_cashier_doc_override.setChecked(cfg.get('allow_cashier_doc_override', '0') == '1')
        self.allow_reprint.setChecked(True)
        self._sync_policy_help()
        self.sync_interval.setValue(int(cfg.get('sync_interval', 30) or 30))
        self.mpesa_till.setText(cfg.get('mpesa_till', ''))
        self.mpesa_paybill.setText(cfg.get('mpesa_paybill', ''))
        self.mpesa_business.setText(cfg.get('mpesa_business_name', '') or cfg.get('shop_name', ''))
        self.mpesa_mode.setCurrentIndex(0)  # receipt numbers only; prompts live on M-Pesa profiles
        if hasattr(self, 'daraja_gateway_url'):
            self.daraja_gateway_url.setText(cfg.get('daraja_gateway_url', ''))
            self._refresh_daraja_readiness()
            if cfg.get('daraja_gateway_url', '').strip():
                self.mpesa_advanced_toggle.setChecked(True)
        if hasattr(self, 'mpesa_status_panel'):
            self.mpesa_status_panel.refresh()
        self.auto_report_daily.setChecked(cfg.get('auto_report_daily', '1') == '1')
        self.auto_report_weekly.setChecked(cfg.get('auto_report_weekly', '0') == '1')
        self.auto_db_backup.setChecked(cfg.get('auto_db_backup', '1') == '1')
        if hasattr(self, 'variance_enabled'):
            self.variance_enabled.setChecked(cfg.get('variance_enabled', '1') == '1')
            self.variance_enable_deposits.setChecked(
                cfg.get('variance_enable_deposits', '1') == '1')
            self.variance_enable_tips.setChecked(cfg.get('variance_enable_tips', '1') == '1')
            self.variance_enable_transport.setChecked(
                cfg.get('variance_enable_transport', '1') == '1')
            self.variance_require_customer.setChecked(
                cfg.get('variance_require_customer_deposit', '1') == '1')
            self.variance_allow_refund.setChecked(False)
            try:
                self.variance_max_cashier.setValue(
                    float(cfg.get('variance_max_cashier', 1000) or 1000))
            except (TypeError, ValueError):
                self.variance_max_cashier.setValue(1000)
        if hasattr(self, 'cash_rounding_enabled'):
            self.cash_rounding_enabled.setChecked(
                cfg.get('cash_rounding_enabled', '1') == '1')
            self.cash_rounding_apply_cash.setChecked(
                cfg.get('cash_rounding_apply_cash', '1') == '1')
            self.cash_rounding_apply_mpesa.setChecked(
                cfg.get('cash_rounding_apply_mpesa', '0') == '1')
            self.cash_rounding_apply_card.setChecked(
                cfg.get('cash_rounding_apply_card', '0') == '1')
            self.cash_rounding_apply_bank.setChecked(
                cfg.get('cash_rounding_apply_bank', '0') == '1')
            mode = (cfg.get('cash_rounding_mode') or 'nearest').strip().lower()
            idx = self.cash_rounding_mode.findData(mode)
            self.cash_rounding_mode.setCurrentIndex(idx if idx >= 0 else 0)
            try:
                self.cash_rounding_value.setValue(
                    float(cfg.get('cash_rounding_value', 5) or 5))
            except (TypeError, ValueError):
                self.cash_rounding_value.setValue(5)
        if hasattr(self, 'fin_currency'):
            code = str(cfg.get('currency_code') or cfg.get('currency_symbol') or 'KES').upper()
            fidx = self.fin_currency.findText(code)
            self.fin_currency.setCurrentIndex(fidx if fidx >= 0 else 0)
            try:
                self.fin_tax_rate.setValue(float(cfg.get('tax_rate', 0) or 0))
            except (TypeError, ValueError):
                self.fin_tax_rate.setValue(0)
            self.fin_receipt_tax.setChecked(cfg.get('receipt_tax_enabled', '1') == '1')
            fy = str(cfg.get('fiscal_year_start_month') or '1')
            fi = self.fin_fy_month.findData(fy)
            self.fin_fy_month.setCurrentIndex(fi if fi >= 0 else 0)
            m = (cfg.get('accounting_method') or 'accrual').strip().lower()
            mi = self.fin_method.findData(m)
            self.fin_method.setCurrentIndex(mi if mi >= 0 else 0)
            c = (cfg.get('inventory_costing') or 'weighted_avg').strip().lower()
            ci = self.fin_costing.findData(c)
            self.fin_costing.setCurrentIndex(ci if ci >= 0 else 0)
            self.fin_cash_acct.setText(cfg.get('acct_cash_code') or '1000')
            self.fin_mpesa_acct.setText(cfg.get('acct_mpesa_code') or '1010')
            self.fin_bank_acct.setText(cfg.get('acct_bank_code') or '1020')
            self.fin_expense_cats.setText(
                cfg.get('expense_category_codes') or '6000,6100,6900')
            self.fin_opening_note.setText(cfg.get('opening_balances_note') or '')
            self.fin_profit_cogs.setChecked(cfg.get('profit_use_inventory_cogs', '1') == '1')
            self.fin_profit_tips.setChecked(cfg.get('profit_include_tips', '1') == '1')
            self.fin_round_off.setChecked(cfg.get('finance_use_cash_rounding', '1') == '1')
        if hasattr(self, 'after_sale_default_customer'):
            cust = (cfg.get('after_sale_default_customer') or 'walk_in').strip().lower()
            cidx = self.after_sale_default_customer.findData(cust)
            self.after_sale_default_customer.setCurrentIndex(cidx if cidx >= 0 else 0)
            pay = (cfg.get('after_sale_default_payment') or 'Cash').strip()
            pidx = self.after_sale_default_payment.findText(pay)
            self.after_sale_default_payment.setCurrentIndex(pidx if pidx >= 0 else 0)
            self.after_sale_focus_barcode.setChecked(
                cfg.get('after_sale_focus_barcode', '1') == '1')
            self.after_sale_auto_clear_cart.setChecked(
                cfg.get('after_sale_auto_clear_cart', '1') == '1')
            self.after_sale_reset_discounts.setChecked(
                cfg.get('after_sale_reset_discounts', '1') == '1')
            self.after_sale_reset_notes.setChecked(
                cfg.get('after_sale_reset_notes', '1') == '1')
        if hasattr(self, 'autofill_cash_paid'):
            self.autofill_cash_paid.setChecked(
                cfg.get('autofill_cash_paid', '1') == '1')
            self.autofill_product_defaults.setChecked(
                cfg.get('autofill_product_defaults', '1') == '1')
            self.autofill_reports_today.setChecked(
                cfg.get('autofill_reports_today', '1') == '1')
            self.autofill_clear_search_on_leave.setChecked(
                cfg.get('autofill_clear_search_on_leave', '1') == '1')
            self.autofill_credit_customer_info.setChecked(
                cfg.get('autofill_credit_customer_info', '1') == '1')
        if hasattr(self, 'pos_checkout_layout'):
            from desktop.pos.layout_ids import normalize_layout_id
            lid = normalize_layout_id(cfg.get('pos_checkout_layout'))
            lidx = self.pos_checkout_layout.findData(lid)
            self.pos_checkout_layout.setCurrentIndex(lidx if lidx >= 0 else 1)
        if hasattr(self, 'wheel_scroll_interval'):
            try:
                interval = int((self.api.read_wheel_scroll() or {}).get('wheel_scroll_interval') or 3)
            except Exception:
                interval = 3
            self.wheel_scroll_interval.blockSignals(True)
            self.wheel_scroll_interval.setValue(min(10, max(1, interval)))
            self.wheel_scroll_interval.blockSignals(False)
            try:
                self.wheel_scroll_interval.valueChanged.disconnect(self._save_wheel_interval)
            except Exception:
                pass
            self.wheel_scroll_interval.valueChanged.connect(self._save_wheel_interval)
        if hasattr(self, 'cv_tile_size'):
            try:
                from backend.category_visual_store import load_prefs
                prefs = load_prefs()
                self.cv_tile_size.setValue(int(prefs.get('tile_size') or 48))
                self.cv_corner.setValue(int(prefs.get('corner_radius') or 12))
                fit = self.cv_fit.findData(prefs.get('image_fit') or 'cover')
                if fit >= 0:
                    self.cv_fit.setCurrentIndex(fit)
                self.cv_show_labels.setChecked(bool(prefs.get('show_labels', True)))
                self.cv_show_accent.setChecked(bool(prefs.get('show_accent', True)))
                self.cv_compact.setChecked(bool(prefs.get('compact_mode', False)))
                self.cv_placeholder.setText(prefs.get('default_placeholder') or 'generic/_placeholder.svg')
            except Exception:
                pass
        self._refresh_tg_status()
        self._refresh_report_health()
        self._refresh_cf_status()
        self._refresh_cf_health_panel()
        try:
            meta = self.api.get('/api/settings/meta') or {}
        except Exception:
            meta = {}
        if isinstance(meta, dict):
            try:
                self._config_version = int(meta.get('config_version') or 0)
            except (TypeError, ValueError):
                self._config_version = 0
        else:
            meta = {}
        self._dirty = False
        self._suspend_dirty = False
        self._paint_save_status(meta)
        self._drain_print_commands()
        panel = getattr(self, '_cloud_panel', None)
        if panel is not None:
            try:
                panel.refresh()
            except Exception:
                pass

    def _refresh_cf_health_panel(self):
        """Admin diagnostic strip — token/zone/DNS/SSL (no secrets)."""
        if not hasattr(self, '_cf_health'):
            return
        # get_cloudflare_health_panel() does DNS lookups, a Cloudflare API call
        # and an HTTPS check (8s timeout) for the shop domain.  It used to run
        # right here on the GUI thread on every Settings open, freezing the till
        # for seconds offline or on slow DNS.  Run it on a worker (3.1.107).
        if getattr(self, '_cf_health_busy', False):
            return
        self._cf_health_busy = True
        if not (self._cf_health.text() or '').strip():
            self._cf_health.setText('Checking Cloudflare status…')
        import threading

        def _work():
            try:
                from backend.cloudflare_setup import get_cloudflare_health_panel
                res = ('ok', get_cloudflare_health_panel())
            except Exception as e:
                res = ('err', e)

            def _ui(res=res):
                self._cf_health_busy = False
                try:
                    self._paint_cf_health_panel(*res)
                except RuntimeError:
                    pass  # tab already closed
            from desktop.utils.qt_dispatch import run_on_ui_thread
            run_on_ui_thread(_ui)

        threading.Thread(target=_work, daemon=True, name='CF-HealthPanel').start()

    def _paint_cf_health_panel(self, kind, p):
        if kind != 'ok':
            self._cf_health.setText(f'Health panel unavailable: {p}')
            return
        try:
            lines = [
                f"State: {p.get('connection_state')}  ·  Token: {p.get('token_type')} "
                f"({'valid' if p.get('token_valid') else 'check'})",
                f"Zone: {p.get('zone_detail') or '—'}  ·  DNS: "
                f"{'OK' if p.get('dns_ok') else 'FAIL'}  ·  SSL: "
                f"{'OK' if p.get('ssl_ok') else 'FAIL'}",
                f"Tunnel: {'up' if p.get('tunnel_running') else 'down'}  ·  "
                f"Queue: {p.get('retry_queue_len', 0)}  ·  "
                f"Err: {p.get('last_error') or '—'}",
            ]
            self._cf_health.setText('\n'.join(lines))
        except Exception as e:
            self._cf_health.setText(f'Health panel unavailable: {e}')

    def _repair_cloudflare(self):
        if not self._require_cf_admin():
            return
        self._cf_status.setText('⏳ Repairing Cloudflare (DNS/ingress/HTTPS)…')
        self._cf_repair_btn.setEnabled(False)

        from desktop.utils.qt_dispatch import run_on_ui_thread

        def _cb(level, msg):
            run_on_ui_thread(lambda l=level, m=msg: self._cf_log_append(l, m))

        def worker():
            try:
                from backend.cloudflare_setup import (
                    reconcile_cloudflare_state, process_cf_retry_queue, _SetupLog,
                )
                log = _SetupLog(_cb)
                rep = reconcile_cloudflare_state(
                    force_dns=True, verify_https=True, log=log)
                process_cf_retry_queue(max_items=3)
                run_on_ui_thread(lambda: self._on_cf_repair_done(rep))
            except Exception as e:
                run_on_ui_thread(lambda: self._on_cf_repair_done(
                    {'ok': False, 'errors': [str(e)], 'active': False}))

        threading.Thread(target=worker, daemon=True, name='CF-Repair').start()

    def _on_cf_repair_done(self, rep: dict):
        if hasattr(self, '_cf_repair_btn'):
            self._cf_repair_btn.setEnabled(True)
        if rep.get('active'):
            self._cf_status.setText('✓ Repair OK — remote ACTIVE')
            self._cf_status.setStyleSheet(
                f"color:{C['ok']}; font-size:13px; font-weight:600;")
        elif rep.get('ok'):
            self._cf_status.setText(
                'Repair ran — still pending DNS/HTTPS (not ACTIVE yet).')
            self._cf_status.setStyleSheet(
                f"color:{C['warn']}; font-size:13px; font-weight:600;")
        else:
            errs = '; '.join(rep.get('errors') or ['repair failed'])[:200]
            self._cf_status.setText(f'✗ Repair: {errs}')
            self._cf_status.setStyleSheet(
                f"color:{C['err']}; font-size:13px; font-weight:600;")
        self._refresh_cf_status()
        self._refresh_cf_health_panel()

    def _refresh_report_health(self):
        """Update Automatic Reports health panel (no secrets)."""
        if not hasattr(self, '_rh_connected'):
            return
        try:
            from backend.cloud.report_engine import get_report_health
            h = get_report_health(self.config_getter())
        except Exception as e:
            self._rh_connected.setText(f'Connected: error ({e})')
            self._rh_sched.setText('Scheduler: —')
            return

        connected = h.get('connected', True)
        if connected:
            self._rh_connected.setText('Connected: Yes — MugoByte Platform notification center')
            self._rh_connected.setStyleSheet(
                f"color:{C['ok']}; font-size:12px; background:transparent;")
        else:
            self._rh_connected.setText('Connected: No — check cloud configuration')
            self._rh_connected.setStyleSheet(
                f"color:{C['warn']}; font-size:12px; background:transparent;")

        last_date = h.get('last_report_date') or 'never'
        last_st = h.get('last_report_status') or 'none'
        sent_at = h.get('last_sent_at') or ''
        self._rh_last.setText(
            f'Last Report: {last_date} ({last_st})'
            + (f'  ·  {sent_at}' if sent_at else '')
        )

        pending = h.get('delivery_pending', 0)
        failed = h.get('delivery_failed', 0)
        self._rh_delivery.setText(
            f'Delivery: {pending} pending / retrying  ·  {failed} failed'
        )
        self._rh_failed.setText(
            f"Failed Attempts: {h.get('failed_attempts', 0)}"
        )

        sched = h.get('scheduler') or 'STOPPED'
        detail = h.get('scheduler_detail') or ''
        self._rh_sched.setText(f'Scheduler: {sched}' + (f'  ·  {detail}' if detail else ''))
        if sched == 'RUNNING':
            self._rh_sched.setStyleSheet(
                f"color:{C['ok']}; font-size:12px; background:transparent;")
        else:
            self._rh_sched.setStyleSheet(
                f"color:{C['text2']}; font-size:12px; background:transparent;")

    def _refresh_cf_status(self, live_status=None):
        # live_status is None when called from the UI (tab show, after setup);
        # we then paint from the last known status and fetch a fresh one on a
        # worker.  get_remote_dashboard_status() shells out to tasklist, which
        # takes a second or more on slow PCs, so it must not run on the GUI
        # thread (3.1.107).  The worker repaints by calling back with the dict.
        try:
            from backend.cloudflare_setup import (
                load_web_config, shop_to_subdomain, full_domain,
                refresh_remote_setup_status,
            )
            # Never block the UI thread on network/DNS during tab show
            if live_status is None and getattr(self, '_cf_status_busy', False):
                self._cf_status_again = True  # re-check once the current one lands
            if live_status is None and not getattr(self, '_cf_status_busy', False):
                try:
                    import threading
                    self._cf_status_busy = True

                    def _cf_status_worker():
                        st = None
                        try:
                            refresh_remote_setup_status()
                        except Exception:
                            pass
                        try:
                            from backend.cloudflare_setup import get_remote_dashboard_status
                            st = get_remote_dashboard_status() or {}
                        except Exception:
                            st = {}

                        def _ui(st=st):
                            self._cf_status_busy = False
                            self._cf_last_status = st
                            again = getattr(self, '_cf_status_again', False)
                            self._cf_status_again = False
                            try:
                                self._refresh_cf_status(live_status=None if again else st)
                            except RuntimeError:
                                pass  # tab already closed
                        from desktop.utils.qt_dispatch import run_on_ui_thread
                        run_on_ui_thread(_ui)

                    threading.Thread(
                        target=_cf_status_worker, daemon=True,
                        name='CFStatusRefresh').start()
                except Exception:
                    self._cf_status_busy = False
            wcfg = load_web_config()
        except Exception:
            wcfg = {}
        remote = bool(wcfg.get('remote_enabled'))
        domain = wcfg.get('tunnel_domain', '')
        setup_ok = bool(wcfg.get('remote_setup_ok'))
        self._cf_mode_remote.setChecked(remote)
        self._cf_mode_lan.setChecked(not remote)
        sub = wcfg.get('tunnel_subdomain', '')
        shop_slug = self._production_subdomain()
        if shop_slug:
            self._cf_subdomain.setText(shop_slug)
        elif sub:
            self._cf_subdomain.setText(sub)
        self._toggle_cf_remote_box()
        self._update_cf_preview()
        if remote and domain and setup_ok:
            self._cf_icon.setText('✓')
            self._cf_icon.setStyleSheet(f"font-size:22px; color:{C['ok']}; background:transparent;")
            self._cf_title.setText('Remote dashboard ACTIVE')
            self._cf_title.setStyleSheet(
                f"color:{C['ok']}; font-size:14px; font-weight:700; background:transparent;")
            self._cf_sub.setText(f'https://{domain}  ·  Keep MBT POS running for remote access.')
            self._cf_status_row.setStyleSheet(
                f"QFrame{{background:{C['ok_dim']};border:1px solid {qss_alpha(C['ok'], 0.25)};border-radius:10px;}}")
            self._cf_status.setText('ACTIVE — DNS + HTTPS verified. Tunnel auto-starts on launch.')
            self._cf_setup_btn.setText('Repair / Re-check')
        else:
            # Prefer live status helper when available
            st = live_status if live_status is not None else (
                getattr(self, '_cf_last_status', None) or {})
            state = st.get('state') or (
                'configured' if (remote and domain) else 'needs_setup')
            detail = st.get('detail') or (
                f'https://{domain} — finish one-time setup' if domain else
                'View sales and inventory from anywhere via your mugobyte.com link.')
            if state == 'active':
                self._cf_icon.setText('✓')
                self._cf_icon.setStyleSheet(f"font-size:22px; color:{C['ok']}; background:transparent;")
                self._cf_title.setText('Remote dashboard ACTIVE')
                self._cf_title.setStyleSheet(
                    f"color:{C['ok']}; font-size:14px; font-weight:700; background:transparent;")
                self._cf_sub.setText(detail)
                self._cf_status_row.setStyleSheet(
                    f"QFrame{{background:{C['ok_dim']};border:1px solid {qss_alpha(C['ok'], 0.25)};border-radius:10px;}}")
                self._cf_status.setText('ACTIVE — DNS + HTTPS verified.')
                self._cf_setup_btn.setText('Repair / Re-check')
            elif state == 'pending':
                self._cf_icon.setText('◐')
                self._cf_icon.setStyleSheet(f"font-size:22px; color:{C['warn']}; background:transparent;")
                self._cf_title.setText('Remote pending DNS/HTTPS')
                self._cf_title.setStyleSheet(
                    f"color:{C['warn']}; font-size:14px; font-weight:700; background:transparent;")
                self._cf_sub.setText(detail)
                self._cf_status_row.setStyleSheet(
                    f"QFrame{{background:{C['card2']};border:1px solid {C['border2']};border-radius:10px;}}")
                self._cf_status.setText(
                    'Infra ready — not ACTIVE until DNS + HTTPS health pass. Use Test / Repair.')
                self._cf_setup_btn.setText('Retry / Repair')
            elif state == 'running':
                self._cf_icon.setText('✓')
                self._cf_icon.setStyleSheet(f"font-size:22px; color:{C['warn']}; background:transparent;")
                self._cf_title.setText('Tunnel running — verifying…')
                self._cf_title.setStyleSheet(
                    f"color:{C['warn']}; font-size:14px; font-weight:700; background:transparent;")
                self._cf_sub.setText(detail)
                self._cf_status_row.setStyleSheet(
                    f"QFrame{{background:{C['card2']};border:1px solid {C['border2']};border-radius:10px;}}")
                self._cf_status.setText('Tunnel is up. HTTPS verify still needed for ACTIVE.')
                self._cf_setup_btn.setText('Retry / Repair')
            elif state == 'configured':
                self._cf_icon.setText('✓')
                self._cf_icon.setStyleSheet(f"font-size:22px; color:{C['warn']}; background:transparent;")
                self._cf_title.setText('Remote dashboard configured')
                self._cf_title.setStyleSheet(
                    f"color:{C['warn']}; font-size:14px; font-weight:700; background:transparent;")
                self._cf_sub.setText(detail)
                self._cf_status_row.setStyleSheet(
                    f"QFrame{{background:{C['card2']};border:1px solid {C['border2']};border-radius:10px;}}")
                self._cf_status.setText('Configured — awaiting ACTIVE (DNS + HTTPS).')
                self._cf_setup_btn.setText('Retry / Repair')
            elif state == 'vendor_token_missing':
                self._cf_icon.setText('!')
                self._cf_icon.setStyleSheet(f"font-size:22px; color:{C['err']}; background:transparent;")
                self._cf_title.setText('Vendor token required')
                self._cf_title.setStyleSheet(
                    f"color:{C['err']}; font-size:14px; font-weight:700; background:transparent;")
                self._cf_sub.setText(detail)
                self._cf_status_row.setStyleSheet(
                    f"QFrame{{background:{C['card2']};border:1px solid {C['border2']};border-radius:10px;}}")
                self._cf_status.setText(
                    'Contact MugoByte — place management API token in deploy.local.json. '
                    'Cashiers do not need Cloudflare login.')
                self._cf_setup_btn.setText('Retry auto-setup')
            elif state == 'broken':
                self._cf_icon.setText('!')
                self._cf_icon.setStyleSheet(f"font-size:22px; color:{C['err']}; background:transparent;")
                self._cf_title.setText('Remote setup needs vendor fix')
                self._cf_title.setStyleSheet(
                    f"color:{C['err']}; font-size:14px; font-weight:700; background:transparent;")
                self._cf_sub.setText(detail)
                self._cf_status_row.setStyleSheet(
                    f"QFrame{{background:{C['card2']};border:1px solid {C['border2']};border-radius:10px;}}")
                self._cf_status.setText(
                    'Vendor: fix central API token, or use Vendor recovery (browser) as last resort.')
                self._cf_setup_btn.setText('Retry auto-setup')
            elif remote and domain:
                self._cf_icon.setText('◐')
                self._cf_icon.setStyleSheet(f"font-size:22px; color:{C['warn']}; background:transparent;")
                self._cf_title.setText('Remote provisioning…')
                self._cf_title.setStyleSheet(
                    f"color:{C['warn']}; font-size:14px; font-weight:700; background:transparent;")
                self._cf_sub.setText(detail)
                self._cf_status_row.setStyleSheet(
                    f"QFrame{{background:{C['card2']};border:1px solid {C['border2']};border-radius:10px;}}")
                self._cf_status.setText(
                    'Automatic — tunnel is created on launch. No Cloudflare browser login needed.')
                self._cf_setup_btn.setText('Run setup now')
            else:
                self._cf_icon.setText('○')
                self._cf_icon.setStyleSheet(f"font-size:22px; color:{C['muted']}; background:transparent;")
                self._cf_title.setText('Remote dashboard not configured')
                self._cf_title.setStyleSheet(
                    f"color:{C['text']}; font-size:14px; font-weight:700; background:transparent;")
                self._cf_sub.setText(
                    'View sales and inventory from anywhere via your mugobyte.com link.')
                self._cf_status_row.setStyleSheet(
                    f"QFrame{{background:{C['card2']};border:1px solid {C['border2']};border-radius:10px;}}")
                self._cf_status.setText(
                    'Enable remote access — setup is automatic when the vendor API token is present.')
                self._cf_setup_btn.setText('Set Up Cloudflare')
        is_admin = self.user.get('user', {}).get('role', '') in ('admin', 'superadmin')
        for btn in (self._cf_setup_btn, self._cf_relogin_btn):
            btn.setEnabled(is_admin)
            btn.setVisible(is_admin)
        # Vendor recovery is emergency-only — keep visible for admin but not primary
        self._cf_test_btn.setEnabled(True)
        if hasattr(self, '_cf_repair_btn'):
            self._cf_repair_btn.setEnabled(is_admin)
            self._cf_repair_btn.setVisible(is_admin)

    def _toggle_cf_remote_box(self):
        remote = self._cf_mode_remote.isChecked()
        self._cf_remote_box.setEnabled(remote)
        if remote:
            self._update_cf_preview()

    def _production_subdomain(self) -> str:
        """DNS slug always derived from shop name — one shop, one URL."""
        try:
            from backend.cloudflare_setup import shop_to_subdomain, load_web_config
            shop = self.shop_name.text().strip()
            if shop:
                return shop_to_subdomain(shop)
            wcfg = load_web_config()
            return (wcfg.get('tunnel_subdomain') or '').strip()
        except Exception:
            return ''

    def _update_cf_preview(self):
        sub = self._production_subdomain()
        self._cf_subdomain.setText(sub or '—')
        try:
            from backend.cloudflare_setup import full_domain
            if sub:
                dom = full_domain(sub)
                self._cf_preview.setText(f'https://{dom}')
            else:
                self._cf_preview.setText('https://….mugobyte.com')
        except Exception:
            self._cf_preview.setText('https://….mugobyte.com')

    def _cf_log_append(self, level, msg):
        colours = {'ok': C['ok'], 'error': C['err'], 'warn': C['warn']}
        colour = colours.get(level, C['text2'])
        self._cf_log.append(f'<span style="color:{colour}">{msg}</span>')
        self._cf_log.verticalScrollBar().setValue(
            self._cf_log.verticalScrollBar().maximum())

    def _save_web_remote_config(self, remote_setup_ok=None):
        try:
            from backend.cloudflare_setup import (
                full_domain, save_web_config, shop_to_subdomain,
            )
            remote = self._cf_mode_remote.isChecked()
            sub = self._production_subdomain()
            if remote and sub:
                slug = shop_to_subdomain(sub)
                payload = {
                    'base_domain': 'mugobyte.com',
                    'tunnel_subdomain': slug,
                    'tunnel_domain': full_domain(sub),
                    'tunnel_name': f'mbt-pos-{slug}',
                    'remote_enabled': True,
                }
                if remote_setup_ok is not None:
                    payload['remote_setup_ok'] = remote_setup_ok
                save_web_config(payload)
            else:
                save_web_config({'remote_enabled': False})
        except Exception:
            pass

    def _cf_setup_or_fix(self):
        """Primary action: start existing tunnel or API auto-setup (no browser)."""
        force = False
        try:
            from backend.cloudflare_setup import get_remote_dashboard_status
            # Use the status the background check already fetched (the call
            # runs tasklist); only the vendor-token answer matters here.
            st = (getattr(self, '_cf_last_status', None)
                  or get_remote_dashboard_status()).get('state')
            if st == 'vendor_token_missing':
                st = get_remote_dashboard_status().get('state')  # confirm live
            # Never force browser from primary button — Vendor recovery only
            force = False
            if st == 'vendor_token_missing':
                QMessageBox.warning(
                    self, 'Vendor token required',
                    'Central Cloudflare management API token is missing or wrong type.\n\n'
                    'MugoByte must place a cfat_… token in:\n'
                    '  config/deploy.local.json (before BUILD), or\n'
                    '  %LOCALAPPDATA%\\MugoByte\\MBT POS\\config\\deploy.local.json\n\n'
                    'Shop staff do not log into Cloudflare.\n'
                    'Use “Vendor recovery” only as last-resort emergency.')
                return
        except Exception:
            force = False
        self._run_cloudflare_setup(force)

    def _require_cf_admin(self):
        if self.user.get('user', {}).get('role', '') not in ('admin', 'superadmin'):
            QMessageBox.warning(self, 'Permission', 'Admin only.')
            return False
        return True

    def _run_cloudflare_setup(self, force_relogin=False):
        if self._cf_setup_running:
            return
        if force_relogin:
            reply = QMessageBox.question(
                self, 'Vendor recovery — Cloudflare browser login',
                'Emergency only. This opens a browser login for the MugoByte '
                'Cloudflare account that owns mugobyte.com.\n\n'
                'Normal shop installs must NOT need this — use the central '
                'management API token in deploy.local.json instead.\n\nContinue?',
                QMessageBox.Yes | QMessageBox.No)
            if reply != QMessageBox.Yes:
                return
        if not self._require_cf_admin():
            return
        if not self._cf_mode_remote.isChecked():
            QMessageBox.warning(self, 'Remote Access',
                'Select “Remote access” first.')
            return
        shop = self.shop_name.text().strip()
        if not shop:
            QMessageBox.warning(self, 'Required', 'Enter shop name first.')
            return
        sub = self._production_subdomain()
        if not sub:
            QMessageBox.warning(self, 'Required', 'Shop name could not be converted to a URL.')
            return
        wcfg = {}
        try:
            from backend.cloudflare_setup import load_web_config
            wcfg = load_web_config()
        except Exception:
            pass
        live_sub = (wcfg.get('tunnel_subdomain') or '').strip()
        if live_sub and live_sub != sub and wcfg.get('remote_setup_ok'):
            reply = QMessageBox.warning(
                self, 'Change Remote URL?',
                f'This shop is already live at:\n'
                f'  https://{live_sub}.mugobyte.com\n\n'
                f'Shop name would create:\n'
                f'  https://{sub}.mugobyte.com\n\n'
                f'In production, keep the original URL unless MugoByte approves a change.\n'
                f'Continue and run full setup?',
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return
        # Already configured with credentials → start only (no re-auth)
        if not force_relogin:
            try:
                from backend.cloudflare_setup import (
                    _remote_infra_ready, CloudflareTunnelService,
                    refresh_remote_setup_status,
                )
                if _remote_infra_ready():
                    self._cf_status.setText('Already configured — starting tunnel…')
                    ok = CloudflareTunnelService().start()
                    refresh_remote_setup_status()
                    self._refresh_cf_status()
                    if ok:
                        QMessageBox.information(
                            self, 'Remote Dashboard',
                            'Tunnel was already configured and is now running.\n'
                            'No re-login needed.')
                        return
            except Exception:
                pass
        self._cf_setup_running = True
        self._save_web_remote_config(remote_setup_ok=False)
        self._cf_setup_btn.setEnabled(False)
        self._cf_test_btn.setEnabled(False)
        self._cf_relogin_btn.setEnabled(False)
        self._cf_status.setText('⏳ Setting up Cloudflare tunnel…')
        self._cf_log.clear()

        from desktop.utils.qt_dispatch import run_on_ui_thread

        def _cb(level, msg):
            run_on_ui_thread(lambda l=level, m=msg: self._cf_log_append(l, m))

        def worker():
            try:
                from backend.cloudflare_setup import CloudflareSetup
                result = CloudflareSetup(
                    shop, subdomain=sub, log_callback=_cb,
                    force_relogin=force_relogin,
                ).run()
                run_on_ui_thread(lambda: self._on_cf_setup_done(result))
            except Exception as e:
                run_on_ui_thread(lambda: self._on_cf_setup_done({
                    'ok': False, 'errors': [str(e)], 'log_path': '',
                }))

        threading.Thread(target=worker, daemon=True).start()

    def _on_cf_setup_done(self, result: dict):
        self._cf_setup_running = False
        self._cf_setup_btn.setEnabled(True)
        self._cf_test_btn.setEnabled(True)
        self._cf_relogin_btn.setEnabled(True)
        if result.get('ok'):
            # ACTIVE only when setup verified HTTPS — never force remote_setup_ok
            active = bool(result.get('active') or result.get('remote_ok'))
            self._save_web_remote_config(remote_setup_ok=True if active else False)
            try:
                from backend.cloudflare_setup import refresh_remote_setup_status
                refresh_remote_setup_status()
            except Exception:
                pass
            if active:
                self._cf_status.setText(
                    '✓ Cloudflare ACTIVE — remote URL is live. '
                    'Tunnel auto-starts every launch.')
            else:
                self._cf_status.setText(
                    '✓ Tunnel configured — DNS/HTTPS still propagating. '
                    'Not ACTIVE yet; use Test Connection / Retry in a few minutes.')
            self._cf_status.setStyleSheet(
                f"color:{C['ok' if active else 'warn']}; font-size:13px; font-weight:600;")
        else:
            errs = '; '.join(result.get('errors', [])[:2]) or 'Setup failed'
            self._cf_status.setText(f'✗ {errs}')
            self._cf_status.setStyleSheet(
                f"color:{C['err']}; font-size:13px; font-weight:600;")
            log_path = result.get('log_path', '')
            if log_path:
                self._cf_log.append(
                    f'<span style="color:{C["muted"]}">Full log: {log_path}</span>')
        self._refresh_cf_status()

    def _test_cloudflare(self):
        self._cf_status.setText('⏳ Running diagnostics…')
        self._cf_test_btn.setEnabled(False)

        from desktop.utils.qt_dispatch import run_on_ui_thread

        def _cb(level, msg):
            run_on_ui_thread(lambda l=level, m=msg: self._cf_log_append(l, m))

        def worker():
            try:
                from backend.cloudflare_setup import run_diagnostics
                rep = run_diagnostics(_cb)
                run_on_ui_thread(lambda: self._on_cf_test_done(rep))
            except Exception as e:
                run_on_ui_thread(lambda: self._on_cf_test_done(
                    {'ok': False, 'checks': [], 'error': str(e)}))

        threading.Thread(target=worker, daemon=True).start()

    def _on_cf_test_done(self, report: dict):
        self._cf_test_btn.setEnabled(True)
        ok = report.get('ok', False)
        self._cf_status.setText(
            '✓ All checks passed.' if ok else '✗ Some checks failed — see log below.')
        self._cf_status.setStyleSheet(
            f"color:{C['ok' if ok else 'err']}; font-size:13px; font-weight:600;")
        for c in report.get('checks', []):
            mark = 'OK' if c.get('ok') else 'FAIL'
            fix = f" — Fix: {c['fix']}" if not c.get('ok') and c.get('fix') else ''
            self._cf_log_append(
                'ok' if c.get('ok') else 'error',
                f'{mark}: {c.get("name")} ({c.get("detail", "")}){fix}')
        self._refresh_cf_status()

    # ── Save ──────────────────────────────────────────────────────────────────

    def _refresh_daraja_readiness(self):
        url = self.daraja_gateway_url.text().strip() if hasattr(self, 'daraja_gateway_url') else ''
        lines = [
            'Only for shops already on the separate payment gateway. New shops: leave empty and use',
            'M-Pesa Setup & Profiles (direct Safaricom Daraja). A health check is not a payment.',
        ]
        head = 'Legacy gateway: not used.' if not url else 'Legacy gateway URL: saved. Not verified.'
        self.daraja_status.setText(head + '\n' + '\n'.join(lines))

    def _open_mpesa_setup(self):
        role = (self.user.get('user') or self.user or {}).get('role', '')
        if role not in ('admin', 'superadmin'):
            QMessageBox.information(self, 'M-Pesa setup', 'Only an admin can set up M-Pesa.')
            return
        from desktop.pos.mpesa_setup_dialog import MpesaSetupDialog
        MpesaSetupDialog(self.user, self).exec_()
        if hasattr(self, 'mpesa_status_panel'):
            self.mpesa_status_panel.refresh()

    def _test_daraja_gateway(self):
        from urllib.parse import urlparse
        from urllib.request import urlopen
        url = self.daraja_gateway_url.text().strip().rstrip('/')
        parsed = urlparse(url)
        host = (parsed.hostname or '').lower()
        if parsed.scheme not in ('http', 'https') or not host or 'safaricom' in host:
            self.daraja_status.setText(
                'Enter the lab gateway URL. The till must not call Safaricom directly.')
            return
        # The health check runs off the GUI thread. A hostname lookup can take
        # far longer than the 3 s timeout on a shop with bad DNS, and this
        # used to freeze the whole till until it gave up (3.1.107).
        if getattr(self, '_daraja_test_busy', False):
            return
        self._daraja_test_busy = True
        self.daraja_status.setText('Checking the gateway…')

        def _work():
            try:
                with urlopen(url + '/api/v1/health', timeout=3) as response:
                    code = getattr(response, 'status', 0)
                text = f'Gateway health HTTP {code}. Checkout is still manual. Payment is not confirmed.'
            except Exception as exc:
                text = f'Gateway unavailable: {exc.__class__.__name__}'

            def _show():
                self._daraja_test_busy = False
                try:
                    self.daraja_status.setText(text)
                except RuntimeError:
                    pass
            from desktop.utils.qt_dispatch import run_on_ui_thread
            run_on_ui_thread(_show)

        threading.Thread(target=_work, daemon=True, name='MBT-DarajaHealth').start()

    def _common_payload(self):
        payload = {
            'shop_name':           self.shop_name.text().strip(),
            'shop_address':        self.shop_address.text().strip(),
            'shop_phone':          self.shop_phone.text().strip(),
            'currency_symbol':     self.currency.currentText(),
            'tax_rate':            str(self.tax_rate.value()),
            'receipt_footer':      self.receipt_footer.text().strip(),
            'auto_print':          '1' if self.auto_print.isChecked() else '0',
            'printer_port':        self.printer_port.text().strip(),
            'printer_name':        self.printer_name.text().strip(),
            'printer_connection':  self.printer_connection.currentData() or 'USB',
            'printer_host':        self.printer_host.text().strip(),
            'paper_size':          self.paper_size.currentData() or '80',
            'printer_language':    self.printer_language.currentData() or 'escpos',
            'document_policy':     self.document_policy.currentData() or 'C',
            'print_customer_copy': '1' if self.print_customer_copy.isChecked() else '0',
            'print_duplicate_copy': '1' if self.print_duplicate_copy.isChecked() else '0',
            'show_document_preview': '1' if self.show_document_preview.isChecked() else '0',
            'allow_cashier_doc_override': '1' if self.allow_cashier_doc_override.isChecked() else '0',
            'allow_reprint':       '1',
            # sync_interval / post-finalize refund are not wired — persist safe defaults only.
            # mpesa_mode / daraja_environment are not sent: the M-Pesa profile owns them (3.1.114).
            'sync_interval':       '30',
            'mpesa_till':          self.mpesa_till.text().strip(),
            'mpesa_paybill':       self.mpesa_paybill.text().strip(),
            'mpesa_business_name': self.mpesa_business.text().strip(),
            'daraja_gateway_url':  self.daraja_gateway_url.text().strip(),
            'auto_report_daily':   '1' if self.auto_report_daily.isChecked() else '0',
            'auto_report_weekly':  '1' if self.auto_report_weekly.isChecked() else '0',
            'auto_db_backup':      '1' if self.auto_db_backup.isChecked() else '0',
            'auto_db_backup_interval_hours': '24',
            'auto_report_interval_hours': '4',
            'variance_enabled': '1' if self.variance_enabled.isChecked() else '0',
            'variance_enable_deposits': '1' if self.variance_enable_deposits.isChecked() else '0',
            'variance_enable_tips': '1' if self.variance_enable_tips.isChecked() else '0',
            'variance_enable_transport': '1' if self.variance_enable_transport.isChecked() else '0',
            'variance_require_customer_deposit':
                '1' if self.variance_require_customer.isChecked() else '0',
            'variance_allow_refund_after_finalize': '0',
            'variance_max_cashier': str(self.variance_max_cashier.value()),
            'cash_rounding_enabled':
                '1' if self.cash_rounding_enabled.isChecked() else '0',
            'cash_rounding_apply_cash':
                '1' if self.cash_rounding_apply_cash.isChecked() else '0',
            'cash_rounding_apply_mpesa':
                '1' if self.cash_rounding_apply_mpesa.isChecked() else '0',
            'cash_rounding_apply_card':
                '1' if self.cash_rounding_apply_card.isChecked() else '0',
            'cash_rounding_apply_bank':
                '1' if self.cash_rounding_apply_bank.isChecked() else '0',
            'cash_rounding_mode':
                self.cash_rounding_mode.currentData() or 'nearest',
            'cash_rounding_value': str(int(self.cash_rounding_value.value())),
            'after_sale_default_customer':
                self.after_sale_default_customer.currentData() or 'walk_in',
            'after_sale_default_payment':
                self.after_sale_default_payment.currentText() or 'Cash',
            'after_sale_focus_barcode':
                '1' if self.after_sale_focus_barcode.isChecked() else '0',
            'after_sale_auto_clear_cart':
                '1' if self.after_sale_auto_clear_cart.isChecked() else '0',
            'after_sale_reset_discounts':
                '1' if self.after_sale_reset_discounts.isChecked() else '0',
            'after_sale_reset_notes':
                '1' if self.after_sale_reset_notes.isChecked() else '0',
            'autofill_cash_paid':
                '1' if self.autofill_cash_paid.isChecked() else '0',
            'autofill_product_defaults':
                '1' if self.autofill_product_defaults.isChecked() else '0',
            'autofill_reports_today':
                '1' if self.autofill_reports_today.isChecked() else '0',
            'autofill_clear_search_on_leave':
                '1' if self.autofill_clear_search_on_leave.isChecked() else '0',
            'autofill_credit_customer_info':
                '1' if self.autofill_credit_customer_info.isChecked() else '0',
            'pos_checkout_layout':
                self.pos_checkout_layout.currentData() or 'product_explorer',
        }
        if hasattr(self, 'fin_currency'):
            code = self.fin_currency.currentText().strip().upper() or 'KES'
            # Keep shop currency combo in sync when Finance is the source of truth
            payload['currency_symbol'] = code
            payload['currency_code'] = code
            payload['tax_rate'] = str(self.fin_tax_rate.value())
            payload['receipt_tax_enabled'] = '1' if self.fin_receipt_tax.isChecked() else '0'
            payload['fiscal_year_start_month'] = self.fin_fy_month.currentData() or '1'
            payload['accounting_method'] = self.fin_method.currentData() or 'accrual'
            payload['inventory_costing'] = self.fin_costing.currentData() or 'weighted_avg'
            payload['acct_cash_code'] = (self.fin_cash_acct.text() or '1000').strip()
            payload['acct_mpesa_code'] = (self.fin_mpesa_acct.text() or '1010').strip()
            payload['acct_bank_code'] = (self.fin_bank_acct.text() or '1020').strip()
            payload['expense_category_codes'] = (
                self.fin_expense_cats.text() or '6000,6100,6900').strip()
            payload['opening_balances_note'] = self.fin_opening_note.text().strip()
            payload['profit_use_inventory_cogs'] = (
                '1' if self.fin_profit_cogs.isChecked() else '0')
            payload['profit_include_tips'] = (
                '1' if self.fin_profit_tips.isChecked() else '0')
            payload['finance_use_cash_rounding'] = (
                '1' if self.fin_round_off.isChecked() else '0')
            # Mirror into shop currency dropdown for consistency
            try:
                cidx = self.currency.findText(code)
                if cidx >= 0:
                    self.currency.setCurrentIndex(cidx)
                self.tax_rate.setValue(self.fin_tax_rate.value())
            except Exception:
                pass
        return payload

    def _open_finance_module(self):
        w = self.window()
        if hasattr(w, '_goto'):
            try:
                w._goto('accounting')
                return
            except Exception:
                pass
        QMessageBox.information(
            self, 'Finance',
            'Open Finance from the sidebar to view Overview, Money, and reports.')

    def _save_wheel_interval(self, value):
        if getattr(self, '_suspend_dirty', False):
            return
        saved = self.api.save_wheel_scroll(value)
        if not saved.get('success'):
            return
        try:
            from desktop.utils.wheel_scroll import set_wheel_scroll_interval
            set_wheel_scroll_interval(saved.get('wheel_scroll_interval') or value)
        except Exception:
            pass

    def _changed_settings(self, payload: dict) -> dict:
        """Send keys the form actually changed. A missing costing value stays put."""
        loaded = getattr(self, '_loaded_settings', None) or {}
        changed = {
            'config_version': payload.get('config_version', getattr(self, '_config_version', 0)),
            'source': payload.get('source') or 'desktop',
        }
        for key, value in payload.items():
            if key in ('config_version', 'source', 'device_id'):
                continue
            previous = loaded.get(key)
            if previous is None and key == 'inventory_costing':
                continue
            if previous is not None and str(previous) == str(value):
                continue
            if previous is None:
                continue
            changed[key] = value
        if 'inventory_costing' in changed:
            changed['confirm_inventory_costing'] = '1'
        return changed

    def _save(self):
        if not self.shop_name.text().strip():
            QMessageBox.warning(self, 'Required', 'Shop name is required.'); return
        payload = self._changed_settings(self._common_payload())
        payload['config_version'] = getattr(self, '_config_version', 0)
        payload['source'] = 'desktop'
        res = self.api.update_settings(payload)
        if res and res.get('conflict'):
            QMessageBox.warning(
                self, 'Settings changed elsewhere',
                res.get('error') or 'Reload settings before saving again. Your entries are still on this form.')
            return
        if res and res.get('success'):
            try:
                self._config_version = int(res.get('config_version') or self._config_version)
            except (TypeError, ValueError):
                pass
            self._suspend_dirty = True
            self._save_web_remote_config()
            self._save_category_visual_prefs()
            self._save_audio_settings()
            self._refresh_cf_status()
            self._apply_checkout_layout_live()
            self._suspend_dirty = False
            self._dirty = False
            self._paint_save_status({
                'config_version': self._config_version,
                'updated_at': 'just now',
                'updated_by': (self.user.get('user') or {}).get('username') or '',
            })
            try:
                from desktop.utils.audio_manager import play as _audio_play
                _audio_play('save')
            except Exception:
                pass
            from desktop.utils.quiet_ui import action_ok
            action_ok(self, 'Settings saved.')
        else:
            try:
                from desktop.utils.audio_manager import play as _audio_play
                _audio_play('error')
            except Exception:
                pass
            from desktop.utils.quiet_ui import action_fail
            action_fail(
                self,
                (res or {}).get('error') or 'Failed to save settings. Your entries are still on this form.')

    def _apply_checkout_layout_live(self):
        """Push Checkout Layout to Sales tab immediately (no restart)."""
        try:
            lid = self.pos_checkout_layout.currentData() or 'product_explorer'
        except Exception:
            return
        w = self.window()
        sales = None
        try:
            tabs = getattr(w, '_tabs', None) or {}
            sales = tabs.get('sales')
        except Exception:
            sales = None
        if sales is not None and hasattr(sales, 'set_checkout_layout'):
            try:
                sales.set_checkout_layout(lid)
            except Exception:
                pass
        # Keep POS toolbar Layout combo in sync
        try:
            combo = getattr(sales, '_layout_combo', None) if sales else None
            if combo is not None:
                combo.blockSignals(True)
                cidx = combo.findData(lid)
                if cidx >= 0:
                    combo.setCurrentIndex(cidx)
                combo.blockSignals(False)
                combo.show()
        except Exception:
            pass

    def _save_audio_settings(self):
        panel = getattr(self, '_audio_panel', None)
        if panel is None:
            return
        try:
            panel.save_silent()
        except Exception:
            try:
                from desktop.utils.audio_manager import get_audio
                get_audio().save_settings(panel.collect_patch())
            except Exception:
                pass

    def _save_category_visual_prefs(self):
        try:
            from backend.category_visual_store import save_prefs
            save_prefs({
                'tile_size': int(self.cv_tile_size.value()),
                'corner_radius': int(self.cv_corner.value()),
                'image_fit': self.cv_fit.currentData() or 'cover',
                'show_labels': self.cv_show_labels.isChecked(),
                'show_accent': self.cv_show_accent.isChecked(),
                'compact_mode': self.cv_compact.isChecked(),
                'default_placeholder': (self.cv_placeholder.text() or '').strip()
                    or 'generic/_placeholder.svg',
            })
        except Exception:
            pass

    def _open_category_manager(self):
        from desktop.dialogs.category_manager import CategoryManagerDialog
        CategoryManagerDialog(self.api, self).exec_()

    def _save_silent(self):
        """Save without any dialog — used for auto-saves like chat ID linking."""
        try:
            self.api.update_settings(self._common_payload())
            self._save_category_visual_prefs()
        except Exception:
            pass

    # ── Actions ───────────────────────────────────────────────────────────────

    def _drain_print_commands(self):
        """Run a dashboard test-page request on this till. Do not claim the paper printed."""
        claim = getattr(self.api, 'claim_print_test', None)
        finish = getattr(self.api, 'finish_print_test', None)
        if claim is None or finish is None:
            return
        try:
            job = claim()
        except Exception:
            return
        if not job:
            return
        try:
            from printing.printer_engine import print_document_bytes, text_to_escpos
            cfg = self.api.get_settings() or {}
            sample = "MBT POS\nTEST PRINT\nThis page does not create a sale."
            outcome = print_document_bytes(cfg, text_to_escpos(sample, "TEST"), label="TEST", text=sample)
            finish(job.get('id'), outcome.get('status') or 'failed', outcome.get('message') or '')
        except Exception:
            try:
                finish(job.get('id'), 'failed', 'The till could not queue the test page.')
            except Exception:
                pass

    def _test_print(self):
        try:
            sys.path.insert(0, _PR)
            from printing.printer_engine import print_document_bytes, text_to_escpos
            cfg = self.api.get_settings() or {}
            sample = "MBT POS\nTEST PRINT\nThis page does not create a sale."
            outcome = print_document_bytes(cfg, text_to_escpos(sample, "TEST"), label="TEST", text=sample)
            QMessageBox.information(self, 'Test', outcome.get('message') or 'Test page was not sent.')
        except Exception as e:
            QMessageBox.critical(self, 'Error', str(e))

    def _send_report_now(self):
        self._send_report_now_btn.setEnabled(False)
        self._send_report_now_btn.setText('Sending…')
        from backend.cloud.report_engine import ReportEngine
        from mbt_paths import get_db_path

        def _run():
            engine = ReportEngine(get_db_path(), config_getter=self.config_getter)
            ok, msg = engine.send_report_now('daily')
            def _ui():
                self._send_report_now_btn.setEnabled(True)
                self._send_report_now_btn.setText('Send Today\'s Report Now')
                if ok:
                    QMessageBox.information(self, 'Report Sent', msg)
                else:
                    QMessageBox.warning(self, 'Report', msg)
            from desktop.utils.qt_dispatch import run_on_ui_thread
            run_on_ui_thread(_ui)
        threading.Thread(target=_run, daemon=True).start()

    def _send_backup_now(self):
        self._send_backup_now_btn.setEnabled(False)
        self._send_backup_now_btn.setText('Backing up…')
        from backend.db_backup import send_db_backup_now

        def on_done(ok, msg):
            def _ui():
                self._send_backup_now_btn.setEnabled(True)
                self._send_backup_now_btn.setText('Send Database Backup Now')
                if ok:
                    QMessageBox.information(self, 'Backup Sent', msg)
                else:
                    QMessageBox.warning(self, 'Backup', msg)
            from desktop.utils.qt_dispatch import run_on_ui_thread
            run_on_ui_thread(_ui)

        send_db_backup_now(self.config_getter, api=self.api, on_done=on_done, reason='manual')

    def _test_tg(self):
        pass  # Telegram removed — notifications via cloud center

    def _start_connect(self):
        pass  # Telegram removed

    def _disconnect(self):
        pass  # Telegram removed

    def _refresh_tg_status(self):
        pass  # Cloud notification center always active

    def _void_sale(self):
        from desktop.utils.security import prompt_void_sale
        receipt = self._void_receipt.text().strip()
        if prompt_void_sale(self.api, self, receipt_prefill=receipt):
            self._void_receipt.clear()

    def _reset_wiz(self):
        if self.user.get('user', {}).get('role', '') not in ('admin', 'superadmin'):
            QMessageBox.warning(self, 'Permission', 'Admin only.'); return
        pw, ok = QInputDialog.getText(
            self, 'Confirm', 'Admin password:', QLineEdit.Password)
        if not ok or not pw: return
        try:
            res = self.api.login(self.user.get('user', {}).get('username', 'admin'), pw)
            if not res or 'token' not in res:
                QMessageBox.warning(self, 'Wrong', 'Incorrect password.'); return
        except Exception:
            QMessageBox.critical(self, 'Error', 'Could not verify.'); return
        try:
            sys.path.insert(0, _PR)
            from desktop.wizard.setup_wizard import reset_wizard
            reset_wizard()
            QMessageBox.information(self, 'Done', 'Wizard reset. Restart to re-run setup.')
        except Exception as e:
            QMessageBox.critical(self, 'Error', str(e))


class SecuritySettingsTab(QWidget):
    """Super-admin PIN management — embedded in Settings."""
    def __init__(self, api, user, config_getter):
        super().__init__()
        self.api = api; self.user = user; self.config_getter = config_getter
        self._build()

    def _build(self):
        from desktop.utils.widgets import page_layout, section_card
        lay, _ = page_layout(self, margins=(0, 0, 0, 0), spacing=12)
        from PyQt5.QtWidgets import QFormLayout
        grp, body = section_card('!', 'Super-Admin PIN', 'Required for stock adjust, voids, and overrides')
        fl  = QFormLayout(); fl_w = QWidget(); fl_w.setLayout(fl)

        info = QLabel(
            'The Super-Admin PIN is required to:\n'
            '  • Adjust stock quantities directly\n'
            '  • Void / edit completed sales\n'
            '  • Access security overrides\n'
            '  • Clear audit logs\n\n'
            'Keep this PIN strictly private — do NOT share with cashiers.')
        info.setStyleSheet(f"color:{C['text2']}; font-size:13px; background:transparent;")
        info.setWordWrap(True)
        fl.addRow(info)

        self._current = QLineEdit(); self._current.setEchoMode(QLineEdit.Password)
        self._current.setMinimumHeight(40); self._current.setPlaceholderText('Current PIN (leave blank if not set)')
        self._new     = QLineEdit(); self._new.setEchoMode(QLineEdit.Password)
        self._new.setMinimumHeight(40); self._new.setPlaceholderText('New PIN (min 6 digits)')
        self._confirm = QLineEdit(); self._confirm.setEchoMode(QLineEdit.Password)
        self._confirm.setMinimumHeight(40); self._confirm.setPlaceholderText('Confirm new PIN')

        for lbl, w in [('Current PIN', self._current),
                        ('New PIN', self._new),
                        ('Confirm PIN', self._confirm)]:
            l = QLabel(lbl); l.setStyleSheet(f"color:{C['text2']}; font-size:13px;")
            fl.addRow(l, w)

        save = PrimaryBtn('Set Super-Admin PIN', 44)
        save.clicked.connect(self._save_pin); fl.addRow(save)
        body.addWidget(fl_w)
        lay.addWidget(grp)

    def _save_pin(self):
        from desktop.utils.security import verify_superadmin_pin, set_superadmin_pin
        new = self._new.text().strip()
        conf = self._confirm.text().strip()
        if len(new) < 6:
            QMessageBox.warning(self,'Too Short','PIN must be at least 6 characters.'); return
        if new != conf:
            QMessageBox.warning(self,'Mismatch','New PIN and confirmation do not match.'); return
        cfg = self.api.get_settings() or {}
        if cfg.get('superadmin_pin_hash'):
            curr = self._current.text().strip()
            if not curr:
                QMessageBox.warning(self,'Required','Enter current PIN to change it.'); return
            if not verify_superadmin_pin(curr, self.api, self, log_attempt=True):
                return
        from desktop.utils.quiet_ui import action_fail, action_ok
        if set_superadmin_pin(new, self.api):
            action_ok(self, 'Super-Admin PIN updated.')
            self._current.clear(); self._new.clear(); self._confirm.clear()
        else:
            action_fail(self, 'Failed to save PIN.')
