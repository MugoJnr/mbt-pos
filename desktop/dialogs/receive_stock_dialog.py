"""Suppliers list + receive stock dialogs."""
from desktop.utils.quiet_ui import info_toast

from PyQt5.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QLineEdit, QDoubleSpinBox,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView, QCheckBox, QTextEdit,
    QMessageBox, QFormLayout, QSizePolicy, QWidget, QSplitter,
)
from PyQt5.QtCore import Qt

from desktop.utils.theme import C, apply_themed_dialog
from desktop.utils.widgets import PrimaryBtn, SecondaryBtn, DangerBtn, H2, Body
from desktop.utils.select_controls import SearchableSelect


def _money(value) -> str:
    return f"{float(value or 0):,.2f}"


def _qty(value) -> str:
    text = f"{float(value or 0):.4f}".rstrip('0').rstrip('.')
    return text or '0'


class SuppliersDialog(QDialog):
    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self.setWindowTitle('Suppliers')
        self.setMinimumSize(640, 480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)
        lay.addWidget(H2('Suppliers'))
        lay.addWidget(Body('Add a supplier once. Later deliveries can select the same name.', muted=True))

        form = QFormLayout()
        form.setSpacing(8)
        self._name = QLineEdit()
        self._name.setPlaceholderText('Supplier name')
        self._name.setMinimumHeight(40)
        self._phone = QLineEdit()
        self._phone.setPlaceholderText('Phone')
        self._phone.setMinimumHeight(40)
        self._contact = QLineEdit()
        self._contact.setPlaceholderText('Contact person')
        self._contact.setMinimumHeight(40)
        self._email = QLineEdit()
        self._email.setPlaceholderText('Email')
        self._email.setMinimumHeight(40)
        self._address = QLineEdit()
        self._address.setPlaceholderText('Address')
        self._address.setMinimumHeight(40)
        self._tax = QLineEdit()
        self._tax.setPlaceholderText('PIN or tax number')
        self._tax.setMinimumHeight(40)
        self._notes = QLineEdit()
        self._notes.setPlaceholderText('Notes')
        self._notes.setMinimumHeight(40)
        form.addRow('Name', self._name)
        form.addRow('Contact', self._contact)
        form.addRow('Phone', self._phone)
        form.addRow('Email', self._email)
        form.addRow('Address', self._address)
        form.addRow('PIN / tax', self._tax)
        form.addRow('Notes', self._notes)
        lay.addLayout(form)

        add_row = QHBoxLayout()
        add_btn = PrimaryBtn('Add supplier', 40)
        add_btn.clicked.connect(self._add)
        add_row.addStretch(1)
        add_row.addWidget(add_btn)
        lay.addLayout(add_row)

        self._tbl = QTableWidget(0, 4)
        self._tbl.setHorizontalHeaderLabels(['Name', 'Phone', 'Contact', 'Notes'])
        self._tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self._tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._tbl.verticalHeader().setVisible(False)
        self._tbl.setShowGrid(False)
        lay.addWidget(self._tbl, 1)

        close = SecondaryBtn('Close', 40)
        close.clicked.connect(self.accept)
        lay.addWidget(close, 0, Qt.AlignRight)
        from desktop.utils.dialog_keys import wire_dialog_keys
        wire_dialog_keys(self, primary=add_btn, cancel=close)
        apply_themed_dialog(self)
        self._reload()

    def _reload(self):
        rows = self.api.get_suppliers() or []
        self._tbl.setRowCount(0)
        for s in rows:
            r = self._tbl.rowCount()
            self._tbl.insertRow(r)
            self._tbl.setItem(r, 0, QTableWidgetItem(str(s.get('name') or '')))
            self._tbl.setItem(r, 1, QTableWidgetItem(str(s.get('phone') or '')))
            self._tbl.setItem(r, 2, QTableWidgetItem(str(s.get('contact_name') or '')))
            self._tbl.setItem(r, 3, QTableWidgetItem(str(s.get('notes') or '')))

    def _add(self):
        res = self.api.create_supplier({
            'name': self._name.text(),
            'phone': self._phone.text(),
            'contact_name': self._contact.text(),
            'email': self._email.text(),
            'address': self._address.text(),
            'tax_pin': self._tax.text(),
            'notes': self._notes.text(),
        })
        if res and res.get('success'):
            self._name.clear()
            self._phone.clear()
            self._contact.clear()
            self._email.clear()
            self._address.clear()
            self._tax.clear()
            self._notes.clear()
            self._reload()
        else:
            QMessageBox.warning(self, 'Supplier', (res or {}).get('error', 'Failed'))


class _NewSupplierDialog(QDialog):
    """Name only. Phone and notes stay on the full Suppliers list."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('New supplier')
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(12)
        lay.addWidget(H2('New supplier'))
        self._name = QLineEdit()
        self._name.setPlaceholderText('Supplier name')
        self._name.setMinimumHeight(40)
        lay.addWidget(self._name)
        self._phone = QLineEdit()
        self._phone.setPlaceholderText('Phone')
        self._phone.setMinimumHeight(40)
        lay.addWidget(self._phone)
        row = QHBoxLayout()
        cancel = SecondaryBtn('Cancel', 40)
        cancel.clicked.connect(self.reject)
        add = PrimaryBtn('Add supplier', 40)
        add.clicked.connect(self._accept_name)
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(add)
        lay.addLayout(row)
        from desktop.utils.dialog_keys import wire_dialog_keys
        wire_dialog_keys(self, primary=add, cancel=cancel)
        apply_themed_dialog(self)
        self._name.setFocus()

    def _accept_name(self):
        if not self._name.text().strip():
            QMessageBox.warning(self, 'Supplier', 'Supplier name is required.')
            return
        self.accept()

    def supplier_name(self) -> str:
        return self._name.text().strip()

    def supplier_phone(self) -> str:
        return self._phone.text().strip()


class NewDeliveryProductDialog(QDialog):
    """Register a product that is on this delivery, without leaving the delivery."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('New product on this delivery')
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(H2('New product'))
        lay.addWidget(Body(
            'This product is saved only when the delivery is saved. A matching code is refused. A similar name is not merged.',
            muted=True,
        ))
        form = QFormLayout()
        self._name = QLineEdit()
        self._name.setPlaceholderText('Product name')
        self._name.setMinimumHeight(40)
        self._sku = QLineEdit()
        self._sku.setPlaceholderText('SKU or product code, optional')
        self._sku.setMinimumHeight(40)
        self._barcode = QLineEdit()
        self._barcode.setPlaceholderText('Barcode, optional')
        self._barcode.setMinimumHeight(40)
        self._unit = QLineEdit()
        self._unit.setPlaceholderText('pcs')
        self._unit.setText('pcs')
        self._unit.setMinimumHeight(40)
        form.addRow('Name', self._name)
        form.addRow('SKU', self._sku)
        form.addRow('Barcode', self._barcode)
        form.addRow('Unit', self._unit)
        lay.addLayout(form)
        row = QHBoxLayout()
        cancel = SecondaryBtn('Cancel', 40)
        cancel.clicked.connect(self.reject)
        add = PrimaryBtn('Use on this delivery', 40)
        add.clicked.connect(self._accept_product)
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(add)
        lay.addLayout(row)
        from desktop.utils.dialog_keys import wire_dialog_keys
        wire_dialog_keys(self, primary=add, cancel=cancel)
        apply_themed_dialog(self)
        self._name.setFocus()

    def _accept_product(self):
        if not self._name.text().strip():
            QMessageBox.warning(self, 'Product', 'Product name is required.')
            return
        self.accept()

    def product_spec(self) -> dict:
        return {
            'name': self._name.text().strip(),
            'sku': self._sku.text().strip(),
            'barcode': self._barcode.text().strip(),
            'unit': self._unit.text().strip() or 'pcs',
        }


