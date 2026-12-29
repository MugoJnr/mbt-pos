"""Admin bulk price and product editor for the Main Till."""
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QHeaderView, QLineEdit, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from desktop.utils.theme import apply_themed_dialog


class BulkProductsDialog(QDialog):
    def __init__(self, api, user, parent=None):
        super().__init__(parent)
        self.api = api
        self.user = user
        self.setWindowTitle('Bulk Price & Product Editor')
        self.resize(980, 620)
        apply_themed_dialog(self)
        root = QVBoxLayout(self)
        filters = QHBoxLayout()
        self.kind = QComboBox()
        for value, label in (
            ('', 'All products'),
            ('missing_price', 'Missing selling price'),
            ('missing_cost', 'Missing buying price'),
            ('negative_margin', 'Negative margin'),
            ('low_stock', 'Low stock'),
            ('zero_stock', 'Zero stock'),
        ):
            self.kind.addItem(label, value)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Search name, SKU, barcode')
        reload_btn = QPushButton('Refresh')
        reload_btn.clicked.connect(self.reload)
        filters.addWidget(self.kind)
        filters.addWidget(self.search, 1)
        filters.addWidget(reload_btn)
        root.addLayout(filters)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ['Product', 'Buying', 'Selling', 'Margin %', 'Reorder', 'Stock', 'Active', 'Warnings']
        )
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        root.addWidget(self.table, 1)
        actions = QHBoxLayout()
        save = QPushButton('Save changes')
        save.clicked.connect(self.save)
        archive = QPushButton('Archive selected')
        archive.clicked.connect(lambda: self._set_active(False))
        restore = QPushButton('Reactivate selected')
        restore.clicked.connect(lambda: self._set_active(True))
        export = QPushButton('Export CSV')
        export.clicked.connect(self.export_csv)
        close = QPushButton('Close')
        close.clicked.connect(self.accept)
        for btn in (save, archive, restore, export, close):
            actions.addWidget(btn)
        root.addLayout(actions)
        self.kind.currentIndexChanged.connect(self.reload)
        self.search.returnPressed.connect(self.reload)
        self.reload()

    def reload(self):
        result = self.api.bulk_list_products({
            'filter': self.kind.currentData() or '',
            'q': self.search.text().strip(),
            'include_archived': '1',
        })
        if result.get('error'):
            QMessageBox.warning(self, 'Bulk prices', result['error'])
            return
        rows = result.get('products') or []
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            name = QTableWidgetItem(f"{row.get('name')} ({row.get('sku') or row.get('id')})")
            name.setData(32, int(row['id']))
            self.table.setItem(i, 0, name)
            self.table.setItem(i, 1, QTableWidgetItem(str(row.get('cost_price') or 0)))
            self.table.setItem(i, 2, QTableWidgetItem(str(row.get('price') or 0)))
            margin = row.get('margin_percent')
            self.table.setItem(i, 3, QTableWidgetItem('' if margin is None else str(margin)))
            self.table.setItem(i, 4, QTableWidgetItem(str(row.get('min_stock') or 0)))
            stock = QTableWidgetItem(str(row.get('stock') or 0))
            stock.setFlags(stock.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(i, 5, stock)
            self.table.setItem(i, 6, QTableWidgetItem('1' if int(row.get('is_active') or 0) else '0'))
            self.table.setItem(i, 7, QTableWidgetItem('; '.join(row.get('warnings') or [])))

    def save(self):
        items = []
        for i in range(self.table.rowCount()):
            pid = self.table.item(i, 0).data(32)
            items.append({
                'id': pid,
                'cost_price': self.table.item(i, 1).text(),
                'price': self.table.item(i, 2).text(),
                'min_stock': self.table.item(i, 4).text(),
                'is_active': self.table.item(i, 6).text(),
            })
        result = self.api.bulk_update_products(items)
        if result.get('error'):
            from desktop.utils.quiet_ui import action_fail
            action_fail(self, result['error'])
            return
        from desktop.utils.quiet_ui import action_ok
        action_ok(self, f"Saved {result.get('updated') or 0} product(s).")
        self.reload()

    def _selected_ids(self):
        ids = []
        for idx in self.table.selectionModel().selectedRows():
            ids.append(self.table.item(idx.row(), 0).data(32))
        return ids

    def _set_active(self, active: bool):
        ids = self._selected_ids()
        if not ids:
            QMessageBox.information(self, 'Bulk prices', 'Select one or more products first.')
            return
        result = self.api.bulk_update_products(
            [{'id': pid, 'is_active': 1 if active else 0} for pid in ids]
        )
        if result.get('error'):
            from desktop.utils.quiet_ui import action_fail
            action_fail(self, result['error'])
            return
        from desktop.utils.quiet_ui import action_ok
        action_ok(self, 'Products updated.')
        self.reload()

    def export_csv(self):
        from backend.bulk_products import export_csv
        from desktop.utils.api_client import _db
        db = _db()
        try:
            text = export_csv(db, {'include_archived': '1'})
        finally:
            db.close()
        from PyQt5.QtWidgets import QFileDialog
        path, _ = QFileDialog.getSaveFileName(self, 'Export CSV', 'mbt-products.csv', 'CSV (*.csv)')
        if not path:
            return
        with open(path, 'w', encoding='utf-8', newline='') as handle:
            handle.write(text)
