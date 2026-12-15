"""MBT POS — Point of Sale  |  MugoByte Technologies"""
from PyQt5.QtWidgets import *
from PyQt5.QtCore    import *
from PyQt5.QtGui     import *
from datetime        import datetime
import time
from desktop.utils.theme   import C, ThemeManager, qss_alpha, RADIUS, PADDING, GAP
from desktop.utils.widgets import (Card, H2, Caption, PrimaryBtn, SecondaryBtn,
                                    DangerBtn, IconBtn)
from desktop.utils.pos_components import (
    ProductCard, ProductGrid, PaymentSegment, SummaryCard,
    CustomerCard, CartList, PosSearchBar,
    safe_price as _safe_price,
    fmt_stock_short as _fmt_stock_short, qty_step_for_unit, round_qty, refresh_pos_components,
)
from desktop.utils.option_lists import POS_PAYMENT_METHODS
from desktop.utils.select_controls import Select
from desktop.utils.quiet_ui import info_toast, sale_complete_feedback, soft_warn


def _sfx(event: str, **kw):
    try:
        from desktop.utils.audio_manager import play
        play(event, **kw)
    except Exception:
        pass


class _KesEdit(QLineEdit):
    """KES amount field — select-all on focus so typing 60 replaces 0.00 without sip crashes."""

    def focusInEvent(self, e):
        super().focusInEvent(e)
        QTimer.singleShot(0, self.selectAll)