class ReceiveStockDialog(QDialog):
    """One supplier, many products, no second PIN."""

    def __init__(self, api, parent=None, products: list = None):
        super().__init__(parent)
        self.api = api
        self.products = [p for p in (products or api.get_products() or []) if p.get('is_active', 1)]
        self._by_id = {int(p.get('id')): p for p in self.products if p.get('id') is not None}
        self._lines = []
        self._token = ''
        from desktop.utils.security import client_actor, has_permission
        actor = client_actor(self.api)
        self._see_cost = True
        self._can_create = has_permission(actor, 'inventory.create')
        self._can_batch_price = has_permission(actor, 'inventory.batch_price')
        self._can_excess = has_permission(actor, 'restock.manage')
        self.setWindowTitle('Receive stock')
        self.setMinimumSize(860, 560)
        self.resize(1120, 740)
        self.setSizeGripEnabled(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(12)
        lay.addWidget(H2('Receive stock'))
        lay.addWidget(Body(
            'One delivery can include several products. Search an existing product, or add a new one, then save once.',
            muted=True,
        ))

        form = QFormLayout()
        form.setSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        supplier_items = [
            (s.get('name') or f"Supplier {s.get('id')}", s.get('id'))
            for s in (api.get_suppliers() or [])
        ]
        sup_host = QWidget()
        sup_col = QVBoxLayout(sup_host)
        sup_col.setContentsMargins(0, 0, 0, 0)
        sup_col.setSpacing(6)
        self._sup = SearchableSelect(
            placeholder='No suppliers yet — create one' if not supplier_items else 'Search suppliers',
            items=supplier_items,
        )
        self._sup.set_empty_label('Create a supplier')
        self._sup.setMinimumHeight(40)
        self._sup.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        new_sup = SecondaryBtn('New supplier', 36)
        new_sup.setFixedWidth(148)
        new_sup.clicked.connect(self._new_supplier)
        sup_col.addWidget(self._sup)
        sup_col.addWidget(new_sup, 0, Qt.AlignLeft)
        self._ref = QLineEdit()
        self._ref.setPlaceholderText('Invoice or delivery note')
        self._ref.setMinimumHeight(40)
        self._notes = QLineEdit()
        self._notes.setPlaceholderText('Optional note for this delivery')
        self._notes.setMinimumHeight(40)
        self._paid = QDoubleSpinBox()
        self._paid.setRange(0, 99999999)
        self._paid.setDecimals(2)
        self._paid.setPrefix('KES ')
        self._paid.setMinimumHeight(40)
        self._paid.setMinimumWidth(96)
        self._paid.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._paid.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self._pay_method = QLineEdit()
        self._pay_method.setPlaceholderText('cash')
        self._pay_method.setText('cash')
        self._pay_method.setMinimumHeight(40)
        self._pay_method.setMinimumWidth(64)
        self._pay_method.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._pay_ref = QLineEdit()
        self._pay_ref.setPlaceholderText('Payment reference')
        self._pay_ref.setMinimumHeight(40)
        self._pay_ref.setMinimumWidth(80)
        self._pay_ref.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._due = QLineEdit()
        self._due.setPlaceholderText('Due YYYY-MM-DD')
        self._due.setMinimumHeight(40)
        self._due.setMinimumWidth(96)
        self._due.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        pay_host = QWidget()
        pay_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        pay_grid = QGridLayout(pay_host)
        pay_grid.setContentsMargins(0, 0, 0, 0)
        pay_grid.setHorizontalSpacing(8)
        pay_grid.setVerticalSpacing(8)
        pay_grid.addWidget(self._paid, 0, 0)
        pay_grid.addWidget(self._pay_method, 0, 1)
        pay_grid.addWidget(self._pay_ref, 1, 0)
        pay_grid.addWidget(self._due, 1, 1)
        pay_grid.setColumnStretch(0, 1)
        pay_grid.setColumnStretch(1, 1)
        form.addRow('Supplier', sup_host)
        form.addRow('Reference', self._ref)
        form.addRow('Notes', self._notes)
        self._extra = QDoubleSpinBox()
        self._extra.setRange(0, 9999999)
        self._extra.setDecimals(2)
        self._extra.setPrefix('KES ')
        self._extra.setMinimumHeight(40)
        self._extra.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self._extra.setToolTip(
            'Transport or handling for this delivery. It is split across the products by their buy value. Leave at zero when there is none.'
        )
        self._extra.valueChanged.connect(lambda _v: self._paint_total())
        form.addRow('Additional cost', self._extra)
        form.addRow('Paid now', pay_host)
        details = QWidget()
        details_lay = QVBoxLayout(details)
        details_lay.setContentsMargins(0, 0, 0, 0)
        details_lay.addLayout(form)
        self._splitter = QSplitter(Qt.Vertical)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.setHandleWidth(8)
        self._splitter.addWidget(details)
        lines_host = QWidget()
        lines_lay = QVBoxLayout(lines_host)
        lines_lay.setContentsMargins(0, 0, 0, 0)
        lines_lay.setSpacing(8)

        add_row = QHBoxLayout()
        add_row.setSpacing(8)
        product_items = []
        for p in self.products:
            sku = p.get('sku') or '—'
            unit = p.get('unit') or 'pcs'
            product_items.append((
                f"{p.get('name')}  ·  {sku}  ·  {unit}  ·  stock {_qty(p.get('stock'))}",
                p.get('id'),
            ))
        self._prod = SearchableSelect(placeholder='Search products', items=product_items)
        self._prod.setMinimumHeight(40)
        self._prod.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._prod.currentIndexChanged.connect(self._fill_cost)
        self._qty = QDoubleSpinBox()
        self._qty.setRange(0.0001, 999999)
        self._qty.setDecimals(4)
        self._qty.setSingleStep(0.01)
        self._qty.setValue(1)
        self._qty.setMinimumHeight(40)
        self._qty.setMinimumWidth(120)
        self._qty.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self._cost = QDoubleSpinBox()
        self._cost.setRange(0, 9999999)
        self._cost.setDecimals(2)
        self._cost.setMinimumHeight(40)
        self._cost.setMinimumWidth(130)
        self._cost.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self._cost.setPrefix('KES ')
        self._cost.setToolTip('Buying price for this delivery. It does not show older costs.')
        self._sell = QDoubleSpinBox()
        self._sell.setRange(0, 9999999)
        self._sell.setDecimals(2)
        self._sell.setMinimumHeight(40)
        self._sell.setMinimumWidth(130)
        self._sell.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self._sell.setPrefix('KES ')
        self._sell.setSpecialValueText('Normal')
        self._sell.setToolTip('Optional selling price for this batch only. Zero uses the normal product price.')
        sell_box = QWidget()
        sell_col = QVBoxLayout(sell_box)
        sell_col.setContentsMargins(0, 0, 0, 0)
        sell_col.setSpacing(2)
        sell_label = QLabel('Batch selling price')
        sell_label.setStyleSheet(f"color:{C['text2']};font-size:11px;font-weight:700;background:transparent;")
        sell_col.addWidget(sell_label)
        sell_col.addWidget(self._sell)
        cost_box = QWidget()
        cost_col = QVBoxLayout(cost_box)
        cost_col.setContentsMargins(0, 0, 0, 0)
        cost_col.setSpacing(2)
        cost_label = QLabel('Buying price')
        cost_label.setStyleSheet(f"color:{C['text2']};font-size:11px;font-weight:700;background:transparent;")
        cost_col.addWidget(cost_label)
        cost_col.addWidget(self._cost)
        self._ordered = QDoubleSpinBox()
        self._ordered.setRange(0, 999999)
        self._ordered.setDecimals(4)
        self._ordered.setSpecialValueText('—')
        self._ordered.setMinimumHeight(40)
        self._ordered.setMinimumWidth(110)
        self._ordered.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self._ordered.setToolTip('Ordered quantity. Leave at zero when this delivery is not tracking an order.')
        self._rejected = QDoubleSpinBox()
        self._rejected.setRange(0, 999999)
        self._rejected.setDecimals(4)
        self._rejected.setMinimumHeight(40)
        self._rejected.setMinimumWidth(110)
        self._rejected.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self._rejected.setToolTip('Damaged or rejected quantity. It is recorded and is not added to sellable stock.')
        self._free = QCheckBox('Free stock')
        self._free.setToolTip('Record a buying price of zero on purpose. Leave this off when the price is simply unknown.')
        self._excess = QCheckBox('Confirm extra quantity')
        self._excess.setToolTip('A manager confirms goods that arrived above the ordered quantity.')
        self._excess.setVisible(self._can_excess)
        add_btn = SecondaryBtn('Add product', 40)
        add_btn.clicked.connect(self._add_line)
        new_btn = SecondaryBtn('New product', 40)
        new_btn.setToolTip('Register a product that is not in the shop yet. It is saved with this delivery.')
        new_btn.clicked.connect(self._new_product)
        new_btn.setVisible(self._can_create)
        add_row.addWidget(self._prod, 1)
        add_row.addWidget(new_btn)
        add_row.addWidget(self._qty)
        add_row.addWidget(self._ordered)
        add_row.addWidget(self._rejected)
        if self._see_cost:
            add_row.addWidget(cost_box)
        if self._can_batch_price:
            add_row.addWidget(sell_box)
        add_row.addWidget(self._free)
        add_row.addWidget(self._excess)
        add_row.addWidget(add_btn)
        if not self._see_cost:
            self._free.setVisible(False)
        self._batch_code = QLineEdit()
        self._batch_code.setPlaceholderText('Supplier batch number, optional')
        self._batch_code.setMinimumHeight(40)
        self._made = QLineEdit()
        self._made.setPlaceholderText('Made YYYY-MM-DD')
        self._made.setMinimumHeight(40)
        self._expires = QLineEdit()
        self._expires.setPlaceholderText('Expires YYYY-MM-DD')
        self._expires.setMinimumHeight(40)
        batch_row = QHBoxLayout()
        batch_row.setSpacing(8)
        batch_row.addWidget(self._batch_code, 2)
        batch_row.addWidget(self._made, 1)
        batch_row.addWidget(self._expires, 1)
        lines_lay.addLayout(add_row)
        lines_lay.addLayout(batch_row)

        self._tbl = QTableWidget(0, 8)
        self._tbl.setHorizontalHeaderLabels([
            '#', 'Product', 'SKU', 'Unit', 'Qty received', 'Unit cost', 'Line total', '',
        ])
        header = self._tbl.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setStretchLastSection(False)
        for col, width in ((0, 44), (2, 110), (3, 80), (4, 130), (5, 140), (6, 120), (7, 120)):
            self._tbl.setColumnWidth(col, width)
        self._tbl.verticalHeader().setVisible(False)
        self._tbl.verticalHeader().setDefaultSectionSize(48)
        self._tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._tbl.setShowGrid(False)
        self._tbl.setMinimumHeight(140)
        lines_lay.addWidget(self._tbl, 1)
        self._splitter.addWidget(lines_host)
        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setSizes([240, 320])
        self._splitter.setStyleSheet(
            f"QSplitter::handle {{ background:{C['border']}; margin:2px 0; }}"
        )
        lay.addWidget(self._splitter, 1)

        self._total = QLabel('Delivery total  0.00')
        self._total.setStyleSheet(f"color:{C['text']}; font-size:16px; font-weight:800;")
        lay.addWidget(self._total)

        row = QHBoxLayout()
        manage = SecondaryBtn('Suppliers', 40)
        manage.clicked.connect(self._manage_suppliers)
        recent = SecondaryBtn('Recent deliveries', 40)
        recent.clicked.connect(self._show_recent)
        cancel = SecondaryBtn('Cancel', 40)
        cancel.clicked.connect(self.reject)
        go = PrimaryBtn('Save delivery', 44)
        go.clicked.connect(self._submit)
        row.addWidget(manage)
        row.addWidget(recent)
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(go)
        lay.addLayout(row)
        from desktop.utils.dialog_keys import wire_dialog_keys
        wire_dialog_keys(self, primary=go, cancel=cancel)
        apply_themed_dialog(self)
        self._fill_cost()

    def _supplier_items(self):
        return [
            (s.get('name') or f"Supplier {s.get('id')}", s.get('id'))
            for s in (self.api.get_suppliers() or [])
        ]

    def _reload_suppliers(self, select_id=None):
        self._sup.set_items(self._supplier_items())
        if select_id is not None:
            self._sup.set_value(select_id)

    def _new_supplier(self):
        dlg = _NewSupplierDialog(self)
        if dlg.exec_() != QDialog.Accepted:
            return
        name = dlg.supplier_name()
        if not name:
            return
        for label, sid in self._supplier_items():
            if label.strip().lower() == name.lower():
                self._reload_suppliers(sid)
                return
        res = self.api.create_supplier({'name': name, 'phone': dlg.supplier_phone()})
        if not (res and res.get('success')):
            QMessageBox.warning(self, 'Supplier', (res or {}).get('error', 'Could not add the supplier.'))
            return
        self._reload_suppliers(res.get('id'))

    def _manage_suppliers(self):
        current = self._sup.current_value()
        SuppliersDialog(self.api, self).exec_()
        self._reload_suppliers(current)

    def _product(self, pid):
        try:
            return self._by_id.get(int(pid))
        except (TypeError, ValueError):
            return None

    def _fill_cost(self):
        product = self._product(self._prod.current_value())
        if product is None:
            return
        from desktop.utils.security import client_actor, sees_product_cost
        if sees_product_cost(client_actor(self.api)):
            self._cost.setValue(float(product.get('cost_price') or 0))
        else:
            self._cost.setValue(0)

    def _new_product(self):
        if not self._can_create:
            QMessageBox.warning(
                self, 'Product',
                'You can receive stock, but you cannot register a new product.',
            )
            return
        dlg = NewDeliveryProductDialog(self)
        if dlg.exec_() != QDialog.Accepted:
            return
        spec = dlg.product_spec()
        name = spec['name']
        sku = spec['sku']
        barcode = spec['barcode']
        for product in self.products:
            existing_sku = str(product.get('sku') or '').strip()
            existing_barcode = str(product.get('barcode') or '').strip()
            if sku and existing_sku.lower() == sku.lower():
                QMessageBox.warning(
                    self, 'Product',
                    f"SKU {sku} already belongs to {product.get('name')}. Select that product instead.",
                )
                return
            if barcode and existing_barcode == barcode:
                QMessageBox.warning(
                    self, 'Product',
                    f"Barcode {barcode} already belongs to {product.get('name')}. Select that product instead.",
                )
                return
        for line in self._lines:
            staged = line.get('new_product') or {}
            if str(staged.get('name') or '').strip().lower() == name.lower():
                QMessageBox.warning(self, 'Already added', f'{name} is already on this delivery.')
                return
            if sku and str(staged.get('sku') or '').strip().lower() == sku.lower():
                QMessageBox.warning(self, 'Already added', f'SKU {sku} is already on this delivery.')
                return
        similar = []
        for product in self.products:
            existing = str(product.get('name') or '').strip()
            if not existing:
                continue
            left = existing.lower()
            right = name.lower()
            if left == right or right in left or left in right:
                similar.append(existing)
        if similar:
            answer = QMessageBox.question(
                self, 'Possible match',
                'These products look similar:\n\n'
                + '\n'.join(similar[:8])
                + '\n\nCreate a separate product anyway? Nothing is saved until you save the delivery.',
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
        from desktop.utils.quantities import QuantityError, parse_quantity
        try:
            qty = parse_quantity(self._qty.value(), spec['unit'], allow_zero=True)
        except QuantityError as exc:
            QMessageBox.warning(self, 'Quantity', str(exc))
            return
        if qty <= 0:
            QMessageBox.warning(self, 'Required', 'Enter a quantity greater than zero.')
            return
        explicit = bool(self._see_cost and self._free.isChecked())
        cost = round(float(self._cost.value()), 4) if self._see_cost else None
        if self._see_cost and not explicit and (cost is None or cost <= 0):
            QMessageBox.warning(
                self, 'Buying price',
                'Enter a buying price, or tick Free stock. A blank price is not saved as zero.',
            )
            return
        sell = round(float(self._sell.value()), 4) if self._can_batch_price else 0
        if sell <= 0:
            QMessageBox.warning(self, 'Selling price', f'Enter a selling price for {name}.')
            return
        line = {
            'product_id': None,
            'new_product': spec,
            'name': name,
            'sku': sku,
            'unit': spec['unit'],
            'quantity': qty,
            'rejected_qty': 0,
            'unit_cost': 0 if explicit else cost,
            'explicit_zero': explicit,
            'line_total': round(qty * (0 if explicit else float(cost or 0)), 2),
            'sell_price': sell,
        }
        code = self._batch_code.text().strip()
        expires = self._expires.text().strip()
        if code:
            line['batch_code'] = code[:40]
        if expires:
            line['expires_on'] = expires
        self._lines.append(line)
        self._batch_code.clear()
        self._expires.clear()
        self._free.setChecked(False)
        self._sell.setValue(0)
        self._refresh_table()

    def _add_line(self):
        pid = self._prod.current_value()
        if not pid:
            QMessageBox.warning(self, 'Required', 'Search and select a product.')
            return
        if any(line['product_id'] == int(pid) for line in self._lines):
            QMessageBox.warning(self, 'Already added', 'That product is already on this delivery. Edit its quantity in the list.')
            return
        product = self._product(pid) or {}
        from desktop.utils.quantities import QuantityError, parse_quantity
        unit = product.get('unit') or ''
        try:
            flag = product.get('allow_decimal_qty')
            qty = parse_quantity(self._qty.value(), unit, allow_zero=True, decimal_qty=flag)
            rejected = parse_quantity(self._rejected.value(), unit, allow_zero=True, decimal_qty=flag)
            ordered = parse_quantity(self._ordered.value(), unit, allow_zero=True, decimal_qty=flag)
        except QuantityError as exc:
            message = str(exc)
            if 'whole units' in message:
                message = f"'{product.get('name') or 'This product'}' is sold in whole units."
            QMessageBox.warning(self, 'Quantity', message)
            return
        explicit = bool(self._see_cost and self._free.isChecked())
        cost = round(float(self._cost.value()), 4) if self._see_cost else None
        if qty <= 0 and rejected <= 0:
            QMessageBox.warning(self, 'Required', 'Enter a quantity greater than zero, or a rejected quantity.')
            return
        if self._see_cost and not explicit and (cost is None or cost <= 0):
            QMessageBox.warning(
                self, 'Buying price',
                'Enter a buying price, or tick Free stock. A blank price is not saved as zero.',
            )
            return
        if ordered > 0 and qty + rejected - ordered > 0.00001 and not self._excess.isChecked():
            QMessageBox.warning(
                self, 'Extra quantity',
                'Received plus rejected is above the ordered quantity. Tick Confirm extra quantity, or reduce the line.',
            )
            return
        line = {
            'product_id': int(pid),
            'name': product.get('name') or 'Product',
            'sku': product.get('sku') or '',
            'unit': product.get('unit') or '',
            'allow_decimal_qty': flag,
            'quantity': qty,
            'rejected_qty': rejected,
            'unit_cost': 0 if explicit else cost,
            'explicit_zero': explicit,
            'line_total': round(qty * (0 if explicit else float(cost or 0)), 2),
        }
        if ordered > 0:
            line['ordered_qty'] = ordered
        if self._can_batch_price and float(self._sell.value()) > 0:
            line['sell_price'] = round(float(self._sell.value()), 4)
        code = self._batch_code.text().strip()
        made = self._made.text().strip()
        expires = self._expires.text().strip()
        for label, day in (('manufacturing date', made), ('expiry date', expires)):
            if day and (len(day) != 10 or day[4] != '-' or day[7] != '-'):
                QMessageBox.warning(self, 'Date', f'Enter the {label} as YYYY-MM-DD, or leave it blank.')
                return
        if code:
            line['batch_code'] = code[:40]
        if made:
            line['manufactured_on'] = made
        if expires:
            line['expires_on'] = expires
        if self._excess.isChecked():
            line['allow_excess'] = True
        self._lines.append(line)
        self._batch_code.clear()
        self._made.clear()
        self._expires.clear()
        self._rejected.setValue(0)
        self._ordered.setValue(0)
        self._free.setChecked(False)
        self._excess.setChecked(False)
        self._sell.setValue(0)
        self._refresh_table()

    def _remove_line(self, idx):
        if 0 <= idx < len(self._lines):
            self._lines.pop(idx)
            self._refresh_table()

    def _set_qty(self, idx, value):
        if not (0 <= idx < len(self._lines)):
            return
        line = self._lines[idx]
        from desktop.utils.quantities import QuantityError, parse_quantity
        try:
            qty = parse_quantity(value, line.get('unit'), decimal_qty=line.get('allow_decimal_qty'))
        except QuantityError as exc:
            message = str(exc)
            if 'whole units' in message:
                message = f"'{line.get('name') or 'This product'}' is sold in whole units."
            widget = self._tbl.cellWidget(idx, 4)
            if widget is not None:
                widget.blockSignals(True)
                widget.setValue(float(line['quantity']))
                widget.blockSignals(False)
            QMessageBox.warning(self, 'Quantity', message)
            return
        line['quantity'] = qty
        self._recalc(idx)

    def _set_cost(self, idx, value):
        if 0 <= idx < len(self._lines):
            self._lines[idx]['unit_cost'] = round(float(value), 4)
            self._recalc(idx)

    def _recalc(self, idx):
        line = self._lines[idx]
        line['line_total'] = round(line['quantity'] * float(line.get('unit_cost') or 0), 2)
        item = self._tbl.item(idx, 6)
        if item is not None:
            item.setText(_money(line['line_total']))
        self._paint_total()

    def _paint_total(self):
        goods = sum(line['line_total'] for line in self._lines)
        extra = round(float(self._extra.value()), 2) if hasattr(self, '_extra') else 0
        self._total.setText(
            f"Goods  {_money(goods)}    Additional  {_money(extra)}    Delivery total  {_money(round(goods + extra, 2))}"
        )

    def _refresh_table(self):
        self._tbl.setRowCount(0)
        for i, line in enumerate(self._lines):
            self._tbl.insertRow(i)
            number = QTableWidgetItem(str(i + 1))
            number.setTextAlignment(Qt.AlignCenter)
            self._tbl.setItem(i, 0, number)
            name = line['name']
            if line.get('new_product'):
                name = f"{name} · new"
            rejected = float(line.get('rejected_qty') or 0)
            ordered = line.get('ordered_qty')
            if rejected or ordered:
                extra = []
                if ordered:
                    extra.append(f"ordered {_qty(ordered)}")
                if rejected:
                    extra.append(f"rejected {_qty(rejected)}")
                name = f"{name} ({', '.join(extra)})"
            self._tbl.setItem(i, 1, QTableWidgetItem(name))
            self._tbl.setItem(i, 2, QTableWidgetItem(line.get('sku') or '—'))
            self._tbl.setItem(i, 3, QTableWidgetItem(line.get('unit') or '—'))
            qty = QDoubleSpinBox()
            qty.setRange(0.0001, 999999)
            qty.setDecimals(4)
            qty.setSingleStep(0.01)
            qty.setValue(float(line['quantity']))
            qty.setButtonSymbols(QDoubleSpinBox.NoButtons)
            qty.setMinimumHeight(36)
            qty.valueChanged.connect(lambda value, idx=i: self._set_qty(idx, value))
            self._tbl.setCellWidget(i, 4, qty)
            cost = QDoubleSpinBox()
            cost.setRange(0, 9999999)
            cost.setDecimals(2)
            cost.setValue(float(line.get('unit_cost') or 0))
            cost.setPrefix('KES ')
            cost.setButtonSymbols(QDoubleSpinBox.NoButtons)
            cost.setMinimumHeight(36)
            cost.valueChanged.connect(lambda value, idx=i: self._set_cost(idx, value))
            self._tbl.setCellWidget(i, 5, cost)
            total = QTableWidgetItem(_money(line['line_total']))
            total.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self._tbl.setItem(i, 6, total)
            remove = DangerBtn('Remove', 32)
            remove.setFixedSize(104, 34)
            remove.setStyleSheet(
                f"QPushButton{{background:{C['err']};color:#ffffff;border:none;"
                f"min-width:104px;max-width:104px;min-height:34px;max-height:34px;"
                f"padding:0;font-size:13px;font-weight:700;border-radius:8px;}}"
            )
            remove.clicked.connect(lambda _=False, idx=i: self._remove_line(idx))
            self._tbl.setCellWidget(i, 7, remove)
        self._paint_total()

    def _show_recent(self):
        rows = []
        if hasattr(self.api, 'list_stock_receipts'):
            rows = self.api.list_stock_receipts(20) or []
        dlg = QDialog(self)
        dlg.setWindowTitle('Recent deliveries')
        dlg.setMinimumSize(1080, 520)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(16, 16, 16, 16)
        table = QTableWidget(0, 6)
        table.setHorizontalHeaderLabels(['Receipt', 'Supplier', 'Total', 'Paid', 'Outstanding', 'Status'])
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        for col in (2, 3, 4, 5):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.verticalHeader().setVisible(False)
        table.setShowGrid(False)
        for i, row in enumerate(rows):
            table.insertRow(i)
            table.setItem(i, 0, QTableWidgetItem(str(row.get('receipt_number') or '')))
            table.setItem(i, 1, QTableWidgetItem(str(row.get('supplier_name') or '')))
            table.setItem(i, 2, QTableWidgetItem(_money(row.get('grand_total'))))
            table.setItem(i, 3, QTableWidgetItem(_money(row.get('amount_paid'))))
            status = row.get('payment_status') or row.get('status') or 'posted'
            outstanding = row.get('outstanding')
            if str(row.get('status') or '').lower() == 'reversed':
                status = 'VOIDED'
                outstanding = 0
            table.setItem(i, 4, QTableWidgetItem(_money(outstanding)))
            table.setItem(i, 5, QTableWidgetItem(str(status)))
            table.item(i, 0).setData(Qt.UserRole, row.get('id'))
        table.cellDoubleClicked.connect(lambda *_: open_selected())
        lay.addWidget(table, 1)

        def open_selected():
            current = table.currentRow()
            if current < 0:
                return
            receipt_id = table.item(current, 0).data(Qt.UserRole)
            full = self.api.get_stock_receipt(receipt_id) if hasattr(self.api, 'get_stock_receipt') else None
            if not full or full.get('error'):
                QMessageBox.warning(dlg, 'Delivery', (full or {}).get('error', 'Could not open that delivery.'))
                return
            DeliveryReceiptDialog(self.api, full, dlg).exec_()

        buttons = QHBoxLayout()
        open_btn = PrimaryBtn('Open', 40)
        open_btn.clicked.connect(open_selected)
        close = SecondaryBtn('Close', 40)
        close.clicked.connect(dlg.accept)
        buttons.addStretch(1)
        buttons.addWidget(open_btn)
        buttons.addWidget(close)
        lay.addLayout(buttons)
        apply_themed_dialog(dlg)
        dlg.exec_()

    def _submit(self):
        supplier_id = self._sup.current_value()
        if not supplier_id:
            QMessageBox.warning(self, 'Required', 'Select a supplier.')
            return
        if not self._lines:
            QMessageBox.warning(self, 'Required', 'Add at least one product.')
            return
        if not self._token:
            import uuid
            self._token = uuid.uuid4().hex
        res = self.api.receive_delivery(
            supplier_id,
            self._lines,
            reference=self._ref.text().strip(),
            notes=self._notes.text().strip(),
            client_token=self._token,
            payment_amount=float(self._paid.value()),
            payment_method=self._pay_method.text().strip() or 'cash',
            payment_reference=self._pay_ref.text().strip(),
            due_date=self._due.text().strip(),
            delivery_extra=float(self._extra.value()),
        )
        if not res or not res.get('success'):
            from desktop.utils.quiet_ui import action_fail
            action_fail(self, (res or {}).get('error', 'Receive failed.'))
            return
        if res.get('duplicate'):
            saved = f"{res.get('receipt_number')} was already saved. Stock was not added again."
            full = self.api.get_stock_receipt(res.get('receipt_id')) if res.get('receipt_id') else res
        else:
            saved = (
                f"{res.get('receipt_number')} · {len(res.get('lines') or self._lines)} products · {_money(res.get('grand_total'))}"
            )
            full = res
        if full and not full.get('error'):
            DeliveryReceiptDialog(self.api, full, self).exec_()
        from desktop.utils.quiet_ui import action_ok, stable_toast_host
        host = stable_toast_host(self.parent() or self)
        self.accept()
        action_ok(host, saved)


class DeliveryReceiptDialog(QDialog):
    def __init__(self, api, receipt: dict, parent=None):
        super().__init__(parent)
        self.api = api
        self.receipt = receipt or {}
        number = self.receipt.get('receipt_number') or 'Delivery'
        self.setWindowTitle(f"Stock delivery receipt {number}")
        self.setMinimumSize(980, 640)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)
        status = (self.receipt.get('status') or 'posted').replace('_', ' ')
        lay.addWidget(H2(f"STOCK DELIVERY / GOODS RECEIVED RECEIPT  {number}"))
        who = self.receipt.get('actor_display_name') or self.receipt.get('username') or ''
        if who:
            lay.addWidget(Body(f"Received by {who}", muted=True))
        supplier = self.receipt.get('supplier_name') or 'Supplier'
        reference = self.receipt.get('reference') or self.receipt.get('reference_note') or ''
        notes = self.receipt.get('notes') or ''
        lay.addWidget(Body(
            ' · '.join(bit for bit in (supplier, reference, status) if bit),
            muted=True,
        ))
        if notes:
            lay.addWidget(Body(notes, muted=True))

        lines = self.receipt.get('lines') or []
        table = QTableWidget(len(lines), 7)
        table.setHorizontalHeaderLabels([
            '#', 'Product', 'Qty', 'Unit cost', 'Line total', 'Before', 'After',
        ])
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setShowGrid(False)
        table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        table.setMinimumHeight(180)
        for i, line in enumerate(lines):
            table.setItem(i, 0, QTableWidgetItem(str(i + 1)))
            product_label = str(line.get('product_name') or line.get('name') or '')
            extras = []
            if line.get('batch_code'):
                extras.append(f"batch {line.get('batch_code')}")
            if line.get('expires_on'):
                extras.append(f"expires {line.get('expires_on')}")
            if line.get('sell_price') not in (None, ''):
                extras.append(f"sell {_money(line.get('sell_price'))}")
            if extras:
                product_label = f"{product_label} ({', '.join(extras)})"
            table.setItem(i, 1, QTableWidgetItem(product_label))
            qty_text = _qty(line.get('quantity'))
            returned = float(line.get('returned_qty') or 0)
            rejected = float(line.get('rejected_qty') or 0)
            ordered = line.get('ordered_qty')
            if ordered not in (None, ''):
                qty_text = f"{qty_text} received · ordered {_qty(ordered)}"
            if rejected:
                qty_text = f"{qty_text} · rejected {_qty(rejected)} not stocked"
            if returned:
                qty_text = f"{qty_text} · returned {_qty(returned)}"
            table.setItem(i, 2, QTableWidgetItem(qty_text))
            table.setItem(i, 3, QTableWidgetItem(_money(line.get('unit_cost'))))
            table.setItem(i, 4, QTableWidgetItem(_money(line.get('line_total'))))
            before = line.get('old_stock')
            after = line.get('new_stock')
            table.setItem(i, 5, QTableWidgetItem('—' if before is None else _qty(before)))
            table.setItem(i, 6, QTableWidgetItem('—' if after is None else _qty(after)))
        reversed_delivery = str(self.receipt.get('status') or '').lower() == 'reversed'
        paid = _money(self.receipt.get('amount_paid'))
        outstanding = '0.00' if reversed_delivery else _money(self.receipt.get('outstanding'))
        pay_status = 'VOIDED' if reversed_delivery else (self.receipt.get('payment_status') or 'UNPAID')
        total = QLabel(
            f"Invoice {_money(self.receipt.get('grand_total'))}    "
            f"Paid {paid}    Outstanding {outstanding}    {pay_status}"
        )
        total.setStyleSheet(f"color:{C['text']}; font-size:16px; font-weight:800;")
        total.setWordWrap(True)
        lay.addWidget(total)
        payments = self.receipt.get('payments') or []
        if payments:
            bits = []
            for payment in payments:
                bits.append(
                    f"{payment.get('payment_number') or 'Payment'}  "
                    f"{_money(payment.get('allocated') or payment.get('amount'))}  "
                    f"{payment.get('method') or ''}  {payment.get('reference') or ''}"
                )
            lay.addWidget(Body('Payments: ' + ' · '.join(bits), muted=True))
        from desktop.utils.security import client_actor, has_permission
        held = client_actor(self.api)
        admin = has_permission(held, 'supplier.manage')
        can_pay = has_permission(held, 'supplier.pay')
        can_request = has_permission(held, 'supplier.request') and not admin
        open_receipt = self.receipt.get('status') != 'reversed'
        row = QHBoxLayout()
        if can_pay and pay_status not in ('PAID', 'VOIDED') and open_receipt:
            pay = PrimaryBtn('Record payment', 40)
            pay.clicked.connect(self._pay)
            row.addWidget(pay)
        if admin and open_receipt:
            edit = SecondaryBtn('Edit details', 40)
            edit.clicked.connect(self._edit)
            back = SecondaryBtn('Backdate', 40)
            back.clicked.connect(self._backdate)
            send_back = SecondaryBtn('Return', 40)
            send_back.clicked.connect(self._return_line)
            void = DangerBtn('Void', 40)
            void.clicked.connect(self._void)
            row.addWidget(edit)
            row.addWidget(back)
            row.addWidget(send_back)
            row.addWidget(void)
        elif can_request and open_receipt:
            ask_date = SecondaryBtn('Request backdate', 40)
            ask_date.clicked.connect(self._ask_backdate)
            ask_void = SecondaryBtn('Request void', 40)
            ask_void.clicked.connect(self._ask_void)
            row.addWidget(ask_date)
            row.addWidget(ask_void)
        preview = SecondaryBtn('Print / preview', 40)
        preview.clicked.connect(self._preview)
        row.addWidget(preview)
        row.addStretch(1)
        close = SecondaryBtn('Close', 40)
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)
        lay.addWidget(table, 1)
        apply_themed_dialog(self)

    def _preview(self):
        from printing.sheet import goods_received_lines
        from desktop.utils.security import client_actor, sees_product_cost
        show_cost = sees_product_cost(client_actor(self.api))
        text = "\n".join(goods_received_lines(self.receipt, 48, show_cost=show_cost))
        printed = False
        message = "No receipt printer is connected. The goods received note is saved and shown here."
        try:
            from printing.printer_engine import print_document_bytes
            outcome = print_document_bytes(
                {}, text.encode("utf-8"),
                label=str(self.receipt.get("receipt_number") or "GRN"),
                text=text,
            )
            printed = bool(outcome.get("printed"))
            message = outcome.get("message") or message
        except Exception:
            printed = False
        dialog = QDialog(self)
        dialog.setWindowTitle("Stock delivery receipt")
        dialog.resize(520, 680)
        layout = QVBoxLayout(dialog)
        note = QLabel("Sent to the printer." if printed else message)
        note.setWordWrap(True)
        layout.addWidget(note)
        view = QTextEdit()
        view.setReadOnly(True)
        view.setPlainText(text)
        layout.addWidget(view, 1)
        close = SecondaryBtn("Close", 40)
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, 0, Qt.AlignRight)
        apply_themed_dialog(dialog)
        dialog.exec_()

    def _reload(self):
        fresh = self.api.get_stock_receipt(self.receipt.get('id'))
        if fresh and not fresh.get('error'):
            self.receipt = fresh
            QMessageBox.information(self, 'Delivery', 'Saved. Open the delivery again to see the updated receipt.')
            self.accept()

    def _pay(self):
        from desktop.dialogs.supplier_payment_dialog import prompt_supplier_payment
        if str(self.receipt.get('status') or '').lower() == 'reversed':
            QMessageBox.warning(self, 'Payment', 'A voided delivery cannot be paid.')
            return
        chosen = prompt_supplier_payment(
            self,
            supplier_name=str(self.receipt.get('supplier_name') or 'Supplier'),
            outstanding=float(self.receipt.get('outstanding') or 0),
        )
        if not chosen:
            return
        amount = chosen['amount']
        receipt_id = self.receipt.get('id') or self.receipt.get('receipt_id')
        if not receipt_id:
            QMessageBox.warning(self, 'Payment', 'This delivery has no invoice to allocate the payment to.')
            return
        owed = float(self.receipt.get('outstanding') or self.receipt.get('grand_total') or 0)
        res = self.api.record_supplier_payment(
            self.receipt.get('supplier_id'), amount,
            method=chosen['method'], reference=chosen['reference'],
            mode='manual', allow_overpay=bool(chosen.get('allow_overpay')),
            allocations=[{'receipt_id': int(receipt_id), 'amount': min(amount, owed)}],
        )
        if not res or not res.get('success'):
            QMessageBox.warning(self, 'Payment', (res or {}).get('error', 'Could not record the payment.'))
            return
        self._reload()

    def _edit(self):
        from PyQt5.QtWidgets import QInputDialog
        reference, ok = QInputDialog.getText(
            self, 'Edit delivery', 'Supplier invoice reference',
            text=str(self.receipt.get('reference_note') or self.receipt.get('reference') or ''),
        )
        if not ok:
            return
        res = self.api.update_stock_receipt_header(self.receipt.get('id'), reference=reference)
        from desktop.utils.quiet_ui import action_fail, action_ok
        if not res or not res.get('success'):
            action_fail(self, (res or {}).get('error', 'Could not edit the delivery.'))
            return
        from desktop.utils.quiet_ui import stable_toast_host
        host = stable_toast_host(self.parent() or self)
        self._reload()
        action_ok(host, res.get('message') or 'Delivery details saved.')

    def _backdate(self):
        from PyQt5.QtWidgets import QInputDialog
        day, ok = QInputDialog.getText(self, 'Backdate', 'Effective delivery date (YYYY-MM-DD)')
        if not ok or not day.strip():
            return
        reason, ok = QInputDialog.getText(self, 'Backdate', 'Reason')
        if not ok or not reason.strip():
            return
        res = self.api.backdate_stock_receipt(self.receipt.get('id'), day.strip(), reason.strip())
        if not res or not res.get('success'):
            QMessageBox.warning(self, 'Backdate', (res or {}).get('error', 'Could not backdate the delivery.'))
            return
        self._reload()

    def _void(self):
        from PyQt5.QtWidgets import QInputDialog, QLineEdit, QMessageBox
        number = self.receipt.get('receipt_number') or 'this delivery'
        confirm = QMessageBox.question(
            self, 'Void this delivery?',
            f'Void {number}? Stock, the supplier balance, and the journal entry are reversed.',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if confirm != QMessageBox.Yes:
            return
        reason, ok = QInputDialog.getText(self, 'Void delivery', 'Reason')
        if not ok or not reason.strip():
            return
        pin, ok = QInputDialog.getText(
            self, 'Void delivery', 'Super Admin PIN', QLineEdit.Password,
        )
        if not ok or not str(pin or '').strip():
            return
        res = self.api.reverse_stock_receipt(self.receipt.get('id'), reason=reason.strip(), pin=pin)
        if not res or not res.get('success'):
            QMessageBox.warning(self, 'Void', (res or {}).get('error', 'Could not void the delivery.'))
            return
        self._reload()

    def _ask_backdate(self):
        from PyQt5.QtWidgets import QInputDialog
        day, ok = QInputDialog.getText(self, 'Request backdate', 'Requested date (YYYY-MM-DD)')
        if not ok or not day.strip():
            return
        reason, ok = QInputDialog.getText(self, 'Request backdate', 'Reason')
        if not ok or not reason.strip():
            return
        res = self.api.request_delivery_action(self.receipt.get('id'), 'backdate', reason.strip(), day.strip())
        if not res or not res.get('success'):
            QMessageBox.warning(self, 'Request', (res or {}).get('error', 'Could not send the request.'))
            return
        QMessageBox.information(self, 'Request', 'Backdate request sent. The date stays until an admin approves it.')

    def _ask_void(self):
        from PyQt5.QtWidgets import QInputDialog
        reason, ok = QInputDialog.getText(self, 'Request void', 'Reason')
        if not ok or not reason.strip():
            return
        res = self.api.request_delivery_action(self.receipt.get('id'), 'void', reason.strip())
        from desktop.utils.quiet_ui import action_fail, action_ok
        if not res or not res.get('success'):
            action_fail(self, (res or {}).get('error', 'Could not send the request.'))
            return
        action_ok(self, 'Void request sent. Nothing is reversed until an admin approves it.')

    def _return_line(self):
        from PyQt5.QtWidgets import QInputDialog
        choices = []
        lines = []
        for line in self.receipt.get('lines') or []:
            left = float(line.get('quantity') or 0) - float(line.get('returned_qty') or 0)
            if left <= 0.0001:
                continue
            lines.append(line)
            choices.append(f"{line.get('product_name') or 'Product'}  ·  {left:g} still here")
        if not choices:
            QMessageBox.information(self, 'Return', 'Nothing on this delivery is left to return.')
            return
        choice, ok = QInputDialog.getItem(self, 'Return to supplier', 'Product', choices, 0, False)
        if not ok:
            return
        line = lines[choices.index(choice)]
        left = float(line.get('quantity') or 0) - float(line.get('returned_qty') or 0)
        qty, ok = QInputDialog.getDouble(
            self, 'Return to supplier', 'Quantity to return', left, 0.0001, left, 4,
        )
        if not ok or qty <= 0:
            return
        reason, ok = QInputDialog.getText(self, 'Return to supplier', 'Reason')
        if not ok:
            return
        pin = ''
        if (getattr(self.api, '_role', '') or '').lower() != 'superadmin':
            pin, ok = QInputDialog.getText(self, 'Return to supplier', 'Super-Admin PIN', QLineEdit.Password)
            if not ok:
                return
        res = self.api.return_receipt_line(
            self.receipt.get('id'), line.get('product_id'), qty,
            reason=(reason or '').strip() or 'Returned to supplier', pin=pin,
        )
        if not res or not res.get('success'):
            QMessageBox.warning(self, 'Return', (res or {}).get('error', 'Could not return that stock.'))
            return
        self._reload()
