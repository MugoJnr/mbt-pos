"""
MBT POS ? Main Application Entry Point
MugoByte Technologies | mugobyte.com

All services run as internal threads ? no terminal or CMD windows.
"""
import sys
import os
import threading
import time
import tempfile
import logging
from datetime import datetime

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# Path setup (single source: mbt_paths)
from mbt_paths import get_project_root, get_db_path, ensure_data_dirs

if getattr(sys, 'frozen', False):
    BUNDLE_DIR = sys._MEIPASS
    BASE_DIR   = os.path.join(BUNDLE_DIR, 'desktop')
else:
    BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
    BUNDLE_DIR = os.path.dirname(BASE_DIR)

PROJECT_ROOT = ensure_data_dirs(get_project_root())
ASSETS_DIR   = os.path.join(BUNDLE_DIR, 'assets')
LOGS_DIR     = os.path.join(PROJECT_ROOT, 'logs')
os.makedirs(LOGS_DIR, exist_ok=True)

for p in (BUNDLE_DIR, PROJECT_ROOT):
    if p and p not in sys.path:
        sys.path.insert(0, p)

logging.basicConfig(
    filename=os.path.join(LOGS_DIR, 'app.log'),
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
)
log = logging.getLogger('main')
log.info('MBT POS data root: %s', PROJECT_ROOT)
log.info('MBT POS database: %s', get_db_path())

# Update this tag whenever shipping visual/runtime patches.
APP_BUILD_TAG = "RC-2026-12-29-v3.1.125"
APP_VERSION   = "3.1.125"   # must match version.json; RC tag may add a prerelease suffix


def install_crash_handler():
    """Log unhandled errors and show a dialog instead of silent exit."""
    import traceback

    def _hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        msg = ''.join(traceback.format_exception(exc_type, exc, tb))
        log.error('Unhandled exception:\n%s', msg)
        # Prefer non-modal status when MainWindow exists (avoid cashier surprise OK)
        try:
            app = QApplication.instance()
            win = None
            if app:
                for w in app.topLevelWidgets():
                    if w.__class__.__name__ == 'MainWindow' and w.isVisible():
                        win = w
                        break
            if win is not None and hasattr(win, '_set_status'):
                win._set_status(f'Error: {exc}'[:120])
                return
            if app:
                QMessageBox.critical(
                    None, 'MBT POS - Unexpected Error',
                    'Something went wrong.\n\n'
                    f'{exc}\n\n'
                    'The app will keep running. Details were written to the log file.')
        except Exception:
            pass

    sys.excepthook = _hook


from PyQt5.QtWidgets import *
from PyQt5.QtCore    import *
from PyQt5.QtGui     import *

from desktop.utils.api_client       import APIClient
from desktop.utils.responsive import (
    install_screen_fit, refresh_when_visible, seconds_since_user_input,
)
from desktop.utils.theme            import (
    MBT_STYLESHEET, C, ThemeManager, is_light_mode, ensure_fonts, qss_alpha,
    PADDING, RADIUS,
)
from desktop.utils.splash           import SplashScreen
from desktop.wizard.setup_wizard    import SetupWizard, needs_wizard, reset_wizard
from desktop.tabs.dashboard_tab     import DashboardTab
from desktop.tabs.sales_tab         import SalesTab
from desktop.tabs.inventory_tab     import InventoryTab
from desktop.tabs.consumption_tab   import ConsumptionTab
from desktop.tabs.receipts_tab      import ReceiptsTab
from desktop.tabs.debt_tab          import DebtTab
from desktop.tabs.finance_tab       import FinanceTab, AccountingTab
from desktop.tabs.reports_tab       import ReportsTab
from desktop.tabs.notes_tab         import NotesTab
from desktop.tabs.admin_tab         import AdminTab
from desktop.tabs.settings_tab      import SettingsTab
from desktop.tabs.diagnostics_tab   import DiagnosticsTab
from desktop.tabs.ai_ops_tab        import AiOpsTab
from desktop.tabs.license_tab       import LicenseTab
from desktop.tabs.security_tab      import SecurityTab

BACKEND_URL  = "http://127.0.0.1:5050"
_main_window = None   # global ref ? prevents GC
_web_svc     = None   # embedded Flask dashboard (app lifetime)


# ?? Icon / logo loaders ????????????????????????????????????????????????????????
def _load_icon() -> QIcon:
    # Prefer multi-size ICO, then transparent PNG icons (no black/white plate)
    for name in ('mbt_icon.ico', 'mbt_icon.png', 'mbt_icon_256.png', 'mbt_icon_64.png'):
        p = os.path.join(ASSETS_DIR, name)
        if os.path.exists(p):
            return QIcon(p)
    return QIcon()


