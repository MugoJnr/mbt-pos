"""Admin PIN or Request prompt for the Main Till (3.1.113).

Shown when an activity is set to Admin PIN or Request and nothing has run or
been queued yet. The person enters a Super Admin PIN to run it now, or sends
it to Requests for approval.
"""
from PyQt5.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)


class PinOrRequestDialog(QDialog):
    PIN = 'pin'
    QUEUE = 'queue'

    def __init__(self, parent=None, message='', pin_error=''):
        super().__init__(parent)
        self.setWindowTitle('Admin PIN or Request')
        self.setMinimumWidth(420)
        try:
            from desktop.utils.theme import apply_themed_dialog
            apply_themed_dialog(self)
        except Exception:
            pass
        self.choice = None
        lay = QVBoxLayout(self)
        text = QLabel(message or 'Enter a Super Admin PIN to do this now, or send it to Requests for approval.')
        text.setWordWrap(True)
        lay.addWidget(text)
        self.error = QLabel(pin_error or '')
        self.error.setWordWrap(True)
        self.error.setStyleSheet('color:#e05252;')
        self.error.setVisible(bool(pin_error))
        lay.addWidget(self.error)
        self.username = QLineEdit()
        self.username.setPlaceholderText('Super Admin username')
        self.pin = QLineEdit()
        self.pin.setPlaceholderText('Super Admin PIN')
        self.pin.setEchoMode(QLineEdit.Password)
        lay.addWidget(self.username)
        lay.addWidget(self.pin)
        row = QHBoxLayout()
        self.cancel_btn = QPushButton('Cancel')
        self.queue_btn = QPushButton('Send to Requests')
        self.pin_btn = QPushButton('Enter Super Admin PIN')
        self.pin_btn.setDefault(True)
        row.addWidget(self.cancel_btn)
        row.addStretch(1)
        row.addWidget(self.queue_btn)
        row.addWidget(self.pin_btn)
        lay.addLayout(row)
        note = QLabel('A wrong PIN is refused. Nothing goes to Requests unless you choose Send to Requests.')
        note.setWordWrap(True)
        lay.addWidget(note)
        self.cancel_btn.clicked.connect(self.reject)
        self.queue_btn.clicked.connect(self._queue)
        self.pin_btn.clicked.connect(self._use_pin)

    def _queue(self):
        self.choice = {'queue': True}
        self.accept()

    def _use_pin(self):
        pin = self.pin.text().strip()
        if not pin:
            self.error.setText('Enter the Super Admin PIN, or choose Send to Requests.')
            self.error.setVisible(True)
            return
        self.choice = {'pin': pin, 'pin_username': self.username.text().strip()}
        self.accept()


def till_choice_prompt(info: dict):
    """Ask on the till. Returns {'pin', 'pin_username'}, {'queue': True}, or None."""
    app = QApplication.instance()
    if app is None:
        return None
    try:
        from PyQt5.QtCore import QThread
        if QThread.currentThread() is not app.thread():
            return None
    except Exception:
        return None
    dialog = PinOrRequestDialog(
        app.activeWindow(), (info or {}).get('error') or '', (info or {}).get('pin_error') or '',
    )
    if dialog.exec_() != QDialog.Accepted:
        return None
    return dialog.choice