class SalesTab(QWidget):
    sale_completed = pyqtSignal()
    theme_changed = pyqtSignal(bool)
    focus_mode_toggled = pyqtSignal(bool)  # True = hide shell chrome for POS focus

    def __init__(self, api, user, db_path, config_getter):
        super().__init__()
        self.api = api; self.user = user
        self.db_path = db_path; self.config_getter = config_getter
        self.cart = []; self.products = []
        self._subtotal = self._discount = self._tax = self._total = 0.0
        self._original_total = 0.0
        self._rounding_adj = 0.0
        self._rounding_info = {}
        self._currency = 'KES'
        self._is_light  = bool(ThemeManager.is_light())
        self._last_sale_id = None
        self._last_receipt = ''
        self._printer_mgr = None
        self._credit_to_apply = 0.0
        self._wallet_by_customer = {}
        # Cash Paid smart auto-fill: once cashier edits, do not overwrite
        # until payment method change or sale reset.
        self._cash_paid_dirty = False
        self._paid_programmatic = False
        self._elec_paid_dirty = False
        self._elec_programmatic = False
        self._held = None  # park/resume single slot (session + durable JSON)
        self._focus_mode = False  # session-only; MainWindow hides sidebar/topbar
        self._processing_sale = False  # atomic click debounce guard
        self._cart_maximized = False  # hide product grid; cart fills Sales tab
        # Catalog cache — avoid full DB + grid rebuild on every tab switch
        self._catalog_loaded = False
        self._catalog_mono = 0.0
        self._catalog_ttl_s = 45.0
        self._grid_painted = False
        self._resize_filter_timer = None
        self._search_filter_timer = None
        try:
            from desktop.utils.shop_time import shop_today
            self._business_day = shop_today()
        except Exception:
            from datetime import date as _date
            self._business_day = _date.today()
        try:
            from desktop.utils.held_sale import load_held_sale
            self._held = load_held_sale()
        except Exception:
            self._held = None
        self._build()
        # Do NOT auto-refresh here — warm-tab creation would stall Dashboard.
        # First paint + catalog load happen in on_show() after the tab is visible.

    # ── Build UI ──────────────────────────────────────────────────────────────

    def _build(self):
        """Create shared panels once, then assemble via checkout layout shell."""
        from desktop.pos.panel_factory import build_shared_panels
        from desktop.pos.layout_ids import (
            CHECKOUT_LAYOUT_KEY, DEFAULT_CHECKOUT_LAYOUT, normalize_layout_id,
        )
        from desktop.pos.layouts.shells import apply_layout_shell

        root = QVBoxLayout(self)
        root.setContentsMargins(PADDING, 12, PADDING, 12)
        root.setSpacing(0)
        self._root_lay = root

        # Prevent the Sales tab itself from scrolling — panels scroll independently.
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        build_shared_panels(self)
        from desktop.pos.mpesa_prompt import wire_mpesa_prompt
        wire_mpesa_prompt(self)

        self._shell = QWidget()
        self._shell.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        root.addWidget(self._shell, 1)

        layout_id = DEFAULT_CHECKOUT_LAYOUT
        try:
            cfg = self.api.get_settings() or {}
            from desktop.utils.pos_components import set_pos_qty_step
            from desktop.utils.wheel_scroll import apply_saved_interval
            set_pos_qty_step(cfg.get('wheel_pos_qty') or 0.25)
            apply_saved_interval(self.api)
            layout_id = normalize_layout_id(cfg.get(CHECKOUT_LAYOUT_KEY))
        except Exception:
            layout_id = DEFAULT_CHECKOUT_LAYOUT
        self._checkout_layout = layout_id
        apply_layout_shell(self, layout_id)
        self._sync_layout_combo(layout_id)
        self._update_hold_buttons()

    def _open_backdate_requests(self):
        from desktop.tabs.backdate_dialog import BackdateDialog
        BackdateDialog(self.api, self.user, self).exec_()

    def _request_price_correction(self):
        from PyQt5.QtWidgets import QDialog, QFormLayout, QComboBox, QLineEdit, QDialogButtonBox
        dlg = QDialog(self)
        dlg.setWindowTitle('Request a discount or price correction')
        form = QFormLayout(dlg)
        kind = QComboBox()
        kind.addItem('Price correction', 'price_override')
        kind.addItem('Discount', 'large_discount')
        product = QLineEdit()
        product.setPlaceholderText('Product or receipt')
        amount = QLineEdit()
        amount.setPlaceholderText('Amount')
        reason = QLineEdit()
        reason.setPlaceholderText('Why this should change')
        form.addRow('Request', kind)
        form.addRow('About', product)
        form.addRow('Amount', amount)
        form.addRow('Reason', reason)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText('Submit request')
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        if dlg.exec_() != QDialog.Accepted:
            return
        result = self.api.request_sale_correction({
            'type': kind.currentData(),
            'product_name': product.text().strip(),
            'title': product.text().strip(),
            'amount': amount.text().strip(),
            'reason': reason.text().strip(),
        })
        if result.get('success'):
            QMessageBox.information(self, 'Request sent', result.get('message') or 'Waiting for approval.')
            return
        QMessageBox.warning(self, 'Request not sent', result.get('error') or 'The request was not saved.')

    def _open_requests_centre(self, kind=''):
        from desktop.tabs.requests_centre_dialog import RequestsCentreDialog
        RequestsCentreDialog(self.api, self.user, self, initial_type=kind or '').exec_()

    def _open_debt(self):
        widget = self
        while widget is not None:
            goto = getattr(widget, '_goto', None)
            if callable(goto):
                goto('debt')
                return
            widget = widget.parent()

    def _sync_layout_combo(self, layout_id: str):
        """Keep POS Layout combo aligned without re-firing change handlers."""
        combo = getattr(self, '_layout_combo', None)
        if combo is None:
            return
        from desktop.pos.layout_ids import normalize_layout_id
        lid = normalize_layout_id(layout_id)
        try:
            combo.blockSignals(True)
            idx = combo.findData(lid)
            if idx >= 0 and combo.currentIndex() != idx:
                combo.setCurrentIndex(idx)
            combo.show()
        except Exception:
            pass
        finally:
            try:
                combo.blockSignals(False)
            except Exception:
                pass

    def _on_layout_combo_changed(self, *_args):
        """Toolbar Layout combo — persist + apply immediately."""
        combo = getattr(self, '_layout_combo', None)
        if combo is None:
            return
        lid = combo.currentData()
        if not lid:
            return
        if lid == getattr(self, '_checkout_layout', None):
            return
        self.set_checkout_layout(lid)
        try:
            from desktop.pos.layout_ids import CHECKOUT_LAYOUT_KEY
            self.api.update_settings({CHECKOUT_LAYOUT_KEY: lid})
        except Exception:
            pass
        # Keep Settings → Checkout Layout in sync when that tab is open
        try:
            w = self.window()
            tabs = getattr(w, '_tabs', None) or {}
            settings = tabs.get('settings')
            sc = getattr(settings, 'pos_checkout_layout', None) if settings else None
            if sc is not None:
                sc.blockSignals(True)
                sidx = sc.findData(lid)
                if sidx >= 0:
                    sc.setCurrentIndex(sidx)
                sc.blockSignals(False)
        except Exception:
            pass

    def set_checkout_layout(self, layout_id: str, *, animate: bool = True) -> str:
        """Switch Retail Classic / Product Explorer / Checkout Pro without restart.

        Preserves cart, customer, payment, and search state — only geometry changes.
        """
        from desktop.pos.layout_ids import normalize_layout_id
        from desktop.pos.layouts.shells import apply_layout_shell

        lid = normalize_layout_id(layout_id)
        if lid == getattr(self, '_checkout_layout', None) and getattr(self, '_shell', None):
            # Still re-apply if shell is empty (first paint edge case)
            if self._shell.layout() is not None and self._shell.layout().count() > 0:
                self._sync_layout_combo(lid)
                return lid

        # Snapshot UI values that live on widgets (already on self.cart / spins)
        search_text = ''
        try:
            search_text = self._search.text()
        except Exception:
            pass
        cat_text = ''
        try:
            cat_text = self._cat.currentText()
        except Exception:
            pass

        if animate:
            try:
                self._shell.setUpdatesEnabled(False)
            except Exception:
                pass
        try:
            apply_layout_shell(self, lid)
        finally:
            if animate:
                try:
                    self._shell.setUpdatesEnabled(True)
                    self._shell.update()
                except Exception:
                    pass

        self._sync_layout_combo(lid)

        # Restore search/category where appropriate (widgets are the same instances)
        try:
            if search_text and self._search.text() != search_text:
                self._search.setText(search_text)
            if cat_text:
                idx = self._cat.findText(cat_text)
                if idx >= 0:
                    self._cat.setCurrentIndex(idx)
        except Exception:
            pass

        try:
            self._refresh_cart()
            self._filter(defer=True)
            self._on_payment_changed(self._pay.currentText())
        except Exception:
            pass
        try:
            self._search.setFocus(Qt.OtherFocusReason)
        except Exception:
            pass
        return lid

    # ── POS focus / cart maximize (session-only) ──────────────────────────────

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_F9:
            try:
                self._process()
            except Exception:
                pass
            event.accept()
            return
        if event.key() == Qt.Key_Escape:
            if getattr(self, '_cart_maximized', False):
                self.set_cart_maximized(False)
                event.accept()
                return
            if getattr(self, '_focus_mode', False):
                self.set_focus_mode(False)
                event.accept()
                return
        super().keyPressEvent(event)

    def _toggle_focus_mode(self):
        self.set_focus_mode(not bool(getattr(self, '_focus_mode', False)))

    def set_focus_mode(self, enabled: bool):
        """Enter/exit POS focus mode. Emits focus_mode_toggled for MainWindow chrome."""
        enabled = bool(enabled)
        if bool(getattr(self, '_focus_mode', False)) == enabled:
            return
        self._focus_mode = enabled
        btn = getattr(self, '_focus_btn', None)
        if btn is not None:
            btn.setText('Restore' if enabled else 'Focus')
            btn.setToolTip(
                'Restore sidebar and top bar' if enabled else
                'Maximize Point of Sale — hide sidebar and top bar. Esc or Restore to exit.')
        self.focus_mode_toggled.emit(enabled)
        try:
            from desktop.pos.layouts.splitters import reveal_cart_stack
            QTimer.singleShot(0, lambda: reveal_cart_stack(self))
            QTimer.singleShot(120, lambda: reveal_cart_stack(self))
        except Exception:
            pass

    def _toggle_cart_maximized(self):
        self.set_cart_maximized(not bool(getattr(self, '_cart_maximized', False)))

    def set_cart_maximized(self, enabled: bool):
        """Review mode: cart fills the sales tab so long carts are easy to confirm/edit."""
        enabled = bool(enabled)
        if bool(getattr(self, '_cart_maximized', False)) == enabled:
            return
        self._cart_maximized = enabled
        left = getattr(self, '_product_panel', None) or getattr(self, '_left_panel', None)
        sale = getattr(self, '_sale_panel', None)
        actions = getattr(self, '_actions_panel', None)
        cart = getattr(self, '_right_panel', None)
        shell = getattr(self, '_shell', None)
        shell_lay = shell.layout() if shell is not None else None
        clist = getattr(self, '_cart_list', None)
        layout_id = getattr(self, '_checkout_layout', 'product_explorer')

        if left is not None:
            left.setVisible(not enabled)
        # Classic bottom payment strip — hide while reviewing cart
        pf = getattr(self, '_payment_footer_bar', None)
        if pf is not None and layout_id == 'retail_classic':
            pf.setVisible(not enabled)
        # All layouts: hide the payment/customer rail in Review so the line list
        # owns vertical space. Complete Sale stays on Classic/Explorer foot;
        # Checkout Pro cashiers Restore to pay (same as prior Pro Review).
        if actions is not None:
            actions.setVisible(not enabled)

        focus_panel = sale if layout_id == 'checkout_pro' else cart
        if focus_panel is not None:
            if enabled:
                focus_panel.setMinimumWidth(480)
                focus_panel.setMaximumWidth(16777215)
                sp = focus_panel.sizePolicy()
                sp.setHorizontalPolicy(QSizePolicy.Expanding)
                sp.setHorizontalStretch(1)
                focus_panel.setSizePolicy(sp)
                if shell_lay is not None:
                    try:
                        shell_lay.setStretchFactor(focus_panel, 1)
                        if left is not None:
                            shell_lay.setStretchFactor(left, 0)
                    except Exception:
                        pass
            else:
                # Restore layout-specific sizing via re-apply (preserves state)
                try:
                    from desktop.pos.layouts.shells import apply_layout_shell
                    apply_layout_shell(self, layout_id)
                except Exception:
                    if layout_id == 'product_explorer' and cart is not None:
                        cart.setMinimumWidth(740)
                        cart.setMaximumWidth(920)
                        cart.setFixedWidth(880)

        if clist is not None and hasattr(clist, 'set_expanded'):
            # Review expands the cart; cashier mode keeps the 5-row viewport.
            clist.set_expanded(enabled)
            if hasattr(clist, 'set_cashier_viewport'):
                try:
                    from desktop.utils.pos_components import CART_CASHIER_ROWS
                    clist.set_cashier_viewport(0 if enabled else CART_CASHIER_ROWS)
                except Exception:
                    pass

        summary = getattr(self, '_summary', None)
        if summary is not None and hasattr(summary, 'set_review_compact'):
            try:
                summary.set_review_compact(enabled)
            except Exception:
                pass

        hdr = getattr(self, '_sale_hdr', None)
        if hdr is not None:
            try:
                if enabled:
                    hdr.setText('Review Cart')
                elif layout_id == 'checkout_pro':
                    n = len(getattr(self, 'cart', []) or [])
                    hdr.setText(f'Current Sale ({n} item{"s" if n != 1 else ""})')
                else:
                    hdr.setText('Current Sale')
            except Exception:
                pass

        btn = getattr(self, '_cart_max_btn', None)
        if btn is not None:
            btn.setText('Back to products' if enabled else 'View Cart')
            btn.setToolTip(
                'Return to the product list. The sale stays as it is.' if enabled else
                'Open a larger cart so you can check and edit a long sale.')
            # Pro chrome hides Review in the header; show it while maximized so
            # cashiers can Restore without hunting the quick-actions pad.
            if layout_id == 'checkout_pro':
                try:
                    btn.setVisible(True)
                    cnt = getattr(self, '_cnt', None)
                    if cnt is not None:
                        n = len(getattr(self, 'cart', []) or [])
                        cnt.setText(f'{n} item{"s" if n != 1 else ""}')
                        cnt.setVisible(True)
                except Exception:
                    pass

        try:
            sc = getattr(self, '_cart_max_esc', None)
            if enabled:
                if sc is None:
                    sc = QShortcut(QKeySequence(Qt.Key_Escape), self)
                    sc.setContext(Qt.WidgetWithChildrenShortcut)
                    sc.activated.connect(self._exit_cart_or_focus)
                    self._cart_max_esc = sc
                sc.setEnabled(True)
            elif sc is not None:
                sc.setEnabled(False)
        except Exception:
            pass

        try:
            self.updateGeometry()
            if focus_panel is not None:
                focus_panel.updateGeometry()
        except Exception:
            pass

        # After Focus/Review/layout: cart splitter + rows must paint with height.
        # Review installs an 80–90% list bias; Restore re-applies persisted sizes.
        try:
            from desktop.pos.layouts.splitters import install_cart, reveal_cart_stack
            reveal_cart_stack(self)
            install_cart(self, layout_id)
            QTimer.singleShot(0, lambda: reveal_cart_stack(self))
            QTimer.singleShot(120, lambda: reveal_cart_stack(self))
        except Exception:
            pass

    def _exit_cart_or_focus(self):
        """Esc: restore cart first, then POS focus chrome."""
        if getattr(self, '_cart_maximized', False):
            self.set_cart_maximized(False)
            return
        if getattr(self, '_focus_mode', False):
            self.set_focus_mode(False)

    def _select_pay_method(self, method: str):
        if hasattr(self, '_pay_seg'):
            self._pay_seg.select(method, emit=False)
        for k, b in getattr(self, '_pay_btns', {}).items():
            b.setChecked(k == method)
        idx = self._pay.findText(method)
        if idx >= 0:
            self._pay.setCurrentIndex(idx)

    # ── Theme toggle ──────────────────────────────────────────────────────────

    def _on_theme_bar(self, want_light: bool):
        self.theme_changed.emit(want_light)

    def _toggle_theme(self):
        self.theme_changed.emit(not ThemeManager.is_light())

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _tot_row(self, parent_lay, label):
        row = QHBoxLayout(); row.setContentsMargins(0, 0, 0, 0)
        l = QLabel(label)
        l.setStyleSheet(f"color:{C['text2']};font-size:14px;background:transparent;")
        v = QLabel('KES 0.00')
        v.setStyleSheet(f"color:{C['text']};font-size:14px;background:transparent;")
        row.addWidget(l); row.addStretch(); row.addWidget(v)
        parent_lay.addLayout(row); return v

    def _catalog_is_fresh(self) -> bool:
        """True when a catalog load completed recently (empty shop is still fresh)."""
        if not getattr(self, '_catalog_loaded', False):
            return False
        try:
            age = time.monotonic() - float(getattr(self, '_catalog_mono', 0) or 0)
        except Exception:
            return False
        return age < float(getattr(self, '_catalog_ttl_s', 45) or 45)

    def invalidate_catalog(self):
        """Force next on_show / refresh to reload products (e.g. after inventory)."""
        self._catalog_loaded = False
        self._catalog_mono = 0.0

    def on_show(self):
        """Show path: paint first; reuse cached catalog when fresh."""
        self._start_price_watch()
        try:
            self._ensure_business_day_current()
        except Exception:
            pass
        try:
            self._on_payment_changed(self._pay.currentText())
        except Exception:
            pass
        try:
            self._search.setFocus(Qt.OtherFocusReason)
        except Exception:
            pass
        if self._catalog_is_fresh() and getattr(self, '_grid_painted', False):
            return
        if self._catalog_is_fresh() and not getattr(self, '_grid_painted', False):
            # Data in memory (rare) but grid never painted — fill without DB round-trip
            QTimer.singleShot(0, lambda: self._filter(defer=True))
            return
        # First open or stale: load after this event so shell paints first
        QTimer.singleShot(0, lambda: self.refresh(defer_grid=True))

    def showEvent(self, event):
        super().showEvent(event)
        self._start_price_watch()

    def hideEvent(self, event):
        """Drop the catalog cache when the till is left.

        A sale on this screen updates its own cards. Stock changed on the
        dashboard, or on another screen, must show when the cashier comes back
        instead of waiting out the short cache.
        """
        super().hideEvent(event)
        self._stop_price_watch()
        self.invalidate_catalog()

    # A price changed on the web dashboard (or another till screen) lands in
    # the database while this screen stays open. Without this check the cards
    # keep the old price until the cashier leaves and returns.
    _PRICE_WATCH_MS = 5000

    def _start_price_watch(self):
        timer = getattr(self, '_price_watch_timer', None)
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(self._PRICE_WATCH_MS)
            timer.timeout.connect(self._check_catalog_changes)
            self._price_watch_timer = timer
        if not timer.isActive():
            timer.start()

    def _stop_price_watch(self):
        timer = getattr(self, '_price_watch_timer', None)
        if timer is not None:
            timer.stop()

    @staticmethod
    def _listing_differs(products, snapshot) -> bool:
        """True when the cards on screen no longer match the database."""
        shown = {}
        for p in products or []:
            try:
                shown[int(p.get('id'))] = p
            except (TypeError, ValueError):
                continue
        live = {pid: row for pid, row in (snapshot or {}).items() if row.get('active')}
        if set(shown) != set(live):
            return True
        for pid, row in live.items():
            try:
                shown_price = round(float(shown[pid].get('price') or 0), 4)
            except (TypeError, ValueError):
                shown_price = 0.0
            if abs(shown_price - float(row.get('price') or 0)) > 0.00005:
                return True
            if (shown[pid].get('name') or '') != (row.get('name') or ''):
                return True
        return False

    def _check_catalog_changes(self):
        """Cheap poll: reload the cards only when a price, name or listing moved."""
        if not self.isVisible() or getattr(self, '_processing_sale', False):
            return
        if not getattr(self, '_catalog_loaded', False):
            return
        try:
            snapshot = self.api.product_price_snapshot()
        except Exception:
            return
        if not self._listing_differs(self.products, snapshot):
            return
        self._reload_changed_catalog(snapshot)

    def _reload_changed_catalog(self, snapshot=None):
        """Repaint the cards from the database and fix cart lines left at an old price."""
        old_prices = {}
        for p in self.products or []:
            try:
                old_prices[int(p.get('id'))] = round(float(p.get('price') or 0), 4)
            except (TypeError, ValueError):
                continue
        try:
            self.products = self.api.get_products() or []
        except Exception:
            return
        try:
            self._catalog_mono = time.monotonic()
        except Exception:
            pass
        # Keep the search text, category and cart. Only the cards are repainted.
        self._apply_product_filter(False)
        new_prices = {}
        for p in self.products:
            try:
                new_prices[int(p.get('id'))] = round(float(p.get('price') or 0), 4)
            except (TypeError, ValueError):
                continue
        changed = {
            pid: (old_prices[pid], new_prices[pid])
            for pid in new_prices
            if pid in old_prices and abs(old_prices[pid] - new_prices[pid]) > 0.00005
        }
        if changed:
            self._reprice_cart_after_change(changed)

    def _reprice_cart_after_change(self, changed):
        """Move untouched cart lines to the new selling price.

        A line the cashier priced by hand, a batch line, or a line whose
        batches carry their own price is left alone and named in the message.
        """
        fixed, left = [], []
        for item in self.cart:
            try:
                pid = int(item.get('product_id') or 0)
            except (TypeError, ValueError):
                continue
            if pid not in changed:
                continue
            old_price, new_price = changed[pid]
            name = item.get('base_name') or item.get('product_name') or 'Product'
            if abs(float(item.get('unit_price') or 0) - old_price) > 0.005:
                continue  # cashier set this price or a batch price applies
            if item.get('fifo_override') or item.get('batch_priced') or item.get('layer_id'):
                left.append(name)
                continue
            try:
                quote = self.api.quote_product_sale(pid, item.get('quantity') or 0) or {}
            except Exception:
                quote = {}
            lines = quote.get('lines') or []
            if len(lines) == 1 and not lines[0].get('split'):
                price = float(lines[0].get('unit_price') or 0)
            elif not lines and not quote.get('error'):
                price = new_price
            else:
                left.append(name)
                continue
            item['unit_price'] = price
            self._apply_line_total(item)
            fixed.append(f"{name} now {self._currency} {price:,.2f}")
        if fixed or left:
            self._refresh_cart()
        notes = []
        if fixed:
            notes.append('Price changed: ' + '; '.join(fixed[:3]) + '. Cart updated.')
        if left:
            notes.append(
                'Price changed for ' + ', '.join(sorted(set(left))[:3])
                + '. Remove it and add it again.')
        if notes:
            try:
                info_toast(self, ' '.join(notes), tone='warn', ms=7000)
            except Exception:
                pass

    def resizeEvent(self, event):
        super().resizeEvent(event)
        try:
            sp = getattr(self, '_pos_splitter', None)
            if sp is not None and sp.count() >= 2:
                t_sp = getattr(self, '_splitter_resize_timer', None)
                if t_sp is None:
                    t_sp = QTimer(self)
                    t_sp.setSingleShot(True)
                    t_sp.setInterval(100)

                    def _rescale_columns():
                        if getattr(self, '_pos_splitter_dragging', False):
                            return
                        from desktop.pos.layout_ids import normalize_layout_id
                        from desktop.pos.layouts.splitters import apply_sizes
                        s = getattr(self, '_pos_splitter', None)
                        if s is None or s.count() < 2:
                            return
                        apply_sizes(
                            self,
                            normalize_layout_id(getattr(self, '_checkout_layout', '')),
                            s.count(),
                        )

                    t_sp.timeout.connect(_rescale_columns)
                    self._splitter_resize_timer = t_sp
                t_sp.start()
            from desktop.pos.layout_ids import LAYOUT_CHECKOUT_PRO, normalize_layout_id
            if normalize_layout_id(getattr(self, '_checkout_layout', '')) == LAYOUT_CHECKOUT_PRO:
                t_sq = getattr(self, '_pro_square_layout_timer', None)
                if t_sq is None:
                    t_sq = QTimer(self)
                    t_sq.setSingleShot(True)
                    t_sq.setInterval(120)

                    def _sync_square():
                        try:
                            from desktop.pos.checkout_pro_chrome import sync_pro_square_layout
                            sync_pro_square_layout(self)
                        except Exception:
                            pass

                    t_sq.timeout.connect(_sync_square)
                    self._pro_square_layout_timer = t_sq
                t_sq.start()
        except Exception:
            pass
        try:
            cols = self._product_columns()
            if getattr(self, '_last_cols', None) == cols:
                return
            self._last_cols = cols
            # Debounce — layout reparent / maximize fires many resizes
            t = getattr(self, '_resize_filter_timer', None)
            if t is None:
                t = QTimer(self)
                t.setSingleShot(True)
                t.setInterval(80)
                t.timeout.connect(lambda: self._filter(defer=False))
                self._resize_filter_timer = t
            t.start()
        except Exception:
            pass

    def _amount_due(self):
        """Payable after store credit and cash rounding (when active)."""
        info = self._compute_rounding()
        return round(float(info.get('amount_due', max(0.0, self._total - float(self._credit_to_apply or 0)))), 2)

    def _using_tender_lines(self) -> bool:
        board = getattr(self, '_tender_lines', None)
        if board is None:
            return False
        method = self._pay.currentText() if hasattr(self, '_pay') else ''
        return method == 'Mixed'

    def _on_tender_lines_changed(self):
        if not self._using_tender_lines():
            return
        self._update_rounding_ui()
        self._calc_change()
        self._sync_split_mpesa_ui()

    def _elec_portion(self) -> float:
        if self._using_tender_lines():
            from desktop.utils.payment_tenders import is_credit_method
            return round(sum(
                row['amount'] for row in self._tender_lines.rows()
                if str(row.get('method') or '').lower() != 'cash'
                and not is_credit_method(row.get('method') or '')
            ), 2)
        if not hasattr(self, '_elec_paid'):
            return 0.0
        return round(float(self._elec_paid.value() or 0), 2)

    def _elec_method_name(self) -> str:
        if hasattr(self, '_elec_method'):
            try:
                return (self._elec_method.currentText() or 'M-Pesa').strip()
            except Exception:
                pass
        return 'M-Pesa'

    def _is_split_method(self, method=None) -> bool:
        method = method or (self._pay.currentText() if hasattr(self, '_pay') else 'Cash')
        return method in ('Cash', 'Mixed')

    def _is_part_sale(self) -> bool:
        if getattr(self, '_pro_sale_type', '') == 'part':
            return True
        method = self._pay.currentText() if hasattr(self, '_pay') else ''
        return method == 'Part Payment'

    def _is_credit_sale(self) -> bool:
        if getattr(self, '_pro_sale_type', '') == 'credit':
            return True
        method = self._pay.currentText() if hasattr(self, '_pay') else ''
        return method in ('Credit Sale', 'Credit Account')

    def _tendered_now(self, method=None) -> tuple:
        """Cash + electronic collected at till (excludes leftover debt)."""
        method = method or (self._pay.currentText() if hasattr(self, '_pay') else 'Cash')
        if self._using_tender_lines():
            cash = elec = 0.0
            from desktop.utils.payment_tenders import is_credit_method
            for row in self._tender_lines.rows():
                name = str(row.get('method') or '')
                amount = round(float(row.get('amount') or 0), 2)
                if name.lower() == 'cash':
                    cash += amount
                elif not is_credit_method(name):
                    elec += amount
            return round(cash, 2), round(elec, 2), round(cash + elec, 2)
        cash = float(self._paid.value() or 0) if hasattr(self, '_paid') else 0.0
        elec = self._elec_portion() if self._is_split_method(method) else 0.0
        if elec < 0.009:
            return round(cash, 2), 0.0, round(cash, 2)
        return round(cash, 2), round(elec, 2), round(cash + elec, 2)

    def _prepare_part_pay_amounts(self):
        """If amounts still cover the bill, clear them so Part pay is a remainder."""
        if not self._is_part_sale():
            return
        due = self._amount_due()
        _cash, _elec, paid = self._tendered_now()
        if paid + 0.009 < due:
            return
        self._set_paid_value(0.0, mark_clean=True)
        if hasattr(self, '_elec_paid'):
            self._set_elec_value(0.0, mark_clean=True)

    def _cash_due_amount(self) -> float:
        """Cash portion due (post rounding) — used for Cash Paid autofill on split."""
        info = self._rounding_info or self._compute_rounding()
        elec = float(info.get('electronic') or 0)
        if elec > 0.009:
            return round(float(info.get('cash_rounded', 0)), 2)
        return round(float(info.get('amount_due', self._amount_due())), 2)

    def _set_elec_value(self, value: float, *, mark_clean: bool = False):
        if not hasattr(self, '_elec_paid'):
            return
        self._elec_programmatic = True
        try:
            self._elec_paid.blockSignals(True)
            self._elec_paid.setValue(round(float(value or 0), 2))
        except Exception:
            pass
        finally:
            try:
                self._elec_paid.blockSignals(False)
            except Exception:
                pass
            self._elec_programmatic = False
        if mark_clean:
            self._elec_paid_dirty = False

    def _maybe_autofill_split_remainder(self) -> bool:
        """When Mixed and cash is typed, fill electronic with the unpaid remainder."""
        if self._using_tender_lines():
            return False
        if not hasattr(self, '_elec_paid'):
            return False
        method = self._pay.currentText() if hasattr(self, '_pay') else 'Cash'
        if method != 'Mixed':
            return False
        if self._is_part_sale():
            return False
        if not getattr(self, '_cash_paid_dirty', False):
            return False
        if getattr(self, '_elec_paid_dirty', False):
            return False
        raw_due = round(max(0.0, float(self._total or 0) - float(self._credit_to_apply or 0)), 2)
        cash = float(self._paid.value() or 0) if hasattr(self, '_paid') else 0.0
        from desktop.utils.payment_tenders import remainder_electronic
        rem = remainder_electronic(raw_due, cash, 0.0)
        if abs(float(self._elec_paid.value() or 0) - rem) < 0.009:
            return False
        self._set_elec_value(rem, mark_clean=True)
        return True

    def _sync_split_mpesa_ui(self):
        method = self._pay.currentText() if hasattr(self, '_pay') else 'Cash'
        show = method == 'M-Pesa'
        if not show and method == 'Mixed':
            if self._using_tender_lines():
                from backend.mpesa_service import _is_mpesa
                show = any(
                    _is_mpesa(str(row.get('method') or ''))
                    for row in self._tender_lines.rows()
                )
            else:
                show = self._elec_method_name() == 'M-Pesa'
        if hasattr(self, '_mpesa_frame'):
            try:
                self._mpesa_frame.setVisible(show)
            except RuntimeError:
                pass
        if not show:
            return
        cfg = self._cfg()
        till = cfg.get('mpesa_till', '').strip()
        pb = cfg.get('mpesa_paybill', '').strip()
        biz = cfg.get('mpesa_business_name', '') or cfg.get('shop_name', 'Shop')
        parts = [biz]
        if till:
            parts.append(f'Till: {till}')
        if pb:
            parts.append(f'Paybill: {pb}')
        if not till and not pb:
            parts.append('Set Till/Paybill in Settings → M-Pesa')
        if hasattr(self, '_mpesa_info'):
            self._mpesa_info.setText(' · '.join(parts))

    def _on_elec_paid_changed(self, *_args):
        if not getattr(self, '_elec_programmatic', False):
            self._elec_paid_dirty = True
        # Split tender: remaining cash due re-fills Cash Paid when not dirty
        self._recalc()

    def _cfg(self) -> dict:
        try:
            return self.config_getter() or {}
        except Exception:
            return {}

    def _set_paid_value(self, value: float, *, mark_clean: bool = False):
        """Programmatic Cash Paid / Received update (does not set dirty)."""
        self._paid_programmatic = True
        try:
            self._paid.blockSignals(True)
            self._paid.setValue(round(float(value or 0), 2))
        except Exception:
            pass
        finally:
            try:
                self._paid.blockSignals(False)
            except Exception:
                pass
            self._paid_programmatic = False
        if mark_clean:
            self._cash_paid_dirty = False

    def _on_paid_changed(self, *_args):
        if not self._paid_programmatic:
            method = self._pay.currentText() if hasattr(self, '_pay') else 'Cash'
            # Only Cash / Mixed use the dirty flag for auto-fill
            try:
                from desktop.utils.auto_fill import AutoFillService
                if AutoFillService.is_cash_like(method):
                    self._cash_paid_dirty = True
            except Exception:
                if method in ('Cash', 'Mixed'):
                    self._cash_paid_dirty = True
            if method == 'Mixed' and self._maybe_autofill_split_remainder():
                self._compute_rounding()
                self._update_rounding_ui()
        self._calc_change()

    def _focus_cash_paid(self):
        """Auto-focus Cash Paid and select-all for quick overwrite."""
        def _do():
            try:
                self._paid.setFocus(Qt.OtherFocusReason)
                le = self._paid.lineEdit() if hasattr(self._paid, 'lineEdit') else None
                if le is not None:
                    le.selectAll()
                elif hasattr(self._paid, 'selectAll'):
                    self._paid.selectAll()
            except Exception:
                pass
        QTimer.singleShot(0, _do)

    def _set_cash_paid_ui_visible(self, visible: bool):
        if hasattr(self, '_paid'):
            self._paid.setVisible(visible)
        # Shared Amount Paid caption (all layouts) — never use legacy Cash Paid label
        cap = getattr(self, '_amount_paid_cap', None)
        if cap is not None:
            try:
                cap.setVisible(visible)
                if visible:
                    cap.setText('Amount Paid')
            except RuntimeError:
                pass
        block = getattr(self, '_amount_paid_block', None) or getattr(self, '_amount_block', None)
        if block is not None:
            try:
                block.setVisible(visible)
            except RuntimeError:
                pass
        # Legacy label stays hidden — Amount Paid cap replaces it across layouts
        if hasattr(self, '_cash_paid_lbl'):
            try:
                self._cash_paid_lbl.hide()
            except RuntimeError:
                pass
        if hasattr(self, '_chg_frame'):
            self._chg_frame.setVisible(visible)
        if hasattr(self, '_chg_lbl'):
            self._chg_lbl.setVisible(visible)
        if hasattr(self, '_chg'):
            self._chg.setVisible(visible)

    def _maybe_autofill_cash_paid(self, *, focus: bool = False):
        """Fill Cash Paid = cash due (post rounding) when allowed."""
        method = self._pay.currentText() if hasattr(self, '_pay') else 'Cash'
        cfg = self._cfg()
        try:
            from desktop.utils.auto_fill import AutoFillService
            ok = AutoFillService.should_autofill_cash_paid(
                method, dirty=bool(self._cash_paid_dirty), cfg=cfg)
        except Exception:
            ok = (
                method in ('Cash', 'Mixed')
                and not self._cash_paid_dirty
                and cfg.get('autofill_cash_paid', '1') != '0'
            )
        if not ok:
            return False
        if self._is_part_sale():
            return False
        # Split: only autofill the cash portion, not electronic + cash
        due = self._cash_due_amount()
        self._set_paid_value(due, mark_clean=True)
        if focus and due > 0.009:
            self._focus_cash_paid()
        return True

    def _compute_rounding(self) -> dict:
        """Recompute cash rounding for current cart / payment method."""
        from desktop.utils.cash_rounding_service import CashRoundingService
        cfg = {}
        try:
            cfg = self.config_getter() or {}
        except Exception:
            cfg = {}
        method = self._pay.currentText() if hasattr(self, '_pay') else 'Cash'
        credit = float(self._credit_to_apply or 0)
        # A credit sale has no cash tender. Rounding must not change that total.
        if self._is_credit_sale():
            cart_total = round(max(0.0, float(self._subtotal) - float(self._discount)) + float(self._tax), 2)
            info = {
                'adjustment': 0.0, 'applied': False, 'amount_due': cart_total,
                'cart_total': cart_total, 'original_due': cart_total,
                'original': cart_total, 'cash_original': 0.0, 'cash_rounded': 0.0,
                'electronic': 0.0, 'rounded_total': cart_total,
            }
            self._rounding_info = info
            self._original_total = cart_total
            self._rounding_adj = 0.0
            return info
        # Electronic portion only on Cash / Mixed (split tender)
        elec = self._elec_portion() if self._is_split_method(method) else 0.0
        # Mixed always applies cash-portion rounding rules
        round_method = 'Cash' if method == 'Mixed' else method
        info = CashRoundingService.apply_to_total(
            self._subtotal, self._discount, self._tax, round_method, cfg,
            credit_applied=credit, electronic_portion=elec)
        self._rounding_info = info
        self._original_total = float(info.get('cart_total', self._total))
        self._rounding_adj = float(info.get('adjustment') or 0)
        return info

    def _update_rounding_ui(self):
        info = self._rounding_info or self._compute_rounding()
        method = self._pay.currentText() if hasattr(self, '_pay') else 'Cash'
        from desktop.utils.cash_rounding_service import CashRoundingService
        cfg = {}
        try:
            cfg = self.config_getter() or {}
        except Exception:
            pass
        st = CashRoundingService.settings_from_config(cfg)
        adj = float(info.get('adjustment') or 0)
        # Rounding badge/lines ONLY when Cash/Mixed + enabled + non-zero delta
        show_round = (
            not self._is_credit_sale()
            and self._is_split_method(method)
            and bool(st.get('enabled'))
            and CashRoundingService.should_apply('cash', st)
            and abs(adj) > 0.009
        )
        if hasattr(self, '_round_frame'):
            self._round_frame.setVisible(show_round)
            if show_round:
                cur = self._currency
                orig = float(info.get('original_due', info.get('original', 0)))
                due = float(info.get('amount_due', orig))
                cash_orig = float(info.get('cash_original') or orig)
                cash_rnd = float(info.get('cash_rounded') or due)
                elec = float(info.get('electronic') or 0)
                if elec > 0.009:
                    self._orig_due_lbl.setText(
                        f'Cash original: {cur} {cash_orig:,.2f}')
                    self._amount_due_lbl.setText(
                        f'Cash due: {cur} {cash_rnd:,.2f}')
                else:
                    self._orig_due_lbl.setText(f'Original: {cur} {orig:,.2f}')
                    self._amount_due_lbl.setText(f'Amount Due: {cur} {due:,.2f}')
                sign = '+' if adj >= 0 else ''
                self._round_adj_lbl.setText(
                    f'Cash Rounding: {sign}{cur} {adj:,.2f}')
                self._round_badge.setVisible(True)
                gold, mute, text = C['gold'], C['text2'], C['text']
                self._round_badge.setStyleSheet(
                    f"color:{gold};font-size:11px;font-weight:800;background:transparent;")
                self._orig_due_lbl.setStyleSheet(
                    f"color:{mute};font-size:12px;font-weight:600;background:transparent;")
                self._round_adj_lbl.setStyleSheet(
                    f"color:{mute};font-size:12px;font-weight:600;background:transparent;")
                self._amount_due_lbl.setStyleSheet(
                    f"color:{text};font-size:13px;font-weight:800;background:transparent;")
                self._round_frame.setStyleSheet(
                    f"QFrame#posRoundFrame{{background:{C['card2']};"
                    f"border:1px solid {C['border2']};border-radius:8px;}}")

        # Split tender panel — Mixed / Split Pay tile (all layouts)
        show_split = method == 'Mixed'
        if hasattr(self, '_split_frame'):
            self._split_frame.setVisible(show_split)
            if show_split:
                mute = C['text2']
                self._split_frame.setStyleSheet(
                    f"QFrame#posSplitFrame{{background:{C['card2']};"
                    f"border:1px solid {C['border2']};border-radius:8px;}}")
                self._elec_lbl.setStyleSheet(
                    f"color:{mute};font-size:12px;background:transparent;")
                self._split_hdr.setStyleSheet(
                    f"color:{mute};font-size:11px;font-weight:700;background:transparent;")
                elec = float(info.get('electronic') or 0)
                cash_due = float(info.get('cash_rounded') or 0)
                cash_paid = float(self._paid.value() or 0) if hasattr(self, '_paid') else cash_due
                cur = self._currency
                em = self._elec_method_name()
                if elec > 0.009:
                    total_tender = round(elec + cash_paid, 2)
                    if self._is_part_sale():
                        due_now = self._amount_due()
                        bal = max(0.0, round(due_now - total_tender, 2))
                        self._split_summary.setText(
                            f'{em} {cur} {elec:,.2f}  +  Cash {cur} {cash_paid:,.2f}'
                            f'  =  {cur} {total_tender:,.2f}'
                            f'   ·  on account {cur} {bal:,.2f}')
                        self._split_hdr.setText('Split Pay — remainder on account')
                    else:
                        self._split_summary.setText(
                            f'{em} {cur} {elec:,.2f}  +  Cash {cur} {cash_paid:,.2f}'
                            f'  =  {cur} {total_tender:,.2f}'
                            f'   (cash due {cur} {cash_due:,.2f})')
                        self._split_hdr.setText('Split Pay')
                else:
                    if self._is_part_sale():
                        self._split_summary.setText(
                            f'Type cash and {em} paid now. Anything left is customer debt.')
                        self._split_hdr.setText('Split Pay — remainder on account')
                    else:
                        self._split_summary.setText(
                            'Add a payment for each method. Remaining updates as you type.')
                        self._split_hdr.setText('Split Pay')
                if hasattr(self, '_tender_lines'):
                    credit_left = self._tender_lines.remainder_on_credit()
                    self._tender_lines.set_due(self._amount_due(), self._currency)
                    self._split_hdr.setText(
                        'Split Pay — remainder on account' if credit_left else 'Split Pay')
                    self._split_summary.setText(self._tender_lines.summary(self._currency))
                self._sync_split_mpesa_ui()


    def _is_till_method(self, method=None):
        method = method or self._pay.currentText()
        return method in ('M-Pesa',)

    def _on_customer_changed(self, *_args):
        cust_id = self._customer.selected_id() if hasattr(self, '_customer') else None
        cust = None
        if cust_id:
            try:
                for c in (self.api.get_customers() or []):
                    if c.get('id') == cust_id or c.get('id') == int(cust_id):
                        cust = c
                        break
            except Exception:
                cust = None
            if cust is not None:
                try:
                    self._wallet_by_customer[cust_id] = float(
                        cust.get('wallet_balance') or 0)
                    if hasattr(self, '_cust_card') and self._cust_card is not None:
                        self._cust_card.set_customers_cache(
                            getattr(self._cust_card, '_customers_cache', []) or [cust]
                        )
                except Exception:
                    pass
        bal = float(self._wallet_by_customer.get(cust_id) or 0) if cust_id else 0.0
        if hasattr(self, '_cust_card') and self._cust_card is not None:
            try:
                self._cust_card.set_customer(cust, walk_in=not cust_id)
            except Exception:
                pass
        # Credit customer summary tooltip (balance / limit / outstanding)
        try:
            from desktop.utils.auto_fill import AutoFillService
            cfg = self._cfg() if hasattr(self, '_cfg') else (self.config_getter() or {})
            if cust_id and AutoFillService.enabled(cfg, 'autofill_credit_customer_info'):
                summary = AutoFillService.credit_customer_summary(cust, cfg)
                hint = AutoFillService.format_credit_customer_hint(
                    summary, self._currency)
                if hasattr(self, '_customer'):
                    self._customer.setToolTip(hint or '')
                if hasattr(self, '_cust_card') and self._cust_card is not None:
                    try:
                        self._cust_card._btn.setToolTip(
                            hint or self._cust_card._btn.toolTip())
                    except Exception:
                        pass
            elif hasattr(self, '_customer'):
                self._customer.setToolTip('')
        except Exception:
            pass
        if cust_id and bal > 0.009:
            self._credit_frame.show()
            self._credit_info.setText(
                f'Store credit available: {self._currency} {bal:,.2f}')
            self._credit_spin.blockSignals(True)
            self._credit_spin.setMaximum(min(bal, self._total if self._total > 0 else bal))
            # Keep existing apply if still valid
            apply = min(float(self._credit_to_apply or 0), bal, self._total)
            self._credit_spin.setValue(apply)
            self._credit_spin.blockSignals(False)
            self._credit_to_apply = apply
        else:
            self._credit_frame.hide()
            self._credit_to_apply = 0.0
            self._credit_spin.blockSignals(True)
            self._credit_spin.setValue(0)
            self._credit_spin.blockSignals(False)
        self._calc_change()

    def _on_credit_apply_changed(self, val):
        self._credit_to_apply = round(float(val or 0), 2)
        method = self._pay.currentText()
        if self._is_till_method():
            self._set_paid_value(self._amount_due())
        elif method in ('Cash', 'Mixed') and not self._is_part_sale():
            self._maybe_autofill_cash_paid(focus=False)
        self._calc_change()

    def _apply_all_credit(self):
        cust_id = self._customer.selected_id()
        bal = float(self._wallet_by_customer.get(cust_id) or 0) if cust_id else 0.0
        self._credit_spin.setValue(min(bal, self._total))

    def _on_payment_changed(self, method: str):
        try:
            from desktop.pos.mpesa_prompt import reset_mpesa_prompt
            reset_mpesa_prompt(self)  # a method change forgets the previous prompt
        except Exception:
            pass
        seg_keys = ('Cash', 'M-Pesa', 'Card', 'Bank Transfer', 'Mixed')
        if hasattr(self, '_pay_seg') and method in seg_keys:
            self._pay_seg.select(method, emit=False)
        if hasattr(self, '_pay_btns'):
            for k, b in self._pay_btns.items():
                if not b.isEnabled():
                    continue
                b.blockSignals(True)
                b.setChecked(k == method)
                b.blockSignals(False)
        # Credit Sale leaves tender tiles unchecked. Part pay keeps Cash/Split/etc.
        if method in ('Credit Sale', 'Credit Account'):
            if hasattr(self, '_pay_btns'):
                for b in self._pay_btns.values():
                    if not b.isEnabled():
                        continue
                    b.blockSignals(True)
                    b.setChecked(False)
                    b.blockSignals(False)
        try:
            from desktop.pos.checkout_pro_chrome import sync_sale_type_from_method
            sync_sale_type_from_method(self, method)
        except Exception:
            pass

        from desktop.utils.auto_fill import AutoFillService

        is_mpesa = method == 'M-Pesa'
        self._mpesa_frame.setVisible(is_mpesa)
        if hasattr(self, '_var_frame'):
            # Checkout Pro: never permanently show Additional Payment Handling strip
            if getattr(self, '_checkout_layout', '') == 'checkout_pro':
                self._var_frame.hide()
            else:
                self._var_frame.setVisible(is_mpesa)

        # Switching payment method resets Cash Paid dirty flag for Cash/Mixed
        if AutoFillService.is_cash_like(method):
            self._cash_paid_dirty = False
            self._elec_paid_dirty = False
        else:
            # Leaving split methods — clear electronic portion
            if hasattr(self, '_elec_paid'):
                self._elec_paid.blockSignals(True)
                self._elec_paid.setValue(0)
                self._elec_paid.blockSignals(False)
            self._elec_paid_dirty = False

        part = self._is_part_sale()
        if is_mpesa:
            cfg = self._cfg()
            till = cfg.get('mpesa_till', '').strip()
            pb   = cfg.get('mpesa_paybill', '').strip()
            biz  = cfg.get('mpesa_business_name', '') or cfg.get('shop_name', 'Shop')
            parts = [biz]
            if till:
                parts.append(f'Till: {till}')
            if pb:
                parts.append(f'Paybill: {pb}')
            if not till and not pb:
                parts.append('Set Till/Paybill in Settings → M-Pesa')
            self._mpesa_info.setText(' · '.join(parts))
            self._set_cash_paid_ui_visible(True)
            if hasattr(self, '_amount_paid_cap'):
                self._amount_paid_cap.setText('Amount Paid')
            self._paid.setEnabled(True)
            if part:
                self._paid.setToolTip('Amount paid now via Till (remainder on account)')
                self._chg_lbl.setText('Balance Due')
                if self._paid.value() + 0.009 >= self._amount_due():
                    self._set_paid_value(0.0, mark_clean=True)
            else:
                self._set_paid_value(self._amount_due())
                self._paid.setToolTip('Amount Paid — enter what customer paid via Till')
                self._chg_lbl.setText('Change')
            self._pay_lbl.setText('Method')
            if getattr(self, '_checkout_layout', '') == 'checkout_pro':
                if not part:
                    self._chg_lbl.setText('Change')
                if hasattr(self, '_cash_paid_lbl'):
                    self._cash_paid_lbl.hide()
                if hasattr(self, '_pay_lbl'):
                    self._pay_lbl.hide()
        elif method in ('Credit Sale', 'Credit Account'):
            self._set_cash_paid_ui_visible(True)
            if hasattr(self, '_amount_paid_cap'):
                self._amount_paid_cap.setText('Amount Paid')
            self._set_paid_value(0.0)
            self._paid.setEnabled(False)
            self._mpesa_ref.clear()
            self._paid.setToolTip('')
            self._chg_lbl.setText('Change')
        elif AutoFillService.hides_cash_paid_ui(method):
            if part:
                self._set_cash_paid_ui_visible(True)
                if hasattr(self, '_amount_paid_cap'):
                    self._amount_paid_cap.setText('Amount Paid')
                self._paid.setEnabled(True)
                self._mpesa_ref.clear()
                self._paid.setToolTip('Amount paid now (remainder on account)')
                self._chg_lbl.setText('Balance Due')
                if self._paid.value() + 0.009 >= self._amount_due():
                    self._set_paid_value(0.0, mark_clean=True)
            else:
                self._set_cash_paid_ui_visible(False)
                self._set_paid_value(self._amount_due())
                self._paid.setEnabled(False)
                self._mpesa_ref.clear()
                self._paid.setToolTip('')
                self._chg_lbl.setText('Change')
        elif method == 'Part Payment':
            self._set_cash_paid_ui_visible(True)
            if hasattr(self, '_amount_paid_cap'):
                self._amount_paid_cap.setText('Amount Paid')
            self._paid.setEnabled(True)
            self._mpesa_ref.clear()
            self._paid.setToolTip('Amount paid now (remainder on credit)')
            self._chg_lbl.setText('Balance Due')
            if self._paid.value() <= 0.009:
                self._set_paid_value(0.0)
        else:
            # Cash / Mixed
            self._set_cash_paid_ui_visible(True)
            if hasattr(self, '_amount_paid_cap'):
                self._amount_paid_cap.setText(
                    'Cash paid' if method == 'Mixed' else 'Amount Paid')
            self._paid.setEnabled(True)
            self._mpesa_ref.clear()
            if part:
                self._paid.setToolTip(
                    'Cash paid now. On Split, enter M-Pesa/card too; leftover is debt.'
                    if method == 'Mixed'
                    else 'Amount paid now (remainder on account)')
                self._chg_lbl.setText('Balance Due')
                if method == 'Mixed':
                    self._sync_split_mpesa_ui()
            else:
                self._paid.setToolTip(
                    'Cash tendered. On Split Pay, remaining due is the electronic method.'
                    if method == 'Mixed'
                    else 'Amount Paid — defaults to Amount Due; edit for change')
                self._chg_lbl.setText('Change')
                self._maybe_autofill_cash_paid(focus=False)
                if method == 'Mixed':
                    self._sync_split_mpesa_ui()
        if hasattr(self, '_tender_lines') and method == 'Mixed':
            self._set_cash_paid_ui_visible(False)
            self._tender_lines.set_due(self._amount_due(), getattr(self, '_currency', 'KES'))
        self._sync_new_customer_section(method)
        self._update_rounding_ui()
        self._calc_change()

    def _sync_new_customer_section(self, method: str = ''):
        card = getattr(self, '_cust_card', None)
        if card is None or not hasattr(card, 'show_new_customer_section'):
            return
        method = method or (self._pay.currentText() if hasattr(self, '_pay') else '')
        show = method in ('Credit Sale', 'Credit Account', 'Part Payment') or self._is_part_sale()
        card.show_new_customer_section(show)

    def refresh(self, force: bool = False, defer_grid: bool = False):
        """Reload catalog from DB and repaint the product grid.

        ``defer_grid=True`` paints shell first, then fills cards in chunks
        (used on tab open). Manual refresh button uses synchronous fill.
        """
        if not force and self._catalog_is_fresh() and getattr(self, '_grid_painted', False):
            return
        try:
            self.products = self.api.get_products() or []
        except Exception:
            self.products = []
        try:
            self._currency = (self.config_getter() or {}).get('currency_symbol', 'KES') or 'KES'
        except Exception:
            pass
        try:
            self._categories_by_name = self.api.categories_by_name_map()
        except Exception:
            self._categories_by_name = {}
        try:
            customers = self.api.get_customers() or []
            self._wallet_by_customer = {
                c.get('id'): float(c.get('wallet_balance') or 0)
                for c in customers if c.get('id')
            }
            if hasattr(self, '_cust_card') and self._cust_card is not None:
                self._cust_card.set_api(self.api)
                self._cust_card.set_customers_cache(customers)
            if hasattr(self, '_customer'):
                self._customer.load_customers(customers)
                self._on_customer_changed()
        except Exception:
            pass
        cats = set()
        has_blank = False
        for p in self.products:
            raw = (p.get('category') or '').strip()
            if raw:
                cats.add(raw)
            else:
                has_blank = True
        try:
            managed = [c.get('name') for c in (self.api.get_categories() or []) if c.get('name')]
            cats.update(name for name in managed if (name or '').strip())
        except Exception:
            pass
        labels = sorted(cats, key=str.casefold)
        if has_blank:
            labels.append('Uncategorised')
        self._rebuild_category_combo(labels)
        try:
            from desktop.pos.checkout_pro_chrome import sync_category_chips
            sync_category_chips(self)
        except Exception:
            pass
        self._catalog_loaded = True
        try:
            self._catalog_mono = time.monotonic()
        except Exception:
            self._catalog_mono = 0.0
        self._filter(defer=bool(defer_grid))

    def _on_barcode_enter(self, text: str):
        """Barcode / SKU Enter — add exact match and clear search for next scan."""
        t = getattr(self, '_search_filter_timer', None)
        if t is not None:
            t.stop()
        q = (text or '').strip()
        if not q:
            return
        from desktop.utils.pos_search import filter_pos_products, match_score
        ranked = filter_pos_products(self.products, q, limit=8)
        hit = None
        if ranked:
            top = ranked[0]
            sc = match_score(q, top)
            if sc is not None and sc <= 1:
                hit = top
            elif len(ranked) == 1:
                hit = ranked[0]
        if hit is not None:
            try:
                stock_n = float(hit.get('stock', 0) or 0)
            except (TypeError, ValueError):
                stock_n = 0
            if stock_n <= 0:
                _sfx('warning')
                self._stock_notice(f'{(hit.get("name") or "Item")} is out of stock. It was not added.')
            else:
                self._add(hit, from_scan=True)
            self._search.clear()
            self._search.setFocus(Qt.OtherFocusReason)
        else:
            self._filter()

    def _rebuild_category_combo(self, cats: list):
        """Rebuild category list; defer icon pixmaps so first paint stays snappy."""
        self._cat.blockSignals(True)
        cur = self._cat.currentText()
        self._cat.clear()
        self._cat.addItem('All Categories')
        for c in cats:
            self._cat.addItem(c)
        idx = self._cat.findText(cur)
        if idx >= 0:
            self._cat.setCurrentIndex(idx)
        else:
            self._cat.setCurrentIndex(0)
        self._cat.blockSignals(False)
        # Icons after first paint — optional polish, not required for selling
        QTimer.singleShot(0, lambda names=list(cats): self._apply_category_icons(names))

    def _apply_category_icons(self, cats: list):
        try:
            from desktop.utils.category_visuals import icon_to_pixmap
        except Exception:
            return
        cmap = getattr(self, '_categories_by_name', None) or {}
        try:
            self._cat.blockSignals(True)
            for i in range(1, self._cat.count()):
                name = self._cat.itemText(i)
                if name not in cats and cats:
                    continue
                meta = cmap.get(name) or {}
                if not meta.get('icon_name'):
                    continue
                try:
                    self._cat.setItemIcon(
                        i, QIcon(icon_to_pixmap(icon_id=meta['icon_name'], size=20)))
                except Exception:
                    pass
        except Exception:
            pass
        finally:
            try:
                self._cat.blockSignals(False)
            except Exception:
                pass

    def _filter(self, defer: bool = False):
        # QLineEdit.textChanged / QComboBox.currentTextChanged pass a str.
        if isinstance(defer, str):
            t = getattr(self, '_search_filter_timer', None)
            if t is None:
                t = QTimer(self)
                t.setSingleShot(True)
                t.setInterval(120)
                t.timeout.connect(lambda: self._apply_product_filter(False))
                self._search_filter_timer = t
            t.start()
            return
        self._apply_product_filter(bool(defer))

    def _apply_product_filter(self, defer: bool = False):
        from desktop.utils.pos_search import SEARCH_LIMIT, filter_pos_products
        q = ''
        try:
            q = self._search.text()
        except Exception:
            q = ''
        cat = ''
        try:
            cat = self._cat.currentText()
        except Exception:
            cat = ''
        try:
            from desktop.utils.display_category import display_category as _dcat

            def _cat_match(p):
                if cat in ('All Categories', 'All', ''):
                    return True
                raw = (p.get('category') or '').strip()
                if cat == 'Uncategorised':
                    return not raw
                lab, _ = _dcat(raw, p.get('name') or '')
                return raw == cat or lab == cat
        except Exception:
            def _cat_match(p):
                raw = (p.get('category') or '').strip()
                if cat in ('All Categories', 'All', ''):
                    return True
                if cat == 'Uncategorised':
                    return not raw
                return raw == cat

        filtered = filter_pos_products(
            self.products, q, category=cat, cat_match=_cat_match,
            limit=SEARCH_LIMIT)
        show_empty = getattr(self, '_show_empty_overlay', None)
        if not filtered:
            self._prod_grid.clear()
            self._grid_painted = True
            if callable(show_empty):
                show_empty(True)
        else:
            if callable(show_empty):
                show_empty(False)
            self._prod_grid.set_currency(self._currency)
            self._prod_grid.set_light(bool(getattr(self, '_is_light', False)))
            self._prod_grid.set_categories_map(
                getattr(self, '_categories_by_name', None) or {})
            cols = self._product_columns()
            # Typing / category change: sync. Tab open: chunked for smoothness.
            # Not typing and the cards must be rebuilt (different products or
            # columns, e.g. a layout switch on a big shop): build them in small
            # batches (12 now, 12 per tick) so the till does not freeze. The same
            # products again (refresh after a sale) keep the quick in-place update.
            use_chunk = bool(defer) and not str(q or '').strip()
            if not use_chunk and not str(q or '').strip():
                grid = self._prod_grid
                try:
                    cap = int(getattr(grid, 'MAX_VISIBLE', 48) or 48)
                    same = (
                        [p.get('id') for p in filtered[:cap]]
                        == [p.get('id') for p in (getattr(grid, '_products', None) or [])]
                        and int(cols) == int(getattr(grid, '_last_populate_cols', -1) or -1))
                    use_chunk = not same
                except Exception:
                    use_chunk = False
            self._prod_grid.populate(filtered, columns=cols, chunked=use_chunk)
            self._grid_painted = True

    def _show_empty_overlay(self, visible: bool):
        empty = getattr(self, '_empty', None)
        panel = getattr(self, '_product_panel', None)
        if empty is None:
            return
        if visible and panel is not None:
            try:
                scroll = getattr(self, '_prod_scroll', None)
                if scroll is not None and scroll.isVisible():
                    empty.setGeometry(scroll.geometry())
                else:
                    top = 56
                    chips = getattr(self, '_cat_chips', None)
                    if chips is not None and chips.isVisible():
                        top = max(top, chips.y() + chips.height())
                    empty.setGeometry(
                        0, top, max(120, panel.width()), max(80, panel.height() - top))
                empty.raise_()
            except Exception:
                pass
            empty.show()
        else:
            empty.hide()
            try:
                empty.lower()
            except Exception:
                pass

    def _retint_prod_grid(self):
        """Update product card colors in place — no destroy/rebuild (theme switch fast path)."""
        if hasattr(self, '_prod_grid'):
            self._prod_grid.set_light(bool(getattr(self, '_is_light', False)))
            self._prod_grid.retint()
        refresh_pos_components(self)

    def _catalog_inner_width(self) -> int:
        """Width the product cards can actually occupy, margins excluded."""
        grid = getattr(self, '_prod_grid', None)
        extra = 36
        if grid is not None:
            try:
                m = grid._grid.contentsMargins()
                extra = int(m.left() + m.right())
            except Exception:
                extra = 36
        scroll = getattr(self, '_prod_scroll', None)
        vp = 0
        if scroll is not None and scroll.viewport() is not None:
            try:
                vp = int(scroll.viewport().width() or 0)
            except Exception:
                vp = 0
        left = getattr(self, '_product_panel', None) or getattr(self, '_left_panel', None)
        pane = 0
        if left is not None:
            try:
                pane = int(left.width() or 0)
            except Exception:
                pane = 0
        base = vp if vp > 80 else pane
        if base <= 80:
            return 760
        return max(120, base - extra)

    def _product_columns(self) -> int:
        layout_id = getattr(self, '_checkout_layout', 'product_explorer')
        available = self._catalog_inner_width()
        if layout_id == 'checkout_pro':
            # Measured, not assumed: a hardcoded 2 clipped the right-hand card
            # whenever the Pro product column was under ~560px.
            if hasattr(self, '_prod_grid'):
                return self._prod_grid.columns_for_width(available)
            return 1
        if layout_id == 'retail_classic':
            # Prefer denser list feel on supermarket layout
            if hasattr(self, '_prod_grid'):
                return min(5, self._prod_grid.columns_for_width(available))
        if hasattr(self, '_prod_grid'):
            return self._prod_grid.columns_for_width(available)
        card_w = 214 if self._is_light else 206
        gap = 14
        cols = max(1, int((available + gap) // (card_w + gap)))
        return min(4, cols)

    def _prod_btn(self, p):
        """Legacy helper — ProductGrid builds ProductCard now."""
        card = ProductCard(
            p, currency=self._currency,
            card_size=(232, 156) if self._is_light else (226, 152))
        card.clicked.connect(self._add)
        return card

    def _set_card_text(self, label: QLabel, text: str, width: int, max_lines: int):
        """Clamp label text with ellipsis to keep POS cards readable."""
        safe = (text or '').strip()
        if not safe:
            label.setText('')
            return
        fm = label.fontMetrics()
        lines, current = [], ''
        for word in safe.split():
            probe = (current + ' ' + word).strip()
            if fm.horizontalAdvance(probe) <= width:
                current = probe
            else:
                if current:
                    lines.append(current)
                if len(lines) >= max_lines:
                    break
                if fm.horizontalAdvance(word) <= width:
                    current = word
                else:
                    chunk = ''
                    for ch in word:
                        test = chunk + ch
                        if fm.horizontalAdvance(test) <= width:
                            chunk = test
                        else:
                            if chunk:
                                lines.append(chunk)
                            if len(lines) >= max_lines:
                                chunk = ''
                                break
                            chunk = ch
                    current = chunk
        if current and len(lines) < max_lines:
            lines.append(current)
        if len(lines) > max_lines:
            lines = lines[:max_lines]
        rendered = '\n'.join(lines[:max_lines])
        if rendered.replace('\n', ' ') != safe and lines:
            lines[-1] = fm.elidedText(lines[-1], Qt.ElideRight, width)
            rendered = '\n'.join(lines[:max_lines])
        label.setText(rendered)

    def _display_name(self, name: str, limit: int = 22) -> str:
        """
        Keep product names readable on buttons, even for long single words.
        Split into up to three lines and ellipsize tail.
        """
        if not name:
            return ''
        words = name.split()
        lines = []
        line = ''
        for w in words:
            if len(w) > 12:
                # Break very long words so they still wrap in button text.
                chunks = [w[i:i + 12] for i in range(0, len(w), 12)]
            else:
                chunks = [w]
            for c in chunks:
                candidate = (line + ' ' + c).strip()
                if len(candidate) <= 12:
                    line = candidate
                else:
                    if line:
                        lines.append(line)
                    line = c
                    if len(lines) >= 3:
                        break
            if len(lines) >= 3:
                break
        if line and len(lines) < 3:
            lines.append(line)
        text = '\n'.join(lines[:3])
        if len(words) > 0 and len(' '.join(words)) > len(text.replace('\n', ' ')):
            if '\n' in text:
                head, tail = text.rsplit('\n', 1)
                text = head + '\n' + (tail[:10] + '…')
            else:
                text = text[:11] + '…'
        return text

    def _line_gross(self, item):
        return round(float(item.get('quantity') or 0) * float(item.get('unit_price') or 0), 2)

    def _apply_line_total(self, item):
        """Clamp Disc (KES) to line gross and set line total after discount."""
        gross = self._line_gross(item)
        disc = max(0.0, min(float(item.get('discount') or 0), gross))
        item['discount'] = round(disc, 2)
        item['total'] = round(gross - disc, 2)
        return item['total']

    def _stock_notice(self, text: str = ''):
        """Keep a stock message on the sale panel. A toast alone is not enough."""
        lbl = getattr(self, '_stock_notice_lbl', None)
        if lbl is None:
            lbl = QLabel(self)
            lbl.setWordWrap(True)
            lbl.setObjectName('stockNotice')
            self._stock_notice_lbl = lbl
            host = getattr(self, '_cart_host', None) or self
            lay = host.layout() if hasattr(host, 'layout') else None
            if lay is not None:
                lay.insertWidget(min(1, lay.count()), lbl)
        if text:
            lbl.setText(text)
            lbl.setStyleSheet(
                'color:#9B1C1C; background:#FEE2E2; font-size:14px; font-weight:700;'
                ' padding:8px; border-radius:6px;')
            lbl.show()
        else:
            lbl.clear()
            lbl.hide()

    def _stock_for(self, product_id):
        for product in getattr(self, 'products', None) or []:
            try:
                if int(product.get('id') or 0) == int(product_id or 0):
                    return float(product.get('stock') or 0)
            except (TypeError, ValueError):
                continue
        return None

    def _cart_stock_block(self) -> str:
        lines = []
        seen = {}
        for item in getattr(self, 'cart', None) or []:
            pid = item.get('product_id')
            seen[pid] = seen.get(pid, 0) + float(item.get('quantity') or 0)
        for pid, qty in seen.items():
            stock = self._stock_for(pid)
            if stock is None:
                continue
            if qty > stock + 1e-6:
                name = next((
                    str(i.get('base_name') or i.get('product_name') or 'Item')
                    for i in self.cart if i.get('product_id') == pid
                ), 'Item')
                lines.append(f'{name} needs {qty:g} but only {stock:g} is in stock.')
        return ' '.join(lines)

    def _add(self, p, from_scan: bool = False):
        if from_scan:
            _sfx('barcode_scan')
        else:
            _sfx('product_add')
        # Low-stock cue (grouped) — never audio-only; UI already shows stock on cards
        try:
            stock_n = float(p.get('stock', 0) or 0)
            reorder = float(p.get('reorder_level') or p.get('min_stock') or 5)
            if 0 < stock_n <= reorder:
                _sfx('low_stock')
        except (TypeError, ValueError):
            pass
        current = round(sum(
            float(item.get('quantity') or 0)
            for item in self.cart
            if item.get('product_id') == p['id'] and not item.get('fifo_override')
        ), 4)
        step = qty_step_for_unit(p.get('unit'), decimal_qty=p.get('allow_decimal_qty'))
        quantity = 1.0 if current <= 0 else round(current + step, 4)
        try:
            stock_n = float(p.get('stock', 0) or 0)
        except (TypeError, ValueError):
            stock_n = 0
        if quantity > stock_n + 1e-6 and stock_n - current > 1e-6:
            # The next tap asks for more than is left, but part of a unit is
            # still on the shelf. A product that sells in fractions gets the
            # rest of it. A whole-number product never does: 0.5 of a piece
            # is not something the till will sell, and stock above the stock
            # count is still refused below.
            from desktop.utils.quantities import allows_fraction
            if allows_fraction(p.get('unit'), p.get('allow_decimal_qty')):
                quantity = round(stock_n, 4)
        if quantity > stock_n + 1e-6:
            name = p.get('name') or p.get('product_name') or 'Item'
            self._stock_notice(
                f'{name} is out of stock.' if stock_n <= 0
                else f'{name} only has {stock_n:g} in stock. The sale was not increased.')
            _sfx('warning')
            return
        self._stock_notice('')
        self._replace_product_lines(p, quantity)

    def _cart_fg(self):
        """High-contrast cart text — never inherit a stale light-mode dark fg on dark bg."""
        from desktop.utils.theme import DARK, LIGHT, ThemeManager
        light = bool(getattr(self, '_is_light', False) or ThemeManager.is_light())
        # Dark navy text on light cards; near-white on dark cards
        return '#0C1828' if light else '#F5F7FA'

    def _refresh_cart(self):
        for item in self.cart:
            self._apply_line_total(item)
        if hasattr(self, '_cart_list') and self._cart_list is not None:
            sel = getattr(self, '_cart_select_idx', None)
            if sel is None and self.cart:
                sel = len(self.cart) - 1
            elif self.cart and sel is not None:
                sel = max(0, min(int(sel), len(self.cart) - 1))
            else:
                sel = None
            self._cart_list.set_items(
                self.cart, currency=self._currency, select_index=sel)
            if sel is not None:
                self._cart_select_idx = sel
        n = len(self.cart)
        self._cnt.setText(f"{n} item{'s' if n != 1 else ''}")
        if getattr(self, '_checkout_layout', '') == 'checkout_pro':
            hdr = getattr(self, '_sale_hdr', None)
            if hdr is not None and not getattr(self, '_cart_maximized', False):
                hdr.setText(f'Current Sale ({n} item{"s" if n != 1 else ""})')
            elif getattr(self, '_cart_maximized', False):
                cnt = getattr(self, '_cnt', None)
                if cnt is not None:
                    try:
                        cnt.setText(f'{n} item{"s" if n != 1 else ""}')
                        cnt.show()
                    except Exception:
                        pass
        try:
            from desktop.pos.layouts.splitters import reveal_cart_stack
            reveal_cart_stack(self)
        except Exception:
            pass
        self._recalc()
        self._update_hold_buttons()

    def _update_hold_buttons(self):
        if hasattr(self, '_hold_btn'):
            self._hold_btn.setEnabled(bool(self.cart))
        if hasattr(self, '_resume_btn'):
            held = getattr(self, '_held', None)
            self._resume_btn.setEnabled(bool(held and held.get('cart')))
            n = len(held.get('cart') or []) if held else 0
            self._resume_btn.setToolTip(
                f'Restore held cart ({n} item{"s" if n != 1 else ""})'
                if n else 'No held sale')
        # Checkout Pro mirrors these buttons as tiles — keep both in step
        try:
            from desktop.pos.checkout_pro_chrome import sync_quick_action_state
            sync_quick_action_state(self)
        except Exception:
            pass

    def _snapshot_pos(self):
        import copy
        cust_id = None
        try:
            if hasattr(self, '_customer') and self._customer is not None:
                cust_id = self._customer.selected_id()
        except Exception:
            cust_id = None
        disc_txt = ''
        try:
            disc_txt = self._disc.text() if hasattr(self, '_disc') else ''
        except Exception:
            pass
        note = ''
        try:
            note = self._note.text() if hasattr(self, '_note') else ''
        except Exception:
            pass
        pay = 'Cash'
        try:
            pay = self._pay.currentText() if hasattr(self, '_pay') else 'Cash'
        except Exception:
            pass
        amount_paid = 0.0
        try:
            amount_paid = float(self._paid.value() or 0)
        except Exception:
            pass
        elec = 0.0
        emethod = ''
        try:
            elec = self._elec_portion() if self._is_split_method(pay) else 0.0
            emethod = self._elec_method_name() if elec > 0.009 else ''
        except Exception:
            pass
        mpesa_ref = ''
        try:
            mpesa_ref = self._mpesa_ref.text().strip() if hasattr(self, '_mpesa_ref') else ''
        except Exception:
            pass
        return {
            'cart': copy.deepcopy(self.cart),
            'customer_id': cust_id,
            'disc': disc_txt,
            'note': note,
            'payment': pay,
            'sale_type': getattr(self, '_pro_sale_type', 'cash'),
            'credit_to_apply': float(getattr(self, '_credit_to_apply', 0) or 0),
            'amount_paid': amount_paid,
            'electronic_paid': elec,
            'electronic_method': emethod,
            'mpesa_ref': mpesa_ref,
        }

    def _hold_sale(self):
        if not self.cart:
            _sfx('warning')
            soft_warn(self, 'Add items before holding a sale.')
            return
        replaced = bool(self._held and self._held.get('cart'))
        snap = self._snapshot_pos()
        self._held = snap
        try:
            from desktop.utils.held_sale import save_held_sale
            save_held_sale(snap)
        except Exception:
            pass
        self._clear(force=True)
        self._update_hold_buttons()
        _sfx('ok')
        if replaced:
            info_toast(self, 'Held sale replaced — use Resume to restore.')
        else:
            info_toast(self, 'Sale held — use Resume to restore.')

    def _suspend_sale(self):
        """Checkout Pro Suspend — same park backend as Hold (design label)."""
        if not self.cart:
            _sfx('warning')
            soft_warn(self, 'Add items before suspending a sale.')
            return
        replaced = bool(self._held and self._held.get('cart'))
        snap = self._snapshot_pos()
        self._held = snap
        try:
            from desktop.utils.held_sale import save_held_sale
            save_held_sale(snap)
        except Exception:
            pass
        self._clear(force=True)
        self._update_hold_buttons()
        _sfx('ok')
        if replaced:
            info_toast(self, 'Parked sale replaced — restore from Resume / Hold.')
        else:
            info_toast(self, 'Sale suspended — restore from Resume / Hold.')

    def _open_recent_sales(self):
        """Open business-day sales browser for the selected (or today) date."""
        self._open_business_day_sales()

    def begin_backdated_sale(self):
        """Stash the live cart and open a past-day sale in the normal cart.

        An admin or manager records that day directly. A cashier is asked for a
        reason and the sale stays a request until someone else approves it.
        """
        from datetime import timedelta
        from PyQt5.QtWidgets import QInputDialog
        from desktop.utils.date_controls import apply_shop_day_edit, pick_shop_day_dialog
        from desktop.utils.quiet_ui import soft_warn
        from desktop.utils.security import can_set_business_day
        from desktop.utils.shop_time import shop_today
        direct = can_set_business_day(self.user)
        yesterday = shop_today() - timedelta(days=1)
        day = pick_shop_day_dialog(
            self,
            yesterday,
            title='Business date' if direct else 'Business date for this request',
            max_date=yesterday,
        )
        if day is None:
            return
        reason = ''
        if not direct:
            from desktop.utils.option_lists import BACKDATE_REASONS
            from desktop.utils.select_controls import prompt_reason
            reason = prompt_reason(
                self,
                title='Backdating request',
                prompt='Why is this sale for an earlier day? Choose a reason. Stock and money stay unchanged until it is approved.',
                reasons=BACKDATE_REASONS,
            )
            if not reason or len(reason.strip()) < 3 or reason.strip() == 'Other':
                soft_warn(self, 'A backdated sale needs a reason before the cart opens.')
                return
            reason = reason.strip()
        self._stashed_cart = [dict(item) for item in (self.cart or [])]
        self._clear()
        self._backdate_request_mode = not direct
        self._backdate_reason = reason
        self._business_day = day
        editor = getattr(self, '_biz_date', None)
        if editor is not None:
            self._business_day = apply_shop_day_edit(editor, day, today=shop_today(), block_signals=False)
        self._sync_business_day_warn()

    def _exit_backdate_mode(self, restore=True):
        stash = [dict(item) for item in (getattr(self, '_stashed_cart', None) or [])]
        self._backdate_request_mode = False
        self._backdate_reason = ''
        self._stashed_cart = None
        self._reset_business_day_today()
        # Always replace the request lines. An empty stash means the till
        # had no cart before the request, so Complete Sale must not still
        # be holding the lines that were just sent for approval.
        if restore:
            self.cart = stash
            self._refresh_cart()

    def _submit_cashier_backdate(self, sale_payload: dict, cust_id) -> bool:
        """A past date, or an explicit request, is saved for approval instead of posted."""
        from datetime import date as date_cls
        from desktop.utils.quiet_ui import info_toast, soft_warn
        from desktop.utils.security import can_set_business_day, has_permission
        from desktop.utils.shop_time import shop_today
        day = getattr(self, '_business_day', None)
        if not isinstance(day, date_cls):
            try:
                day = date_cls(day.year(), day.month(), day.day())
            except Exception:
                return False
        forced = bool(getattr(self, '_backdate_request_mode', False))
        if day >= shop_today():
            if forced:
                soft_warn(self, 'Choose a past business date before sending this request.')
                return True
            return False
        if not forced and can_set_business_day(self.user):
            return False
        if not has_permission(self.user, 'sales.request_backdate'):
            soft_warn(self, 'This till records sales for today.')
            return True
        if getattr(self, '_backdate_busy', False):
            return True
        reason = (getattr(self, '_backdate_reason', '') or '').strip()
        if len(reason) < 3 or reason == 'Other':
            from desktop.utils.option_lists import BACKDATE_REASONS
            from desktop.utils.select_controls import prompt_reason
            typed = prompt_reason(
                self,
                title='Backdating request',
                prompt='Choose why this sale is for an earlier day. A listed reason is enough. For Other, write what happened.',
                reasons=BACKDATE_REASONS,
            )
            typed = (typed or '').strip()
            if len(typed) < 3 or typed == 'Other':
                soft_warn(self, 'The sale was not recorded. Choose a reason, or write one after Other.')
                return True
            reason = typed
            self._backdate_reason = reason
        method = str(sale_payload.get('payment_method') or 'Cash')
        label = {
            'part payment': 'Part Payment',
            'credit sale': 'Credit Sale',
            'mixed': 'Mixed',
            'cash': 'Cash',
            'm-pesa': 'M-Pesa',
        }.get(method.lower(), method)
        body = {
            'business_date': self._business_day_iso(),
            'reason': reason,
            'sales': [{
                'customer_id': cust_id,
                'payment_method': label,
                'amount_paid': sale_payload.get('amount_paid') or 0,
                'cash_paid': sale_payload.get('cash_paid') or 0,
                'electronic_paid': sale_payload.get('electronic_paid') or 0,
                'mpesa_ref': sale_payload.get('mpesa_ref') or '',
                'notes': sale_payload.get('notes') or '',
                'lines': [{
                    'product_id': item.get('product_id'),
                    'product_name': item.get('product_name'),
                    'quantity': item.get('quantity'),
                    'unit_price': item.get('unit_price'),
                    'discount': item.get('discount') or 0,
                } for item in self.cart],
            }],
        }
        from PyQt5.QtWidgets import QMessageBox
        preview = [
            f"Business date {body['business_date']}",
            f"Reason: {reason}",
            f"Payment: {label}",
            f"Amount: {float(sale_payload.get('total') or sale_payload.get('amount_paid') or 0):,.2f}",
        ]
        for item in body['sales'][0]['lines']:
            preview.append(
                f"{item.get('product_name') or 'Product'}  "
                f"{item.get('quantity')} × {float(item.get('unit_price') or 0):,.2f}"
            )
        from backend.dated_actions import warning_for
        preview.append(warning_for(body['business_date']))
        preview.append('This does not record the sale until an administrator approves it.')
        box = QMessageBox(self)
        box.setWindowTitle('Review backdated sale')
        box.setText('\n'.join(preview))
        submit_btn = box.addButton('Submit for approval', QMessageBox.AcceptRole)
        draft_btn = box.addButton('Save draft', QMessageBox.ActionRole)
        back_btn = box.addButton('Back to cart', QMessageBox.RejectRole)
        for btn in (submit_btn, draft_btn, back_btn):
            btn.setMinimumWidth(168)
        box.setMinimumWidth(520)
        box.exec_()
        chosen = box.clickedButton()
        if chosen not in (submit_btn, draft_btn):
            return True
        self._backdate_busy = True
        try:
            created = self.api.create_backdate_request(body) or {}
            if created.get('error') or not created.get('id'):
                soft_warn(self, created.get('error') or 'The request was not saved.')
                return True
            if chosen is submit_btn:
                submitted = self.api.submit_backdate_request(created['id'], created.get('version')) or {}
                if submitted.get('error'):
                    soft_warn(self, submitted.get('error') or 'The request was saved but not submitted.')
                    return True
                created = submitted
                info_toast(
                    self,
                    f"Request {created.get('reference')} is pending approval. The sale was not recorded.",
                    tone='ok',
                    ms=4500,
                )
            else:
                info_toast(
                    self,
                    f"Draft {created.get('reference')} was saved. It is not a sale.",
                    tone='ok',
                    ms=4500,
                )
            if forced:
                self._exit_backdate_mode(restore=True)
            else:
                self._reset_business_day_today()
                self._clear()
            self._open_backdate_requests()
        finally:
            self._backdate_busy = False
        return True

    def _business_day_iso(self) -> str:
        from desktop.utils.shop_time import business_day_iso
        return business_day_iso(getattr(self, '_business_day', None))

    def _ensure_business_day_current(self):
        """Refresh QDateEdit max to shop today; unstick stale 'today' after year/clock drift."""
        from datetime import date as date_cls
        from desktop.utils.security import can_set_business_day
        from desktop.utils.shop_time import shop_today
        from desktop.utils.date_controls import apply_shop_day_edit
        today = shop_today()
        if getattr(self, '_backdate_request_mode', False):
            self._sync_business_day_warn()
            return
        ed = getattr(self, '_biz_date', None)
        cur = getattr(self, '_business_day', today)
        if not isinstance(cur, date_cls):
            try:
                cur = date_cls(cur.year(), cur.month(), cur.day())
            except Exception:
                cur = today
        if ed is not None:
            old_max = ed.maximumDate()
            try:
                old_max_d = date_cls(old_max.year(), old_max.month(), old_max.day())
            except Exception:
                old_max_d = today
            # Max was frozen before calendar/clock moved forward → prior "today" pin
            if old_max_d < today and (not can_set_business_day(self.user) or cur >= old_max_d):
                cur = today
        from desktop.utils.security import has_permission
        can_keep_past = can_set_business_day(self.user) or has_permission(
            self.user, 'sales.request_backdate')
        if not can_keep_past or cur > today:
            cur = today
        self._business_day = cur
        if ed is not None:
            self._business_day = apply_shop_day_edit(ed, cur, today=today)
        self._sync_business_day_warn()

    def _sync_business_day_warn(self):
        warn = getattr(self, '_biz_warn', None)
        if warn is None:
            return
        from desktop.utils.shop_time import sale_day_caption, shop_today
        from desktop.utils.theme import C
        day = getattr(self, '_business_day', shop_today())
        text, tone = sale_day_caption(day)
        if getattr(self, '_backdate_request_mode', False):
            reason = getattr(self, '_backdate_reason', '') or ''
            warn.setText(
                f'{text}. Request only — {reason}. '
                'Complete Sale asks you to review it. Back to today cancels and restores the previous cart.'
            )
            warn.setStyleSheet(
                f"color:{C.get('err', '#DC2626')};font-size:12px;font-weight:800;"
                f"background:transparent;"
            )
            self._refresh_business_day_bar()
            return
        if tone == 'today':
            warn.setText('')
        else:
            from desktop.utils.security import can_set_business_day
            if not can_set_business_day(self.user):
                text = f'{text}. Approval is required before this sale is recorded.'
            warn.setText(text)
            warn.setStyleSheet(
                f"color:{C.get('err', '#DC2626')};font-size:12px;font-weight:800;"
                f"background:transparent;"
            )
        self._refresh_business_day_bar()

    def _refresh_business_day_bar(self):
        bar = getattr(self, '_business_day_bar', None)
        if bar is None or getattr(bar, '_applying', False):
            return
        request = getattr(bar, '_request_layout', None)
        if request:
            request()
            return
        try:
            bar._apply_layout(force=True)
        except Exception:
            pass
        catalog = getattr(self, '_catalog_bar', None)
        if catalog is not None and hasattr(catalog, 'relayout'):
            catalog.relayout(force=True)

    def _on_business_day_changed(self, qdate):
        from desktop.utils.security import can_set_business_day
        from desktop.utils.shop_time import shop_today
        from desktop.utils.date_controls import apply_shop_day_edit
        from datetime import date as date_cls
        today = shop_today()
        ed = getattr(self, '_biz_date', None)
        from desktop.utils.security import has_permission
        if not can_set_business_day(self.user) and not has_permission(self.user, 'sales.request_backdate'):
            self._business_day = today
            if ed is not None:
                apply_shop_day_edit(ed, today, today=today)
            self._sync_business_day_warn()
            return
        try:
            new_day = date_cls(qdate.year(), qdate.month(), qdate.day())
        except Exception:
            return
        if new_day > today:
            soft_warn(self, 'Sale date cannot be in the future.')
            new_day = today
            if ed is not None:
                apply_shop_day_edit(ed, today, today=today)
        old = getattr(self, '_business_day', today)
        self._business_day = new_day
        self._sync_business_day_warn()
        if old != new_day:
            try:
                uid = (self.user.get('user') or self.user).get('id')
                uname = (self.user.get('user') or self.user).get('username') or 'staff'
                from desktop.utils.api_client import _audit
                _audit(
                    uid, uname, 'SET_BUSINESS_DAY', 'sales',
                    f"from={old.isoformat() if hasattr(old, 'isoformat') else old} "
                    f"to={new_day.isoformat()}",
                )
            except Exception:
                pass

    def _reset_business_day_today(self):
        from desktop.utils.quiet_ui import info_toast
        from desktop.utils.shop_time import shop_today
        from desktop.utils.date_controls import apply_shop_day_edit
        if getattr(self, '_backdate_request_mode', False):
            self._exit_backdate_mode(restore=True)
            info_toast(self, 'Backdated sale cancelled. The previous cart is restored.', tone='ok')
            return
        today = shop_today()
        ed = getattr(self, '_biz_date', None)
        self._business_day = today
        if ed is not None:
            # Must raise maximumDate before setDate or Qt keeps the old year.
            # Leave signals on so the button caption follows the date. The
            # hidden edit used to update while the button stayed on the old day.
            self._business_day = apply_shop_day_edit(
                ed, today, today=today, block_signals=False)
        bar = getattr(self, '_business_day_bar', None)
        picker = getattr(bar, '_picker', None) if bar is not None else None
        if picker is not None:
            picker._sync_label()
        self._sync_business_day_warn()

    def _open_business_day_sales(self):
        from desktop.dialogs.business_day_dialog import open_business_day_sales

        def _on_lines(items, meta):
            self._apply_copied_sale_lines(
                items,
                source_sale_id=(meta or {}).get('sale_id'),
                copy_day=bool((meta or {}).get('copy_day')),
                replace=bool((meta or {}).get('replace')),
                customer_id=(meta or {}).get('customer_id'),
                receipt=(meta or {}).get('receipt') or '',
            )

        open_business_day_sales(
            self.api, self,
            day=self._business_day_iso(),
            currency=getattr(self, '_currency', 'KES'),
            user=self.user,
            on_lines=_on_lines,
        )

    def _apply_copied_sale_lines(
        self, items, *, source_sale_id=None, copy_day=False,
        replace=False, customer_id=None, receipt='',
    ):
        """Load copied lines into the cart. A later copy is added, not wiped."""
        from desktop.utils.copy_sale import copied_cart_lines, place_copied_lines
        products = {}
        for product in self.products or []:
            try:
                products[int(product.get('id') or 0)] = product
            except (TypeError, ValueError):
                continue
        lines = copied_cart_lines(items, products)
        if not lines:
            return
        was_empty = not self.cart or replace
        self.cart = place_copied_lines(self.cart, lines, replace=replace)
        for it in self.cart:
            self._apply_line_total(it)
        if was_empty and customer_id and hasattr(self, '_customer'):
            try:
                self._customer.select_customer(int(customer_id))
                self._on_customer_changed()
            except Exception:
                pass
        note = getattr(self, '_note', None)
        if note is not None:
            tag = receipt or ('Copied day' if copy_day else f'Copied sale #{source_sale_id or "?"}')
            prev = (note.text() or '').strip()
            note.setText(f'{prev} | {tag}'.strip(' |') if prev else tag)
        self._refresh_cart()
        try:
            uid = (self.user.get('user') or self.user).get('id')
            uname = (self.user.get('user') or self.user).get('username') or 'staff'
            from desktop.utils.api_client import _audit
            _audit(
                uid, uname, 'COPY_SALE', 'sales',
                f"source_sale_id={source_sale_id or 'day'} "
                f"lines={len(items)} business_day={self._business_day_iso()} "
                f"copy_day={int(bool(copy_day))}",
            )
        except Exception:
            pass
        _sfx('ok')
        info_toast(
            self,
            f'{len(items)} line(s) loaded for {self._business_day_iso()} — review then Complete Sale.',
        )

    def _focus_notes(self):
        note = getattr(self, '_note', None)
        if note is None:
            return
        note.show()
        note.setFocus(Qt.OtherFocusReason)
        tip, ok = QInputDialog.getMultiLineText(
            self, 'Sale Notes', 'Notes for this sale:', note.text())
        if ok:
            note.setText(tip or '')
        if getattr(self, '_checkout_layout', '') == 'checkout_pro':
            note.hide()

    def _resume_held(self):
        held = getattr(self, '_held', None)
        if not held or not held.get('cart'):
            try:
                from desktop.utils.held_sale import load_held_sale
                held = load_held_sale()
                self._held = held
            except Exception:
                held = None
        if not held or not held.get('cart'):
            soft_warn(self, 'No parked sale to restore.')
            return
        if self.cart:
            r = QMessageBox.question(
                self, 'Replace Current Cart?',
                'Current cart will be replaced by the held sale. Continue?',
                QMessageBox.Yes | QMessageBox.No)
            if r != QMessageBox.Yes:
                return
        import copy
        self.cart = copy.deepcopy(held['cart'])
        if hasattr(self, '_disc') and held.get('disc') is not None:
            self._disc.blockSignals(True)
            self._disc.setText(str(held.get('disc') or ''))
            self._disc.blockSignals(False)
        if hasattr(self, '_note'):
            self._note.setText(str(held.get('note') or ''))
        pay = held.get('payment') or 'Cash'
        self._select_pay_method(pay)
        st = held.get('sale_type')
        if st and hasattr(self, '_sale_type') and hasattr(self._sale_type, 'set_current'):
            try:
                self._sale_type.set_current(st, emit=True)
            except Exception:
                self._pro_sale_type = st
        elif st:
            self._pro_sale_type = st
        self._credit_to_apply = float(held.get('credit_to_apply') or 0)
        cid = held.get('customer_id')
        try:
            if cid and hasattr(self, '_customer') and hasattr(self._customer, 'select_customer'):
                self._customer.select_customer(cid)
            elif hasattr(self, '_customer') and hasattr(self._customer, 'select_walk_in'):
                self._customer.select_walk_in()
            self._on_customer_changed()
        except Exception:
            pass
        # Restore tenders after sale-type chrome so Part pay does not wipe them
        try:
            em = (held.get('electronic_method') or '').strip()
            if em and hasattr(self, '_elec_method'):
                idx = self._elec_method.findText(em)
                if idx >= 0:
                    self._elec_method.setCurrentIndex(idx)
            elec = float(held.get('electronic_paid') or 0)
            paid = float(held.get('amount_paid') or 0)
            if elec > 0.009:
                self._set_elec_value(elec, mark_clean=False)
                self._elec_paid_dirty = True
            if paid > 0.009 or elec > 0.009:
                self._set_paid_value(paid, mark_clean=False)
                self._cash_paid_dirty = True
            ref = (held.get('mpesa_ref') or '').strip()
            if ref and hasattr(self, '_mpesa_ref'):
                self._mpesa_ref.setText(ref)
        except Exception:
            pass
        self._held = None
        try:
            from desktop.utils.held_sale import clear_held_sale
            clear_held_sale()
        except Exception:
            pass
        self._refresh_cart()
        _sfx('ok')

    # ── Till rights (3.1.109) ───────────────────────────────────────────
    # Read once and kept for a minute, so typing in the cart never touches the
    # database. The API checks the same rights again when the sale is saved.
    def _till_rights(self) -> dict:
        now = time.monotonic()
        cached = getattr(self, '_till_rights_cache', None)
        if cached and now - cached[0] < 60:
            return cached[1]
        rights = {'discount': True, 'price': True, 'remove': True, 'reprint': True, 'cap': None}
        try:
            from desktop.utils.security import discount_limit_pct, has_permission, load_user_auth
            user = dict((self.user or {}).get('user') or self.user or {})
            if 'permission_grants' not in user:
                loaded = load_user_auth(user.get('id')) if user.get('id') else None
                if loaded:
                    user.update(loaded)
                    user['permission_grants'] = sorted(loaded['permission_grants'])
                    user['permission_denials'] = sorted(loaded['permission_denials'])
                else:
                    # No stored row (a test shell). Use the role on screen; the
                    # API still checks the saved account when the sale is saved.
                    user.pop('id', None)
            rights = {
                'discount': has_permission(user, 'sales.discount'),
                'price': has_permission(user, 'sales.price_override'),
                'remove': has_permission(user, 'sales.remove_line'),
                'reprint': has_permission(user, 'sales.reprint'),
                'cap': discount_limit_pct(user),
            }
        except Exception:
            pass
        self._till_rights_cache = (now, rights)
        return rights

    def _refuse(self, message: str) -> None:
        _sfx('warning')
        soft_warn(self, message)

    def _discount_room(self, exclude_line=None, include_cart=True) -> float:
        """How much more discount this person may give on the current cart."""
        cap = SalesTab._till_rights(self).get('cap')
        if cap is None:
            return float('inf')
        gross = sum(self._line_gross(i) for i in self.cart)
        used = sum(float(i.get('discount') or 0) for n, i in enumerate(self.cart) if n != exclude_line)
        if include_cart:
            used += self._cart_disc_value()
        return max(0.0, round(gross * cap / 100.0 - used, 2))

    def _allowed_line_disc(self, idx, wanted: float) -> float:
        if wanted <= 0.005:
            return wanted
        rights = SalesTab._till_rights(self)
        if not rights.get('discount'):
            self._refuse('Your account cannot give discounts. Ask a manager.')
            return 0.0
        room = SalesTab._discount_room(self, exclude_line=idx)
        if wanted > room + 0.009:
            self._refuse(f"Your discount limit is {rights.get('cap'):g}% of the sale.")
            return max(0.0, room)
        return wanted

    def _parse_kes(self, text):
        """Parse typed KES amount; commas and spaces allowed."""
        s = (text or '').strip().replace(',', '').replace(' ', '')
        if not s or s in ('-', '.', '-.'):
            return 0.0
        try:
            return max(0.0, float(s))
        except ValueError:
            return None

    def _commit_line_disc_text(self, idx, ed):
        if not (0 <= idx < len(self.cart)):
            return
        parsed = self._parse_kes(ed.text())
        if parsed is None:
            ed.setText(f"{float(self.cart[idx].get('discount') or 0):.2f}")
            return
        self._set_line_disc(idx, parsed)
        # Reflect clamped value
        ed.blockSignals(True)
        ed.setText(f"{float(self.cart[idx].get('discount') or 0):.2f}")
        ed.blockSignals(False)

    def _set_line_disc(self, idx, v):
        if not (0 <= idx < len(self.cart)):
            return
        self._cart_select_idx = idx
        item = self.cart[idx]
        gross = self._line_gross(item)
        if gross <= 0:
            item['discount'] = 0.0
            item['total'] = 0.0
            if hasattr(self, '_cart_list'):
                self._cart_list.update_row(idx, item)
                self._cart_list.select_index(idx, focus_qty=False, scroll=False)
            self._recalc()
            return
        item['discount'] = float(SalesTab._allowed_line_disc(self, idx, float(v)))
        self._apply_line_total(item)
        if hasattr(self, '_cart_list'):
            self._cart_list.update_row(idx, item)
            self._cart_list.select_index(idx, focus_qty=False, scroll=False)
        self._recalc()

    def _set_line_price(self, idx, v):
        if not (0 <= idx < len(self.cart)):
            return
        self._cart_select_idx = idx
        item = self.cart[idx]
        try:
            price = max(0.0, round(float(v), 2))
        except (TypeError, ValueError):
            price = float(item.get('unit_price') or 0)
        if (abs(price - float(item.get('unit_price') or 0)) > 0.005
                and not SalesTab._till_rights(self).get('price')):
            self._refuse('Your account cannot change prices in the cart. Ask a manager.')
            price = float(item.get('unit_price') or 0)
            if hasattr(self, '_cart_list'):
                self._cart_list.update_row(idx, item)
            return
        item['unit_price'] = price
        self._apply_line_total(item)
        if hasattr(self, '_cart_list'):
            self._cart_list.update_row(idx, item)
            self._cart_list.select_index(idx, focus_qty=False, scroll=False)
        self._recalc()

    def _bump_line_disc(self, idx, delta):
        if not (0 <= idx < len(self.cart)):
            return
        item = self.cart[idx]
        gross = self._line_gross(item)
        if gross <= 0:
            return
        new_d = max(0.0, min(gross, float(item.get('discount') or 0) + float(delta)))
        if new_d > float(item.get('discount') or 0):
            new_d = SalesTab._allowed_line_disc(self, idx, new_d)
        item['discount'] = round(new_d, 2)
        self._apply_line_total(item)
        if hasattr(self, '_cart_list'):
            self._cart_list.update_row(idx, item)
        self._recalc()

    def _qty(self, idx, v):
        if not (0 <= idx < len(self.cart)):
            return
        from PyQt5.QtCore import QTimer
        from desktop.utils.quantities import QuantityError, parse_quantity
        unit = self.cart[idx].get('unit')
        try:
            q = parse_quantity(v, unit, decimal_qty=self.cart[idx].get('allow_decimal_qty'))
        except QuantityError as exc:
            message = str(exc)
            if 'whole units' in message:
                name = self.cart[idx].get('product_name') or 'This product'
                message = f"'{name}' is sold in whole units."
            QTimer.singleShot(0, lambda i=idx, text=message: self._reject_qty(i, text))
            return
        self._cart_select_idx = idx
        self.cart[idx]['quantity'] = q
        self._apply_line_total(self.cart[idx])
        self._recalc()
        # Rebuilding the cart inside the spin signal deletes the box and crashes the till.
        self._qty_pending = (idx, q)
        QTimer.singleShot(0, self._flush_qty)

    def _reject_qty(self, idx, message):
        if hasattr(self, '_cart_list') and 0 <= idx < len(self.cart):
            self._cart_list.update_row(idx, self.cart[idx])
        from PyQt5.QtWidgets import QMessageBox, QWidget
        if isinstance(self, QWidget):
            QMessageBox.warning(self, 'Quantity', message)

    def _flush_qty(self):
        pending = getattr(self, '_qty_pending', None)
        self._qty_pending = None
        if not pending:
            return
        idx, q = pending
        if not (0 <= idx < len(self.cart)):
            return
        if abs(float(self.cart[idx].get('quantity') or 0) - float(q)) > 0.0001:
            return
        if self.cart[idx].get('fifo_override'):
            self._apply_line_total(self.cart[idx])
            self._refresh_cart()
            return
        product_id = self.cart[idx].get('product_id')
        total = round(sum(
            float(item.get('quantity') or 0)
            for item in self.cart
            if item.get('product_id') == product_id and not item.get('fifo_override')
        ), 4)
        self._replace_product_lines(self.cart[idx], total)

    def _change_qty(self, idx, delta):
        if not (0 <= idx < len(self.cart)):
            return
        new_q = round_qty(
            self.cart[idx]['quantity'] + delta,
            qty_step_for_unit(
                self.cart[idx].get('unit'),
                decimal_qty=self.cart[idx].get('allow_decimal_qty'),
            ),
            minimum=0.01,
        )
        self.cart[idx]['quantity'] = round(new_q, 2)
        self._cart_select_idx = idx
        if self.cart[idx].get('fifo_override'):
            self._apply_line_total(self.cart[idx])
            self._refresh_cart()
            return
        product_id = self.cart[idx].get('product_id')
        total = round(sum(
            float(item.get('quantity') or 0)
            for item in self.cart
            if item.get('product_id') == product_id and not item.get('fifo_override')
        ), 4)
        self._replace_product_lines(self.cart[idx], total)

    def _rm(self, idx):
        if 0 <= idx < len(self.cart):
            if not SalesTab._till_rights(self).get('remove'):
                self._refuse('Your account cannot remove cart lines. Ask a manager.')
                return
            del self.cart[idx]
            sel = getattr(self, '_cart_select_idx', None)
            if not self.cart:
                self._cart_select_idx = None
            elif sel is None:
                self._cart_select_idx = len(self.cart) - 1
            elif idx < sel:
                self._cart_select_idx = sel - 1
            elif idx == sel:
                self._cart_select_idx = min(sel, len(self.cart) - 1)
            _sfx('product_remove')
            self._refresh_cart()

    def _cart_disc_value(self):
        """Cart-level discount only (not line discounts). Same across all layouts."""
        parsed = self._parse_kes(self._disc.text())
        return 0.0 if parsed is None else parsed

    def _commit_cart_disc(self):
        parsed = self._parse_kes(self._disc.text())
        if parsed is None:
            parsed = 0.0
        if parsed > 0.005:
            rights = SalesTab._till_rights(self)
            if not rights.get('discount'):
                self._refuse('Your account cannot give discounts. Ask a manager.')
                parsed = 0.0
            else:
                room = SalesTab._discount_room(self, include_cart=False)
                if parsed > room + 0.009:
                    self._refuse(f"Your discount limit is {rights.get('cap'):g}% of the sale.")
                    parsed = max(0.0, room)
        self._disc.blockSignals(True)
        self._disc.setText(f'{parsed:.2f}')
        self._disc.setReadOnly(False)
        self._disc.blockSignals(False)
        # Keep legacy Pro mirror in sync if present
        try:
            self._pro_cart_disc = float(parsed)
        except Exception:
            pass
        self._recalc()

    def _recalc(self):
        try:
            rate = float((self.config_getter() or {}).get('tax_rate', 0) or 0) / 100
            cur  = (self.config_getter() or {}).get('currency_symbol', 'KES') or 'KES'
        except Exception:
            rate = 0.0; cur = 'KES'
        self._currency = cur
        for item in self.cart:
            self._apply_line_total(item)
        # Subtotal before discount; total disc = cart KES + per-line KES
        sub = sum(self._line_gross(i) for i in self.cart)
        line_dis = round(sum(float(i.get('discount') or 0) for i in self.cart), 2)
        cart_dis = round(self._cart_disc_value(), 2)
        # Cap cart discount so total discount never exceeds subtotal
        cart_dis = min(cart_dis, max(0.0, sub - line_dis))
        if abs(cart_dis - self._cart_disc_value()) > 0.001:
            self._disc.blockSignals(True)
            self._disc.setText(f'{cart_dis:.2f}')
            self._disc.blockSignals(False)
        try:
            self._pro_cart_disc = float(cart_dis)
        except Exception:
            pass
        dis = round(line_dis + cart_dis, 2)
        tax = round(max(0, sub - dis) * rate, 2)
        tot = round(max(0, sub - dis) + tax, 2)
        self._subtotal = sub; self._discount = dis; self._tax = tax; self._total = tot
        if hasattr(self, '_summary') and hasattr(self._summary, 'set_amounts'):
            self._summary.set_amounts(cur, sub, tax, tot, discount=dis)
        else:
            self._sub_lbl.setText(f'{cur} {sub:,.2f}')
            self._tax_lbl.setText(f'{cur} {tax:,.2f}')
            self._tot_lbl.setText(f'{cur} {tot:,.2f}')
        # Cart-level Discount field stays editable on every layout (line Disc is per row)
        try:
            if hasattr(self, '_disc_lbl') and self._disc_lbl is not None:
                self._disc_lbl.setText(f'Discount ({cur})')
                tip = (
                    f'Cart-level discount in {cur}. '
                    f'Line discounts currently {line_dis:,.2f} (edit Disc on each cart row).'
                )
                self._disc_lbl.setToolTip(tip)
            if hasattr(self, '_disc') and self._disc is not None:
                self._disc.setReadOnly(False)
                self._disc.setToolTip(
                    f'Cart discount ({cur}). Type amount and press Enter. '
                    'Per-item Disc is on each cart line.')
        except Exception:
            pass
        # Cap credit apply to new total
        if self._credit_to_apply > tot:
            self._credit_to_apply = tot
            if hasattr(self, '_credit_spin'):
                self._credit_spin.blockSignals(True)
                self._credit_spin.setMaximum(tot)
                self._credit_spin.setValue(tot)
                self._credit_spin.blockSignals(False)
        elif hasattr(self, '_credit_spin') and self._credit_frame.isVisible():
            cust_id = self._customer.selected_id()
            bal = float(self._wallet_by_customer.get(cust_id) or 0) if cust_id else 0.0
            self._credit_spin.setMaximum(min(bal, tot) if tot > 0 else bal)
        # Cap electronic split to amount due before rounding
        if hasattr(self, '_elec_paid'):
            raw_due = round(max(0.0, tot - float(self._credit_to_apply or 0)), 2)
            self._elec_paid.setMaximum(raw_due if raw_due > 0 else 0)
            if self._elec_paid.value() > raw_due:
                self._elec_paid.blockSignals(True)
                self._elec_paid.setValue(raw_due)
                self._elec_paid.blockSignals(False)
        self._compute_rounding()
        self._update_rounding_ui()
        method = self._pay.currentText()
        part = self._is_part_sale()
        if method in ('Cash', 'Mixed') and not part:
            self._maybe_autofill_cash_paid(focus=False)
        elif method == 'M-Pesa' and not part:
            self._set_paid_value(self._amount_due())
        elif method in ('Card', 'Bank Transfer', 'Cheque', 'Airtel Money') and not part:
            self._set_paid_value(self._amount_due())
        self._calc_change()

    def _calc_change(self):
        due = self._amount_due()
        paid = self._paid.value()
        method = self._pay.currentText() if hasattr(self, '_pay') else 'Cash'
        from desktop.utils.pos_light_theme import L, FS
        from desktop.utils.auto_fill import AutoFillService
        ok_color = L['ok'] if self._is_light else C['ok']
        err_color = L['err'] if self._is_light else C['err']
        warn_color = (
            L.get('warn', C.get('warn', '#E8A838')) if self._is_light
            else C.get('warn', '#E8A838')
        )
        chg_sz = FS['change'] if self._is_light else '22px'

        if self._is_part_sale() or method == 'Part Payment':
            cash, elec, paid_now = self._tendered_now(method)
            rem = max(0.0, round(due - paid_now, 2))
            self._chg_lbl.setText('Balance Due')
            self._chg.setText(f'{self._currency} {rem:,.2f}')
            tone = ok_color if rem < 0.01 else warn_color
            self._chg.setStyleSheet(
                f"color:{tone};font-size:{chg_sz};font-weight:700;background:transparent;")
            if hasattr(self, '_split_frame') and self._split_frame.isVisible():
                self._update_rounding_ui()
        elif AutoFillService.is_cash_like(method) or method in ('Credit Sale', 'Credit Account'):
            elec = self._elec_portion() if self._is_split_method(method) else 0.0
            # Split: Change/Remaining is vs cash portion only
            compare_due = self._cash_due_amount() if elec > 0.009 else due
            st = AutoFillService.cash_change_state(paid, compare_due)
            if elec > 0.009 and st.get('tone') == 'err':
                # Remaining on total bill when cash short
                rem_total = max(0.0, round(due - elec - paid, 2))
                if rem_total > 0.009:
                    self._chg_lbl.setText('Remaining')
                    self._chg.setText(f'{self._currency} {rem_total:,.2f}')
                    self._chg.setStyleSheet(
                        f"color:{err_color};font-size:{chg_sz};font-weight:700;background:transparent;")
                else:
                    self._chg_lbl.setText(st['label'])
                    self._chg.setText(f"{self._currency} {st['amount']:,.2f}")
                    self._chg.setStyleSheet(
                        f"color:{err_color};font-size:{chg_sz};font-weight:700;background:transparent;")
            else:
                self._chg_lbl.setText(st['label'])
                self._chg.setText(f"{self._currency} {st['amount']:,.2f}")
                color = {'ok': ok_color, 'warn': warn_color, 'err': err_color}.get(
                    st['tone'], ok_color)
                self._chg.setStyleSheet(
                    f"color:{color};font-size:{chg_sz};font-weight:700;background:transparent;")
            # Keep split summary in sync when Cash Paid edits
            if hasattr(self, '_split_frame') and self._split_frame.isVisible():
                self._update_rounding_ui()
        else:
            # M-Pesa Difference label handled below; keep Change neutral when hidden
            chg = max(0.0, paid - due)
            self._chg.setText(f'{self._currency} {chg:,.2f}')
            self._chg.setStyleSheet(
                f"color:{ok_color if paid >= due or due == 0 else err_color};"
                f"font-size:{chg_sz};font-weight:700;background:transparent;")

        if hasattr(self, '_var_frame') and self._is_till_method():
            self._expected_lbl.setText(f'Expected Amount: {self._currency} {due:,.2f}')
            self._received_lbl.setText(f'Received Amount: {self._currency} {paid:,.2f}')
            diff = round(paid - due, 2)
            if diff > 0.009:
                self._diff_lbl.setText(
                    f'Difference: {self._currency} {diff:,.2f} excess — choose handling at checkout')
                self._diff_lbl.setStyleSheet(
                    f"color:{warn_color};font-size:12px;font-weight:700;background:transparent;")
            elif diff < -0.009:
                self._diff_lbl.setText(
                    f'Difference: {self._currency} {diff:,.2f} short')
                self._diff_lbl.setStyleSheet(
                    f"color:{err_color};font-size:12px;font-weight:700;background:transparent;")
            else:
                self._diff_lbl.setText(f'Difference: {self._currency} 0.00')
                self._diff_lbl.setStyleSheet(
                    f"color:{ok_color};font-size:12px;font-weight:600;background:transparent;")

    def _clear(self, *_args, force=False):
        """Manual Clear cart — full After Sale defaults (Walk-in, Cash, focus).

        Hold and Suspend save the cart first and pass force=True.
        """
        if not force and self.cart and not SalesTab._till_rights(self).get('remove'):
            self._refuse('Your account cannot clear the cart. Ask a manager.')
            return
        from desktop.utils.state_reset import StateResetManager
        cfg = {}
        try:
            cfg = self.config_getter() or {}
        except Exception:
            pass
        StateResetManager.reset_pos(self, cfg, force_walk_in=True)
        if hasattr(self, '_tender_lines'):
            self._tender_lines.reset()

    def _process(self):
        if getattr(self, '_processing_sale', False):
            return
        if not self.cart:
            _sfx('warning')
            soft_warn(self, 'Add items before charging.')
            return
        # Quotation mode (Checkout Pro): print preview only — no stock / payment
        if getattr(self, '_pro_sale_type', 'cash') == 'quotation':
            self._preview()
            return
        if not getattr(self, '_sale_token', ''):
            import uuid
            self._sale_token = str(uuid.uuid4())
        self._processing_sale = True
        charge = getattr(self, '_charge_btn', None)
        if charge is not None:
            try:
                charge.setEnabled(False)
            except Exception:
                pass
        try:
            self._process_impl()
        finally:
            self._processing_sale = False
            if charge is not None:
                try:
                    charge.setEnabled(True)
                except Exception:
                    pass

    def _process_impl(self):
        pay_method = self._pay.currentText()
        is_part = self._is_part_sale()
        is_credit = self._is_credit_sale()
        is_debt = is_part or is_credit
        due = self._amount_due()
        stock_block = self._cart_stock_block()
        if stock_block:
            self._stock_notice(stock_block + ' The sale was not completed.')
            _sfx('warning')
            return
        self._pending_alloc = None
        if self._using_tender_lines() and (pay_method == 'Mixed' or is_part):
            from desktop.utils.payment_tenders import allocate_sale
            rows = self._tender_lines.rows_for_sale(due, credit_remainder=is_part)
            alloc = allocate_sale(due, rows)
            if alloc.get('error'):
                self._tender_lines.show_error(alloc['error'])
                return
            self._tender_lines.show_error('')
            if float(alloc.get('credit') or 0) > 0.009:
                is_debt = True
                is_part = True
            self._pending_alloc = alloc
        credit_applied = round(float(self._credit_to_apply or 0), 2)
        cfg = self.config_getter() or {}
        variance_enabled = cfg.get('variance_enabled', '1') == '1'

        if pay_method in ('Cash', 'Mixed') and not is_part and not self._pending_alloc:
            elec = self._elec_portion()
            cash_due = self._cash_due_amount()
            cash_paid = float(self._paid.value() or 0)
            if pay_method == 'Mixed' and elec < 0.009 and cash_paid + 0.009 < due:
                from desktop.utils.payment_tenders import remainder_electronic
                rem = remainder_electronic(due, cash_paid, 0.0)
                if rem > 0.009:
                    self._set_elec_value(rem, mark_clean=True)
                    self._compute_rounding()
                    due = self._amount_due()
                    elec = self._elec_portion()
                    cash_due = self._cash_due_amount()
            if elec > 0.009:
                if cash_paid + 0.009 < cash_due:
                    em = self._elec_method_name()
                    soft_warn(
                        self,
                        f'Cash Paid is less than cash due '
                        f'({self._currency} {cash_due:,.2f}); '
                        f'{em}: {self._currency} {elec:,.2f}.')
                    return
            elif cash_paid + 0.009 < due:
                soft_warn(
                    self,
                    'Cash Paid is less than Amount Due — pay remainder, Split, or Part Payment.')
                return
        if is_part and not self._pending_alloc:
            _c, _e, _paid_chk = self._tendered_now(pay_method)
            if _paid_chk < 0.01:
                soft_warn(self, 'Enter the amount paid now — leftover becomes customer debt.')
                return
            if _paid_chk + 0.009 >= due:
                soft_warn(self, 'Paid covers the full total — use Paid now instead of Part pay.')
                return
        if pay_method == 'M-Pesa':
            if not cfg.get('mpesa_till', '').strip() and not cfg.get('mpesa_paybill', '').strip():
                soft_warn(
                    self,
                    'M-Pesa till/paybill not set in Settings — recording sale anyway.')
            if not is_part and self._paid.value() + 0.009 < due:
                soft_warn(
                    self,
                    f'Received Amount is less than Expected ({self._currency} {due:,.2f}).')
                return

        if is_credit:
            paid_now = 0.0
            cash_paid_now = 0.0
            elec_now = 0.0
        else:
            cash_paid_now, elec_now, paid_now = self._tendered_now(pay_method)
        elec_method_name = self._elec_method_name() if elec_now > 0.009 else ''

        cust_id = None
        if hasattr(self, '_customer'):
            cust_id = self._customer.selected_id()
        if is_debt and not cust_id:
            card = getattr(self, '_cust_card', None)
            if card is not None and hasattr(card, 'has_typed_new_customer') and card.has_typed_new_customer():
                cust_id = card.save_new_customer()
                if not cust_id:
                    return
        if is_debt and not cust_id:
            from desktop.dialogs.credit_customer_dialogs import ensure_credit_customer
            cust_id = ensure_credit_customer(self, self.api)
            if not cust_id:
                return
            # Reload customers and assign without leaving POS / clearing cart
            try:
                customers = self.api.get_customers() or []
                self._wallet_by_customer = {
                    c['id']: float(c.get('wallet_balance') or 0)
                    for c in customers if c.get('id')
                }
                self._customer.load_customers(customers)
                if hasattr(self._customer, 'select_customer'):
                    self._customer.select_customer(cust_id)
                else:
                    idx = self._customer.findData(cust_id)
                    if idx >= 0:
                        self._customer.setCurrentIndex(idx)
                self._on_customer_changed()
            except Exception:
                pass
        if credit_applied > 0.009 and not cust_id:
            soft_warn(self, 'Select a customer to apply store credit.')
            return

        variance_payload = None
        change_amount = 0.0
        # Till variance uses full paid vs due; cash split uses cash overpayment only
        if self._is_till_method(pay_method):
            excess = round(paid_now - due, 2) if not is_debt else 0.0
        elif self._is_split_method(pay_method) and elec_now > 0.009:
            excess = round(cash_paid_now - self._cash_due_amount(), 2) if not is_debt else 0.0
        else:
            excess = round(paid_now - due, 2) if not is_debt else 0.0
        if self._pending_alloc:
            excess = 0.0
            change_amount = float(self._pending_alloc.get('change') or 0)
            cash_paid_now = float(self._pending_alloc.get('cash_tendered') or 0)
            elec_now = float(self._pending_alloc.get('electronic') or 0)
            paid_now = float(self._pending_alloc.get('collected') or 0)

        _cash_like_excess = (
            pay_method == 'Cash'
            or (hasattr(self, '_is_split_method') and self._is_split_method(pay_method))
        )
        if variance_enabled and excess > 0.009 and (
                self._is_till_method(pay_method) or _cash_like_excess):
            from desktop.dialogs.payment_variance_dialog import PaymentVarianceDialog
            cust_name = ''
            if cust_id and hasattr(self, '_customer'):
                cust_name = self._customer.currentText().split('  ·  ')[0]
            dlg = PaymentVarianceDialog(
                self, self._currency, due, paid_now, excess,
                settings=cfg, has_customer=bool(cust_id),
                customer_name=cust_name)
            if dlg.exec_() != QDialog.Accepted or not dlg.result_data:
                return
            variance_payload = dlg.result_data
            # Manager approval when excess above threshold
            try:
                max_cash = float(cfg.get('variance_max_cashier', 1000) or 1000)
            except (TypeError, ValueError):
                max_cash = 1000.0
            if excess > max_cash + 0.009:
                from desktop.utils.security import ask_superadmin_pin, has_permission
                role_ok = has_permission(self.user, 'sales.variance_approve')
                if not role_ok:
                    if not ask_superadmin_pin(
                        self.api, self,
                        reason=f'Approve variance {self._currency} {excess:,.2f}'):
                        return
                    variance_payload['manager_approved'] = True
                    variance_payload['manager_name'] = 'superadmin-pin'
                else:
                    u = self.user.get('user', {}) if isinstance(self.user, dict) else {}
                    variance_payload['manager_approved'] = True
                    variance_payload['manager_name'] = (
                        u.get('full_name') or u.get('username') or 'manager')
            if variance_payload.get('handling') == 'return_change':
                change_amount = excess
            # No centered Confirm M-Pesa modal — cashier already chose Till / M-Pesa
            handle_label = {
                'return_change': 'Return Change',
                'additional_payment': 'Additional Customer Payment',
                'deposit': 'Customer Deposit',
                'transport': 'Transport/Delivery Fee',
                'tip': 'Tip',
                'advance': 'Advance Payment',
                'miscellaneous': 'Miscellaneous',
            }.get(variance_payload['handling'], variance_payload['handling'])
            if self._is_till_method(pay_method):
                info_toast(
                    self,
                    f'M-Pesa {self._currency} {paid_now:,.2f} · excess → {handle_label}',
                    tone='ok',
                    ms=2500,
                )
        elif pay_method == 'M-Pesa':
            # Proceed without Yes/No — Amount Paid already entered
            change_amount = max(0.0, excess)
        elif not is_debt and not variance_payload:
            if self._is_split_method(pay_method) and elec_now > 0.009:
                change_amount = max(0.0, round(cash_paid_now - self._cash_due_amount(), 2))
            else:
                change_amount = max(0.0, paid_now - due)

        try:
            info = self._compute_rounding()
            round_adj = float(info.get('adjustment') or 0)
            original_due = float(info.get('original_due', due))
            payable = float(info.get('amount_due', due))
            # Use rounded due for cash validation already done via _amount_due()
            final_total = round(float(info.get('cart_total', self._total)) + round_adj, 2)
            # When credit applied, final_total for storage = cart + adj (credit separate)
            cart_total = float(info.get('cart_total', self._total))
            sale_total = round(cart_total + round_adj, 2) if abs(round_adj) > 0.009 else cart_total
            elec = float(info.get('electronic') or elec_now or 0)
            is_split = elec > 0.009 and self._is_split_method(pay_method)
            if is_part:
                pay_label = 'part payment'
            elif is_credit:
                pay_label = 'credit sale'
            else:
                pay_label = (
                    'mixed' if is_split
                    else (pay_method.lower() if pay_method else 'cash')
                )
            from desktop.utils.payment_tenders import build_tenders, format_tenders
            tenders = []
            if self._pending_alloc:
                tenders = list(self._pending_alloc.get('tenders') or [])
                is_split = True
                pay_label = (
                    'part payment' if float(self._pending_alloc.get('credit') or 0) > 0.009
                    else 'mixed'
                )
                elec = float(self._pending_alloc.get('electronic') or 0)
                named = next((
                    row.get('method') for row in tenders
                    if str(row.get('method') or '').lower() not in ('cash', 'credit')
                    and str(row.get('status') or 'confirmed') == 'confirmed'
                ), '')
                if named:
                    elec_method_name = str(named)
            elif is_split:
                tenders = build_tenders(
                    cash_paid=cash_paid_now,
                    electronic_paid=elec,
                    electronic_method=elec_method_name,
                    store_credit=credit_applied,
                )
            elif is_part and paid_now > 0.009:
                tenders = build_tenders(
                    cash_paid=paid_now if pay_method in ('Cash', 'Part Payment') else 0.0,
                    electronic_paid=(
                        paid_now if pay_method not in ('Cash', 'Part Payment', 'Mixed')
                        else 0.0
                    ),
                    electronic_method=(
                        pay_method if pay_method not in ('Cash', 'Part Payment', 'Mixed')
                        else ''
                    ),
                    store_credit=credit_applied,
                )
                if pay_method not in ('Cash', 'Part Payment', 'Mixed') and paid_now > 0.009:
                    elec = paid_now
                    elec_method_name = pay_method
                    cash_paid_now = 0.0
            from desktop.utils.payment_tenders import electronic_method_label
            combined_electronic = electronic_method_label(tenders)
            if combined_electronic:
                elec_method_name = combined_electronic
            note_bits = [self._note.text().strip()]
            if is_split and tenders:
                money = [
                    row for row in tenders
                    if str(row.get('status') or 'confirmed').lower() == 'confirmed'
                ]
                credit_rows = [
                    row for row in tenders
                    if str(row.get('status') or '').lower() == 'outstanding'
                ]
                paid_note = format_tenders(money)
                if paid_note:
                    note_bits.append('Paid: ' + paid_note)
                credit_total = 0.0
                for row in credit_rows:
                    try:
                        credit_total += float(row.get('amount') or 0)
                    except (TypeError, ValueError):
                        pass
                if credit_total > 0.009:
                    note_bits.append(f'Credit {credit_total:,.2f}')
            notes_joined = ' | '.join(b for b in note_bits if b)
            sale_payload = {
                'items':          self.cart,
                'subtotal':       self._subtotal,
                'discount':       self._discount,
                'tax':            self._tax,
                'total':          sale_total,
                'original_total': cart_total,
                'cash_rounding_adj': round_adj,
                'electronic_paid': elec,
                'electronic_method': elec_method_name if elec > 0.009 else '',
                'cash_paid':      (
                    0.0 if (
                        not is_split and not is_part and not is_credit
                        and str(pay_method or '').strip().lower() not in ('', 'cash', 'part payment', 'mixed', 'credit sale')
                        and elec <= 0.009
                    )
                    else (cash_paid_now if (is_split or elec > 0.009) else paid_now)
                ),
                'cash_original':  float(info.get('cash_original') or 0),
                'cash_rounded':   float(info.get('cash_rounded') or 0),
                'payment_method': pay_label,
                'amount_paid':    paid_now,
                'change_amount':  change_amount,
                'credit_applied': credit_applied,
                'payment_tenders': tenders,
                'notes':          notes_joined,
                'mpesa_ref': (
                    self._mpesa_ref.text().strip()
                    if (pay_method == 'M-Pesa' or (is_split and elec_method_name == 'M-Pesa'))
                    else ''
                ),
                'mpesa_payment_id': (
                    getattr(self, '_mpesa_payment_id', '') or ''
                    if (pay_method == 'M-Pesa' or (is_split and elec_method_name == 'M-Pesa'))
                    else ''
                ),
                'sale_date':      self._business_day_iso(),
                'client_token':   getattr(self, '_sale_token', '') or '',
            }
            if cust_id:
                sale_payload['customer_id'] = cust_id
            if variance_payload:
                sale_payload['variance'] = variance_payload
            # 3.1.116: a till left open past midnight still held yesterday, so
            # the first sale of the day was treated as backdated and refused.
            # The same check as on_show moves a day that was "today" forward;
            # a past day someone chose on purpose stays.
            try:
                self._ensure_business_day_current()
                sale_payload['sale_date'] = self._business_day_iso()
            except Exception:
                pass
            if self._submit_cashier_backdate(sale_payload, cust_id):
                return
            prompt_state = getattr(self, '_mpesa_prompt_state', '')
            if prompt_state in ('sending', 'prompt_sent', 'waiting', 'unknown', 'preparing'):
                soft_warn(
                    self,
                    'The phone prompt is not verified yet. The sale was not completed.',
                )
                return
            res = self.api.create_sale(sale_payload)
            if res and res.get('success'):
                rn  = res.get('receipt_number', 'N/A')
                sid = res.get('sale_id')
                self._last_sale_id = sid
                self._last_receipt = rn
                try:
                    from desktop.utils.audio_manager import get_audio
                    get_audio().play_payment(pay_method)
                    _sfx('sale_complete')
                except Exception:
                    _sfx('sale_complete')
                # Part Payment / Credit Sale → create a debt invoice for the balance
                if is_debt:
                    self._create_debt_invoice(
                        sale_id=sid,
                        receipt_number=rn,
                        total=cart_total,
                        paid=paid_now + credit_applied,
                        method=pay_label,
                        tenders=tenders,
                    )
                else:
                    msg = (
                        f'✓  Sale recorded\n\nInvoice:  {rn}\n'
                        f'Total:    {self._currency} {sale_total:,.2f}\n'
                    )
                    sale_day = res.get('sale_date') or self._business_day_iso()
                    from desktop.utils.shop_time import shop_today
                    if sale_day and sale_day != shop_today().isoformat():
                        msg += f'Sale date: {sale_day}\n'
                    if is_split:
                        msg += (
                            f'{elec_method_name}: {self._currency} {elec:,.2f}\n'
                            f'Cash:     {self._currency} {cash_paid_now:,.2f}\n'
                        )
                    else:
                        msg += f'Received: {self._currency} {paid_now:,.2f}\n'
                    if abs(round_adj) > 0.009:
                        msg += (
                            f'Original: {self._currency} {cart_total:,.2f}\n'
                            f'Rounding: {self._currency} {round_adj:+,.2f}\n'
                        )
                    if credit_applied > 0:
                        msg += f'Credit used: {self._currency} {credit_applied:,.2f}\n'
                    if variance_payload:
                        h = variance_payload.get('handling')
                        msg += f'Excess:   {self._currency} {excess:,.2f} → {h}\n'
                        wb = res.get('wallet_balance')
                        if wb is not None:
                            msg += f'Wallet:   {self._currency} {float(wb):,.2f}\n'
                    elif change_amount > 0:
                        msg += f'Change:   {self._currency} {change_amount:,.2f}\n'
                    sale_complete_feedback(self, 'Sale Complete', msg)
                self._try_print_receipt(sid, rn)
                # The sale is already committed. Update the sold cards from the
                # saved quantities, then reload the catalog after this click
                # returns so the cashier is not waiting on a full grid rebuild.
                self._refresh_sold_stock(sale_payload.get('items') or [])
                QTimer.singleShot(0, lambda: self.refresh(force=True, defer_grid=True))
                from desktop.utils.state_reset import StateResetManager
                cfg = {}
                try:
                    cfg = self.config_getter() or {}
                except Exception:
                    pass
                self._sale_token = ''
                StateResetManager.reset_pos(self, cfg, force_walk_in=True)
                # 3.1.116: a manager or admin who recorded a past-day sale went
                # straight through, and the till stayed on that day with the
                # earlier cart still stashed. Return to today and that cart.
                if getattr(self, '_stashed_cart', None) is not None:
                    try:
                        self._exit_backdate_mode(restore=True)
                    except Exception:
                        pass
                self.sale_completed.emit()
            else:
                err = (res or {}).get('error') if isinstance(res, dict) else None
                if isinstance(res, dict) and res.get('code') == 'batch_price_review':
                    self._apply_batch_price_lines(res.get('lines') or [])
                _sfx('error')
                message = err or 'Failed to record sale.'
                if 'stock' in str(message).lower() or 'insufficient' in str(message).lower():
                    self._stock_notice(str(message))
                else:
                    soft_warn(self, message)
        except Exception as e:
            _sfx('error')
            message = f'Sale failed: {e}'
            if 'stock' in str(e).lower() or 'insufficient' in str(e).lower():
                self._stock_notice(message)
            else:
                soft_warn(self, message)

    def _choose_batch(self, idx):
        """Sell one named batch instead of the oldest stock. The cart updates before payment."""
        if not (0 <= idx < len(self.cart)):
            return
        from desktop.utils.security import has_permission
        if not has_permission(self.user, 'inventory.sales.override_fifo'):
            soft_warn(self, 'You cannot choose a batch.')
            return
        item = self.cart[idx]
        if item.get('fifo_override'):
            soft_warn(self, 'That line is already a chosen batch.')
            return
        pid = item.get('product_id')
        history = self.api.get_product_history(pid) or {}
        batches = [
            batch for batch in (history.get('batches') or [])
            if float(batch.get('remaining_qty') or 0) > 0.0001
        ]
        if not batches:
            soft_warn(self, 'This product has no batch with stock left.')
            return
        labels = [
            f"{batch.get('batch_ref')}   left {batch.get('remaining_qty')}   sells {float(batch.get('effective_sell_price') or 0):,.2f}"
            for batch in batches
        ]
        choice, ok = QInputDialog.getItem(
            self, 'Choose a batch',
            'The oldest batch would sell first.\nChoose a different batch:',
            labels, 0, False,
        )
        if not ok:
            return
        batch = batches[labels.index(choice)]
        qty, ok = QInputDialog.getDouble(
            self, 'Quantity', 'Quantity from this batch:',
            min(float(item.get('quantity') or 1), float(batch.get('remaining_qty') or 1)),
            0.01, float(batch.get('remaining_qty') or 1), 2,
        )
        if not ok:
            return
        reason, ok = QInputDialog.getText(self, 'Reason', 'Why is this batch being sold first?')
        if not ok:
            return  # 3.1.116: Cancel stops quietly; only a short reason is an error.
        if len(str(reason).strip()) < 3:
            soft_warn(self, 'Enter a reason. The batch was not chosen.')
            return
        result = self.api.quote_batch_override(
            pid, [{'layer_id': batch.get('id'), 'quantity': qty}], reason,
        ) or {}
        if result.get('error'):
            soft_warn(self, result['error'])
            return
        old = round(sum(
            float(row.get('quantity') or 0)
            for row in self.cart
            if row.get('product_id') == pid and not row.get('fifo_override')
        ), 4)
        rest = round(old - float(qty), 4)
        self.cart = [
            row for row in self.cart
            if not (row.get('product_id') == pid and not row.get('fifo_override'))
        ]
        if rest > 0.0001:
            self._replace_product_lines(item, rest)
        for line in result.get('lines') or []:
            built = {
                'product_id': pid,
                'product_name': line.get('label') or item.get('base_name') or item.get('product_name'),
                'base_name': item.get('base_name') or item.get('product_name'),
                'sku': item.get('sku') or '',
                'quantity': float(line.get('quantity') or 0),
                'unit': item.get('unit') or 'pcs',
                'allow_decimal_qty': item.get('allow_decimal_qty'),
                'unit_price': float(line.get('unit_price') or 0),
                'discount': 0.0,
                'batch_priced': True,
                'fifo_override': True,
                'layer_id': line.get('layer_id'),
                'override_reason': str(reason).strip(),
                'batch_refs': line.get('batch_refs') or [],
            }
            self._apply_line_total(built)
            self.cart.append(built)
        self._refresh_cart()
        fifo = result.get('fifo_lines') or []
        fifo_text = ', '.join(
            f"{line.get('quantity')} at {float(line.get('unit_price') or 0):,.2f}"
            for line in fifo
        ) or 'no older batch'
        soft_warn(
            self,
            f"FIFO would have sold {fifo_text}.\n"
            f"This sale takes {qty:g} from {batch.get('batch_ref')} "
            f"at {float(line.get('unit_price') or 0):,.2f}.\n"
            f"Reason: {str(reason).strip()}",
        )

    def _replace_product_lines(self, product, quantity):
        """Price this product from its batches before payment."""
        pid = int(product.get('id') or product.get('product_id') or 0)
        quantity = round(float(quantity or 0), 4)
        if not pid or quantity <= 0:
            return
        raw_name = product.get('base_name') or product.get('name') or product.get('product_name') or 'Product'
        name = str(raw_name).split(' · B')[0]
        quote = {}
        try:
            quote = self.api.quote_product_sale(pid, quantity) or {}
        except Exception:
            quote = {}
        built = []
        for line in quote.get('lines') or []:
            item = {
                'product_id': pid,
                'product_name': line.get('label') or name,
                'base_name': name,
                'sku': product.get('sku') or '',
                'category': (product.get('category') or '').strip(),
                'quantity': float(line.get('quantity') or 0),
                'unit': product.get('unit') or 'pcs',
                'allow_decimal_qty': product.get('allow_decimal_qty'),
                'unit_price': float(line.get('unit_price') or 0),
                'discount': 0.0,
                'batch_priced': bool(line.get('split')),
                'batch_refs': line.get('batch_refs') or [],
            }
            self._apply_line_total(item)
            built.append(item)
        if not built:
            price = float(product.get('price') or product.get('unit_price') or 0)
            item = {
                'product_id': pid,
                'product_name': name,
                'base_name': name,
                'sku': product.get('sku') or '',
                'category': (product.get('category') or '').strip(),
                'quantity': quantity,
                'unit': product.get('unit') or 'pcs',
                'allow_decimal_qty': product.get('allow_decimal_qty'),
                'unit_price': price,
                'discount': 0.0,
            }
            self._apply_line_total(item)
            built = [item]
        new_cart = []
        placed = False
        for item in self.cart:
            if int(item.get('product_id') or 0) == pid and not item.get('fifo_override'):
                if not placed:
                    new_cart.extend(built)
                    placed = True
                continue
            new_cart.append(item)
        if not placed:
            new_cart.extend(built)
        self.cart = new_cart
        self._cart_select_idx = max(0, len(self.cart) - 1)
        self._refresh_cart()

    def _apply_batch_price_lines(self, lines):
        """Replace one cart price with the FIFO batch prices the sale refused."""
        product_ids = {int(line.get('product_id') or 0) for line in lines}
        self.cart = [
            item for item in self.cart
            if int(item.get('product_id') or 0) not in product_ids
        ]
        for line in lines:
            name = line.get('product_name') or 'Product'
            for part in line.get('segments') or []:
                qty = float(part.get('quantity') or 0)
                unit = float(part.get('unit_price') or 0)
                item = {
                    'product_id': int(line.get('product_id') or 0),
                    'product_name': f"{name} · {part.get('batch_ref') or part.get('layer_id')}",
                    'sku': '',
                    'quantity': qty,
                    'unit_price': unit,
                    'discount': 0.0,
                    'batch_priced': True,
                }
                self._apply_line_total(item)
                self.cart.append(item)
        self._cart_select_idx = max(0, len(self.cart) - 1)
        self._refresh_cart()

    def _get_printer(self):
        if self._printer_mgr is None:
            from printing.printer_engine import PrinterManager
            self._printer_mgr = PrinterManager(self.config_getter)
        return self._printer_mgr

    def _build_print_data(self, sale_id, receipt_number=None):
        sale = self.api.get_sale(sale_id) if sale_id else {}
        if not sale:
            return None
        elec = float(sale.get('electronic_paid') or 0)
        notes = sale.get('notes', '') or ''
        elec_method = (sale.get('electronic_method') or '').strip()
        if not elec_method and elec > 0.009 and 'Split:' in notes:
            # "Split: M-Pesa 600.00 + Cash 400.00"
            try:
                part = notes.split('Split:', 1)[1].strip()
                elec_method = part.split()[0]
            except Exception:
                elec_method = 'Electronic'
        cash_paid = float(sale.get('cash_paid') or 0)
        if cash_paid < 0.009 and elec > 0.009:
            cash_paid = max(0.0, round(float(sale.get('amount_paid') or 0) - elec, 2))
        variance = sale.get('variance') or {}
        handling = (variance.get('handling') or sale.get('variance_handling') or '').strip().lower()
        amount_paid = float(sale.get('amount_paid') or 0)
        change_amount = float(sale.get('change_amount') or 0)
        # Customer receipt: additional payment is internal-only — print as exact tender
        print_variance = variance
        if handling == 'additional_payment':
            amount_paid = float(sale.get('total') or amount_paid)
            change_amount = 0.0
            print_variance = {}
        return {
            'receipt_number': receipt_number or sale.get('receipt_number', ''),
            'created_at':     sale.get('created_at', datetime.now().isoformat()),
            'sale_date':      sale.get('sale_date') or '',
            'cashier_name':   sale.get('cashier_name', ''),
            'items':          sale.get('items', []),
            'subtotal':       float(sale.get('subtotal') or 0),
            'discount':       float(sale.get('discount') or 0),
            'tax':            float(sale.get('tax') or 0),
            'total':          float(sale.get('total') or 0),
            'original_total': float(sale.get('original_total') or 0) or None,
            'cash_rounding_adj': float(sale.get('cash_rounding_adj') or 0),
            'payment_method': sale.get('payment_method', 'cash'),
            'amount_paid':    amount_paid,
            'change_amount':  change_amount,
            'credit_applied': float(sale.get('credit_applied') or 0),
            'customer_name':  sale.get('customer_name', '') or '',
            'wallet_balance': sale.get('wallet_balance'),
            'variance':       print_variance,
            'notes':          notes,
            'electronic_paid': elec,
            'electronic_method': elec_method,
            'cash_paid': cash_paid,
            'mpesa_till':     (self.config_getter() or {}).get('mpesa_till', ''),
            'mpesa_paybill':  (self.config_getter() or {}).get('mpesa_paybill', ''),
            'mpesa_ref':      sale.get('mpesa_ref', '') or '',
            'mpesa_verification': sale.get('mpesa_verification', '') or '',
            'receipt_footer': (self.config_getter() or {}).get('receipt_footer', 'Thank you!'),
        }

    def _refresh_sold_stock(self, items):
        """Update the cards that were just sold. Other products stay as painted."""
        ids = []
        for line in items or []:
            pid = line.get('product_id') or line.get('id')
            try:
                pid = int(pid)
            except (TypeError, ValueError):
                continue
            if pid not in ids:
                ids.append(pid)
        if not ids:
            return
        try:
            stocks = self.api.product_stocks(ids)
        except Exception:
            return
        for product in self.products or []:
            if product.get('id') in stocks:
                product['stock'] = stocks[product.get('id')]
        grid = getattr(self, '_prod_grid', None)
        if grid is not None and hasattr(grid, 'apply_stock'):
            grid.apply_stock(stocks)

    def _try_print_receipt(self, sale_id, receipt_number):
        """Print the saved document. A printer failure never resubmits the sale."""
        cfg = self.config_getter() or {}
        if str(cfg.get('auto_print', '1')) != '1':
            self._open_sale_document(sale_id)
            return
        try:
            outcome = self.api.print_sale_document(sale_id, automatic=True, reprint=False)
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning(
                'Receipt print failed (sale %s kept): %s', receipt_number, e)
            outcome = {
                'printed': False,
                'sale_saved': True,
                'message': (
                    'Sale saved successfully. Printer unavailable. '
                    'You can view, download or print the document later.'
                ),
            }
        notice = ''
        if outcome and not outcome.get('printed') and not outcome.get('skipped') and outcome.get('message'):
            notice = outcome['message']
            info_toast(self, notice, tone='warn', ms=6500)
        self._open_sale_document(sale_id, notice=notice)

    def _open_sale_document(self, sale_id, notice=''):
        try:
            from desktop.dialogs.sale_document_dialog import SaleDocumentDialog
            self._doc_dialog = SaleDocumentDialog(self.api, int(sale_id), self, notice=notice)
            self._doc_dialog.present()
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning('Document window did not open: %s', exc)

    def _reprint_receipt(self):
        if not SalesTab._till_rights(self).get('reprint'):
            self._refuse('Your account cannot reprint receipts. Ask a manager.')
            return
        default = self._last_receipt or ''
        receipt, ok = QInputDialog.getText(
            self, 'Reprint Receipt',
            'Receipt number to reprint:',
            text=default)
        if not ok or not receipt.strip():
            return
        receipt = receipt.strip()
        try:
            from desktop.utils.api_client import _db
            db = _db()
            row = db.execute(
                "SELECT id, status FROM sales WHERE receipt_number=?", (receipt,)
            ).fetchone()
            db.close()
            if not row:
                soft_warn(self, f'No sale found: {receipt}')
                return
            self._open_sale_document(row['id'])
            if row['status'] == 'voided':
                info_toast(self, f'{receipt} is voided. The reprint keeps the original number and is marked voided.')
            return
        except Exception as e:
            soft_warn(self, f'Print error: {e}')

    def _void_sale(self):
        """Void a completed sale from POS (reason dropdown + Super-Admin PIN)."""
        from desktop.utils.security import prompt_void_sale
        prefill = getattr(self, '_last_receipt', '') or ''
        if prompt_void_sale(self.api, self, receipt_prefill=prefill):
            _sfx('void')
            self.sale_completed.emit()

    def _open_return_sale(self):
        from desktop.dialogs.return_sale_dialog import prompt_return_sale
        prefill = getattr(self, '_last_receipt', '') or ''
        if prompt_return_sale(self.api, self, receipt_prefill=prefill):
            _sfx('ok')
            self.refresh()
            self.sale_completed.emit()

    def _create_debt_invoice(self, sale_id, receipt_number, total, paid, method,
                             tenders=None):
        """Auto-create debt linked to this completed sale (no orphan path)."""
        cust_id = None
        if hasattr(self, '_customer'):
            cust_id = self._customer.selected_id()
        if not cust_id or not sale_id or not receipt_number:
            soft_warn(
                self,
                'Sale recorded but debt invoice missing customer/sale/receipt — contact admin.')
            return
        try:
            from datetime import date as _date, timedelta as _td
            res = self.api.create_debt_invoice({
                'customer_id': cust_id,
                'sale_id': sale_id,
                'receipt_number': receipt_number,
                'total_amount': total,
                'amount_paid': paid,
                'payment_method': (method or 'credit sale').lower(),
                'due_date': (_date.today() + _td(days=30)).isoformat(),
                'notes': f'Auto from POS {method}',
            })
            # Idempotent: create_sale may already have created the invoice.
            if res and (res.get('success') or res.get('invoice_id')):
                bal = float(res.get('balance') or 0)
                inv = res.get('invoice_number', '')
                if not inv and res.get('invoice_id'):
                    try:
                        existing = self.api.get_debt_invoice(int(res['invoice_id']))
                        inv = (existing or {}).get('invoice_number') or inv
                        if bal <= 0 and existing:
                            bal = float(existing.get('balance') or 0)
                    except Exception:
                        pass
                msg = (
                    f'✓  Credit sale recorded\n\n'
                    f'Receipt:  {receipt_number}\n'
                    f'Debt Inv: {inv}\n'
                    f'Total:    {self._currency} {total:,.2f}\n'
                    f'Paid now: {self._currency} {paid:,.2f}\n'
                    f'Balance:  {self._currency} {bal:,.2f}\n'
                )
                try:
                    from desktop.utils.payment_tenders import format_tenders
                    tlabel = format_tenders(tenders)
                    if tlabel:
                        msg += f'Tenders:  {tlabel}\n'
                except Exception:
                    pass
                if bal <= 0.009:
                    msg += '\n✓ Fully paid'
                else:
                    msg += '\n! Outstanding balance due'
                sale_complete_feedback(self, 'Sale Complete', msg)
            else:
                err = (res or {}).get('error', 'Failed to create debt invoice.')
                soft_warn(
                    self,
                    f'Sale {receipt_number} recorded — debt create failed: {err}')
        except Exception as e:
            soft_warn(
                self,
                f'Sale {receipt_number} recorded — debt create failed: {e}')

    def _get_debt_parent(self):
        """Minimal proxy so debt dialogs get api + currency."""
        class _Proxy:
            pass
        p = _Proxy()
        p.api = self.api
        p._currency = self._currency
        return p

    def _preview(self):
        if not self.cart:
            soft_warn(self, 'Add items to preview.')
            return
        try:
            from printing.printer_engine import generate_receipt_text
            cfg  = self.config_getter() or {}
            u    = self.user.get('user', {})
            info = self._compute_rounding()
            data = {
                'receipt_number': 'PREVIEW',
                'created_at':     datetime.now().isoformat(),
                'cashier_name':   u.get('full_name') or u.get('username', 'Staff'),
                'items':          self.cart,
                'subtotal':       self._subtotal,
                'discount':       self._discount,
                'tax':            self._tax,
                'total':          float(info.get('amount_due', self._total)) + float(self._credit_to_apply or 0)
                                  if abs(float(info.get('adjustment') or 0)) > 0.009
                                  else self._total,
                'original_total': float(info.get('cart_total', self._total)),
                'cash_rounding_adj': float(info.get('adjustment') or 0),
                'payment_method': self._pay.currentText(),
                'amount_paid':    self._paid.value(),
                'change_amount':  max(0.0, self._paid.value() - self._amount_due()),
                'credit_applied': float(self._credit_to_apply or 0),
                'receipt_footer': cfg.get('receipt_footer', 'Thank you!'),
                'mpesa_till':     cfg.get('mpesa_till', ''),
                'mpesa_paybill':  cfg.get('mpesa_paybill', ''),
                'mpesa_ref':      self._mpesa_ref.text().strip(),
            }
            if hasattr(self, '_customer') and self._customer.selected_id():
                data['customer_name'] = self._customer.currentText().split('  ·  ')[0]
            shop = str(cfg.get('shop_name') or '').strip()
            if shop.lower() in ('', 'my shop'):
                shop = 'Shop name not set'
            txt = generate_receipt_text(data, shop, self._currency)
            dlg = QDialog(self); dlg.setWindowTitle('Invoice Preview')
            dlg.resize(480, 580); lv = QVBoxLayout(dlg)
            te = QTextEdit(); te.setReadOnly(True); te.setFont(QFont('Consolas', 11))
            te.setStyleSheet(f"background:{C['app']};color:{C['text']};border:none;")
            te.setPlainText(txt); lv.addWidget(te)
            cb = SecondaryBtn('Close'); cb.clicked.connect(dlg.close); lv.addWidget(cb)
            dlg.exec_()
        except Exception as e:
            soft_warn(self, f'Preview error: {e}')