def _load_logo_pixmap(max_w: int = 280, max_h: int = 140) -> QPixmap:
    """HD monitor logo with transparent background (exact brand mark)."""
    for name in ('mbt_logo_hd.png', 'mbt_icon_256.png', 'mbt_icon.png'):
        p = os.path.join(ASSETS_DIR, name)
        if not os.path.exists(p):
            continue
        pm = QPixmap(p)
        if pm.isNull():
            continue
        return pm.scaled(max_w, max_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return QPixmap()


def _make_logo_label(max_w: int = 280, max_h: int = 140) -> QLabel:
    lbl = QLabel()
    lbl.setAlignment(Qt.AlignCenter)
    lbl.setStyleSheet("background:transparent; border:none;")
    pm = _load_logo_pixmap(max_w, max_h)
    if not pm.isNull():
        lbl.setPixmap(pm)
    else:
        lbl.setText("MBT")
        lbl.setObjectName("logoText")
    return lbl


def _login_screen_height() -> int:
    """Usable height of the screen the sign-in window opens on (0 if unknown)."""
    try:
        screen = QApplication.primaryScreen()
        if screen is not None:
            return int(screen.availableGeometry().height())
    except Exception:
        pass
    return 0


def _screen_for_widget(widget=None):
    """Screen the window is on, so sidebar width clamps to that monitor."""
    try:
        if widget is not None:
            screen = widget.screen()
            if screen is not None:
                return screen
    except Exception:
        pass
    try:
        return QApplication.primaryScreen()
    except Exception:
        return None


# ?? Signals ????????????????????????????????????????????????????????????????????
class AppSignals(QObject):
    connection_changed = pyqtSignal(bool)
    sync_status        = pyqtSignal(str)
    update_available   = pyqtSignal(str, str)   # version, notes
    update_ready       = pyqtSignal(str, str)   # installer_path, version
    force_update       = pyqtSignal(str, str)   # version, reason


# ?? Login Dialog ???????????????????????????????????????????????????????????????
class LoginDialog(QDialog):
    def __init__(self, api: APIClient, icon: QIcon):
        super().__init__()
        self.api       = api
        self.user_data = None
        self.setWindowTitle("MBT POS")
        self.setWindowIcon(icon)
        # 630 px tall does not fit a 600 px screen, or a 768 px laptop at 150%
        # scaling (about 512 px). On a short screen the banner and spacing shrink.
        avail_h = _login_screen_height()
        self._compact = 0 < avail_h < 700
        self.setFixedSize(460, 630 if not self._compact else max(440, min(630, avail_h - 48)))
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint)
        # Inherit live QApplication ThemeManager sheet ? do NOT freeze a copy
        # (stale DARK QSS on the dialog caused light-mode hybrid on login).
        self.setStyleSheet('')
        self._build()

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Brand banner ? gradient wash + crisp logo
        banner = QWidget()
        banner.setObjectName("loginBrand")
        banner.setFixedHeight(120 if self._compact else 200)
        banner.setStyleSheet(
            f"QWidget#loginBrand {{"
            f"background: qlineargradient(x1:0,y1:0,x2:1,y2:1,"
            f"stop:0 {C['app']}, stop:0.45 {C['card']}, stop:1 {C['surface']});"
            f"border-bottom: 2px solid {C['gold']};"
            f"}}"
        )
        bl = QVBoxLayout(banner)
        bl.setAlignment(Qt.AlignCenter)
        bl.setContentsMargins(24, 8 if self._compact else 18, 24, 8 if self._compact else 14)
        bl.setSpacing(2 if self._compact else 4)

        logo = _make_logo_label(*((200, 70) if self._compact else (280, 130)))
        brand = QLabel("MugoByte Technologies")
        brand.setObjectName("loginSubtitle")
        brand.setAlignment(Qt.AlignCenter)
        brand.setStyleSheet(
            f"color:{C['gold']}; font-size:13px; font-weight:700; "
            f"letter-spacing:1.5px; background:transparent;")
        tag = QLabel("Modern retail checkout")
        tag.setAlignment(Qt.AlignCenter)
        tag.setStyleSheet(
            f"color:{C['text2']}; font-size:11px; font-weight:500; "
            f"background:transparent;")
        bl.addWidget(logo)
        bl.addWidget(brand)
        bl.addWidget(tag)
        root.addWidget(banner)

        # Form card
        form = QWidget()
        form.setObjectName("loginForm")
        form.setStyleSheet(f"QWidget#loginForm {{ background:{C['surface']}; }}")
        fl = QVBoxLayout(form)
        fl.setContentsMargins(40, 12 if self._compact else 28, 40, 12 if self._compact else 28)
        fl.setSpacing(8 if self._compact else 14)

        self._msg = QLabel("Sign in to continue")
        self._msg.setObjectName("loginStatus")
        self._msg.setAlignment(Qt.AlignCenter)
        self._msg.setWordWrap(True)
        self._msg.setStyleSheet(
            f"color:{C['text2']}; font-size:14px; font-weight:600; background:transparent;")

        field_ss = (
            f"QLineEdit#loginInput {{"
            f" background:{C['input']}; color:{C['text']};"
            f" border:1.5px solid {C['border2']}; border-radius:12px;"
            f" padding:10px 14px; font-size:15px; font-weight:600; }}"
            f"QLineEdit#loginInput:focus {{"
            f" border-color:{C['gold']}; background:{C['card']}; }}"
        )

        self._u = QLineEdit(); self._u.setObjectName("loginInput")
        self._u.setPlaceholderText("Username")
        self._u.setMinimumHeight(50)
        self._u.setStyleSheet(field_ss)

        self._p = QLineEdit(); self._p.setObjectName("loginInput")
        self._p.setPlaceholderText("Password")
        self._p.setEchoMode(QLineEdit.Password)
        self._p.setMinimumHeight(50)
        self._p.setStyleSheet(field_ss)
        self._p.returnPressed.connect(self._login)
        self._u.returnPressed.connect(self._p.setFocus)

        self._eye = QPushButton("Show")
        self._eye.setObjectName("loginEyeBtn")
        self._eye.setFixedSize(64, 50)
        self._eye.setCursor(Qt.PointingHandCursor)
        self._eye.setToolTip("Show / hide password")
        self._eye.setCheckable(True)
        self._eye.toggled.connect(self._toggle_password)
        self._eye.setStyleSheet(
            f"QPushButton#loginEyeBtn {{ background:{C['card2']}; color:{C['text2']};"
            f" border:1.5px solid {C['border2']}; border-radius:12px;"
            f" font-size:13px; font-weight:700; }}"
            f"QPushButton#loginEyeBtn:hover {{ color:{C['gold']}; border-color:{C['gold']}; }}"
            f"QPushButton#loginEyeBtn:checked {{ color:{C['gold']}; border-color:{C['gold']}; }}")

        pw_row = QHBoxLayout(); pw_row.setSpacing(10); pw_row.setContentsMargins(0, 0, 0, 0)
        pw_row.addWidget(self._p, 1)
        pw_row.addWidget(self._eye)

        self._btn = QPushButton("SIGN IN")
        self._btn.setObjectName("loginBtn")
        self._btn.setFixedHeight(54)
        self._btn.setMinimumWidth(200)
        self._btn.setCursor(Qt.PointingHandCursor)
        self._btn.clicked.connect(self._login)
        gold_fg = C.get('gold_fg', '#0A0F1A')
        self._btn.setStyleSheet(
            f"QPushButton#loginBtn {{ background:{C['gold']}; color:{gold_fg};"
            f" border:none; border-radius:14px; font-size:16px; font-weight:800;"
            f" letter-spacing:1.5px; padding:12px; min-height:50px; }}"
            f"QPushButton#loginBtn:hover {{ background:{C['gold_lt']}; color:{gold_fg}; }}"
            f"QPushButton#loginBtn:pressed {{ background:{C['gold_dk']}; color:{gold_fg}; }}"
            f"QPushButton#loginBtn:disabled {{ background:{C['border2']}; color:{C['muted']}; }}")

        foot = QLabel(f"Powered by MugoByte  \u00b7  mugobyte.com  \u00b7  v{APP_VERSION}")
        foot.setObjectName("loginFooter")
        foot.setAlignment(Qt.AlignCenter)
        foot.setStyleSheet(
            f"color:{C['muted']}; font-size:11px; background:transparent;")

        fl.addWidget(self._msg)
        fl.addSpacing(4)
        fl.addWidget(self._u)
        fl.addLayout(pw_row)
        fl.addSpacing(6)
        fl.addWidget(self._btn)

        # Forgot password button
        self._forgot_btn = QPushButton("Forgot password?")
        self._forgot_btn.setObjectName("loginForgotBtn")
        self._forgot_btn.setCursor(Qt.PointingHandCursor)
        self._forgot_btn.clicked.connect(self._forgot_password)
        self._forgot_btn.setStyleSheet(
            f"QPushButton#loginForgotBtn {{ background:transparent; color:{C['text2']};"
            f" border:none; font-size:12px; font-weight:600; padding:6px; }}"
            f"QPushButton#loginForgotBtn:hover {{ color:{C['gold']}; text-decoration:underline; }}")
        fl.addWidget(self._forgot_btn, 0, Qt.AlignCenter)

        fl.addStretch()
        fl.addWidget(foot)
        root.addWidget(form)
        self._login_banner = banner
        self._login_brand = brand
        self._login_tag = tag
        self._login_form = form
        self._login_foot = foot
        self.refresh_theme()
        from desktop.utils.dialog_keys import wire_dialog_keys
        wire_dialog_keys(self, primary=self._btn, submit_exempt=(self._u, self._p))

    def refresh_theme(self):
        """Re-apply live ThemeManager colors to login chrome (no frozen dark copy)."""
        banner = getattr(self, '_login_banner', None)
        if banner is not None:
            banner.setAttribute(Qt.WA_StyledBackground, True)
            banner.setStyleSheet(
                f"QWidget#loginBrand {{"
                f"background: qlineargradient(x1:0,y1:0,x2:1,y2:1,"
                f"stop:0 {C['app']}, stop:0.45 {C['card']}, stop:1 {C['surface']});"
                f"border-bottom: 2px solid {C['gold']};"
                f"}}"
            )
        brand = getattr(self, '_login_brand', None)
        if brand is not None:
            brand.setStyleSheet(
                f"color:{C['gold']}; font-size:13px; font-weight:700; "
                f"letter-spacing:1.5px; background:transparent;")
        tag = getattr(self, '_login_tag', None)
        if tag is not None:
            tag.setStyleSheet(
                f"color:{C['text2']}; font-size:11px; font-weight:500; "
                f"background:transparent;")
        form = getattr(self, '_login_form', None)
        if form is not None:
            form.setAttribute(Qt.WA_StyledBackground, True)
            form.setStyleSheet(f"QWidget#loginForm {{ background:{C['surface']}; }}")
        field_ss = (
            f"QLineEdit#loginInput {{"
            f" background:{C['input']}; color:{C['text']};"
            f" border:1.5px solid {C['border2']}; border-radius:12px;"
            f" padding:10px 14px; font-size:15px; font-weight:600; }}"
            f"QLineEdit#loginInput:focus {{"
            f" border-color:{C['gold']}; background:{C['card']}; }}"
        )
        for w in (getattr(self, '_u', None), getattr(self, '_p', None)):
            if w is not None:
                w.setStyleSheet(field_ss)
        eye = getattr(self, '_eye', None)
        if eye is not None:
            eye.setStyleSheet(
                f"QPushButton#loginEyeBtn {{ background:{C['card2']}; color:{C['text2']};"
                f" border:1.5px solid {C['border2']}; border-radius:12px;"
                f" font-size:13px; font-weight:700; }}"
                f"QPushButton#loginEyeBtn:hover {{ color:{C['gold']}; border-color:{C['gold']}; }}"
                f"QPushButton#loginEyeBtn:checked {{ color:{C['gold']}; border-color:{C['gold']}; }}")
        btn = getattr(self, '_btn', None)
        if btn is not None:
            gold_fg = C.get('gold_fg', '#0A0F1A')
            btn.setStyleSheet(
                f"QPushButton#loginBtn {{ background:{C['gold']}; color:{gold_fg};"
                f" border:none; border-radius:14px; font-size:16px; font-weight:800;"
                f" letter-spacing:1.5px; padding:12px; min-height:50px; }}"
                f"QPushButton#loginBtn:hover {{ background:{C['gold_lt']}; color:{gold_fg}; }}"
                f"QPushButton#loginBtn:pressed {{ background:{C['gold_dk']}; color:{gold_fg}; }}"
                f"QPushButton#loginBtn:disabled {{ background:{C['border2']}; color:{C['muted']}; }}")
        foot = getattr(self, '_login_foot', None)
        if foot is not None:
            foot.setStyleSheet(
                f"color:{C['muted']}; font-size:11px; background:transparent;")
        msg = getattr(self, '_msg', None)
        if msg is not None and not msg.text().startswith('Invalid') and 'Could not' not in msg.text():
            msg.setStyleSheet(
                f"color:{C['text2']}; font-size:14px; font-weight:600; background:transparent;")

    def _toggle_password(self, show: bool):
        self._p.setEchoMode(QLineEdit.Normal if show else QLineEdit.Password)
        self._eye.setText("Hide" if show else "Show")
    def _login(self):
        # Username is case-insensitive (normalized in API / backend)
        u, p = self._u.text().strip(), self._p.text()
        if not u or not p:
            self._set_msg("Enter username and password", err=True); return

        self._btn.setText("Signing in\u2026"); self._btn.setEnabled(False)
        QApplication.processEvents()

        try:
            res = self.api.login(u, p)
            if res and 'token' in res:
                self.user_data = res
                self._btn.setText("SIGN IN"); self._btn.setEnabled(True)
                try:
                    from desktop.utils.audio_manager import play as _audio_play
                    _audio_play('login_success')
                except Exception:
                    pass
                self.accept()
                return
            try:
                from desktop.utils.audio_manager import play as _audio_play
                _audio_play('login_fail')
            except Exception:
                pass
            err = (res or {}).get('error') or 'Invalid username or password'
            if (res or {}).get('locked'):
                self._set_msg(err, err=True)
            elif (res or {}).get('attempts_remaining') is not None:
                left = res['attempts_remaining']
                self._set_msg(
                    f"Invalid username or password ({left} attempt(s) left)",
                    err=True,
                )
            else:
                self._set_msg(err, err=True)
        except Exception as e:
            self._set_msg(f"Could not open database.\n{e}", err=True)
        self._btn.setText("SIGN IN"); self._btn.setEnabled(True)

    def _forgot_password(self):
        """Self-service password recovery using Super-Admin PIN or cloud organization credentials."""
        dlg = QDialog(self)
        dlg.setWindowTitle("Account & Password Recovery")
        dlg.setFixedWidth(460)
        from desktop.utils.theme import apply_themed_dialog
        apply_themed_dialog(dlg)

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        title = QLabel("Password Recovery")
        title.setStyleSheet(f"color:{C['gold']}; font-size:16px; font-weight:700;")
        layout.addWidget(title)

        desc = QLabel(
            "Reset an administrator password using your Super-Admin PIN. "
            "Lost the PIN? Use Developer Emergency Recovery (a one-time code from MugoByte support)."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color:{C['text2']}; font-size:12px;")
        layout.addWidget(desc)

        # Mode Selector Buttons (PIN vs License Key)
        mode_box = QHBoxLayout()
        mode_box.setSpacing(8)
        btn_pin_mode = QPushButton("Super-Admin PIN")
        btn_key_mode = QPushButton("License / Portal Key")
        btn_pin_mode.setCheckable(True); btn_pin_mode.setChecked(True)
        btn_key_mode.setCheckable(True); btn_key_mode.setChecked(False)
        btn_pin_mode.setMinimumHeight(34); btn_key_mode.setMinimumHeight(34)
        btn_pin_mode.setCursor(Qt.PointingHandCursor); btn_key_mode.setCursor(Qt.PointingHandCursor)

        mode_ss = (
            f"QPushButton {{ background:{C['card2']}; color:{C['text2']}; border:1px solid {C['border2']};"
            f" border-radius:8px; font-size:12px; font-weight:700; }}"
            f"QPushButton:checked {{ background:{C['gold']}; color:{C.get('gold_fg', '#0A0F1A')}; border:none; }}"
        )
        btn_pin_mode.setStyleSheet(mode_ss)
        btn_key_mode.setStyleSheet(mode_ss)
        mode_box.addWidget(btn_pin_mode)
        mode_box.addWidget(btn_key_mode)
        # MBT-008: the licence key no longer resets passwords; keep the PIN path only.
        btn_pin_mode.hide()
        btn_key_mode.hide()
        layout.addLayout(mode_box)

        field_ss = (
            f"QLineEdit {{"
            f" background:{C['input']}; color:{C['text']};"
            f" border:1.5px solid {C['border2']}; border-radius:10px;"
            f" padding:8px 12px; font-size:13.5px; }}"
            f"QLineEdit:focus {{ border-color:{C['gold']}; background:{C['card']}; }}"
        )

        pin_input = QLineEdit()
        pin_input.setPlaceholderText("Super-Admin PIN")
        pin_input.setEchoMode(QLineEdit.Password)
        pin_input.setMinimumHeight(42)
        pin_input.setStyleSheet(field_ss)
        layout.addWidget(pin_input)

        key_input = QLineEdit()
        key_input.setPlaceholderText("License Key (e.g. MBT-TRI-XXXX-XXXX-XXXX)")
        key_input.setMinimumHeight(42)
        key_input.setStyleSheet(field_ss)
        key_input.hide()
        layout.addWidget(key_input)

        def _switch_mode(is_key):
            if is_key:
                btn_pin_mode.setChecked(False)
                btn_key_mode.setChecked(True)
                pin_input.hide()
                key_input.show()
                new_pin_input.show()
            else:
                btn_pin_mode.setChecked(True)
                btn_key_mode.setChecked(False)
                key_input.hide()
                new_pin_input.hide()
                pin_input.show()

        btn_pin_mode.clicked.connect(lambda: _switch_mode(False))
        btn_key_mode.clicked.connect(lambda: _switch_mode(True))

        user_input = QLineEdit()
        user_input.setPlaceholderText("Target Username (e.g. admin)")
        user_input.setText(self._u.text().strip() or "admin")
        user_input.setMinimumHeight(42)
        user_input.setStyleSheet(field_ss)
        layout.addWidget(user_input)

        new_pw_input = QLineEdit()
        new_pw_input.setPlaceholderText("New Password (min 6 characters)")
        new_pw_input.setEchoMode(QLineEdit.Password)
        new_pw_input.setMinimumHeight(42)
        new_pw_input.setStyleSheet(field_ss)
        layout.addWidget(new_pw_input)

        confirm_pw_input = QLineEdit()
        confirm_pw_input.setPlaceholderText("Confirm New Password")
        confirm_pw_input.setEchoMode(QLineEdit.Password)
        confirm_pw_input.setMinimumHeight(42)
        confirm_pw_input.setStyleSheet(field_ss)
        layout.addWidget(confirm_pw_input)

        new_pin_input = QLineEdit()
        new_pin_input.setPlaceholderText("Optional: Set New Super-Admin PIN (4-6 digits)")
        new_pin_input.setEchoMode(QLineEdit.Password)
        new_pin_input.setMinimumHeight(42)
        new_pin_input.setStyleSheet(field_ss)
        new_pin_input.hide()
        layout.addWidget(new_pin_input)

        err_lbl = QLabel("")
        err_lbl.setWordWrap(True)
        err_lbl.setStyleSheet(f"color:{C['err']}; font-size:12px; font-weight:600;")
        err_lbl.hide()
        layout.addWidget(err_lbl)

        btn_box = QHBoxLayout()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setMinimumHeight(40)
        cancel_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.clicked.connect(dlg.reject)
        cancel_btn.setStyleSheet(
            f"QPushButton {{ background:{C['card2']}; color:{C['text2']}; border:1px solid {C['border2']};"
            f" border-radius:10px; font-size:13px; font-weight:700; padding:8px 16px; }}"
            f"QPushButton:hover {{ color:{C['text']}; border-color:{C['border']}; }}"
        )

        submit_btn = QPushButton("RESET PASSWORD")
        submit_btn.setMinimumHeight(40)
        submit_btn.setCursor(Qt.PointingHandCursor)
        gold_fg = C.get('gold_fg', '#0A0F1A')
        submit_btn.setStyleSheet(
            f"QPushButton {{ background:{C['gold']}; color:{gold_fg}; border:none;"
            f" border-radius:10px; font-size:13px; font-weight:800; padding:8px 16px; }}"
            f"QPushButton:hover {{ background:{C['gold_lt']}; }}"
        )

        def _do_reset():
            uname = user_input.text().strip()
            npw = new_pw_input.text()
            cpw = confirm_pw_input.text()

            if not uname:
                err_lbl.setText("Target username is required.")
                err_lbl.show(); return
            if len(npw) < 6:
                err_lbl.setText("Password must be at least 6 characters.")
                err_lbl.show(); return
            if npw != cpw:
                err_lbl.setText("Passwords do not match.")
                err_lbl.show(); return

            if btn_key_mode.isChecked():
                lkey = key_input.text().strip()
                if not lkey:
                    err_lbl.setText("Activation License Key is required.")
                    err_lbl.show(); return
                npin = new_pin_input.text().strip()
                res = self.api.reset_admin_via_license_key(lkey, uname, npw, npin)
            else:
                pin = pin_input.text().strip()
                if not pin:
                    err_lbl.setText("Super-Admin PIN is required.")
                    err_lbl.show(); return
                res = self.api.reset_forgotten_admin_password(pin, uname, npw)

            if res.get('success'):
                QMessageBox.information(
                    dlg, "Password Reset",
                    f"Password for user '{res.get('username')}' has been reset successfully.\nYou can now sign in."
                )
                self._u.setText(res.get('username'))
                self._p.setText(npw)
                self._set_msg(f"Password reset for '{res.get('username')}'. Sign in now.")
                dlg.accept()
            else:
                err_lbl.setText(res.get('error') or "Reset failed.")
                err_lbl.show()

        submit_btn.clicked.connect(_do_reset)
        btn_box.addWidget(cancel_btn)
        btn_box.addWidget(submit_btn)
        layout.addLayout(btn_box)

        dlg.exec_()

    def _developer_emergency_recovery(self):
        """Offline Super Admin reset. The portal only issued the code."""
        dlg = QDialog(self)
        dlg.setObjectName("developerRecoveryDialog")
        dlg.setWindowTitle("Developer Emergency Recovery")
        dlg.setMinimumWidth(480)
        from desktop.utils.theme import apply_themed_dialog
        apply_themed_dialog(dlg)

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        title = QLabel("Developer Emergency Recovery")
        title.setStyleSheet(f"color:{C['gold']}; font-size:16px; font-weight:700;")
        layout.addWidget(title)

        ctx = {}
        try:
            ctx = self.api.developer_recovery_context() or {}
        except Exception:
            ctx = {'error': 'This computer could not show its shop identity.'}

        desc = QLabel(ctx.get('explanation') or (
            "A MugoByte developer issues a one-time code for this shop and this computer. "
            "The portal does not change the password. This till checks the code here, "
            "with no network, then sets a new Super Admin password."
        ))
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color:{C['text2']}; font-size:12px;")
        layout.addWidget(desc)

        admins = ctx.get('superadmins') if isinstance(ctx.get('superadmins'), list) else []
        active = [row for row in admins if row.get('active', True) and row.get('username')]
        admin_text = ', '.join(
            f"{row.get('full_name') or row.get('username')} ({row.get('username')})"
            for row in active
        ) or 'No active Super Admin'

        facts = QLabel(
            f"Shop: {ctx.get('shop_name') or '—'}\n"
            f"Shop id: {ctx.get('shop_id') or '—'}\n"
            f"Device: {ctx.get('device_id') or '—'}\n"
            f"Licence: {ctx.get('licence_state') or '—'}\n"
            f"Super Admin: {admin_text}"
        )
        facts.setObjectName("developerRecoveryFacts")
        facts.setWordWrap(True)
        facts.setTextInteractionFlags(Qt.TextSelectableByMouse)
        facts.setStyleSheet(
            f"color:{C['text']}; background:{C['card']}; border:1px solid {C['border2']};"
            f" border-radius:10px; padding:10px; font-size:12px;"
        )
        layout.addWidget(facts)
        if ctx.get('error'):
            err_lbl = QLabel(str(ctx.get('error')))
            err_lbl.setWordWrap(True)
            err_lbl.setStyleSheet(f"color:{C['err']}; font-size:12px; font-weight:600;")
            layout.addWidget(err_lbl)

        field_ss = (
            f"QLineEdit, QPlainTextEdit {{"
            f" background:{C['input']}; color:{C['text']};"
            f" border:1.5px solid {C['border2']}; border-radius:10px;"
            f" padding:8px 12px; font-size:13px; }}"
            f"QLineEdit:focus, QPlainTextEdit:focus {{ border-color:{C['gold']}; }}"
        )
        token_hint = QLabel("Type the 12-character code. Dashes and spaces are optional.")
        token_hint.setStyleSheet(f"color:{C['text2']}; font-size:11px;")
        layout.addWidget(token_hint)
        token_input = QLineEdit()
        token_input.setObjectName("developerRecoveryToken")
        token_input.setPlaceholderText("K7NP-4RWM-9QHD")
        token_input.setMaxLength(20)
        token_input.setAlignment(Qt.AlignCenter)
        token_input.setMinimumHeight(44)
        token_input.setStyleSheet(
            field_ss + "QLineEdit { font-family: Consolas, monospace; font-size: 20px; letter-spacing: 2px; }"
        )
        layout.addWidget(token_input)

        new_pw = QLineEdit()
        new_pw.setObjectName("developerRecoveryPassword")
        new_pw.setPlaceholderText("New Super Admin password")
        new_pw.setEchoMode(QLineEdit.Password)
        new_pw.setMinimumHeight(40)
        new_pw.setStyleSheet(field_ss)
        layout.addWidget(new_pw)

        confirm_pw = QLineEdit()
        confirm_pw.setObjectName("developerRecoveryConfirm")
        confirm_pw.setPlaceholderText("Confirm new password")
        confirm_pw.setEchoMode(QLineEdit.Password)
        confirm_pw.setMinimumHeight(40)
        confirm_pw.setStyleSheet(field_ss)
        layout.addWidget(confirm_pw)

        err_lbl = QLabel("")
        err_lbl.setObjectName("developerRecoveryError")
        err_lbl.setWordWrap(True)
        err_lbl.setStyleSheet(f"color:{C['err']}; font-size:12px; font-weight:600;")
        err_lbl.hide()
        layout.addWidget(err_lbl)

        buttons = QHBoxLayout()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setMinimumHeight(40)
        cancel_btn.clicked.connect(dlg.reject)
        submit_btn = QPushButton("SET SUPER ADMIN PASSWORD")
        submit_btn.setObjectName("developerRecoverySubmit")
        submit_btn.setMinimumHeight(40)
        gold_fg = C.get('gold_fg', '#0A0F1A')
        submit_btn.setStyleSheet(
            f"QPushButton {{ background:{C['gold']}; color:{gold_fg}; border:none;"
            f" border-radius:10px; font-size:12px; font-weight:800; padding:8px 14px; }}"
        )

        def _apply():
            token = token_input.text()
            result = self.api.developer_emergency_recover(
                token, new_pw.text(), confirm_pw.text(),
            ) or {}
            if result.get('success'):
                token_input.clear()
                QMessageBox.information(
                    dlg,
                    "Password updated",
                    f"The Super Admin password for '{result.get('username')}' was updated.\n"
                    "Sign in with the new password. The old password was not shown.",
                )
                if result.get('username'):
                    self._u.setText(result.get('username'))
                self._set_msg("Super Admin password updated. Sign in with the new password.")
                dlg.accept()
                return
            err_lbl.setText(result.get('error') or "Recovery failed.")
            err_lbl.show()

        submit_btn.clicked.connect(_apply)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(submit_btn)
        layout.addLayout(buttons)
        dlg.exec_()

    def _set_msg(self, txt, err=False):
        self._msg.setText(txt)
        self._msg.setStyleSheet(
            f"color:{C['err'] if err else C['ok']}; font-size:13px;")

    # Allow dragging the frameless window
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_pos = e.globalPos() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if e.buttons() == Qt.LeftButton and hasattr(self, '_drag_pos'):
            self.move(e.globalPos() - self._drag_pos)


# ?? Main Window ????????????????????????????????????????????????????????????????
class MainWindow(QMainWindow):
    def __init__(self, user_data: dict, api: APIClient, icon: QIcon):
        super().__init__()
        self.user_data = user_data
        self.api       = api
        try:
            from desktop.utils.wheel_scroll import apply_saved_interval
            apply_saved_interval(self.api)
        except Exception:
            log.exception('Could not apply this account mouse-wheel interval')
        self.signals   = AppSignals()
        self._svc_net  = None
        self._svc_lic  = None
        self._svc_diag = None
        self._conn_ok  = True
        # Updater state must exist before any timer/callback reads it.
        # _start_services runs at 500ms and can take >1.5s; _restore_pending_update
        # fires at 2000ms and previously raced before these attrs were set.
        self._updater = None
        self._pending_update_version = ''
        self._pending_installer_path = None
        self._pending_update_notes = ''
        self._closing = False
        self._services_started = False
        self._resume_recovery_pending = False
        self._windows_session_hwnd = None

        self.setWindowTitle("MBT POS - MugoByte Technologies")
        self.setWindowIcon(icon)
        self.setMinimumSize(self._responsive_minimum())
        # Do NOT freeze a copy of MBT_STYLESHEET on the window ? it blocks ThemeManager
        # light/dark updates (QApp sheet never reaches #sidebar / #topbar). Inherit QApp.
        self.setStyleSheet('')

        self._db_path = get_db_path()

        # Apply saved theme BEFORE building widgets. Re-applying light QSS after
        # 11 tabs exist re-polishes the whole tree and freezes Windows 25?80s
        # (Responding=False). Build once under the correct palette instead.
        self._boot_is_light = self._read_theme_pref()
        try:
            if bool(self._boot_is_light) != bool(ThemeManager.is_light()):
                ThemeManager.apply(self._boot_is_light, force=True)
            self.setStyleSheet('')
        except Exception as e:
            log.warning(f'boot theme: {e}')
            self._boot_is_light = bool(ThemeManager.is_light())

        # UI first ? services second (never block render)
        self._build_ui()
        try:
            from desktop.utils.audio_manager import get_audio
            get_audio().ensure_qt(self)
            QTimer.singleShot(400, lambda: get_audio().play('startup'))
        except Exception:
            pass
        # Lazy tabs: only build the first page before paint. Eagerly constructing
        # all 11 tabs under light QSS freezes Windows (Not Responding) for 40?80s
        # and blocks QA/theme evidence dumps.
        self._tabs = {}
        self._tab_kw = dict(
            api=self.api, user=self.user_data,
            db_path=self._db_path, config_getter=self._cfg)
        self._tab_cls = {
            'dashboard':   DashboardTab,
            'sales':       SalesTab,
            'receipts':    ReceiptsTab,
            'inventory':   InventoryTab,
            'consumption': ConsumptionTab,
            'debt':        DebtTab,
            'accounting':  FinanceTab,
            'reports':     ReportsTab,
            'notes':       NotesTab,
            'admin':       AdminTab,
            'settings':    SettingsTab,
            'security':    SecurityTab,
            'diagnostics': DiagnosticsTab,
            'license':     LicenseTab,
            'ai_ops':      AiOpsTab,
        }
        # Prefetch dashboard only so first paint has content
        self._ensure_tab('dashboard')
        # Paint shell chrome from live C (sidebar/topbar need WA_StyledBackground tint)
        self._refresh_chrome_styles()
        # Floating AI assistant (every screen) ? vendor-managed OpenRouter; offline-safe
        self._install_ai_assistant()

        self.signals.connection_changed.connect(self._on_conn)
        self.signals.sync_status.connect(self._on_sync)
        self.signals.update_available.connect(self._ui_update_available)
        self.signals.update_ready.connect(self._ui_update_ready)
        self.signals.force_update.connect(self._ui_force_update)

        # Wire dashboard quick-action navigation (tab exists)
        if 'dashboard' in self._tabs:
            dash = self._tabs['dashboard']
            if hasattr(dash, 'navigate'):
                dash.navigate.connect(self._goto)
            if hasattr(dash, 'theme_changed'):
                dash.theme_changed.connect(self._apply_app_theme)

        # Paint chrome first ? defer first-tab show so the maximized frame paints
        self.showMaximized()
        self._install_windows_session_events()
        # Optional evidence dumps: set MBT_QA_THEME=1 before RUN_DEV
        if os.environ.get('MBT_QA_THEME', '').strip() in ('1', 'true', 'yes'):
            try:
                QApplication.processEvents()
                self._qa_dump_theme_evidence()
            except Exception as e:
                log.warning('QA sync dump: %s', e)
        self._till_end_timer = QTimer(self)
        self._till_end_timer.setInterval(4000)
        self._till_end_timer.timeout.connect(self._poll_till_end)
        self._till_end_timer.start()
        self._shop_revision = None
        self._shop_revision_timer = QTimer(self)
        self._shop_revision_timer.setInterval(2000)
        self._shop_revision_timer.timeout.connect(self._poll_shop_revision)
        self._shop_revision_timer.start()
        QTimer.singleShot(120, self._open_first_tab)
        QTimer.singleShot(200, self._load_saved_theme)
        QTimer.singleShot(600, self._start_services)
        QTimer.singleShot(1600, self._initial_conn_check)
        QTimer.singleShot(2200, self._restore_pending_update)
        # Warm remaining tabs slowly after first paint + services settle
        QTimer.singleShot(8000, self._warm_remaining_tabs)
        self._install_global_search()
        self._install_idle_watchdog()

    def _install_idle_watchdog(self):
        """S03: sign out after prolonged inactivity (default 45 min).

        Override with env MBT_SESSION_IDLE_SEC (seconds). Set 0 to disable.
        Activity = mouse / key / wheel / touch on the app.
        """
        try:
            from desktop.utils.select_controls import install_combo_popup_fix
            install_combo_popup_fix()
        except Exception:
            pass
        try:
            raw = (os.environ.get('MBT_SESSION_IDLE_SEC') or '').strip()
            if raw == '':
                timeout_sec = 45 * 60
            else:
                timeout_sec = float(raw)
        except (TypeError, ValueError):
            timeout_sec = 45 * 60
        self._idle_timeout_sec = max(0.0, timeout_sec)
        self._last_activity_ts = time.time()
        self._idle_logged_out = False
        self._idle_timer = None
        if self._idle_timeout_sec <= 0:
            log.info('Session idle timeout disabled (MBT_SESSION_IDLE_SEC=0)')
            return
        try:
            app = QApplication.instance()
            if app is not None:
                app.installEventFilter(self)
            t = QTimer(self)
            t.setInterval(15_000)  # poll every 15s
            t.timeout.connect(self._check_idle_timeout)
            t.start()
            self._idle_timer = t
            log.info(
                'Session idle timeout armed: %.0f min',
                self._idle_timeout_sec / 60.0,
            )
        except Exception as e:
            log.warning('idle watchdog: %s', e)

    def _note_user_activity(self):
        self._last_activity_ts = time.time()

    def _idle_elapsed_sec(self) -> float:
        return max(0.0, time.time() - float(getattr(self, '_last_activity_ts', time.time()) or time.time()))

    def _should_idle_logout(self) -> bool:
        timeout = float(getattr(self, '_idle_timeout_sec', 0) or 0)
        if timeout <= 0:
            return False
        if getattr(self, '_idle_logged_out', False):
            return False
        return self._idle_elapsed_sec() >= timeout

    def _check_idle_timeout(self):
        if not self._should_idle_logout():
            return
        self._idle_session_logout()

    def _idle_session_logout(self):
        """Force return to login after inactivity (no confirm dialog)."""
        if getattr(self, '_idle_logged_out', False):
            return
        self._idle_logged_out = True
        try:
            t = getattr(self, '_idle_timer', None)
            if t is not None:
                t.stop()
        except Exception:
            pass
        log.info(
            'Idle session logout after %.0fs inactivity',
            self._idle_elapsed_sec(),
        )
        # Non-modal: status only Ã¢â‚¬â€ login screen is the next step (no surprise OK)
        try:
            self._set_status('Signed out due to inactivity')
        except Exception:
            pass
        self._perform_logout(confirm=False)

    def eventFilter(self, obj, event):
        try:
            if event.type() == QEvent.Resize and obj is getattr(self, '_sidebar', None):
                self._on_sidebar_resized()
        except Exception:
            pass
        try:
            et = event.type()
            if et in (
                QEvent.MouseMove,
                QEvent.MouseButtonPress,
                QEvent.MouseButtonDblClick,
                QEvent.KeyPress,
                QEvent.Wheel,
                QEvent.TouchBegin,
                QEvent.TabletPress,
            ):
                self._note_user_activity()
        except Exception:
            pass
        return super().eventFilter(obj, event)

    def _install_global_search(self):
        """Ctrl+K / Ctrl+F omnisearch across products, receipts, customers, debts."""
        try:
            from PyQt5.QtWidgets import QShortcut
            from PyQt5.QtGui import QKeySequence
            sc = QShortcut(QKeySequence('Ctrl+K'), self)
            sc.setContext(Qt.ApplicationShortcut)
            sc.activated.connect(self._open_global_search)
            sc2 = QShortcut(QKeySequence('Ctrl+Shift+F'), self)
            sc2.setContext(Qt.ApplicationShortcut)
            sc2.activated.connect(self._open_global_search)
            self._global_search_shortcuts = (sc, sc2)
        except Exception as e:
            log.warning('global search shortcut: %s', e)

    def _open_global_search(self):
        try:
            from desktop.dialogs.global_search_dialog import GlobalSearchDialog
            dlg = GlobalSearchDialog(
                self.api, self,
                allowed_modules=set(getattr(self, '_nav', {}).keys()),
            )
            dlg.navigate.connect(self._on_global_search_nav)
            dlg.exec_()
        except Exception as e:
            log.warning('global search open: %s', e)
            QMessageBox.warning(self, 'Search', f'Could not open search:\n{e}')

    def _on_global_search_nav(self, module: str, payload):
        self._goto(module or 'dashboard')
        tab = self._tabs.get(module)
        if not tab or not payload:
            return
        try:
            if module == 'inventory' and hasattr(tab, '_search'):
                q = (payload or {}).get('query') or ''
                tab._search.setText(q)
                if hasattr(tab, '_filter'):
                    tab._filter()
            elif module == 'sales':
                rn = (payload or {}).get('receipt_number') or ''
                if rn and hasattr(tab, '_reprint_receipt'):
                    # Prefer focusing search / note ? receipt open is user-driven
                    if hasattr(tab, '_search'):
                        tab._search.setText(rn)
                elif hasattr(tab, '_search') and (payload or {}).get('query'):
                    tab._search.setText(str(payload.get('query')))
            elif module == 'debt':
                q = (payload or {}).get('query') or ''
                for attr in ('_search', '_filter_edit', '_q'):
                    w = getattr(tab, attr, None)
                    if w is not None and hasattr(w, 'setText'):
                        w.setText(q)
                        break
                if hasattr(tab, '_filter'):
                    try:
                        tab._filter()
                    except TypeError:
                        pass
                if hasattr(tab, 'refresh'):
                    try:
                        tab.refresh()
                    except Exception:
                        pass
        except Exception as e:
            log.debug('global search nav apply: %s', e)

    def _open_first_tab(self):
        first = next(iter(self._nav), 'dashboard')
        self._goto(first)

    def _ensure_tab(self, tid: str):
        if tid in self._tabs:
            return self._tabs[tid]
        if tid not in getattr(self, '_nav', {}):
            return None
        cls = self._tab_cls.get(tid)
        if not cls:
            return None
        try:
            if tid == 'license':
                w = cls(**self._tab_kw, license_service=getattr(self, '_svc_lic', None))
            else:
                w = cls(**self._tab_kw)
        except Exception as e:
            w = QLabel(f"Error loading {tid}:\n{e}")
            w.setStyleSheet(f"color:{C['err']}; padding:32px; font-size:14px;")
        self._tabs[tid] = w
        self._stack.addWidget(w)
        # Wire sales hooks when first created
        if tid == 'sales':
            if hasattr(w, 'sale_completed'):
                if 'dashboard' in self._tabs and hasattr(self._tabs['dashboard'], '_load'):
                    _dash = self._tabs['dashboard']
                    # Only reload when the dashboard is on screen; it reloads
                    # itself when opened (3.1.107: was a stall after every sale).
                    w.sale_completed.connect(getattr(_dash, 'load_if_visible', _dash._load))
                # reports may not exist yet ? reconnect in _ensure_tab('reports') if needed
            if hasattr(w, 'theme_changed'):
                w.theme_changed.connect(self._apply_app_theme)
            if hasattr(w, 'focus_mode_toggled'):
                w.focus_mode_toggled.connect(self.set_pos_focus_mode)
        if tid == 'reports' and 'sales' in self._tabs:
            sales = self._tabs['sales']
            if hasattr(sales, 'sale_completed') and hasattr(w, 'refresh'):
                try:
                    # Rebuilding the whole report after every sale froze the till for
                    # 1 to 2 s on a big shop. Reports reloads itself in on_show().
                    sales.sale_completed.connect(refresh_when_visible(w))
                except Exception:
                    pass
        if tid == 'receipts' and 'sales' in self._tabs:
            sales = self._tabs['sales']
            if hasattr(sales, 'sale_completed') and hasattr(w, 'refresh'):
                try:
                    sales.sale_completed.connect(refresh_when_visible(w))   # reloads in on_show()
                except Exception:
                    pass
        if tid == 'sales' and 'receipts' in self._tabs:
            receipts = self._tabs['receipts']
            if hasattr(w, 'sale_completed') and hasattr(receipts, 'refresh'):
                try:
                    w.sale_completed.connect(refresh_when_visible(receipts))   # reloads in on_show()
                except Exception:
                    pass
        return w

    def _warm_remaining_tabs(self):
        """Create non-dashboard tabs one-per-tick so UI stays responsive."""
        pending = [t for t in self._nav.keys() if t not in self._tabs]
        if not pending:
            return
        # Building a tab can take a second on a big shop. Do it while nobody is
        # typing, scanning or clicking, so a sale in progress never freezes.
        try:
            if seconds_since_user_input() < 2.0:
                QTimer.singleShot(1000, self._warm_remaining_tabs)
                return
        except Exception:
            pass
        tid = pending[0]
        try:
            self._ensure_tab(tid)
        except Exception as e:
            log.warning('warm tab %s: %s', tid, e)
        if len(pending) > 1:
            QTimer.singleShot(80, self._warm_remaining_tabs)

    def _qa_dump_theme_evidence(self):
        """Write light/dark hybrid evidence screenshots (Desktop folder)."""
        try:
            out = os.path.join(
                os.path.expanduser('~'), 'OneDrive', 'Desktop',
                'QA_EVIDENCE_LIGHT_THEME')
            os.makedirs(out, exist_ok=True)
            QApplication.processEvents()
            pm = self.grab()
            full = os.path.join(out, '01_full_light_hybrid.png')
            pm.save(full, 'PNG')
            w, h = pm.width(), pm.height()
            if w > 10 and h > 10:
                pm.copy(0, 0, min(260, w), h).save(
                    os.path.join(out, '02_sidebar.png'), 'PNG')
                pm.copy(0, 0, w, min(90, h)).save(
                    os.path.join(out, '03_topbar.png'), 'PNG')
                pm.copy(min(228, w // 4), min(56, h // 10),
                        max(1, w - min(228, w // 4)),
                        max(1, h - min(56, h // 10) - 36)).save(
                    os.path.join(out, '04_content.png'), 'PNG')
                pm.copy(w // 3, h // 5, max(1, w // 3), max(1, h // 5)).save(
                    os.path.join(out, '05_content_center.png'), 'PNG')
            mode = 'light' if ThemeManager.is_light() else 'dark'
            log.info('QA theme evidence dump (%s) -> %s (%dx%d)', mode, out, w, h)
            # Late dump after dashboard paints (no auto POS nav ? that raced warm-tabs)
            QTimer.singleShot(1200, self._qa_dump_theme_evidence_late)
        except Exception as e:
            log.warning('QA evidence dump: %s', e)

    def _qa_dump_theme_evidence_late(self):
        try:
            out = os.path.join(
                os.path.expanduser('~'), 'OneDrive', 'Desktop',
                'QA_EVIDENCE_LIGHT_THEME')
            QApplication.processEvents()
            pm = self.grab()
            pm.save(os.path.join(out, '01b_after_dashboard_load.png'), 'PNG')
            log.info('QA late dashboard dump done')
        except Exception as e:
            log.warning('QA late dump: %s', e)

    def _qa_dump_sales_evidence(self):
        """Optional ? call manually / from tests; not auto-chained (avoids hang)."""
        try:
            out = os.path.join(
                os.path.expanduser('~'), 'OneDrive', 'Desktop',
                'QA_EVIDENCE_LIGHT_THEME')
            QApplication.processEvents()
            pm = self.grab()
            pm.save(os.path.join(out, '06_pos_full.png'), 'PNG')
            w, h = pm.width(), pm.height()
            if w > 400 and h > 200:
                left = min(228, w // 5)
                mid = left + (w - left) // 2
                pm.copy(left, 56, max(1, mid - left), max(1, h - 100)).save(
                    os.path.join(out, '07_pos_products.png'), 'PNG')
                pm.copy(mid, 56, max(1, w - mid - 8), max(1, h - 100)).save(
                    os.path.join(out, '08_pos_cart.png'), 'PNG')
            log.info('QA POS evidence dump -> %s', out)
        except Exception as e:
            log.warning('QA POS dump: %s', e)

    # ?? Config ?????????????????????????????????????????????????????????????????
    def _cfg(self) -> dict:
        try:
            return self.api.get('/api/settings') or {}
        except Exception:
            return {}

    # ?? Background services ????????????????????????????????????????????????????
    def _responsive_minimum(self) -> QSize:
        """Smallest usable shell size, clamped to the screen actually in use.

        A hard 1200x720 minimum pushed the window wider than a 1024x768 screen.
        """
        from PyQt5.QtCore import QSize
        want_w, want_h = 960, 600
        screen = _screen_for_widget(self)
        if screen is not None:
            available = screen.availableGeometry()
            # Leave room for the title bar and borders. Without it a 600 px
            # screen gets a 600 px minimum plus a title bar, so the window can
            # neither maximize nor fit.
            if available.width() > 0:
                want_w = min(want_w, available.width() - 16)
            if available.height() > 0:
                want_h = min(want_h, available.height() - 40)
        return QSize(max(640, want_w), max(480, want_h))

    def _start_services(self):
        # A retired window must never re-arm services, and a replayed timer must
        # not start a second copy of every poller.
        if self._closing or getattr(self, '_services_started', False):
            return
        self._services_started = True
        try:
            from backend.internet_monitor import InternetMonitor
            self._svc_net = InternetMonitor(
                db_path=self._db_path, config_getter=self._cfg,
                status_callback=lambda c: self.signals.connection_changed.emit(c))
            self._svc_net.start()
        except Exception as e:
            log.warning(f"Internet monitor: {e}")

        try:
            from licensing.license_service import LicenseService
            self._svc_lic = LicenseService(
                project_root=PROJECT_ROOT, config_getter=self._cfg,
                on_state_change=self._on_license_state)
            self._svc_lic.start()
        except Exception as e:
            log.warning(f"License service: {e}")

        try:
            from diagnostics.diagnostic_engine import DiagnosticEngine
            self._svc_diag = DiagnosticEngine(self._db_path, self._cfg)
            self._svc_diag.start()
        except Exception as e:
            log.warning(f"Diagnostics: {e}")

        try:
            from backend.cloud.report_engine import (
                start_report_scheduler, validate_report_config,
            )
            cfg0 = self._cfg() or {}
            for w in validate_report_config(cfg0):
                log.warning('Daily reports config: %s', w)
            from mbt_paths import get_db_path
            self._svc_sched = start_report_scheduler(
                get_db_path(), self._cfg,
                is_online_getter=lambda: getattr(self._svc_net, 'is_connected', False),
            )
        except Exception as e:
            log.warning(f"Report scheduler: {e}")

        self._updater = None
        self._pending_update_version = ''
        self._pending_installer_path = None
        self._pending_update_notes = ''
        self._unattended_idle_streak = 0
        self._unattended_install_started = False
        try:
            from backend.updater import UpdateChecker
            online_fn = lambda: getattr(
                getattr(self, '_svc_net', None), 'is_connected', False)
            self._updater = UpdateChecker(
                APP_VERSION,
                is_online_getter=online_fn,
                idle_getter=self.is_safe_to_auto_update,
            )
            self._updater.on_update_available = self._on_update_available
            self._updater.on_download_ready   = self._on_update_ready
            self._updater.on_force_required   = self._on_force_update
            self._updater.on_install_failed   = self._on_install_failed
            self._updater.on_download_failed  = self._on_download_failed
            self._updater.on_download_progress = self._on_download_progress
            self._updater.on_up_to_date       = self._on_update_up_to_date
            self._updater.start()
            self._remote_update_timer = QTimer(self)
            self._remote_update_timer.setInterval(5000)
            self._remote_update_timer.timeout.connect(self._poll_remote_update)
            self._remote_update_timer.start()
        except Exception as e:
            log.warning(f"UpdateChecker: {e}")

        try:
            from backend.cloudflare_setup import start_auto_cloudflare
            start_auto_cloudflare(
                on_done=self._on_auto_cloudflare_done,
                on_failed=self._on_auto_cloudflare_failed,
            )
        except Exception as e:
            log.warning(f"Auto Cloudflare: {e}")

        try:
            from desktop.utils.ai.config import ensure_vendor_ai_seeded
            ensure_vendor_ai_seeded()
        except Exception as e:
            log.warning(f"Vendor AI seed: {e}")

        try:
            from backend.cloud_backup import start_cloud_backup_service
            from backend.cloud_backup.device_manager import get_or_create_device_id
            get_or_create_device_id()
            start_cloud_backup_service()
        except Exception as e:
            log.warning(f"Cloud backup service: {e}")

        try:
            from backend.local_db_backup import start_local_backup_scheduler
            start_local_backup_scheduler(
                config_getter=lambda: self.api.get_settings() if hasattr(self, 'api') else {},
                api=getattr(self, 'api', None),
            )
        except Exception as e:
            log.warning(f"Local DB backup: {e}")

        # Pass license service to license tab if it exists
        if 'license' in self._tabs and self._svc_lic:
            try:
                self._tabs['license'].license_service = self._svc_lic
            except Exception:
                pass

    def _on_license_state(self, state: str, data: dict):
        """
        Called immediately when LicenseService detects a state change ?
        including from remote commands (revoke, extend, activate).
        Runs on the license service thread ? must use QTimer to touch UI.
        """
        from licensing.license_engine import (
            STATE_TAMPERED, STATE_EXPIRED, STATE_INACTIVE, STATE_UNACTIVATED
        )

        def _ui_update():
            # 1. Always refresh the license tab so it shows new state instantly
            if 'license' in self._tabs:
                try:
                    self._tabs['license'].refresh()
                except Exception:
                    pass

            # 2. Lock the app if revoked / tampered / expired
            if state in (STATE_TAMPERED, STATE_INACTIVE, STATE_EXPIRED):
                # Expired vs. "needs internet to revalidate" (signed lease).
                from licensing.license_engine import expired_state_text
                _exp = expired_state_text(data if isinstance(data, dict) else {})
                reason = {
                    STATE_TAMPERED:  "WARNING: License Tampered\n\nThis license has been flagged. The application will now close.",
                    STATE_INACTIVE:  "License Revoked\n\nYour license has been revoked by MugoByte Technologies.\nPlease contact support to renew.",
                    STATE_EXPIRED: f"{_exp['title']}\n\n{_exp['body']}",
                }.get(state, "License invalid.")

                # Avoid stealing focus mid-sale: status + license tab first;
                # modal only when cart/payment is idle (or hard revoke/tamper).
                busy = False
                try:
                    busy = not self.is_safe_to_auto_update()
                except Exception:
                    try:
                        pos = self._tabs.get('sales')
                        cart = getattr(pos, 'cart', None) if pos is not None else None
                        busy = bool(cart)
                    except Exception:
                        busy = False

                short = {
                    STATE_TAMPERED: 'License tampered Ã¢â‚¬â€ contact support',
                    STATE_INACTIVE: 'License revoked Ã¢â‚¬â€ contact support',
                    STATE_EXPIRED: _exp['short'],
                }.get(state, 'License invalid')
                try:
                    self._set_status(short)
                except Exception:
                    pass

                hard = state in (STATE_TAMPERED, STATE_INACTIVE)
                if hard or not busy:
                    self._pending_license_alert = None
                    QMessageBox.critical(self, 'MBT POS - License', reason)
                else:
                    # Soft: cashier can finish the sale; re-check on next idle tick
                    log.warning('License %s deferred modal (POS busy): %s', state, short)
                    # Never navigate away from an active sale. The persistent
                    # status warning remains visible until the cashier is idle.
                    self._queue_deferred_license_alert(state, reason)

                if hard:
                    # Hard close Ã¢â‚¬â€ no way to continue
                    QApplication.quit()

            else:
                self._pending_license_alert = None

        from desktop.utils.qt_dispatch import run_on_ui_thread
        run_on_ui_thread(_ui_update)

    def _queue_deferred_license_alert(self, state, reason):
        self._pending_license_alert = (state, reason)
        if getattr(self, '_license_alert_timer_scheduled', False):
            return
        self._license_alert_timer_scheduled = True
        QTimer.singleShot(1500, self._replay_deferred_license_alert)

    def _replay_deferred_license_alert(self):
        self._license_alert_timer_scheduled = False
        pending = getattr(self, '_pending_license_alert', None)
        if not pending:
            return
        state, reason = pending
        try:
            if self._svc_lic is None or self._svc_lic.state != state:
                self._pending_license_alert = None
                return
            if not self.is_safe_to_auto_update():
                self._queue_deferred_license_alert(state, reason)
                return
        except Exception:
            self._queue_deferred_license_alert(state, reason)
            return
        self._pending_license_alert = None
        QMessageBox.critical(self, 'MBT POS - License', reason)

    def _on_update_available(self, version, notes, asset_url):
        from backend.update_session import installer_version_from_path, is_newer_release
        pending_path = getattr(self, '_pending_installer_path', None) or ''
        cached_ver = installer_version_from_path(pending_path) or (
            getattr(self, '_pending_update_version', '') or '')
        if cached_ver and is_newer_release(version, cached_ver):
            # A newer release is published. The older installer is no longer
            # the one to install, even if it finished downloading earlier.
            self._pending_installer_path = None
        self._pending_update_version = version
        self._pending_update_notes = notes or ''
        log.info(f"Update available: v{version}")
        self.signals.update_available.emit(version, notes or '')

    def _on_update_ready(self, installer_path, version):
        from backend.update_session import is_newer_release
        known = getattr(self, '_pending_update_version', '') or ''
        updater = getattr(self, '_updater', None)
        latest = ''
        if updater is not None:
            latest = getattr(updater, '_latest_requested_version', '') or ''
        newest = latest or known
        if newest and is_newer_release(newest, version):
            log.info(
                'Ignoring ready installer v%s; newest published release is v%s',
                version, newest)
            return
        self._pending_installer_path = installer_path
        self._pending_update_version = version
        log.info(f"Update downloaded: v{version}")
        self.signals.update_ready.emit(installer_path, version)

    def _on_force_update(self, version, reason):
        self._pending_update_version = version
        log.warning(f"Force update required: v{version}")
        self.signals.force_update.emit(version, reason or '')

    def _on_install_failed(self, version, reason):
        info = getattr(getattr(self, '_updater', None), 'last_install_failure', None) or {}
        line = str(info.get('line') or '')

        def _show():
            # Non-modal: status + Update button. Avoid surprise OK dialogs on POS open.
            title = 'Update Could Not Install'
            msg = reason or ''
            if msg and '\n\n' in msg:
                head, body = msg.split('\n\n', 1)
                if len(head) < 60 and not head.startswith('Update v'):
                    title = head
                    msg = body
            key = f'install:{version}:{title}'
            if key == getattr(self, '_update_fail_key', None):
                return
            if not self._update_is_newer(version):
                return
            self._update_fail_key = key
            # Say why on the update strip, in plain words.
            if line:
                try:
                    self._show_update_session('failed', version, detail=line[:120])
                except Exception:
                    pass
            btn = getattr(self, '_update_btn', None)
            if btn:
                btn.setText(f'  Update v{version}  ')
                btn.setToolTip(f'{title}\n\n{msg}'[:500])
                btn.show()
                btn.raise_()
            try:
                if hasattr(self, '_sync_lbl') and self._sync_lbl is not None:
                    self._sync_lbl.setText(f'Update: {title}'[:40])
            except Exception:
                pass
        from desktop.utils.qt_dispatch import run_on_ui_thread
        run_on_ui_thread(lambda: QTimer.singleShot(3000, _show))

    def _on_download_failed(self, version, title, reason):
        def _show():
            key = f'dl:{version}:{title}'
            if key == getattr(self, '_update_fail_key', None):
                return
            self._update_fail_key = key
            self._show_update_session(
                'failed', version, detail=(reason or title or 'Try again.'))
        from desktop.utils.qt_dispatch import run_on_ui_thread
        run_on_ui_thread(_show)

    def is_safe_to_auto_update(self) -> bool:
        """True when no sale/payment/dialog/critical UI would be interrupted."""
        from backend.updater import evaluate_idle_window
        try:
            app = QApplication.instance()
            has_modal = bool(app and app.activeModalWidget() is not None)
            has_popup = bool(app and app.activePopupWidget() is not None)
        except Exception:
            has_modal = has_popup = True
        cart_items = 0
        critical = False
        backup_busy = False
        try:
            sales = (getattr(self, '_tabs', {}) or {}).get('sales')
            if sales is not None:
                cart = getattr(sales, 'cart', None) or []
                cart_items = len(cart)
                critical = bool(getattr(sales, '_processing_sale', False))
        except Exception:
            cart_items = 1
        try:
            for tid, tab in (getattr(self, '_tabs', {}) or {}).items():
                panel = getattr(tab, '_cloud_panel', None) or tab
                if getattr(panel, '_busy', False):
                    backup_busy = True
                    break
        except Exception:
            pass
        idle, reason = evaluate_idle_window(
            has_modal=has_modal,
            has_popup=has_popup,
            cart_items=cart_items,
            critical_operation=critical,
            backup_busy=backup_busy,
        )
        try:
            from backend.remote_update import write_till_idle
            write_till_idle(
                idle=idle, reason=reason, cart_items=cart_items,
                processing_sale=critical,
            )
        except Exception:
            pass
        return idle

    def _poll_remote_update(self):
        """Dashboard asked for an install. Download, wait for idle, then reuse the till installer."""
        from backend.remote_update import read_request, set_request_state, clear_request
        from backend.update_progress import write_update_progress
        req = read_request()
        if not req or req.get('state') in ('failed',):
            return
        updater = getattr(self, '_updater', None)
        if updater is None:
            return
        version = req.get('to_version') or getattr(self, '_pending_update_version', '') or ''
        latest = getattr(updater, '_latest_requested_version', '') or ''
        if latest:
            from backend.update_session import is_newer_release
            if not version or is_newer_release(latest, version):
                version = latest
        path = getattr(self, '_pending_installer_path', None) or updater.get_cached_installer()
        if path and os.path.isfile(path):
            from backend.update_session import installer_matches_version, installer_version_from_path
            file_ver = installer_version_from_path(path)
            if version and file_ver and not installer_matches_version(path, version):
                log.info(
                    'Remote update asked for v%s; cached installer is v%s — downloading newest',
                    version, file_ver)
                path = None
                self._pending_installer_path = None
            else:
                updater._installer_path = path
                updater._pending_version = version or updater.get_pending_version()
        if not path or not os.path.isfile(path):
            set_request_state('downloading', 'Downloading the signed update.')
            write_update_progress(state='downloading', version=version, message='Downloading the signed update.')
            self._show_update_session('downloading', version)
            try:
                if getattr(updater, 'is_busy', lambda: False)():
                    return
                updater.check_now()
            except Exception as exc:
                log.warning('Remote update download: %s', exc)
            return
        if not self.is_safe_to_auto_update():
            set_request_state('waiting_idle', 'Waiting for the open sale to finish.')
            write_update_progress(state='waiting_idle', version=version, message='Waiting for the open sale to finish.')
            self._show_update_session('waiting_idle', version, detail='Waiting for the open sale to finish.')
            return
        can, reason = updater.can_unattended_install()
        if not can:
            if reason in ('no_installer',):
                return
            set_request_state('failed', reason)
            write_update_progress(state='failed', version=version, message=reason)
            self._show_update_session('failed', version, detail=reason)
            return
        set_request_state('installing', 'Installing the verified update.')
        write_update_progress(state='installing', version=version, message='Installing the verified update.')
        self._show_update_session('installing', version)
        try:
            ok, err = updater.install_and_restart(path, unattended=True)
        except Exception as exc:
            ok, err = False, str(exc)
        if not ok:
            set_request_state('failed', err or 'Install failed')
            write_update_progress(state='failed', version=version, message=(err or 'Install failed')[:240])
            self._show_update_session('failed', version, detail=(err or 'Try again.')[:120])
            return
        set_request_state('restarting', 'The till is restarting.')
        write_update_progress(state='restarting', version=version, message='The till is restarting.')
        clear_request()
        self._stop_services()
        QApplication.instance().quit()

    def _schedule_unattended_install(self):
        """Poll for a stable idle window, then silent-install + restart."""
        if getattr(self, '_unattended_install_started', False):
            return
        timer = getattr(self, '_unattended_timer', None)
        if timer is None:
            self._unattended_timer = QTimer(self)
            self._unattended_timer.setInterval(15000)
            self._unattended_timer.timeout.connect(self._try_unattended_install)
            timer = self._unattended_timer
        self._unattended_idle_streak = 0
        if not timer.isActive():
            timer.start()

    def _try_unattended_install(self):
        if getattr(self, '_unattended_install_started', False):
            return
        path = getattr(self, '_pending_installer_path', None) or ''
        version = getattr(self, '_pending_update_version', None) or ''
        updater = getattr(self, '_updater', None)
        if not path or not os.path.isfile(path) or not updater:
            self._unattended_idle_streak = 0
            return
        from backend.update_session import installer_version_from_path, is_newer_release
        file_ver = installer_version_from_path(path)
        latest = getattr(updater, '_latest_requested_version', '') or version
        if latest and file_ver and is_newer_release(latest, file_ver):
            self._unattended_idle_streak = 0
            return
        if not self.is_safe_to_auto_update():
            self._unattended_idle_streak = 0
            return
        self._unattended_idle_streak = int(
            getattr(self, '_unattended_idle_streak', 0) or 0) + 1
        # ~60s consecutive idle (4 x 15s) before auto-install
        if self._unattended_idle_streak < 4:
            return
        can, reason = updater.can_unattended_install()
        if not can:
            log.info('Unattended update deferred: %s', reason)
            # Missing helper/checksum ? keep manual button; stop hammering
            if reason in (
                'missing_checksum', 'helper_not_registered',
                'fail_cooldown', 'already_installed', 'blocked_version',
            ):
                try:
                    self._unattended_timer.stop()
                except Exception:
                    pass
            self._unattended_idle_streak = 0
            return
        self._unattended_install_started = True
        try:
            self._unattended_timer.stop()
        except Exception:
            pass
        log.info('Starting unattended install for v%s', version)
        try:
            ok, err = updater.install_and_restart(path, unattended=True)
            if not ok:
                self._unattended_install_started = False
                log.warning('Unattended install blocked: %s', err)
                return
            self._pending_installer_path = getattr(
                updater, '_installer_path', path) or path
            self._stop_services()
            QApplication.instance().quit()
        except Exception as e:
            self._unattended_install_started = False
            log.error('Unattended install failed: %s', e)

    def _ui_update_available(self, version, notes):
        self._pending_update_version = version
        self._pending_update_notes = notes
        self._show_update_session('available', version)

    def _ui_update_ready(self, installer_path, version):
        from backend.update_session import is_newer_release
        updater = getattr(self, '_updater', None)
        latest = ''
        if updater is not None:
            latest = getattr(updater, '_latest_requested_version', '') or ''
        known = getattr(self, '_pending_update_version', '') or ''
        newest = latest or known
        if newest and is_newer_release(newest, version):
            log.info(
                'Not showing ready installer v%s; newest published release is v%s',
                version, newest)
            return
        self._pending_installer_path = installer_path
        self._pending_update_version = version
        self._show_update_session('complete', version, percent=100)

    def _ui_force_update(self, version, reason):
        # Non-modal: same pattern as install-fail Ã¢â‚¬â€ Update button + status (no surprise OK)
        self._pending_update_version = version
        title = f'Update required: v{version}'
        try:
            self._set_status(title)
        except Exception:
            pass
        self._show_update_session('available', version)
        log.warning('Force update required (non-modal): v%s — %s', version, reason or '')

    def _restore_pending_update(self):
        """If a update was downloaded while UI was not ready, show the button."""
        import glob
        import re
        from backend.updater import _version_gt, BLOCKED_VERSIONS

        search_roots = [tempfile.gettempdir()]
        try:
            search_roots.append(os.path.join(PROJECT_ROOT, 'updates'))
        except Exception:
            pass

        # Start each session with the strip hidden. It only comes back if a
        # downloaded installer newer than this build is found below.
        self._hide_update_strip_if_stale()

        pending = getattr(self, '_pending_installer_path', None)
        if pending and os.path.isfile(pending):
            ver = getattr(self, '_pending_update_version', None) or '?'
            try:
                if ver not in BLOCKED_VERSIONS and _version_gt(ver, APP_VERSION):
                    updater = getattr(self, '_updater', None)
                    if updater is not None:
                        updater._installer_path = pending
                        updater._pending_version = ver
                    self._ui_update_ready(pending, ver)
                    try:
                        if updater is not None:
                            updater.check_now()
                    except Exception as exc:
                        log.warning('Update check after restore: %s', exc)
                    return
                try:
                    os.remove(pending)
                except Exception:
                    pass
            except Exception:
                pass
            # The pending file was for this build or older. Keep looking in the
            # cache folders instead of stopping here.
            self._pending_installer_path = None

        from backend.update_session import cached_installer_action
        best = None
        best_ver = ''
        for root in search_roots:
            pattern = os.path.join(root, 'MBT_POS_Setup_v*.exe')
            for path in glob.glob(pattern):
                m = re.search(r'_v([\d.]+)\.exe$', path, re.I)
                if not m:
                    continue
                ver = m.group(1)
                try:
                    size = os.path.getsize(path)
                except OSError:
                    size = 0
                action = cached_installer_action(
                    size, ver, APP_VERSION, BLOCKED_VERSIONS)
                if action != 'keep':
                    try:
                        os.remove(path)
                        log.info(f'Removed cached installer v{ver}: {action}')
                    except Exception:
                        pass
                    continue
                if not best_ver or _version_gt(ver, best_ver):
                    best, best_ver = path, ver
        if best:
            log.info(f"Restored pending update: v{best_ver} at {best}")
            updater = getattr(self, '_updater', None)
            if updater is not None:
                updater._installer_path = best
                updater._pending_version = best_ver
            self._ui_update_ready(best, best_ver)
            # Ask immediately whether a newer release has been published so a
            # reopened till does not sit on yesterday's installer.
            try:
                if updater is not None:
                    updater.check_now()
            except Exception as exc:
                log.warning('Update check after restore: %s', exc)
        else:
            self._hide_update_strip_if_stale()


    def _on_download_progress(self, version, percent, message):
        from desktop.utils.qt_dispatch import run_on_ui_thread

        # Read the updater's state now, on its thread: a failure message is
        # plain words (for example "Windows permission was declined...") and
        # does not have to contain the word "fail".
        failed = str(getattr(getattr(self, '_updater', None), '_progress_state', '') or '') == 'failed'

        def _show():
            text = (message or '').lower()
            if failed or 'fail' in text:
                self._show_update_session('failed', version, detail=message or 'Try again.')
                return
            if 'close and reopen' in text:
                self._show_update_session('installing', version)
                return
            if 'verif' in text or 'checking the download' in text:
                self._show_update_session('verifying', version)
                return
            if percent == 100 or 'ready' in text or 'complete' in text:
                self._show_update_session('complete', version, percent=100)
                return
            self._show_update_session('downloading', version, percent=percent)

        run_on_ui_thread(_show)

    def _show_update_session(self, state, version='', percent=None, detail=''):
        banner = getattr(self, '_update_banner', None)
        ver = version or getattr(self, '_pending_update_version', '') or ''
        # Last line of defence: never tell the cashier about an update that is
        # not newer than the build they are running.
        if state not in ('idle',) and not self._update_is_newer(ver):
            log.info(
                'Update strip hidden: v%s is not newer than running v%s',
                ver or '?', APP_VERSION)
            state = 'idle'
            self._clear_pending_update()
        if banner is not None:
            banner.show_state(state, ver, percent, detail)
        btn = getattr(self, '_update_btn', None)
        if btn is not None and state not in ('idle',):
            btn.hide()

    def _on_update_later(self):
        banner = getattr(self, '_update_banner', None)
        if banner is not None:
            banner.show_state('idle')
        ver = getattr(self, '_pending_update_version', '') or ''
        btn = getattr(self, '_update_btn', None)
        if btn is not None and ver and not self._update_is_newer(ver):
            btn.hide()
        elif btn is not None and ver:
            btn.setText(f'  Update v{ver}  ')
            btn.show()

    def _hide_update_strip_if_stale(self):
        pending = getattr(self, '_pending_update_version', '') or ''
        if pending and self._update_is_newer(pending):
            return
        self._hide_update_strip()

    def _update_is_newer(self, version) -> bool:
        from backend.update_session import is_newer_release
        return is_newer_release(version, APP_VERSION)

    def _clear_pending_update(self):
        self._pending_update_version = ''
        self._pending_update_notes = ''
        self._pending_installer_path = None
        btn = getattr(self, '_update_btn', None)
        if btn is not None:
            btn.hide()

    def _hide_update_strip(self):
        """Hide the update strip and the small Update button."""
        banner = getattr(self, '_update_banner', None)
        if banner is not None:
            banner.show_state('idle')
        self._clear_pending_update()

    def _on_update_up_to_date(self, running_version=''):
        """The update check found nothing newer than this build."""
        from desktop.utils.qt_dispatch import run_on_ui_thread

        def _hide():
            pending = getattr(self, '_pending_update_version', '') or ''
            if pending and self._update_is_newer(pending):
                # A newer installer is already downloaded and waiting.
                return
            self._hide_update_strip()

        run_on_ui_thread(_hide)

    def _on_update_retry(self):
        ver = getattr(self, '_pending_update_version', '') or ''
        self._show_update_session('available', ver)
        updater = getattr(self, '_updater', None)
        if updater is not None:
            updater.check_now()

    def _on_update_install_clicked(self):
        version = getattr(self, '_pending_update_version', None) or ''
        path = getattr(self, '_pending_installer_path', None) or ''
        updater = getattr(self, '_updater', None)
        latest = ''
        if updater is not None:
            latest = getattr(updater, '_latest_requested_version', '') or updater.get_pending_version() or ''
        from backend.update_session import installer_version_from_path, is_newer_release
        file_ver = installer_version_from_path(path)
        newest = latest or version
        if newest and file_ver and is_newer_release(newest, file_ver):
            self._pending_installer_path = None
            self._show_update_session('available', newest)
            if updater is not None:
                updater.check_now()
            return
        if not path or not os.path.isfile(path):
            self._show_update_session(
                'failed', version, detail='The update file is not ready yet.')
            return
        self._show_update_session('installing', version)
        app = QApplication.instance()
        if app is not None:
            app.processEvents()
        if updater is None:
            self._show_update_session('failed', version, detail='Try again.')
            return
        try:
            ok, err = updater.install_and_restart(path, unattended=False)
        except Exception as e:
            log.error('Install update: %s', e)
            self._show_update_session('failed', version, detail='Try again.')
            return
        if not ok:
            info = getattr(updater, 'last_install_failure', None) or {}
            if info.get('soft'):
                self._show_update_session('complete', version, percent=100)
                return
            line = info.get('line') or (err or 'Try again.').split('\n', 1)[0]
            self._show_update_session('failed', version, detail=line[:120])
            from desktop.utils.quiet_ui import action_fail
            action_fail(self, line[:120] or 'The update was not started.')
            return
        from desktop.utils.quiet_ui import action_ok
        action_ok(self, 'The update is installing.')
        self._pending_installer_path = getattr(updater, '_installer_path', path) or path
        self._stop_services()
        if app is not None:
            app.quit()

    def _on_update_btn_clicked(self):
        version = getattr(self, '_pending_update_version', None) or ''
        path = getattr(self, '_pending_installer_path', None) or ''
        if path and os.path.isfile(path):
            self._show_update_session('complete', version, percent=100)
            return
        self._on_update_retry()

    def _stop_services(self):
        """Tear down everything ``_start_services`` armed.

        Logout hides this window but the object survives until Qt deletes it,
        so any poller left running keeps hitting the database and the network
        under the previous user's session.
        """
        self._services_started = False
        updater = getattr(self, '_updater', None)
        if updater:
            try:
                updater.stop()
            except Exception:
                pass
        self._updater = None
        for attr in ('_svc_net', '_svc_lic', '_svc_diag', '_svc_sched'):
            svc = getattr(self, attr, None)
            if svc:
                try:
                    svc.stop()
                except Exception:
                    pass
            setattr(self, attr, None)
        for module, func in (
            ('backend.cloud_backup', 'stop_cloud_backup_service'),
            ('backend.local_db_backup', 'stop_local_backup_scheduler'),
            ('backend.cloud.report_engine', 'stop_report_scheduler'),
            ('backend.cloudflare_setup', 'stop_auto_cloudflare'),
        ):
            try:
                mod = __import__(module, fromlist=[func])
                getattr(mod, func)()
            except Exception as e:
                log.debug('%s.%s: %s', module, func, e)
        try:
            from desktop.utils.lifecycle import stop_timers
            stopped = stop_timers(self)
            if stopped:
                log.info('Stopped %d window timer(s) during teardown', stopped)
        except Exception:
            pass

    # ?? UI ?????????????????????????????????????????????????????????????????????
    def _build_ui(self):
        central = QWidget()
        central.setObjectName("appRoot")
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        from desktop.utils.shell_splitter import ShellSplitter
        split = ShellSplitter(Qt.Horizontal)
        split.set_reset_callback(self._reset_sidebar_width)
        self._shell_splitter = split

        self._sidebar = self._build_sidebar()
        split.addWidget(self._sidebar)

        right = QWidget(); right.setObjectName("content")
        rl = QVBoxLayout(right); rl.setContentsMargins(0,0,0,0); rl.setSpacing(0)
        rl.addWidget(self._build_topbar())
        from desktop.utils.update_session_banner import UpdateSessionBanner
        self._update_banner = UpdateSessionBanner()
        self._update_banner.install_clicked.connect(self._on_update_install_clicked)
        self._update_banner.later_clicked.connect(self._on_update_later)
        self._update_banner.retry_clicked.connect(self._on_update_retry)
        rl.addWidget(self._update_banner)
        self._stack = QStackedWidget(); self._stack.setObjectName("pageStack")
        rl.addWidget(self._stack)
        rl.addWidget(self._build_statusbar())
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        root.addWidget(split, 1)

        self._restore_sidebar_prefs()
        self._connect_sidebar()
        self._apply_sidebar_state(persist=False)

    def _build_sidebar(self):
        # Width is applied by _apply_sidebar_state (never fixed here or in QSS).
        sb = QWidget(); sb.setObjectName("sidebar")
        # QWidget backgrounds need styled-background or light QSS never paints
        sb.setAttribute(Qt.WA_StyledBackground, True)
        sb.setAutoFillBackground(True)
        self._sidebar = sb
        sl = QVBoxLayout(sb); sl.setContentsMargins(0,0,0,0); sl.setSpacing(0)

        # Logo block ? HD mark + MBT / POS SYSTEM
        lw = QWidget(); lw.setObjectName("sidebarLogo"); lw.setFixedHeight(80)
        ll = QHBoxLayout(lw)
        ll.setContentsMargins(16, 12, 16, 12); ll.setSpacing(12)
        ll.setAlignment(Qt.AlignVCenter)
        logo = _make_logo_label(44, 44)
        logo.setFixedSize(48, 48)
        brand = QVBoxLayout(); brand.setSpacing(0); brand.setContentsMargins(0, 0, 0, 0)
        t1 = QLabel("MBT"); t1.setObjectName("sidebarLogoText")
        t2 = QLabel("POS SYSTEM"); t2.setObjectName("sidebarLogoSub")
        brand.addWidget(t1); brand.addWidget(t2)
        toggle = QPushButton()
        toggle.setObjectName("sidebarToggle")
        toggle.setCursor(Qt.PointingHandCursor)
        toggle.setFocusPolicy(Qt.StrongFocus)
        toggle.setFlat(True)
        toggle.setToolTip("Collapse navigation")
        ll.addWidget(logo); ll.addLayout(brand, 1); ll.addWidget(toggle, 0, Qt.AlignVCenter)
        sl.addWidget(lw)
        self._sidebar_logo_row = lw
        self._sidebar_logo = logo
        self._sidebar_brand = (t1, t2)
        self._sidebar_toggle = toggle

        sl.addSpacing(8)

        # Navigation ? scrollable when many tabs / short displays
        self._nav = {}
        perms = self.user_data.get('user', {}).get('tab_permissions', [])
        role  = self.user_data.get('user', {}).get('role', '')
        from roles import visible_tabs
        shown = set(visible_tabs(role, perms))
        # A cashier or viewer only keeps Inventory when that account can view it.
        # A saved tab without the permission stays hidden. An explicit grant shows it.
        if str(role or '').strip().lower() in ('cashier', 'viewer'):
            from desktop.utils.security import has_permission
            if has_permission(self.user_data, 'inventory.view'):
                shown.add('inventory')
            else:
                shown.discard('inventory')
        # Painted vector icons (no emoji / ASCII glyph placeholders)
        from desktop.utils.nav_icons import nav_icon
        from PyQt5.QtCore import QSize
        tabs  = [
            ('dashboard',   'Dashboard'),
            ('sales',       'Point of Sale'),
            ('receipts',    'Receipts'),
            ('inventory',   'Inventory'),
            ('consumption', 'Internal Consumption'),
            ('debt',        'Debt Management'),
            ('accounting',  'Finance'),
            ('reports',     'Reports'),
            ('notes',       'Notes'),
            ('ai_ops',      'AI Operations'),
            ('admin',       'Users && Access'),
            ('settings',    'Settings'),
            ('security',    'Security'),
            ('license',     'License'),
            ('diagnostics', 'Diagnostics'),
        ]
        nav_scroll = QScrollArea()
        nav_scroll.setObjectName('posNavScroll')
        nav_scroll.setWidgetResizable(True)
        nav_scroll.setFrameShape(QFrame.NoFrame)
        nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        nav_scroll.setStyleSheet("QScrollArea{border:none;background:transparent;}")
        try:
            from desktop.utils.no_wheel_small_scroll import mark_wheel_scroll
            mark_wheel_scroll(nav_scroll, True)
        except Exception:
            pass
        nav_body = QWidget()
        nav_body.setStyleSheet("background:transparent;")
        nv = QVBoxLayout(nav_body)
        nv.setContentsMargins(0, 6, 0, 6)
        nv.setSpacing(2)
        for tid, lbl in tabs:
            if tid == 'license':
                if role != 'superadmin':
                    continue
            elif tid == 'security':
                # Security cannot be assigned below Super Admin. Shop managers
                # who may read the audit trail still reach it through that permission.
                if role != 'superadmin':
                    from desktop.utils.security import has_permission
                    if not has_permission(self.user_data.get('user') or {'role': role}, 'audit.view'):
                        continue
            elif tid not in shown:
                continue
            btn = QPushButton(f"  {lbl}")
            btn.setObjectName("navBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setProperty('navLabel', lbl)
            btn.setToolTip(lbl)
            btn.setAccessibleName(lbl)
            try:
                btn.setIcon(nav_icon(tid, 18))
                btn.setIconSize(QSize(18, 18))
            except Exception:
                pass
            btn.clicked.connect(lambda _, t=tid: self._goto(t))
            nv.addWidget(btn)
            self._nav[tid] = btn
        nv.addStretch()
        nav_scroll.setWidget(nav_body)
        sl.addWidget(nav_scroll, 1)

        # User panel
        uw = QWidget(); uw.setObjectName("sidebarUser")
        ul = QVBoxLayout(uw); ul.setContentsMargins(16, 14, 16, 14); ul.setSpacing(4)
        u  = self.user_data.get('user', {})
        un = QLabel(u.get('full_name') or u.get('username', ''))
        un.setObjectName("sidebarUserName")
        ur = QLabel(u.get('role', '').upper())
        ur.setObjectName("sidebarUserRole")
        lo = QPushButton("Sign Out"); lo.setObjectName("logoutBtn")
        lo.setCursor(Qt.PointingHandCursor); lo.clicked.connect(self._logout)
        lo.setToolTip('Sign out')
        lo.setAccessibleName('Sign out')
        ul.addWidget(un); ul.addWidget(ur); ul.addWidget(lo)
        sl.addWidget(uw)
        self._sidebar_user = uw
        self._sidebar_user_labels = (un, ur)
        self._sidebar_logout = lo
        return sb

    def _sidebar_screen_width(self) -> int:
        try:
            screen = _screen_for_widget(self)
            if screen is not None and screen.availableGeometry().width() > 0:
                return int(screen.availableGeometry().width())
        except Exception:
            pass
        return 0

    def _sidebar_window_width(self) -> int:
        try:
            return max(int(self.width()), int(self.minimumWidth()))
        except Exception:
            return 0

    def _restore_sidebar_prefs(self):
        from desktop.utils.sidebar_prefs import load_sidebar_prefs
        prefs = load_sidebar_prefs(
            available_width=self._sidebar_screen_width(),
            window_width=self._sidebar_window_width())
        self._sidebar_collapsed = bool(prefs['collapsed'])
        self._sidebar_width = int(prefs['width'])

    def _connect_sidebar(self):
        if getattr(self, '_sidebar_connected', False):
            return
        toggle = getattr(self, '_sidebar_toggle', None)
        if toggle is not None:
            toggle.clicked.connect(self._toggle_sidebar)
        split = getattr(self, '_shell_splitter', None)
        if split is not None:
            split.splitterMoved.connect(self._on_sidebar_splitter_moved)
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(450)
        timer.timeout.connect(self._persist_sidebar_prefs)
        self._sidebar_save_timer = timer
        sidebar = getattr(self, '_sidebar', None)
        if sidebar is not None:
            sidebar.installEventFilter(self)
        try:
            from PyQt5.QtWidgets import QShortcut
            from PyQt5.QtGui import QKeySequence
            shortcut = QShortcut(QKeySequence('Ctrl+B'), self)
            shortcut.setContext(Qt.ApplicationShortcut)
            shortcut.activated.connect(self._toggle_sidebar)
            self._sidebar_shortcut = shortcut
        except Exception as e:
            log.debug('sidebar shortcut: %s', e)
        self._sidebar_connected = True

    def _toggle_sidebar(self, *_args):
        self._sidebar_collapsed = not bool(getattr(self, '_sidebar_collapsed', False))
        self._apply_sidebar_state(persist=True)

    def _reset_sidebar_width(self, *_args):
        from desktop.utils.sidebar_prefs import default_sidebar_state
        _collapsed, width = default_sidebar_state(self._sidebar_screen_width())
        self._sidebar_width = int(width)
        self._apply_sidebar_state(persist=True)

    @staticmethod
    def _repolish(widget):
        try:
            style = widget.style()
            style.unpolish(widget)
            style.polish(widget)
        except Exception:
            pass

    _NAV_LABEL_CHROME = 72

    def _elide_nav_label(self, btn, label: str, width: int) -> str:
        try:
            from PyQt5.QtGui import QFontMetrics
            available = max(36, int(width) - self._NAV_LABEL_CHROME)
            return QFontMetrics(btn.font()).elidedText(
                str(label), Qt.ElideRight, available)
        except Exception:
            return str(label)

    def _on_sidebar_resized(self):
        if getattr(self, '_sidebar_collapsed', False):
            return
        sidebar = getattr(self, '_sidebar', None)
        if sidebar is None:
            return
        width = int(sidebar.width())
        if width == int(getattr(self, '_nav_label_width', -1) or -1):
            return
        self._nav_label_width = width
        self._relabel_nav(width)

    def _relabel_nav(self, width: int, collapsed: bool = None):
        if collapsed is None:
            collapsed = bool(getattr(self, '_sidebar_collapsed', False))
        for tid, btn in (getattr(self, '_nav', {}) or {}).items():
            raw = btn.property('navLabel') or self._TAB_LABELS.get(tid, tid.title())
            title = str(raw).replace('&&', '&')
            btn.setToolTip(title)
            btn.setAccessibleName(title)
            btn.setText('' if collapsed else '  ' + self._elide_nav_label(btn, raw, width))

    def _apply_sidebar_chrome(self, collapsed: bool, width: int):
        toggle = getattr(self, '_sidebar_toggle', None)
        if toggle is not None:
            tip = 'Expand navigation' if collapsed else 'Collapse navigation'
            toggle.setToolTip(tip)
            toggle.setAccessibleName(tip)
            try:
                from desktop.utils.nav_icons import apply_button_icon
                apply_button_icon(
                    toggle, 'sidebar_expand' if collapsed else 'sidebar_collapse', 16)
            except Exception:
                pass
        row = getattr(self, '_sidebar_logo_row', None)
        if row is not None and row.layout() is not None:
            row.layout().setContentsMargins(
                *((12, 12, 12, 12) if collapsed else (16, 12, 16, 12)))
        logo = getattr(self, '_sidebar_logo', None)
        if logo is not None:
            logo.setVisible(not collapsed)
        for label in (getattr(self, '_sidebar_brand', None) or ()):
            label.setVisible(not collapsed)
        self._relabel_nav(width, collapsed=collapsed)
        for btn in (getattr(self, '_nav', {}) or {}).values():
            btn.setProperty('navCollapsed', bool(collapsed))
            self._repolish(btn)
        for label in (getattr(self, '_sidebar_user_labels', None) or ()):
            label.setVisible(not collapsed)
        logout = getattr(self, '_sidebar_logout', None)
        if logout is not None:
            logout.setText('' if collapsed else 'Sign Out')
            logout.setProperty('navCollapsed', bool(collapsed))
            try:
                from desktop.utils.nav_icons import apply_button_icon
                if collapsed:
                    apply_button_icon(logout, 'signout', 16)
                else:
                    logout.setIcon(QIcon())
            except Exception:
                pass
            self._repolish(logout)
        user = getattr(self, '_sidebar_user', None)
        if user is not None:
            user.setProperty('navCollapsed', bool(collapsed))
            if user.layout() is not None:
                user.layout().setContentsMargins(
                    *((10, 10, 10, 10) if collapsed else (16, 14, 16, 14)))
            self._repolish(user)

    def _apply_sidebar_state(self, persist: bool = True):
        sidebar = getattr(self, '_sidebar', None)
        if sidebar is None:
            return
        from desktop.utils.sidebar_prefs import (
            COLLAPSED_WIDTH, EXPANDED_MIN, clamp_sidebar_width, max_width_for_window,
        )
        collapsed = bool(getattr(self, '_sidebar_collapsed', False))
        window_width = self._sidebar_window_width()
        width = clamp_sidebar_width(
            getattr(self, '_sidebar_width', None), window_width)
        self._sidebar_width = width
        target = COLLAPSED_WIDTH if collapsed else width
        self._nav_label_width = -1
        self._sidebar_applying = True
        sidebar.setUpdatesEnabled(False)
        try:
            self._apply_sidebar_chrome(collapsed, target)
            if collapsed:
                sidebar.setMinimumWidth(COLLAPSED_WIDTH)
                sidebar.setMaximumWidth(COLLAPSED_WIDTH)
            else:
                sidebar.setMinimumWidth(EXPANDED_MIN)
                sidebar.setMaximumWidth(max_width_for_window(window_width))
            split = getattr(self, '_shell_splitter', None)
            if split is not None:
                total = max(int(split.width()), window_width, target + 1)
                split.setSizes([target, max(1, total - target)])
                handle = split.handle(1)
                if handle is not None:
                    handle.setEnabled(not collapsed)
                    handle.setCursor(Qt.ArrowCursor if collapsed else Qt.SplitHCursor)
                    handle.update()
        finally:
            sidebar.setUpdatesEnabled(True)
            self._sidebar_applying = False
        if persist:
            self._queue_sidebar_save()

    def _on_sidebar_splitter_moved(self, _pos: int = 0, _index: int = 0):
        if getattr(self, '_sidebar_applying', False) or getattr(self, '_sidebar_collapsed', False):
            return
        sidebar = getattr(self, '_sidebar', None)
        if sidebar is None:
            return
        from desktop.utils.sidebar_prefs import clamp_sidebar_width
        width = clamp_sidebar_width(sidebar.width(), self._sidebar_window_width())
        if width != int(getattr(self, '_sidebar_width', 0) or 0):
            self._sidebar_width = width
            self._relabel_nav(width)
        self._queue_sidebar_save()

    def _reclamp_sidebar_for_window(self):
        sidebar = getattr(self, '_sidebar', None)
        split = getattr(self, '_shell_splitter', None)
        if sidebar is None or split is None or getattr(self, '_sidebar_applying', False):
            return
        if getattr(self, '_sidebar_collapsed', False):
            return
        from desktop.utils.sidebar_prefs import EXPANDED_MIN, max_width_for_window
        allowed = max_width_for_window(self._sidebar_window_width())
        sidebar.setMinimumWidth(EXPANDED_MIN)
        sidebar.setMaximumWidth(allowed)
        if sidebar.width() > allowed:
            self._sidebar_applying = True
            try:
                total = max(int(split.width()), self._sidebar_window_width())
                split.setSizes([allowed, max(1, total - allowed)])
            finally:
                self._sidebar_applying = False
            self._relabel_nav(allowed)

    def _queue_sidebar_save(self):
        timer = getattr(self, '_sidebar_save_timer', None)
        if timer is None:
            self._persist_sidebar_prefs()
            return
        timer.start()

    def _persist_sidebar_prefs(self):
        from desktop.utils.sidebar_prefs import save_sidebar_prefs
        if not save_sidebar_prefs(
            bool(getattr(self, '_sidebar_collapsed', False)),
            getattr(self, '_sidebar_width', None),
        ):
            log.debug('sidebar preference not saved')

    def _build_topbar(self):
        bar = QWidget(); bar.setObjectName("topbar"); bar.setFixedHeight(56)
        bar.setAttribute(Qt.WA_StyledBackground, True)
        bar.setAutoFillBackground(True)
        self._topbar = bar
        lay = QHBoxLayout(bar); lay.setContentsMargins(PADDING, 0, PADDING, 0); lay.setSpacing(12)

        self._page_title = QLabel("Dashboard"); self._page_title.setObjectName("pageTitle")
        lay.addWidget(self._page_title); lay.addStretch()

        # Connection badge ? painted green online/offline dot (no tofu ?)
        conn_wrap = QWidget()
        conn_lay = QHBoxLayout(conn_wrap)
        conn_lay.setContentsMargins(0, 0, 0, 0)
        conn_lay.setSpacing(6)
        self._conn_dot = QLabel()
        self._conn_dot.setFixedSize(12, 12)
        try:
            from desktop.utils.nav_icons import action_icon
            self._conn_dot.setPixmap(action_icon('online', 10, accent=C['ok']).pixmap(10, 10))
        except Exception:
            pass
        self._conn_lbl = QLabel('Online')
        self._conn_lbl.setObjectName('connBadge')
        self._conn_lbl.setStyleSheet(
            f"color:{C['ok']}; font-size:12px; font-weight:600; background:transparent;")
        conn_lay.addWidget(self._conn_dot)
        conn_lay.addWidget(self._conn_lbl)
        lay.addWidget(conn_wrap)
        self._conn_wrap = conn_wrap

        self._sync_lbl = QLabel(""); self._sync_lbl.setObjectName("syncLbl")
        lay.addWidget(self._sync_lbl)

        self._update_btn = QPushButton("  Update  ")
        self._update_btn.setObjectName("updateBtn")
        self._update_btn.setCursor(Qt.PointingHandCursor)
        gold_fg = C.get('gold_fg', '#0A0F1A')
        r = RADIUS['md']
        self._update_btn.setStyleSheet(
            f"QPushButton#updateBtn {{ background:{C['gold']}; color:{gold_fg};"
            f" font-weight:700; font-size:12px; border:none; border-radius:{r}px;"
            f" padding:6px 12px; min-height:36px; }}"
            f"QPushButton#updateBtn:hover {{ background:{C['gold_lt']}; }}"
        )
        self._update_btn.clicked.connect(self._on_update_btn_clicked)
        self._update_btn.hide()
        lay.addWidget(self._update_btn)
        self._update_bar = QProgressBar()
        self._update_bar.setObjectName('updateBar')
        self._update_bar.setFixedSize(120, 8)
        self._update_bar.setTextVisible(False)
        self._update_bar.setRange(0, 100)
        self._update_bar.setValue(0)
        self._update_bar.hide()
        lay.addWidget(self._update_bar)

        web_btn = QPushButton("Live Dashboard")
        web_btn.setObjectName("refreshBtn")
        web_btn.setCursor(Qt.PointingHandCursor)
        web_btn.setToolTip(
            "Choose which dashboard to open:\n"
            "this shop, the owner portal, or the remote shop address.")
        web_btn.clicked.connect(self._open_web_dashboard)
        try:
            from desktop.utils.nav_icons import apply_button_icon
            apply_button_icon(web_btn, 'live', 15)
        except Exception:
            pass
        lay.addWidget(web_btn)

        ref_btn = QPushButton("Refresh"); ref_btn.setObjectName("refreshBtn")
        ref_btn.setCursor(Qt.PointingHandCursor); ref_btn.clicked.connect(self._manual_refresh)
        try:
            from desktop.utils.nav_icons import apply_button_icon
            apply_button_icon(ref_btn, 'refresh', 15)
        except Exception:
            pass
        lay.addWidget(ref_btn)

        from desktop.utils.widgets import ThemeSwitchBar
        self._theme_btn = ThemeSwitchBar(on_toggle=self._on_theme_change)
        lay.addWidget(self._theme_btn)

        self._clk = QLabel(); self._clk.setObjectName("clockLbl")
        lay.addWidget(self._clk)

        t = QTimer(self); t.timeout.connect(self._tick); t.start(1000); self._tick()
        return bar

    def _build_statusbar(self):
        bar = QWidget(); bar.setObjectName("statusBar"); bar.setFixedHeight(36)
        # QWidget ignores QSS backgrounds unless styled-background is on ?
        # without this, light mode can leave a dark parent/chrome strip.
        bar.setAttribute(Qt.WA_StyledBackground, True)
        bar.setAutoFillBackground(True)
        self._status_bar = bar
        lay = QHBoxLayout(bar); lay.setContentsMargins(PADDING, 0, PADDING, 0)
        l = QLabel("MBT POS \u00b7 MugoByte Technologies"); l.setObjectName("statusLeft")
        runtime = "EXE" if getattr(sys, 'frozen', False) else "DEV"
        # Production chrome: version only ? RC / DEV:python stay in tooltip (not footer).
        r = QLabel(f"v{APP_VERSION}")
        r.setObjectName("statusRight")
        r.setToolTip(
            f"Version: {APP_VERSION}\n"
            f"Build: {APP_BUILD_TAG}\n"
            f"Runtime: {runtime}\n"
            f"Executable: {sys.executable}\n"
            f"Database: {get_db_path()}"
        )
        lay.addWidget(l); lay.addStretch(); lay.addWidget(r)
        self._tint_statusbar()
        return bar

    def _tint_chrome_widget(self, widget, object_name: str, bg_key: str,
                            border_side: str = None):
        """Force a chrome strip to live ThemeManager colors (palette + object QSS)."""
        if widget is None:
            return
        from PyQt5.QtGui import QColor, QPalette
        bg = QColor(C.get(bg_key, C.get('panel')))
        fg = QColor(C.get('text2', '#3C5270'))
        widget.setAttribute(Qt.WA_StyledBackground, True)
        widget.setAutoFillBackground(True)
        pal = widget.palette()
        pal.setColor(QPalette.Window, bg)
        pal.setColor(QPalette.Base, bg)
        pal.setColor(QPalette.WindowText, fg)
        pal.setColor(QPalette.Text, fg)
        widget.setPalette(pal)
        border = ''
        if border_side == 'right':
            border = f" border-right:1px solid {C.get('border')};"
        elif border_side == 'bottom':
            border = f" border-bottom:1px solid {C.get('border')};"
        elif border_side == 'top':
            border = f" border-top:1px solid {C.get('border')};"
        widget.setStyleSheet(
            f"QWidget#{object_name} {{ background:{C.get(bg_key)};{border} }}")

    def _tint_statusbar(self):
        """Keep footer panel in sync with ThemeManager palette (light/dark)."""
        bar = getattr(self, '_status_bar', None)
        if bar is None:
            return
        self._tint_chrome_widget(bar, 'statusBar', 'panel', border_side='top')
        # Labels stay readable on the tinted strip
        bar.setStyleSheet(
            f"QWidget#statusBar {{ background:{C.get('panel')}; "
            f"border-top:1px solid {C.get('border')}; }}"
            f"QLabel#statusLeft, QLabel#statusRight {{ color:{C.get('text2')}; "
            f"background:transparent; font-size:11px; }}"
        )

    def _build_tabs(self):
        """Compat: ensure all nav tabs exist (prefer lazy _ensure_tab / warm)."""
        for tid in list(getattr(self, '_nav', {}).keys()):
            self._ensure_tab(tid)

    # ?? Navigation ??????????????????????????????????????????????????????????????
    _TAB_LABELS = {
        'dashboard':'Dashboard', 'sales':'Point of Sale', 'receipts':'Receipts',
        'inventory':'Inventory',
        'consumption':'Internal Consumption',
        'debt':'Debt Management',
        'accounting':'Finance',
        'reports':'Reports', 'notes':'Notes', 'ai_ops':'AI Operations',
        'admin':'Users & Access',
        'settings':'Settings', 'security':'Security & Super-Admin',
        'license':'License & Subscription', 'diagnostics':'Diagnostics',
    }

    def _goto(self, tid: str):
        if tid not in getattr(self, '_nav', {}):
            return
        prev = getattr(self, '_active_tab_id', None)
        if prev == 'settings' and tid != 'settings':
            settings = (getattr(self, '_tabs', {}) or {}).get('settings')
            if settings is not None and hasattr(settings, 'has_unsaved') and settings.has_unsaved():
                answer = QMessageBox.question(
                    self, 'Unsaved settings',
                    'Settings has changes that are not saved. Leave without saving?',
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if answer != QMessageBox.Yes:
                    nav = getattr(self, '_nav', {}) or {}
                    for bid, btn in nav.items():
                        btn.setChecked(bid == 'settings')
                    return
        # Leaving sales while maximized ? restore shell chrome + cart split
        if prev == 'sales' and tid != 'sales':
            sales = self._tabs.get('sales')
            if sales is not None:
                if getattr(self, '_pos_focus_mode', False) and hasattr(sales, 'set_focus_mode'):
                    sales.set_focus_mode(False)
                elif getattr(self, '_pos_focus_mode', False):
                    self.set_pos_focus_mode(False)
                if hasattr(sales, 'set_cart_maximized'):
                    try:
                        sales.set_cart_maximized(False)
                    except Exception:
                        pass
            elif getattr(self, '_pos_focus_mode', False):
                self.set_pos_focus_mode(False)
        if prev and prev != tid and prev in getattr(self, '_tabs', {}):
            try:
                from desktop.utils.auto_fill import AutoFillService
                AutoFillService.on_module_leave(
                    prev, self._tabs.get(prev), self._cfg() if hasattr(self, '_cfg') else {})
            except Exception:
                pass
            # Inventory edits must not leave POS with stale stock cards
            if prev == 'inventory' and 'sales' in getattr(self, '_tabs', {}):
                sales = self._tabs.get('sales')
                if sales is not None and hasattr(sales, 'invalidate_catalog'):
                    try:
                        sales.invalidate_catalog()
                    except Exception:
                        pass
        if prev != tid:
            try:
                from desktop.utils.audio_manager import play as _audio_play
                _audio_play('nav_switch')
            except Exception:
                pass
        self._ensure_tab(tid)
        for bid, btn in self._nav.items():
            btn.setChecked(bid == tid)
        self._page_title.setText(self._TAB_LABELS.get(tid, tid.title()))
        if tid in self._tabs:
            self._stack.setCurrentWidget(self._tabs[tid])
            tab = self._tabs[tid]
            self._active_tab_id = tid
            if hasattr(tab, 'on_show'):
                try: tab.on_show()
                except Exception as e: log.warning(f"on_show {tid}: {e}")
            if tid == 'consumption' and getattr(self, '_pending_consumption_report', False):
                self._pending_consumption_report = False
                if hasattr(tab, 'open_report'):
                    try:
                        tab.open_report()
                    except Exception as e:
                        log.warning(f"open_report consumption: {e}")
        # Keep AI context engine aware of the active module
        try:
            ai = getattr(self, '_ai_panel', None)
            if ai is not None:
                ai.set_module(tid)
        except Exception as e:
            log.debug('ai set_module: %s', e)
        # Re-dock Copilot FAB (hidden on Dashboard ? chart/stat clearance)
        try:
            self._position_ai_chrome()
        except Exception:
            pass

    def set_pos_focus_mode(self, enabled: bool):
        """Hide/show sidebar + topbar so Point of Sale fills the window (U04)."""
        enabled = bool(enabled)
        self._pos_focus_mode = enabled
        side = getattr(self, '_sidebar', None)
        top = getattr(self, '_topbar', None)
        if side is not None:
            side.setVisible(not enabled)
        if top is not None:
            top.setVisible(not enabled)
        # Esc exits focus mode (ApplicationShortcut so it works while typing in search)
        try:
            from PyQt5.QtWidgets import QShortcut
            from PyQt5.QtGui import QKeySequence
            sc = getattr(self, '_pos_focus_esc', None)
            if enabled:
                if sc is None:
                    sc = QShortcut(QKeySequence(Qt.Key_Escape), self)
                    sc.setContext(Qt.ApplicationShortcut)
                    sc.activated.connect(self._exit_pos_focus_mode)
                    self._pos_focus_esc = sc
                sc.setEnabled(True)
            elif sc is not None:
                sc.setEnabled(False)
        except Exception as e:
            log.debug('pos focus Esc shortcut: %s', e)

    def _exit_pos_focus_mode(self):
        """Esc / restore ? cart maximize first, then sync SalesTab focus chrome."""
        try:
            app = QApplication.instance()
            if app is not None and app.activeModalWidget() is not None:
                return  # let dialogs keep Esc for close/cancel
        except Exception:
            pass
        sales = self._tabs.get('sales') if hasattr(self, '_tabs') else None
        if sales is not None and getattr(sales, '_cart_maximized', False):
            if hasattr(sales, 'set_cart_maximized'):
                sales.set_cart_maximized(False)
            return
        if not getattr(self, '_pos_focus_mode', False):
            return
        if sales is not None and hasattr(sales, 'set_focus_mode'):
            sales.set_focus_mode(False)
        else:
            self.set_pos_focus_mode(False)

    def _install_ai_assistant(self):
        """Mount floating AI FAB + slide-over panel + Full Workspace."""
        try:
            from desktop.widgets.ai_assistant import AiAssistantPanel, AiFabButton
            self._ai_panel = AiAssistantPanel(self)
            self._ai_fab = AiFabButton(self)
            self._ai_fab.clicked.connect(self._ai_panel.toggle)
            self._ai_fab.show()
            self._ai_fab.raise_()
            self._ai_workspace = None
            self._ai_ws_active = False
            QTimer.singleShot(0, self._position_ai_chrome)
        except Exception as e:
            log.warning('AI assistant install failed: %s', e)
            self._ai_panel = None
            self._ai_fab = None
            self._ai_workspace = None

    def enter_ai_full_workspace(self):
        """Overlay Full Workspace; POS tabs stay loaded underneath."""
        try:
            from desktop.widgets.ai_workspace import AiFullWorkspace
            central = self.centralWidget()
            if central is None:
                return
            if self._ai_workspace is None:
                self._ai_workspace = AiFullWorkspace(self)
                self._ai_workspace.closed.connect(self.exit_ai_full_workspace)
            self._ai_ws_prev_tab = getattr(self, '_active_tab_id', None)
            if getattr(self, '_ai_panel', None):
                self._ai_panel.hide()
            if getattr(self, '_ai_fab', None):
                self._ai_fab.hide()
            self._ai_ws_active = True
            self._ai_workspace.setGeometry(central.rect())
            mod = getattr(self, '_active_tab_id', None) or 'dashboard'
            self._ai_workspace.enter(mod)
            self._ai_workspace.show()
            self._ai_workspace.raise_()
        except Exception as e:
            log.exception('enter full workspace')
            QMessageBox.warning(self, 'Copilot', f'Could not open Full Workspace:\n{e}')

    def exit_ai_full_workspace(self):
        """Leave Full Workspace; restore FAB and previous POS screen."""
        self._ai_ws_active = False
        ws = getattr(self, '_ai_workspace', None)
        if ws is not None:
            try:
                from desktop.utils.lifecycle import stop_timers
                stop_timers(ws)
            except Exception:
                pass
            ws.hide()
        fab = getattr(self, '_ai_fab', None)
        if fab is not None:
            fab.show()
            fab.raise_()
        self._position_ai_chrome()
        # POS stack/tabs never unloaded ? user returns to same place

    def _position_ai_chrome(self):
        if getattr(self, '_ai_ws_active', False):
            return
        fab = getattr(self, '_ai_fab', None)
        panel = getattr(self, '_ai_panel', None)
        if fab is not None:
            # Dashboard owns a quick-action FAB + payment charts at the fold ?
            # hide Copilot chip here so it never covers By Payment / last KPI row.
            # Point of Sale: the checkout rail fills its own bottom-right corner
            # with the Sale Actions pad + Complete Sale, so a floating chip lands
            # on top of them. AI stays one click away via the sidebar (AI
            # Operations) — quiet-POS wins over an overlay during checkout.
            active = getattr(self, '_active_tab_id', None) or ''
            if active in ('dashboard', 'sales', 'consumption'):
                fab.hide()
            else:
                fab.show()
                fab.move(self.width() - fab.width() - 28, self.height() - fab.height() - 120)
                fab.raise_()
                try:
                    fab.refresh_theme()
                except Exception:
                    pass
        if panel is not None and panel.isVisible():
            try:
                panel._reposition()
                panel.raise_()
            except Exception:
                pass

    # ?? Theme ???????????????????????????????????????????????????????????????????
    def _read_theme_pref(self) -> bool:
        """True if shop prefers light theme."""
        try:
            cfg = self._cfg() or {}
            theme = str(cfg.get('theme') or cfg.get('ui_theme') or 'dark').lower()
            return theme == 'light'
        except Exception:
            return False

    def _on_theme_change(self, is_light: bool):
        """ThemeToggleBtn / sales / dashboard ? single apply path via _sync_theme_ui."""
        self._sync_theme_ui(is_light, persist=True)

    def _load_saved_theme(self):
        """
        Boot already applied the saved theme before widgets were built.
        Only run a full sync if preference drifted (should be rare).
        """
        try:
            want_light = getattr(self, '_boot_is_light', None)
            if want_light is None:
                want_light = self._read_theme_pref()
            if bool(want_light) == bool(ThemeManager.is_light()):
                # Ensure window does not override app QSS (light hybrid fix)
                self.setStyleSheet('')
                self._refresh_chrome_styles()
                return
            self._sync_theme_ui(bool(want_light), persist=False)
        except Exception as e:
            log.warning(f'Load theme: {e}')

    def _apply_app_theme(self, is_light: bool, persist: bool = True):
        """Apply theme from dashboard / sales / saved preference."""
        self._sync_theme_ui(is_light, persist=persist)

    def _theme_overlay_show(self):
        """Blocking-feel-free progress cover while theme QSS + tabs retint."""
        if getattr(self, '_theme_overlay', None) is None:
            ov = QWidget(self)
            ov.setObjectName('mbtThemeOverlay')
            # Use live palette so overlay is not stuck on dark hex in light mode
            ov.setStyleSheet(
                f"QWidget#mbtThemeOverlay {{ background: {qss_alpha(C['app'], 0.72)}; }}"
                f"QLabel#mbtThemeOverlayLbl {{ color: {C['text']}; font-size: 15px; font-weight: 700;"
                f" background: transparent; }}"
                f"QProgressBar#mbtThemeOverlayBar {{ background: {C['panel']}; border: 1px solid {C['border']};"
                f" border-radius: 6px; height: 10px; text-align: center; }}"
                f"QProgressBar#mbtThemeOverlayBar::chunk {{ background: {C['gold']}; border-radius: 5px; }}")
            lay = QVBoxLayout(ov)
            lay.setAlignment(Qt.AlignCenter)
            box = QWidget(); box.setFixedWidth(320)
            bl = QVBoxLayout(box); bl.setSpacing(12)
            lbl = QLabel('Switching theme...'); lbl.setObjectName('mbtThemeOverlayLbl')
            lbl.setAlignment(Qt.AlignCenter)
            bar = QProgressBar(); bar.setObjectName('mbtThemeOverlayBar')
            bar.setRange(0, 0)  # indeterminate ? never looks frozen
            bar.setTextVisible(False)
            bar.setFixedHeight(12)
            bl.addWidget(lbl); bl.addWidget(bar)
            lay.addWidget(box)
            self._theme_overlay = ov
            self._theme_overlay_lbl = lbl
            self._theme_overlay_bar = bar
        self._theme_overlay.setGeometry(self.rect())
        self._theme_overlay.raise_()
        self._theme_overlay.show()
        return self._theme_overlay

    def _theme_overlay_hide(self):
        ov = getattr(self, '_theme_overlay', None)
        if ov is not None:
            ov.hide()

    def resizeEvent(self, event):
        try:
            super().resizeEvent(event)
        except Exception:
            pass
        ov = getattr(self, '_theme_overlay', None)
        if ov is not None and ov.isVisible():
            ov.setGeometry(self.rect())
        ws = getattr(self, '_ai_workspace', None)
        if ws is not None and getattr(self, '_ai_ws_active', False) and self.centralWidget():
            try:
                ws.setGeometry(self.centralWidget().rect())
            except Exception:
                pass
        try:
            self._reclamp_sidebar_for_window()
        except Exception:
            pass
        try:
            self._position_ai_chrome()
        except Exception:
            pass

    def _sync_theme_ui(self, is_light: bool, persist: bool = True):
        """
        Fast theme switch (~instant perceived):
        - one global QSS apply (no duplicate window stylesheet)
        - retint chrome + current tab styles only
        - defer cart rebuild, product grid, and other tabs (no overlay / WaitCursor)
        - never call tab.refresh() (DB reload was a major lag source)
        """
        if getattr(self, '_theme_switching', False):
            return
        self._theme_switching = True
        self._theme_gen = getattr(self, '_theme_gen', 0) + 1
        gen = self._theme_gen
        t0 = time.perf_counter()
        # Freeze paints while QApp stylesheet re-polishes ? cuts Not Responding time
        self.setUpdatesEnabled(False)
        try:
            ThemeManager.apply(is_light, force=True)
            # Clear any leftover window-level QSS so QApplication theme reaches chrome
            self.setStyleSheet('')
            # ThemeManager already set QApplication stylesheet ? do NOT also
            # self.setStyleSheet(full sheet) (second full polish was a major lag source).

            if hasattr(self, '_theme_btn') and hasattr(self._theme_btn, '_refresh_theme'):
                self._theme_btn._refresh_theme()
            elif hasattr(self, '_theme_btn') and hasattr(self._theme_btn, 'setText'):
                self._theme_btn.setText('Switch to dark' if is_light else 'Switch to light')

            self._refresh_chrome_styles()
            try:
                if getattr(self, '_ai_panel', None) is not None:
                    self._ai_panel.refresh_theme()
                if getattr(self, '_ai_fab', None) is not None:
                    self._ai_fab.refresh_theme()
                self._position_ai_chrome()
            except Exception:
                pass

            cur = self._stack.currentWidget() if hasattr(self, '_stack') else None
            cur_tid = None
            for tid, tab in getattr(self, '_tabs', {}).items():
                if tab is cur:
                    cur_tid = tid
                    break

            # Scope findChildren walk to visible page + sidebar QWidget only
            # (never pass self._nav ? that is a dict of buttons, not a QWidget)
            try:
                from desktop.utils.widgets import refresh_themed_widgets
                if cur is not None:
                    refresh_themed_widgets(cur)
                side = getattr(self, '_sidebar', None)
                if side is not None and hasattr(side, 'findChildren'):
                    refresh_themed_widgets(side)
            except Exception as e:
                log.warning(f'theme widget refresh: {e}')

            if cur_tid == 'dashboard' and hasattr(cur, 'set_light_mode'):
                cur.set_light_mode(is_light)
            elif cur_tid == 'sales':
                self._apply_sales_theme(is_light, defer_heavy=True)
            elif cur is not None:
                if hasattr(cur, 'apply_theme'):
                    try: cur.apply_theme(is_light)
                    except Exception: pass
                elif hasattr(cur, 'set_light_mode'):
                    try: cur.set_light_mode(is_light)
                    except Exception: pass

            ms = (time.perf_counter() - t0) * 1000.0
            log.info('theme switch sync %.0fms ? %s', ms, 'light' if is_light else 'dark')

            pending = [
                (tid, tab) for tid, tab in getattr(self, '_tabs', {}).items()
                if tab is not cur
            ]
            self._theme_pending = pending
            self._theme_pending_light = is_light
            self._theme_persist = persist
            self._theme_pending_gen = gen
            # Unlock immediately ? deferred work must not block the toggle
            self._theme_switching = False
            QTimer.singleShot(0, self._theme_apply_pending_tabs)
        except Exception as e:
            log.warning(f'theme sync: {e}')
            self._theme_switching = False
            self._theme_overlay_hide()
        finally:
            self.setUpdatesEnabled(True)

    def _theme_apply_pending_tabs(self):
        gen = getattr(self, '_theme_pending_gen', 0)
        if gen != getattr(self, '_theme_gen', 0):
            return  # superseded by a newer toggle
        is_light = getattr(self, '_theme_pending_light', False)
        pending = getattr(self, '_theme_pending', []) or []
        # One tab per tick ? keep UI responsive, no processEvents storms
        if pending:
            tid, tab = pending[0]
            self._theme_pending = pending[1:]
            try:
                if tid == 'dashboard' and hasattr(tab, 'set_light_mode'):
                    tab.set_light_mode(is_light)
                elif tid == 'sales':
                    self._apply_sales_theme(is_light, defer_heavy=True)
                elif hasattr(tab, 'apply_theme'):
                    tab.apply_theme(is_light)
                elif hasattr(tab, 'set_light_mode'):
                    tab.set_light_mode(is_light)
            except Exception:
                pass
            try:
                from desktop.utils.widgets import refresh_themed_widgets
                refresh_themed_widgets(tab)
            except Exception:
                pass
            QTimer.singleShot(0, self._theme_apply_pending_tabs)
            return

        if getattr(self, '_theme_persist', False):
            threading.Thread(
                target=self._save_theme_pref,
                args=(is_light,),
                daemon=True,
                name='SaveTheme',
            ).start()
        self._theme_overlay_hide()

    def _save_theme_pref(self, is_light: bool):
        try:
            self.api.update_settings({
                'theme': 'light' if is_light else 'dark',
                'ui_theme': 'light' if is_light else 'dark',
            })
        except Exception as e:
            log.warning(f'Save theme: {e}')

    def _apply_sales_theme(self, is_light: bool, defer_heavy: bool = True):
        sales = self._tabs.get('sales')
        if not sales:
            return
        try:
            from desktop.utils.pos_light_theme import apply_light, apply_dark
            if is_light:
                apply_light(sales)
            else:
                apply_dark(sales)
            if hasattr(sales, '_theme_btn'):
                if hasattr(sales._theme_btn, '_refresh_theme'):
                    sales._theme_btn._refresh_theme()
                elif hasattr(sales._theme_btn, 'setText'):
                    sales._theme_btn.setText('Switch to dark' if is_light else 'Switch to light')
            if defer_heavy:
                QTimer.singleShot(0, lambda s=sales: self._sales_theme_heavy(s))
            else:
                self._sales_theme_heavy(sales)
        except Exception as e:
            log.warning(f'Sales theme: {e}')

    def _sales_theme_heavy(self, sales):
        """Cart rebuild + product grid ? deferred so palette/QSS feels instant."""
        try:
            if getattr(sales, 'cart', None) is not None:
                sales._refresh_cart()
            if hasattr(sales, '_filter'):
                sales._filter()
        except Exception as e:
            log.warning(f'Sales theme heavy: {e}')

    def _refresh_chrome_styles(self):
        """Retint shell chrome so Light never leaves dark strips (and vice versa)."""
        # Explicit tint beats a stale window-level QSS copy from older builds
        self._tint_chrome_widget(
            getattr(self, '_sidebar', None), 'sidebar', 'sidebar', border_side='right')
        # Logo / user strips share sidebar/panel tokens
        side = getattr(self, '_sidebar', None)
        if side is not None:
            for child, oname, key, bside in (
                (side.findChild(QWidget, 'sidebarLogo'), 'sidebarLogo', 'sidebar', 'bottom'),
                (side.findChild(QWidget, 'sidebarUser'), 'sidebarUser', 'panel', 'top'),
            ):
                if child is not None:
                    self._tint_chrome_widget(child, oname, key, border_side=bside)
        self._tint_chrome_widget(
            getattr(self, '_topbar', None), 'topbar', 'panel', border_side='bottom')
        if hasattr(self, '_conn_lbl'):
            self._conn_lbl.setStyleSheet(
                f"color:{C['ok'] if getattr(self, '_conn_ok', True) else C['err']}; "
                f"font-size:13px; font-weight:700; background:transparent;")
        if hasattr(self, '_update_btn'):
            gold_fg = C.get('gold_fg', '#0A0F1A')
            self._update_btn.setStyleSheet(
                f"QPushButton#updateBtn {{ background:{C['gold']}; color:{gold_fg};"
                f" font-weight:700; font-size:13px; border:none; border-radius:6px;"
                f" padding:6px 14px; }}"
                f"QPushButton#updateBtn:hover {{ background:{C['gold_lt']}; }}")
        if hasattr(self, '_theme_btn') and hasattr(self._theme_btn, '_refresh_theme'):
            self._theme_btn._refresh_theme()
        self._tint_statusbar()

    # ?? Status slots ????????????????????????????????????????????????????????????
    def _on_conn(self, ok: bool):
        self._conn_ok = ok
        self._conn_lbl.setText("Online" if ok else "Offline")
        color = C['ok'] if ok else C['err']
        self._conn_lbl.setStyleSheet(
            f"color:{color}; font-size:12px; font-weight:600; background:transparent;")
        try:
            from desktop.utils.nav_icons import action_icon
            if hasattr(self, '_conn_dot') and self._conn_dot is not None:
                self._conn_dot.setPixmap(action_icon('online', 10, accent=color).pixmap(10, 10))
        except Exception:
            pass
        self._conn_lbl.setStyleSheet(
            f"color:{C['ok'] if ok else C['err']}; font-size:13px; font-weight:700;")
        if ok:
            # needs_auto_cloudflare_setup() does a network probe (up to 1s per
            # host) and, on Windows, runs tasklist.  It used to run here on the
            # GUI thread every time the connection came back, so a flaky router
            # froze the till each flip.  Decide on the worker (3.1.107).
            def _cf_reconnect():
                try:
                    from backend.cloudflare_setup import (
                        needs_auto_cloudflare_setup, run_auto_cloudflare_setup,
                    )
                    need, _ = needs_auto_cloudflare_setup()
                    if need:
                        run_auto_cloudflare_setup()
                except Exception:
                    pass
            try:
                if not getattr(self, '_cf_reconnect_busy', None) or \
                        not self._cf_reconnect_busy.is_alive():
                    self._cf_reconnect_busy = threading.Thread(
                        target=_cf_reconnect,
                        daemon=True, name='AutoCloudflareReconnect',
                    )
                    self._cf_reconnect_busy.start()
            except Exception:
                pass

    def _on_auto_cloudflare_done(self, result: dict):
        dom = result.get('domain', '')
        log.info('Remote dashboard ready: %s', dom or 'ok')
        def _ui():
            if 'settings' in self._tabs and hasattr(self._tabs['settings'], '_refresh_cf_status'):
                try:
                    self._tabs['settings']._refresh_cf_status()
                except Exception:
                    pass
        from desktop.utils.qt_dispatch import run_on_ui_thread
        run_on_ui_thread(_ui)

    def _on_auto_cloudflare_failed(self, result: dict):
        role = self.user_data.get('user', {}).get('role', '')
        err = result.get('error') or ''
        if isinstance(result.get('errors'), list) and result['errors']:
            err = str(result['errors'][0])
        if not err:
            return
        # Non-blocking: status in Settings + log only (no OK MessageBox on boot)
        log.warning('Remote dashboard auto-configure failed: %s', err)
        def _ui():
            if 'settings' in self._tabs and hasattr(self._tabs['settings'], '_refresh_cf_status'):
                try:
                    self._tabs['settings']._refresh_cf_status()
                except Exception:
                    pass
            # Admins still see a toast-style status, not a modal OK dialog
            try:
                if role in ('admin', 'superadmin') and hasattr(self, '_set_status'):
                    self._set_status(f'Remote dashboard: {err[:120]}')
            except Exception:
                pass
        from desktop.utils.qt_dispatch import run_on_ui_thread
        run_on_ui_thread(_ui)

    def _on_sync(self, s: str):
        self._sync_lbl.setText(
            {'syncing':'Syncing', 'synced':'Synced', 'failed':'Failed', 'idle':'Idle'}.get(s, s))

    def _set_status(self, text: str, *, transient: bool = True):
        """Non-modal status strip Ã¢â‚¬â€ never steal focus with a MessageBox."""
        msg = (text or '').strip()
        if not msg:
            return
        try:
            lbl = getattr(self, '_sync_lbl', None)
            if lbl is not None:
                lbl.setText(msg[:48])
                lbl.setToolTip(msg)
        except Exception:
            pass
        log.info('status: %s', msg)
        # Clear transient status back to sync idle after a few seconds
        if transient:
            try:
                QTimer.singleShot(8000, lambda: self._clear_transient_status(msg))
            except Exception:
                pass

    def _clear_transient_status(self, expected: str):
        try:
            lbl = getattr(self, '_sync_lbl', None)
            if lbl is None:
                return
            tip = (lbl.toolTip() or '')
            if tip.startswith(expected[:40]) or (lbl.text() or '').startswith(expected[:20]):
                # Leave sync state to InternetMonitor; show Idle placeholder
                if not (lbl.text() or '').lower().startswith(('sync', 'failed', 'idle')):
                    lbl.setText('Idle')
                    lbl.setToolTip('')
        except Exception:
            pass

    def _tick(self):
        now = datetime.now()
        self._clk.setText(
            f"{now.strftime('%a %d %b')}   {now.strftime('%H:%M:%S')}")

    def _manual_refresh(self):
        self._sync_lbl.setText("Checking...")
        QTimer.singleShot(80, self._do_refresh)

    def _do_refresh(self):
        # The probe opens sockets. Running it here froze the till for several
        # seconds whenever the shop was offline. The monitor thread owns it.
        if self._svc_net:
            self._svc_net.request_probe()
            ok = bool(self._svc_net.is_connected)
        else:
            ok = False
        self._on_conn(ok)
        cur = self._stack.currentWidget()
        if cur and hasattr(cur, 'refresh'):
            try:
                # Prefer force reload when cashier hits the status refresh
                cur.refresh(force=True)
            except TypeError:
                try:
                    cur.refresh()
                except Exception:
                    pass
            except Exception:
                pass

    def _initial_conn_check(self):
        ok = self._svc_net.is_connected if self._svc_net else False
        self._on_conn(ok)

    def _dashboard_choice(self):
        """Ask which dashboard to open. Returns shop, portal, remote, or ''."""
        remote_url = ''
        try:
            from backend.cloudflare_setup import load_web_config
            wcfg = load_web_config() or {}
            domain = (wcfg.get('tunnel_domain') or '').strip()
            if domain:
                remote_url = f'https://{domain}'
        except Exception:
            remote_url = ''
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle('Open dashboard')
        box.setText('Which dashboard do you want to open?')
        box.setInformativeText(
            'This shop is the live dashboard on this computer.\n'
            'Owner portal is the cloud shop at portal.mugobyte.com.'
            + (f'\nRemote shop is {remote_url}.' if remote_url else '')
        )
        shop = box.addButton('This shop', QMessageBox.AcceptRole)
        portal = box.addButton('Owner portal', QMessageBox.ActionRole)
        remote = box.addButton('Remote shop', QMessageBox.ActionRole) if remote_url else None
        box.addButton('Cancel', QMessageBox.RejectRole)
        box.exec_()
        picked = box.clickedButton()
        if picked == shop:
            return 'shop'
        if picked == portal:
            return 'portal'
        if remote is not None and picked == remote:
            return 'remote'
        return ''

    def _open_web_dashboard(self):
        """Ask which dashboard, then open that one.

        Handles the race where the button is clicked before the background
        WebDashStart thread finishes binding :5050.
        """
        import urllib.request
        import webbrowser

        choice = self._dashboard_choice()
        if choice == 'portal':
            webbrowser.open('https://portal.mugobyte.com')
            log.info('Opened owner portal')
            return
        if choice == 'remote':
            try:
                from backend.cloudflare_setup import load_web_config
                domain = ((load_web_config() or {}).get('tunnel_domain') or '').strip()
            except Exception:
                domain = ''
            if domain:
                webbrowser.open(f'https://{domain}')
                log.info('Opened remote shop dashboard: %s', domain)
                return
        if choice != 'shop':
            return

        _start_web_dashboard()

        local_url = BACKEND_URL
        local_ok = False
        # Poll health up to ~10s while keeping the UI responsive
        deadline = time.time() + 10.0
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f'{local_url}/api/health', timeout=1.5) as r:
                    if getattr(r, 'status', 200) == 200:
                        local_ok = True
                        break
            except Exception:
                pass
            try:
                QApplication.processEvents()
            except Exception:
                pass
            time.sleep(0.35)

        remote_url = ''
        try:
            from backend.cloudflare_setup import load_web_config
            wcfg = load_web_config() or {}
            domain = (wcfg.get('tunnel_domain') or '').strip()
            # Open remote if domain known (even when last config write failed)
            if domain:
                remote_url = f'https://{domain}'
        except Exception:
            pass

        if local_ok:
            webbrowser.open(local_url)
            log.info('Opened web dashboard: %s', local_url)
            return
        if remote_url:
            webbrowser.open(remote_url)
            log.info('Opened remote web dashboard (local down): %s', remote_url)
            return

        log.warning('Web dashboard unavailable (local + remote)')
        QMessageBox.warning(
            self,
            'Live Dashboard',
            'Could not open the web dashboard.\n\n'
            f'Local URL ({local_url}) is not responding yet.\n\n'
            'Try again in a few seconds. If it still fails:\n'
            '? Allow MBT POS through Windows Firewall (port 5050)\n'
            '? Wait for Cloudflare remote setup in Settings, then use your\n'
            '  shop URL (https://yourshop.mugobyte.com)\n'
            '? Desktop POS sales still work without the web dashboard',
        )

    # ?? Auth ????????????????????????????????????????????????????????????????????
    def _change_my_password(self):
        from PyQt5.QtWidgets import QDialog, QFormLayout, QLineEdit, QDialogButtonBox
        dlg = QDialog(self)
        dlg.setWindowTitle('Change my password')
        form = QFormLayout(dlg)
        current = QLineEdit(); current.setEchoMode(QLineEdit.Password)
        new = QLineEdit(); new.setEchoMode(QLineEdit.Password)
        confirm = QLineEdit(); confirm.setEchoMode(QLineEdit.Password)
        current.setPlaceholderText('Current password')
        new.setPlaceholderText('New password, at least 6 characters')
        confirm.setPlaceholderText('Confirm new password')
        form.addRow('Current password', current)
        form.addRow('New password', new)
        form.addRow('Confirm', confirm)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        form.addRow(buttons)
        buttons.rejected.connect(dlg.reject)

        def _save():
            result = self.api.change_own_password(current.text(), new.text(), confirm.text())
            if result.get('success'):
                QMessageBox.information(self, 'Password changed', 'Your password has been changed.')
                dlg.accept()
                return
            QMessageBox.warning(self, 'Password not changed', result.get('error') or 'Could not change the password.')

        buttons.accepted.connect(_save)
        dlg.exec_()

    def _shop_view_is_busy(self, tab) -> bool:
        """Do not reload a view that has unsaved edits, a focused field, or an open dialog."""
        try:
            from PyQt5.QtWidgets import QApplication, QDialog
            app = QApplication.instance()
            if app is not None:
                modal = app.activeModalWidget()
                if modal is not None:
                    return True
                for widget in app.topLevelWidgets():
                    if isinstance(widget, QDialog) and widget.isVisible() and widget is not self:
                        return True
                focus = app.focusWidget()
                if focus is not None and hasattr(focus, 'isReadOnly') and not focus.isReadOnly():
                    name = focus.__class__.__name__
                    if name in ('QLineEdit', 'QTextEdit', 'QPlainTextEdit', 'QSpinBox', 'QDoubleSpinBox', 'QComboBox'):
                        return True
        except Exception:
            pass
        if tab is not None and hasattr(tab, 'has_unsaved') and tab.has_unsaved():
            return True
        return False

    def _apply_shop_revision(self, revision: int):
        previous = getattr(self, '_shop_revision', None)
        pending = bool(getattr(self, '_shop_refresh_pending', False))
        if previous is None:
            self._shop_revision = revision
            return
        if revision == previous and not pending:
            if getattr(self, '_sales_refresh_pending', False):
                sales = (getattr(self, '_tabs', {}) or {}).get('sales')
                if sales is not None and not getattr(sales, 'cart', None):
                    self._sales_refresh_pending = False
                    try:
                        if hasattr(sales, 'invalidate_catalog'):
                            sales.invalidate_catalog()
                    except Exception:
                        pass
            return
        if revision != previous:
            try:
                from desktop.utils.bg_check import invalidate_till_checks
                invalidate_till_checks()
            except Exception:
                pass
            dash = (getattr(self, '_tabs', {}) or {}).get('dashboard')
            if dash is not None and hasattr(dash, '_refresh_pending_banner'):
                try:
                    dash._refresh_pending_banner()
                except Exception:
                    pass
        tid = getattr(self, '_active_tab_id', None)
        tab = (getattr(self, '_tabs', {}) or {}).get(tid)
        if tab is None:
            self._shop_revision = revision
            self._shop_refresh_pending = False
            return
        if self._shop_view_is_busy(tab):
            self._shop_refresh_pending = True
            self._shop_revision_target = revision
            return
        if tid == 'sales' and getattr(tab, 'cart', None):
            self._sales_refresh_pending = True
            self._shop_refresh_pending = True
            self._shop_revision_target = revision
            return
        try:
            if tid == 'dashboard' and hasattr(tab, 'load_if_visible'):
                tab.load_if_visible()
            elif hasattr(tab, 'refresh'):
                tab.refresh()
            elif hasattr(tab, 'load_if_visible'):
                tab.load_if_visible()
        except Exception:
            self._shop_refresh_pending = True
            self._shop_revision_target = revision
            return
        self._shop_revision = revision
        self._shop_refresh_pending = False
        self._sales_refresh_pending = False

    def _retry_pending_shop_refresh(self):
        if not getattr(self, '_shop_refresh_pending', False):
            return
        target = int(getattr(self, '_shop_revision_target', getattr(self, '_shop_revision', 0)) or 0)
        self._apply_shop_revision(target)

    def _poll_shop_revision(self):
        """Read the change counter off the UI thread so a locked DB cannot freeze the till."""
        if getattr(self, '_closing', False) or getattr(self, '_shop_revision_busy', False):
            return
        api = getattr(self, 'api', None)
        if api is None or not hasattr(api, 'shop_revision'):
            return
        self._shop_revision_busy = True

        def _work():
            try:
                revision = int((api.shop_revision() or {}).get('revision') or 0)
            except Exception:
                revision = None
            def _done():
                self._shop_revision_busy = False
                if revision is None:
                    return
                pending = getattr(self, '_shop_revision_pending', None)
                self._shop_revision_pending = revision
                timer = getattr(self, '_shop_revision_apply', None)
                if timer is None:
                    self._shop_revision_apply = QTimer(self)
                    self._shop_revision_apply.setSingleShot(True)
                    self._shop_revision_apply.timeout.connect(
                        lambda: self._apply_shop_revision(int(getattr(self, '_shop_revision_pending', 0) or 0))
                    )
                    timer = self._shop_revision_apply
                timer.start(400)
                retry = getattr(self, '_shop_refresh_retry', None)
                if retry is None:
                    self._shop_refresh_retry = QTimer(self)
                    self._shop_refresh_retry.setInterval(500)
                    self._shop_refresh_retry.timeout.connect(self._retry_pending_shop_refresh)
                    retry = self._shop_refresh_retry
                if not retry.isActive():
                    retry.start()
            try:
                from desktop.utils.qt_dispatch import run_on_ui_thread
                run_on_ui_thread(_done)
            except Exception:
                self._shop_revision_busy = False

        import threading
        threading.Thread(target=_work, name='mbt-shop-revision', daemon=True).start()

    def _poll_till_end(self):
        if getattr(self, '_closing', False):
            return
        try:
            ended = self.api.poll_till_logout()
        except Exception:
            return
        if not ended:
            return
        timer = getattr(self, '_till_end_timer', None)
        if timer is not None:
            timer.stop()
        QMessageBox.information(
            self, 'Signed out',
            'This till sign-in was ended from the dashboard.',
        )
        self._perform_logout(confirm=False)

    def _perform_logout(self, *, confirm: bool = True):
        if confirm:
            if QMessageBox.question(
                self, "Sign Out", "Sign out of MBT POS?",
                QMessageBox.Yes | QMessageBox.No,
            ) != QMessageBox.Yes:
                return
        global _main_window
        self._closing = True
        try:
            from desktop.utils.bg_check import invalidate_till_checks
            invalidate_till_checks()
        except Exception:
            pass
        inv = (getattr(self, '_tabs', {}) or {}).get('inventory')
        if inv is not None and hasattr(inv, 'cancel_issues_request'):
            try:
                inv.cancel_issues_request()
            except Exception:
                pass
        try:
            t = getattr(self, '_idle_timer', None)
            if t is not None:
                t.stop()
        except Exception:
            pass
        workspace = getattr(self, '_ai_workspace', None)
        if workspace is not None:
            try:
                from desktop.utils.lifecycle import stop_timers
                stop_timers(workspace)
                workspace.close()
                workspace.deleteLater()
            except Exception:
                pass
            self._ai_workspace = None
            self._ai_ws_active = False
        self._stop_services()
        api = self.api
        # 3.1.116: the last Super Admin who typed a PIN must not carry over to
        # the next person who signs in on this till.
        for attr in ('_authoriser_username', '_capability_pin', '_capability_pin_username'):
            try:
                setattr(api, attr, '')
            except Exception:
                pass
        try:
            api._capability_queue = False
        except Exception:
            pass
        app = QApplication.instance()
        if app is not None:
            app.setQuitOnLastWindowClosed(False)
        self.hide()
        if _main_window is self:
            _main_window = None
        self.close()
        self.deleteLater()
        QTimer.singleShot(0, lambda: _show_login(api))

    def _logout(self):
        self._perform_logout(confirm=True)

    def _install_windows_session_events(self):
        """Register this window for sleep, unlock, and session-switch events."""
        if sys.platform != 'win32':
            return
        try:
            from desktop.utils.windows_session import register_session_notifications
            hwnd = int(self.winId())
            if register_session_notifications(hwnd):
                self._windows_session_hwnd = hwnd
                log.info('Windows power/session event handling enabled')
        except Exception as e:
            log.warning('Windows session event setup: %s', e)

    def nativeEvent(self, event_type, message):
        """Wake the till after Windows sleep or unlock without a cloud call."""
        try:
            from desktop.utils.windows_session import (
                classify_message, decode_native_message,
            )
            message_id, event_code = decode_native_message(message)
            action = classify_message(message_id, event_code)
            if action in ('resume', 'session-resume'):
                self._schedule_resume_recovery(action)
        except Exception as e:
            log.debug('Windows native event decode skipped: %s', e)
        return False, 0

    def _schedule_resume_recovery(self, reason: str):
        if self._closing or self._resume_recovery_pending:
            return
        self._resume_recovery_pending = True
        QTimer.singleShot(250, lambda: self._recover_after_windows_resume(reason))

    def _recover_after_windows_resume(self, reason: str):
        """Recheck the local license and database after sleep. No cloud call."""
        self._resume_recovery_pending = False
        if self._closing:
            return
        try:
            service = self._svc_lic
            if service is not None:
                previous = service._last_state
                state = service.engine.revalidate()
                service._last_state = state
                status = service.engine.get_status_dict()
                if state != previous:
                    self._on_license_state(state, status)
        except Exception as e:
            log.warning('Post-resume license revalidation: %s', e)
        self._probe_database_after_resume(0)
        try:
            if self._svc_net is not None:
                self._on_conn(bool(self._svc_net.is_connected))
            self._set_status('Session resumed')
        except Exception as e:
            log.warning('Post-resume status refresh: %s', e)

    def _probe_database_after_resume(self, attempt: int):
        if self._closing:
            return
        try:
            from desktop.utils.api_client import _db_light
            db = _db_light()
            try:
                db.execute('SELECT 1').fetchone()
            finally:
                db.close()
        except Exception as e:
            if attempt < 3:
                QTimer.singleShot(
                    1500 * (attempt + 1),
                    lambda n=attempt + 1: self._probe_database_after_resume(n),
                )
            else:
                log.error('Post-resume database reconnect failed: %s', e)
                self._set_status('Database reconnect pending', transient=False)

    def closeEvent(self, event):
        self._closing = True
        try:
            from desktop.utils.bg_check import invalidate_till_checks
            invalidate_till_checks()
        except Exception:
            pass
        inv = (getattr(self, '_tabs', {}) or {}).get('inventory')
        if inv is not None and hasattr(inv, 'cancel_issues_request'):
            try:
                inv.cancel_issues_request()
            except Exception:
                pass
        hwnd = self._windows_session_hwnd
        if hwnd:
            try:
                from desktop.utils.windows_session import unregister_session_notifications
                unregister_session_notifications(hwnd)
            except Exception:
                pass
            self._windows_session_hwnd = None
        try:
            from desktop.utils.lifecycle import stop_timers
            stop_timers(self)
        except Exception:
            pass
        self._stop_services(); event.accept()


# ?? Bootstrap ??????????????????????????????????????????????????????????????????

def _start_web_dashboard():
    """
    Start embedded web dashboard + Cloudflare tunnel in a background thread.

    Must never block the Qt main thread ? tunnel restart / remote HTTPS checks
    can take 1?3 minutes and previously froze splash/login (Not Responding).
    Desktop POS uses direct SQLite and does not need Flask to be ready.
    """
    global _web_svc
    if _web_svc and getattr(_web_svc, 'running', False):
        return True

    def _bg():
        global _web_svc
        try:
            try:
                from backend.cloudflare_setup import bootstrap_cloudflared
                # Local file copy only ? no DNS / network (those blocked splash before)
                bootstrap_cloudflared()
            except Exception:
                pass
            from backend.web_service import WebDashboardService
            svc = WebDashboardService()
            ok = svc.start()
            _web_svc = svc
            if ok:
                log.info(f"Web dashboard: {svc.url}")
            else:
                log.warning("Web dashboard could not start ? desktop POS still works")
        except Exception as e:
            log.warning(f"Web dashboard: {e}")

    threading.Thread(target=_bg, daemon=True, name='WebDashStart').start()
    return True


def _stop_web_dashboard():
    global _web_svc
    if _web_svc:
        try:
            _web_svc.stop()
        except Exception:
            pass
        _web_svc = None


def _ask_opening_float(api) -> None:
    """Ask how much cash is in the drawer before the shift starts."""
    if os.environ.get('MBT_TEST_INSTANCE') == '1':
        return
    if os.environ.get('QT_QPA_PLATFORM', '').lower() == 'offscreen':
        return
    from PyQt5.QtWidgets import QInputDialog
    amount, ok = QInputDialog.getDouble(
        None, 'Opening float',
        'Cash in the drawer at the start of this shift',
        0.0, 0.0, 99999999.0, 2,
    )
    if not ok:
        amount = 0.0
    try:
        from desktop.utils.api_client import _db
        from desktop.utils.account_sessions import set_opening_float
        conn = _db()
        try:
            row = conn.execute(
                "SELECT id FROM till_sessions WHERE user_id=? AND ended_at IS NULL "
                "ORDER BY id DESC LIMIT 1",
                (getattr(api, '_user_id', None),),
            ).fetchone()
            if row:
                set_opening_float(conn, int(row[0]), amount)
                conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


def _show_login(api: APIClient = None):
    """Show login; store MainWindow in global to prevent GC."""
    global _main_window
    icon = _load_icon()
    if api is None:
        api = APIClient(BACKEND_URL)
    try:
        # Admin PIN or Request (3.1.113): ask on the till, then run once more.
        from desktop.dialogs.pin_or_request_dialog import till_choice_prompt
        api._choice_prompt = till_choice_prompt
    except Exception:
        pass

    dlg = LoginDialog(api, icon)
    # Centre it
    app = QApplication.instance()
    if app is not None:
        app.setQuitOnLastWindowClosed(True)
    s = QApplication.primaryScreen().geometry()
    dlg.move(s.center().x() - dlg.width()//2, s.center().y() - dlg.height()//2)

    if dlg.exec_() != QDialog.Accepted:
        QApplication.instance().quit(); return

    ud = dlg.user_data
    api.set_token(ud['token'])
    _ask_opening_float(api)
    _main_window = MainWindow(ud, api, icon)
    _main_window.show()
    try:
        install = getattr(QApplication.instance(), '_mbt_install_tl_logger', None)
        if callable(install):
            install(_main_window)
    except Exception:
        pass


def _shutdown_and_exit(code):
    """Stop owned services and leave without CPython finalizing PyQt.

    On this build, returning from the event loop lets sip walk a wrapper map
    that is already gone and faults the process on the way out. Everything the
    app owns is stopped here, then the process exits immediately.
    """
    try:
        _stop_web_dashboard()
    except Exception:
        pass
    try:
        logging.shutdown()
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None:
                stream.flush()
        except Exception:
            pass
    try:
        exit_code = int(code)
    except Exception:
        exit_code = 0
    os._exit(exit_code)


def _read_boot_theme_is_light(settings) -> bool:
    theme = str((settings or {}).get('theme') or (settings or {}).get('ui_theme') or 'dark').lower()
    return theme == 'light'


def _isolated_disposable_till() -> bool:
    """True only when this process is a QA till pointed away from the live shop.

    Production never sets MBT_TEST_INSTANCE. A test that still uses the live
    ProgramData licence store or the live shop folder is not isolated.
    """
    if os.environ.get('MBT_TEST_INSTANCE') != '1':
        return False
    root = (os.environ.get('MBT_DATA_ROOT') or '').strip()
    if not root:
        return False
    try:
        data = os.path.normcase(os.path.abspath(root))
    except Exception:
        return False
    profile = os.environ.get('USERPROFILE') or ''
    live_shop = os.path.normcase(os.path.join(profile, 'AppData', 'Local', 'MugoByte', 'MBT POS'))
    if data == live_shop or data.startswith(live_shop + os.sep):
        return False
    programdata = os.environ.get('PROGRAMDATA') or r'C:\ProgramData'
    try:
        store = os.path.normcase(os.path.abspath(programdata))
    except Exception:
        store = os.path.normcase(programdata)
    live_store = os.path.normcase(r'C:\ProgramData')
    if store == live_store or store.startswith(live_store + os.sep):
        return False
    return True


def main():
    # Single instance ? prevent duplicate POS during update restart
    try:
        from backend.updater import acquire_single_instance
        test_mutex = None
        if os.environ.get('MBT_TEST_INSTANCE') == '1' and os.environ.get('MBT_DATA_ROOT'):
            test_mutex = 'Global\\MBT_POS_TestInstance'
        if not acquire_single_instance(test_mutex):
            sys.exit(0)
    except Exception:
        pass

    # Hide console on Windows (extra safety)
    if sys.platform == 'win32':
        try:
            import ctypes
            ctypes.windll.user32.ShowWindow(
                ctypes.windll.kernel32.GetConsoleWindow(), 0)
        except Exception:
            pass

    # Force consistent high-DPI behavior so text isn't tiny on some PCs.
    if hasattr(Qt, 'HighDpiScaleFactorRoundingPolicy'):
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    if hasattr(Qt, 'AA_EnableHighDpiScaling'):
        QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    if hasattr(Qt, 'AA_UseHighDpiPixmaps'):
        QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    try:
        install_screen_fit(app)
    except Exception:
        log.exception('screen fit not installed')
    try:
        from desktop.utils.qt_dispatch import install_ui_dispatcher
        install_ui_dispatcher(app)
    except Exception:
        pass
    # Fusion makes QSS colors/borders reliable on Windows (native style ignores many rules)
    try:
        app.setStyle('Fusion')
    except Exception:
        pass
    # App-wide: mouse wheel & touchpad scroll must scroll pages/panels, never modify value controls
    try:
        from desktop.utils.no_wheel_controls import install_systemwide_no_wheel_protection
        install_systemwide_no_wheel_protection(app)
    except Exception:
        log.exception('Failed to install system-wide no-wheel controls protection filter')
    # App-wide: tiny panels must not steal wheel from large lists / pages
    try:
        from desktop.utils.no_wheel_small_scroll import install_no_wheel_small_scroll
        install_no_wheel_small_scroll(app)
    except Exception:
        log.exception('Failed to install no-wheel small-scroll filter')
    try:
        from desktop.utils.wheel_scroll import install_wheel_scroll, set_wheel_scroll_interval
        install_wheel_scroll(app)
        set_wheel_scroll_interval(3)
    except Exception:
        log.exception('Failed to install mouse-wheel scroll interval')
    try:
        from desktop.utils.quiet_ui import (
            install_dark_messagebox_style,
            install_orphan_flash_guard,
            install_toplevel_debug_logger,
        )
        install_dark_messagebox_style()
        install_orphan_flash_guard()
        from desktop.utils.input_guard import install_input_burst_guard
        install_input_burst_guard()
        # Defer logger until main window exists — hooked after show below
        app._mbt_install_tl_logger = install_toplevel_debug_logger
    except Exception:
        log.exception('Failed to install empty message-box guard')
    install_crash_handler()
    app.setApplicationName("MBT POS")
    app.setOrganizationName("MugoByte Technologies")
    # Manrope when bundled; Segoe UI fallback ? never crash if missing
    fam = ensure_fonts()
    try:
        # Prefer first quoted family from font_stack
        primary = fam.split(',')[0].strip().strip("'\"") or 'Segoe UI'
        app.setFont(QFont(primary, 13))
    except Exception:
        app.setFont(QFont('Segoe UI', 13))
    # Rebuild QSS now that fonts (and QApp) are ready ? use saved light/dark so
    # login + MainWindow are not built dark then re-polished to light (80s freeze).
    _boot_light = False
    try:
        _cfg0 = APIClient(BACKEND_URL).get_settings() or {}
        _boot_light = _read_boot_theme_is_light(_cfg0)
    except Exception:
        _boot_light = False
    if _boot_light:
        app.setStyleSheet(ThemeManager.apply(True, force=True))
    else:
        app.setStyleSheet(ThemeManager.apply(False, force=True))

    icon = _load_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)

    # Splash screen
    splash = SplashScreen()
    splash.show()
    splash.set_status("Starting MBT POS...", 5)
    QApplication.processEvents()

    isolated = _isolated_disposable_till()
    splash.set_status("Initialising database...", 30)
    QApplication.processEvents()
    # Init DB directly ? no HTTP server needed
    try:
        from backend.app import init_db
        init_db()
    except Exception as e:
        log.error(f"DB init: {e}")

    if isolated:
        log.info(
            'Disposable till. Embedded dashboard, cloud poller, and activation screen are not started. Data root %s',
            os.environ.get('MBT_DATA_ROOT'),
        )
    else:
        try:
            from backend.cloud.device_service import get_device_service
            from backend.cloud.command_center import get_command_center
            from mbt_paths import get_db_path
            get_device_service(lambda: APIClient(BACKEND_URL).get_settings() or {}).start_heartbeat()
            get_command_center(get_db_path(), lambda: APIClient(BACKEND_URL).get_settings() or {}).start_poller(
                lambda: __import__('backend.cloud_backup.device_manager', fromlist=['get_or_create_device_id']).get_or_create_device_id()
            )
        except Exception as e:
            log.warning(f"Cloud services: {e}")

    splash.set_status("Starting web dashboard...", 55)
    QApplication.processEvents()
    if not isolated:
        _start_web_dashboard()

    splash.set_status("Loading interface...", 80)
    QApplication.processEvents()

    splash.set_status("Ready", 100)
    QApplication.processEvents()

    def _launch():
        global _main_window
        # Run setup wizard if needed
        if needs_wizard():
            api_temp = APIClient(BACKEND_URL)
            wiz = SetupWizard()
            wiz.completed.connect(lambda data: log.info(f"Wizard complete: shop={data.get('shop_name')}"))
            # Centre
            s = QApplication.primaryScreen().geometry()
            wiz.move(s.center().x() - wiz.width()//2, s.center().y() - wiz.height()//2)
            if wiz.exec_() != QDialog.Accepted:
                QApplication.instance().quit(); return

        if _isolated_disposable_till():
            licensed = True
            log.info('Disposable till opened without the shop licence store')
        else:
            try:
                from launcher import ensure_licensed
                licensed = ensure_licensed()
            except Exception:
                log.exception('License gate failed')
                licensed = False
        if not licensed:
            QApplication.instance().quit()
            return

        _show_login()

    splash.finish_and_close(300)
    QTimer.singleShot(700, _launch)

    app.aboutToQuit.connect(_stop_web_dashboard)
    _shutdown_and_exit(app.exec_())


if __name__ == '__main__':
    main()
