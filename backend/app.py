"""
MBT POS System - Backend API
MugoByte Technologies
"""
import os
import sys
import json
import sqlite3
import logging
import secrets
import time
import threading
from datetime import datetime, date
from flask import Flask, request, jsonify, g
from functools import wraps
import jwt
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from runtime_security import get_jwt_secret

try:
    from flask_cors import CORS
    _has_cors = True
except ImportError:
    _has_cors = False

def hash_pw(pw):
    """Hash new passwords with bcrypt (per-record salt); legacy hashes stay readable (MBT-012)."""
    from desktop.utils.api_client import _hash_pw
    return _hash_pw(pw.decode() if isinstance(pw, bytes) else pw)

def check_pw(pw, h):
    """Verify bcrypt or the legacy salt:sha256 format (constant-time)."""
    from desktop.utils.api_client import _check_pw
    return _check_pw(pw.decode() if isinstance(pw, bytes) else pw, h)

app = Flask(__name__)


class _StrictJSONProvider(app.json_provider_class):
    """Request bodies with NaN/Infinity are refused with 400 (MBT-028)."""

    def loads(self, s, **kwargs):
        from backend.num_input import strict_json_loads
        return strict_json_loads(s, **kwargs)


app.json_provider_class = _StrictJSONProvider
app.json = _StrictJSONProvider(app)
# MBT-013: failed sign-ins are counted per real visitor IP (CF-Connecting-IP
# behind the tunnel), per account and per IP, and persist across restarts.
from backend import login_limiter as _login_limiter
from backend.num_input import finite_float
from backend.request_ip import client_ip as _request_client_ip

_login_attempts = _login_limiter._memory  # in-memory fallback; tests may clear it


def _login_failures_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), 'login_failures.db')


def _login_keys(account: str, scope: str = 'local') -> dict:
    return _login_limiter.bucket_keys(_request_client_ip(request), account, scope)


def _login_blocked(keys: dict, account: str | None = None, scope: str = 'local') -> tuple[bool, int]:
    if account is None:
        return _login_limiter.check(_login_failures_path(), keys)
    # MBT-032: a known address is not locked out by other people's failures.
    return _login_limiter.check_login(
        _login_failures_path(), keys, _request_client_ip(request), account, scope)


def _login_failed(keys: dict) -> None:
    _login_limiter.record_failure(_login_failures_path(), keys)


def _login_succeeded(keys: dict, account: str | None = None, scope: str = 'local') -> None:
    _login_limiter.clear_success(_login_failures_path(), keys)
    if account:
        _login_limiter.remember_source(
            _login_failures_path(), _request_client_ip(request), account, scope)


def _too_many_logins(retry_after: int):
    response = jsonify({'error': 'Too many login attempts. Try again later.'})
    response.headers['Retry-After'] = str(retry_after)
    return response, 429


_ALLOWED_ORIGINS = {
    origin.strip().rstrip('/')
    for origin in os.environ.get(
        'MBT_CORS_ORIGINS',
        'https://portal.mugobyte.com,http://127.0.0.1:5173,http://127.0.0.1:5174',
    ).split(',')
    if origin.strip()
}
if _has_cors:
    CORS(
        app,
        origins=sorted(_ALLOWED_ORIGINS),
        allow_headers=['Content-Type', 'Authorization', 'X-Request-ID'],
        methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'],
        supports_credentials=False,
    )
else:
    @app.after_request
    def _cors(r):
        origin = request.headers.get('Origin', '').rstrip('/')
        if origin in _ALLOWED_ORIGINS:
            r.headers['Access-Control-Allow-Origin'] = origin
            r.headers['Vary'] = 'Origin'
        r.headers['Access-Control-Allow-Headers'] = (
            'Content-Type,Authorization,X-Request-ID'
        )
        r.headers['Access-Control-Allow-Methods'] = (
            'GET,POST,PUT,PATCH,DELETE,OPTIONS'
        )
        return r


def _origin_allowed(origin: str) -> bool:
    """Allow the shop's own address even when the tunnel is HTTPS and Flask sees HTTP."""
    origin = (origin or '').rstrip('/')
    if not origin or origin in _ALLOWED_ORIGINS:
        return True
    host = (request.host_url or '').rstrip('/')
    if origin == host:
        return True
    from urllib.parse import urlparse
    origin_host = (urlparse(origin).hostname or '').lower()
    request_host = (urlparse(host).hostname or '').lower()
    return bool(origin_host) and origin_host == request_host


@app.before_request
def _request_context():
    if request.method not in ('GET', 'HEAD', 'OPTIONS'):
        origin = (request.headers.get('Origin') or '').rstrip('/')
        if origin and not _origin_allowed(origin):
            return jsonify({'error': 'Origin is not allowed.'}), 403
    g.request_id = request.headers.get('X-Request-ID') or secrets.token_hex(12)


_LICENSE_WRITE_EXEMPT_PREFIXES = (
    '/api/auth/login',
    '/api/auth/logout',
    '/api/auth/recovery/',
    '/api/cloud/auth/',
    '/api/cloud/licenses',
    '/api/public/licenses/lease',   # Portal lease issue (MBT-033); signs nothing for this host
    '/api/cloud/mbt-pos/recovery/',
    '/api/daraja/stk/callback',
    '/api/payments/mobile/',      # Safaricom STK / C2B callbacks (token in path)
)


@app.before_request
def _block_protected_writes_when_licence_invalid():
    """Block shop mutations when the licence engine is not valid.

    Login and the existing cloud licence routes stay open so a shop can renew.
    Reads stay open. A commercial read-only export mode is not defined.
    """
    if request.method in ('GET', 'HEAD', 'OPTIONS'):
        return None
    path = request.path or ''
    if not path.startswith('/api/'):
        return None
    for prefix in _LICENSE_WRITE_EXEMPT_PREFIXES:
        if path == prefix or path.startswith(prefix):
            return None
    try:
        from licensing.license_engine import protected_write_block_reason
        reason = protected_write_block_reason()
    except Exception:
        logger.warning('licence write gate failed', exc_info=True)
        try:
            from licensing.license_engine import _test_harness_bypass_active
            if _test_harness_bypass_active():
                return None
        except Exception:
            pass
        reason = (
            'License could not be verified. Shop changes are blocked until the licence is valid.'
        )
    if not reason:
        return None
    return jsonify({'error': reason, 'license_block': True}), 403


@app.after_request
def _security_headers(response):
    response.headers['X-Request-ID'] = getattr(g, 'request_id', '')
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    response.headers['Permissions-Policy'] = (
        'camera=(), microphone=(), geolocation=(), payment=()'
    )
    # A handler that sets its own (stricter) CSP, e.g. the generated report
    # pages, keeps it. API responses never need to run scripts (MBT-014).
    if response.headers.get('Content-Security-Policy'):
        pass
    elif request.path.startswith('/api/'):
        response.headers['Content-Security-Policy'] = (
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
    else:
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data: https:; "
            "connect-src 'self' https://*.supabase.co; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        )
    if request.is_secure or request.headers.get('X-Forwarded-Proto') == 'https':
        response.headers['Strict-Transport-Security'] = (
            'max-age=63072000; includeSubDomains; preload'
        )
    if request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    return response


BUNDLE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE_DIR = BUNDLE_DIR  # PyInstaller bundle root (_internal when frozen onedir)
try:
    if BUNDLE_DIR not in sys.path:
        sys.path.insert(0, BUNDLE_DIR)
    from mbt_paths import (
        get_db_path as _get_db_path,
        ensure_data_dirs as _ensure_dirs,
        configure_sqlite_connection,
    )
    DATA_ROOT = _ensure_dirs()
    DB_PATH = _get_db_path()
    CONFIG_PATH = os.path.join(DATA_ROOT, 'config', 'settings.json')
    LOG_PATH = os.path.join(DATA_ROOT, 'logs', 'backend.log')
except Exception:
    DATA_ROOT = BUNDLE_DIR
    DB_PATH = os.path.join(BUNDLE_DIR, 'data', 'mbt_pos.db')
    CONFIG_PATH = os.path.join(BUNDLE_DIR, 'config', 'settings.json')
    LOG_PATH = os.path.join(BUNDLE_DIR, 'logs', 'backend.log')
SECRET_KEY = get_jwt_secret()

os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)

logging.basicConfig(
    filename=LOG_PATH,
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s'
)
logger = logging.getLogger(__name__)


def get_db():
    if 'db' not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=3.0)
        g.db.row_factory = sqlite3.Row
        configure_sqlite_connection(g.db)
        from desktop.utils.api_client import _ensure_permission_columns
        _ensure_permission_columns(g.db)
        from desktop.utils.user_identity import ensure as _ensure_identity
        _ensure_identity(g.db)
        try:
            from backend.shop_revision import ensure_shop_revision
            ensure_shop_revision(g.db)
        except Exception:
            logger.warning('shop revision counter could not be installed', exc_info=True)
    return g.db


def shop_instance_id(db) -> str:
    """Stable id for this database. A token from another shop is refused."""
    try:
        row = db.execute(
            "SELECT value FROM system_settings WHERE key='shop_instance_id'"
        ).fetchone()
    except sqlite3.OperationalError:
        return ''
    if row and str(row['value'] or '').strip():
        return str(row['value'])
    import uuid
    value = uuid.uuid4().hex
    db.execute(
        "INSERT OR REPLACE INTO system_settings (key, value) VALUES ('shop_instance_id', ?)",
        (value,),
    )
    db.commit()
    return value


@app.before_request
def _audit_requests_come_from_the_web():
    try:
        from desktop.utils.api_client import set_audit_source
        set_audit_source('web')
    except Exception:
        logger.debug('audit source', exc_info=True)


@app.errorhandler(500)
def _api_server_error(error):
    """Uncaught route errors on /api answer in JSON with a request id (never 401)."""
    if (request.path or '').startswith('/api/'):
        original = getattr(error, 'original_exception', None) or error
        logger.error('Unhandled error on %s %s: %r', request.method, request.path, original)
        return jsonify({
            'error': 'Server error. Nothing was changed by this request.',
            'request_id': getattr(g, 'request_id', ''),
        }), 500
    return error


@app.teardown_appcontext
def close_db(e=None):
    db = g.pop('db', None)
    if db:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH, timeout=5.0)
    configure_sqlite_connection(db)
    db.row_factory = sqlite3.Row
    cur = db.cursor()

    cur.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'cashier',
        full_name TEXT,
        email TEXT,
        is_active INTEGER DEFAULT 1,
        tab_permissions TEXT DEFAULT '["dashboard","sales","inventory"]',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        last_login TEXT
    );

    CREATE TABLE IF NOT EXISTS products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        sku TEXT UNIQUE,
        category TEXT,
        price REAL NOT NULL DEFAULT 0,
        cost_price REAL DEFAULT 0,
        stock INTEGER DEFAULT 0,
        min_stock INTEGER DEFAULT 5,
        unit TEXT DEFAULT 'pcs',
        barcode TEXT,
        is_active INTEGER DEFAULT 1,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS sales (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        receipt_number TEXT UNIQUE NOT NULL,
        cashier_id INTEGER,
        cashier_name TEXT,
        subtotal REAL DEFAULT 0,
        discount REAL DEFAULT 0,
        tax REAL DEFAULT 0,
        total REAL NOT NULL,
        payment_method TEXT DEFAULT 'cash',
        amount_paid REAL DEFAULT 0,
        change_amount REAL DEFAULT 0,
        notes TEXT,
        status TEXT DEFAULT 'completed',
        synced INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(cashier_id) REFERENCES users(id)
    );

    CREATE TABLE IF NOT EXISTS sale_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sale_id INTEGER NOT NULL,
        product_id INTEGER,
        product_name TEXT NOT NULL,
        sku TEXT,
        quantity REAL NOT NULL,
        unit_price REAL NOT NULL,
        discount REAL DEFAULT 0,
        total REAL NOT NULL,
        FOREIGN KEY(sale_id) REFERENCES sales(id),
        FOREIGN KEY(product_id) REFERENCES products(id)
    );

    CREATE TABLE IF NOT EXISTS audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        username TEXT,
        action TEXT NOT NULL,
        module TEXT,
        details TEXT,
        ip_address TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        title TEXT,
        content TEXT,
        pinned INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS sync_queue (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        action_type TEXT NOT NULL,
        payload TEXT NOT NULL,
        status TEXT DEFAULT 'pending',
        attempts INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        synced_at TEXT
    );

    CREATE TABLE IF NOT EXISTS system_settings (
        key TEXT PRIMARY KEY,
        value TEXT,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS customers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        phone TEXT,
        email TEXT,
        address TEXT,
        credit_limit REAL DEFAULT 0,
        notes TEXT,
        is_active INTEGER DEFAULT 1,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS debt_invoices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        invoice_number TEXT UNIQUE NOT NULL,
        sale_id INTEGER,
        receipt_number TEXT,
        customer_id INTEGER NOT NULL,
        customer_name TEXT NOT NULL,
        customer_phone TEXT,
        total_amount REAL NOT NULL,
        amount_paid REAL DEFAULT 0,
        balance REAL NOT NULL,
        status TEXT DEFAULT 'pending',
        due_date TEXT,
        cashier_id INTEGER,
        cashier_name TEXT,
        notes TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS debt_payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        payment_receipt TEXT UNIQUE NOT NULL,
        invoice_id INTEGER NOT NULL,
        customer_id INTEGER NOT NULL,
        amount REAL NOT NULL,
        payment_method TEXT DEFAULT 'cash',
        balance_before REAL NOT NULL,
        balance_after REAL NOT NULL,
        cashier_id INTEGER,
        cashier_name TEXT,
        notes TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS departments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        active INTEGER DEFAULT 1
    );

    CREATE TABLE IF NOT EXISTS stock_consumptions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        reference_no TEXT UNIQUE NOT NULL,
        date TEXT NOT NULL,
        department_id INTEGER,
        reason TEXT NOT NULL,
        notes TEXT,
        taken_by TEXT,
        total_cost REAL DEFAULT 0,
        created_by INTEGER,
        created_by_name TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        voided INTEGER DEFAULT 0,
        voided_by INTEGER,
        voided_by_name TEXT,
        voided_at TEXT,
        void_reason TEXT
    );

    CREATE TABLE IF NOT EXISTS stock_consumption_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        consumption_id INTEGER NOT NULL,
        product_id INTEGER,
        product_name TEXT,
        quantity REAL NOT NULL,
        unit_cost REAL NOT NULL,
        total_cost REAL NOT NULL
    );

    CREATE TABLE IF NOT EXISTS stock_movements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id INTEGER NOT NULL,
        product_name TEXT NOT NULL,
        movement_type TEXT NOT NULL,
        qty_before REAL NOT NULL,
        qty_change REAL NOT NULL,
        qty_after REAL NOT NULL,
        reference TEXT,
        reason TEXT,
        user_id INTEGER,
        username TEXT,
        device_id TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS customer_wallet (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id INTEGER NOT NULL UNIQUE,
        balance REAL NOT NULL DEFAULT 0,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS wallet_transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id INTEGER NOT NULL,
        sale_id INTEGER,
        receipt_number TEXT,
        txn_type TEXT NOT NULL,
        amount REAL NOT NULL,
        balance_before REAL NOT NULL,
        balance_after REAL NOT NULL,
        notes TEXT,
        cashier_id INTEGER,
        cashier_name TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS payment_variances (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sale_id INTEGER,
        receipt_number TEXT,
        customer_id INTEGER,
        customer_name TEXT,
        payment_method TEXT,
        sale_total REAL NOT NULL,
        amount_received REAL NOT NULL,
        excess_amount REAL NOT NULL,
        handling TEXT NOT NULL,
        misc_category TEXT,
        reason TEXT,
        credit_applied REAL DEFAULT 0,
        tip_amount REAL DEFAULT 0,
        transport_amount REAL DEFAULT 0,
        deposit_amount REAL DEFAULT 0,
        advance_amount REAL DEFAULT 0,
        change_returned REAL DEFAULT 0,
        misc_amount REAL DEFAULT 0,
        manager_approved INTEGER DEFAULT 0,
        manager_name TEXT,
        cashier_id INTEGER,
        cashier_name TEXT,
        notes TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # Production never creates a known default credential. API-only development
    # may opt in with an explicit, non-empty bootstrap password.
    bootstrap_password = os.environ.get('MBT_BOOTSTRAP_ADMIN_PASSWORD', '')
    existing = cur.execute("SELECT id FROM users WHERE username='admin'").fetchone()
    if not existing and bootstrap_password:
        from roles import default_tab_permissions
        pw_hash = hash_pw(bootstrap_password)
        cur.execute("""INSERT INTO users (username, password_hash, role, full_name, tab_permissions)
                       VALUES (?, ?, ?, ?, ?)""",
                    ('admin', pw_hash, 'superadmin', 'Shop Owner',
                     json.dumps(default_tab_permissions('superadmin'))))

    # Default settings
    defaults = {
        'shop_name': '',
        'shop_address': '',
        'shop_phone': '',
        'shop_email': '',
        'currency_symbol': 'KES',
        'tax_rate': '0',
        'receipt_footer': 'Thank you for shopping with us!',
        'theme': 'dark',
        'sync_interval': '30',
        'printer_name': '',
        'printer_port': 'USB',
        'printer_connection': 'USB',
        'printer_host': '',
        'paper_size': '80',
        'document_policy': 'C',
        'print_customer_copy': '1',
        'print_duplicate_copy': '0',
        'show_document_preview': '0',
        'allow_cashier_doc_override': '0',
        'allow_reprint': '1',
        'auto_print': '1',
        'auto_report_daily': '1',
        'auto_report_weekly': '1',
        'auto_report_interval_hours': '4',
        'auto_db_backup': '1',
        'auto_db_backup_interval_hours': '24',
    }
    for k, v in defaults.items():
        cur.execute("INSERT OR IGNORE INTO system_settings (key, value) VALUES (?, ?)", (k, v))

    cols = {r[1] for r in cur.execute("PRAGMA table_info(sales)").fetchall()}
    if 'status' not in cols:
        cur.execute("ALTER TABLE sales ADD COLUMN status TEXT DEFAULT 'completed'")
        cur.execute(
            "UPDATE sales SET status='completed' WHERE status IS NULL OR status=''"
        )
    if 'mpesa_ref' not in cols:
        cur.execute("ALTER TABLE sales ADD COLUMN mpesa_ref TEXT")
    sales_cols = {r[1] for r in cur.execute("PRAGMA table_info(sales)").fetchall()}
    if 'credit_applied' not in sales_cols:
        cur.execute("ALTER TABLE sales ADD COLUMN credit_applied REAL DEFAULT 0")
    if 'customer_id' not in sales_cols:
        cur.execute("ALTER TABLE sales ADD COLUMN customer_id INTEGER")
    if 'variance_handling' not in sales_cols:
        cur.execute("ALTER TABLE sales ADD COLUMN variance_handling TEXT")
    if 'original_total' not in sales_cols:
        cur.execute("ALTER TABLE sales ADD COLUMN original_total REAL DEFAULT 0")
    if 'cash_rounding_adj' not in sales_cols:
        cur.execute("ALTER TABLE sales ADD COLUMN cash_rounding_adj REAL DEFAULT 0")
    if 'electronic_paid' not in sales_cols:
        cur.execute("ALTER TABLE sales ADD COLUMN electronic_paid REAL DEFAULT 0")
    if 'electronic_method' not in sales_cols:
        cur.execute("ALTER TABLE sales ADD COLUMN electronic_method TEXT")
    if 'cash_paid' not in sales_cols:
        cur.execute("ALTER TABLE sales ADD COLUMN cash_paid REAL DEFAULT 0")
    if 'payment_tenders' not in sales_cols:
        cur.execute("ALTER TABLE sales ADD COLUMN payment_tenders TEXT")
    if 'sale_date' not in sales_cols:
        cur.execute("ALTER TABLE sales ADD COLUMN sale_date TEXT")
        cur.execute(
            "UPDATE sales SET sale_date=date(created_at) "
            "WHERE sale_date IS NULL OR sale_date=''"
        )
    if 'client_token' not in sales_cols:
        cur.execute("ALTER TABLE sales ADD COLUMN client_token TEXT")
    if 'issued_document_kind' not in sales_cols:
        cur.execute("ALTER TABLE sales ADD COLUMN issued_document_kind TEXT")
    if 'issued_document_number' not in sales_cols:
        cur.execute("ALTER TABLE sales ADD COLUMN issued_document_number TEXT")
    cur.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_sales_client_token "
        "ON sales(client_token) WHERE client_token IS NOT NULL AND client_token != ''"
    )

    note_cols = {r[1] for r in cur.execute("PRAGMA table_info(notes)").fetchall()}
    if 'pinned' not in note_cols:
        cur.execute("ALTER TABLE notes ADD COLUMN pinned INTEGER DEFAULT 0")

    cur.execute("""
    CREATE TABLE IF NOT EXISTS cash_rounding_adjustments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sale_id INTEGER,
        receipt_number TEXT,
        original_amount REAL NOT NULL,
        rounded_amount REAL NOT NULL,
        adjustment REAL NOT NULL,
        electronic_paid REAL DEFAULT 0,
        cash_original REAL DEFAULT 0,
        cash_rounded REAL DEFAULT 0,
        payment_method TEXT,
        cashier_id INTEGER,
        cashier_name TEXT,
        voided INTEGER DEFAULT 0,
        notes TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    """)

    for k, v in (
        ('variance_enabled', '1'),
        ('variance_enable_deposits', '1'),
        ('variance_enable_tips', '1'),
        ('variance_enable_transport', '1'),
        ('variance_max_cashier', '1000'),
        ('variance_require_customer_deposit', '1'),
        ('variance_allow_refund_after_finalize', '0'),
        ('cash_rounding_enabled', '1'),
        ('cash_rounding_mode', 'nearest'),
        ('cash_rounding_value', '5'),
        ('cash_rounding_apply_cash', '1'),
        ('cash_rounding_apply_mpesa', '0'),
        ('cash_rounding_apply_card', '0'),
        ('cash_rounding_apply_bank', '0'),
        # POS checkout layout: retail_classic | product_explorer | checkout_pro
        ('pos_checkout_layout', 'product_explorer'),
    ):
        cur.execute("INSERT OR IGNORE INTO system_settings (key, value) VALUES (?, ?)", (k, v))

    # Category visual management (mirror desktop api_client)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS categories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        description TEXT,
        visual_type TEXT DEFAULT 'icon',
        icon_name TEXT,
        image_path TEXT,
        accent_color TEXT DEFAULT '#3B82F6',
        sort_order INTEGER DEFAULT 0,
        is_active INTEGER DEFAULT 1,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cat_cols = {r[1] for r in cur.execute("PRAGMA table_info(categories)").fetchall()}
    for col, ddl in (
        ('visual_type', "ALTER TABLE categories ADD COLUMN visual_type TEXT DEFAULT 'icon'"),
        ('icon_name', "ALTER TABLE categories ADD COLUMN icon_name TEXT"),
        ('image_path', "ALTER TABLE categories ADD COLUMN image_path TEXT"),
        ('accent_color', "ALTER TABLE categories ADD COLUMN accent_color TEXT DEFAULT '#3B82F6'"),
        ('description', "ALTER TABLE categories ADD COLUMN description TEXT"),
        ('sort_order', "ALTER TABLE categories ADD COLUMN sort_order INTEGER DEFAULT 0"),
        ('is_active', "ALTER TABLE categories ADD COLUMN is_active INTEGER DEFAULT 1"),
        ('updated_at', "ALTER TABLE categories ADD COLUMN updated_at TEXT DEFAULT CURRENT_TIMESTAMP"),
    ):
        if col not in cat_cols:
            try:
                cur.execute(ddl)
            except Exception:
                pass
    try:
        from desktop.utils.shop_categories import sync_shop_categories
        sync_shop_categories(db)
    except Exception:
        pass

    # Cloud backup sync columns (non-breaking)
    for table in ('products', 'sales', 'customers'):
        try:
            tcols = {r[1] for r in cur.execute(f"PRAGMA table_info({table})").fetchall()}
        except Exception:
            continue
        for col, ddl in (
            ('sync_id', f"ALTER TABLE {table} ADD COLUMN sync_id TEXT"),
            ('sync_status', f"ALTER TABLE {table} ADD COLUMN sync_status TEXT DEFAULT 'local'"),
        ):
            if col not in tcols:
                try:
                    cur.execute(ddl)
                except Exception:
                    pass
        if table == 'customers' and 'updated_at' not in tcols:
            try:
                cur.execute(
                    "ALTER TABLE customers ADD COLUMN updated_at TEXT DEFAULT CURRENT_TIMESTAMP")
            except Exception:
                pass
        if table == 'sales' and 'updated_at' not in tcols:
            try:
                cur.execute(
                    "ALTER TABLE sales ADD COLUMN updated_at TEXT DEFAULT CURRENT_TIMESTAMP")
            except Exception:
                pass
    try:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS cloud_change_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            table_name TEXT NOT NULL,
            row_id INTEGER,
            op TEXT NOT NULL,
            payload TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            synced INTEGER DEFAULT 0
        )
        """)
    except Exception:
        pass
    cur.execute("""
    CREATE TABLE IF NOT EXISTS sync_outbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL UNIQUE,
        entity_type TEXT NOT NULL,
        row_id TEXT NOT NULL,
        operation TEXT NOT NULL CHECK(operation IN ('upsert','delete')),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        available_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        attempts INTEGER NOT NULL DEFAULT 0,
        last_error TEXT,
        processed_at TEXT
    )
    """)
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_sync_outbox_pending "
        "ON sync_outbox(processed_at, available_at, id)"
    )
    # Triggers make the outbox transactional: domain data and its sync event
    # commit or roll back together. Missing optional tables are skipped.
    sync_tables = {
        'products': 'product',
        'sales': 'sale',
        'sale_items': 'sale_item',
        'customers': 'customer',
        'suppliers': 'supplier',
        'expense_entries': 'expense',
        'supplier_payments': 'supplier_payment',
        'purchases': 'purchase',
        'purchase_items': 'purchase_item',
        'employees': 'employee',
        'users': 'user',
        'branches': 'branch',
        # audit_log intentionally omitted — high volume, not needed for portal analytics
        'system_settings': 'setting',
        'debt_invoices': 'debt_invoice',
        'debt_payments': 'debt_payment',
        'stock_movements': 'stock_movement',
        'stock_receipts': 'stock_receipt',
    }
    existing_tables = {
        row[0] for row in cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    for table_name, entity_type in sync_tables.items():
        if table_name not in existing_tables:
            continue
        columns = {
            row[1] for row in cur.execute(
                f'PRAGMA table_info("{table_name}")'
            ).fetchall()
        }
        row_key_new = 'NEW.id' if 'id' in columns else 'NEW.key'
        row_key_old = 'OLD.id' if 'id' in columns else 'OLD.key'
        for suffix, timing, operation, row_key in (
            ('insert', 'AFTER INSERT', 'upsert', row_key_new),
            ('update', 'AFTER UPDATE', 'upsert', row_key_new),
            ('delete', 'AFTER DELETE', 'delete', row_key_old),
        ):
            trigger_name = f'sync_{table_name}_{suffix}'
            cur.execute(f'''
                CREATE TRIGGER IF NOT EXISTS "{trigger_name}"
                {timing} ON "{table_name}"
                BEGIN
                  INSERT INTO sync_outbox(
                    event_id, entity_type, row_id, operation
                  ) VALUES (
                    lower(hex(randomblob(16))),
                    '{entity_type}',
                    CAST({row_key} AS TEXT),
                    '{operation}'
                  );
                END
            ''')
    # 3.1.117: when a sale is voided or un-voided, send its returns to the
    # Portal again. The Portal then drops a return of a voided sale from its
    # totals, as the till reports do (see sync_manager.flush_entity_outbox).
    if 'sales' in existing_tables:
        sale_columns = {
            row[1] for row in cur.execute('PRAGMA table_info("sales")').fetchall()
        }
        if 'original_sale_id' not in sale_columns:
            # The till adds this column too; sales reports now read it.
            cur.execute('ALTER TABLE sales ADD COLUMN original_sale_id INTEGER')
            sale_columns.add('original_sale_id')
        if 'original_sale_id' in sale_columns:
            cur.execute(
                'CREATE INDEX IF NOT EXISTS idx_sales_original_sale_id ON sales(original_sale_id)'
            )
            cur.execute('''
                CREATE TRIGGER IF NOT EXISTS "sync_sales_void_resends_returns"
                AFTER UPDATE OF status ON "sales"
                WHEN lower(COALESCE(NEW.status,'')) != lower(COALESCE(OLD.status,''))
                BEGIN
                  INSERT INTO sync_outbox(event_id, entity_type, row_id, operation)
                  SELECT lower(hex(randomblob(16))), 'sale', CAST(r.id AS TEXT), 'upsert'
                  FROM sales r
                  WHERE r.original_sale_id = NEW.id
                    AND lower(COALESCE(r.status,'')) = 'return';
                END
            ''')

    try:
        from desktop.utils.stock_layers import backfill_sale_line_costs
        backfill_sale_line_costs(db)
    except Exception:
        logger.exception('sale line cost backfill')

    db.commit()
    try:
        from desktop.utils.perf_indexes import ensure_perf_indexes
        ensure_perf_indexes(db)
    except Exception:
        logger.exception('performance indexes')
    db.close()
    logger.info("Database initialized")


def _test_developer_user():
    """Loopback developer session for disposable QA. Dead in release builds (MBT-007/023)."""
    from backend.dev_auth import test_developer_request_ok
    if not test_developer_request_ok(request):
        return None
    return {
        'id': 'developer',
        'username': 'developer',
        'full_name': 'MugoByte Developer',
        'email': '',
        'role': 'platform_admin',
        'tab_permissions': '[]',
        'is_active': 1,
    }


def token_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        developer = _test_developer_user()
        if developer:
            g.current_user = developer
            g.auth_provider = 'test-developer'
            g.session_id = ''
            return f(*args, **kwargs)
        token = request.headers.get('Authorization', '').replace('Bearer ', '')
        if not token:
            return jsonify({'error': 'Token required'}), 401
        # 1) Local Flask JWT (desktop POS / local users)
        try:
            data = jwt.decode(token, SECRET_KEY, algorithms=['HS256'])
            db = get_db()
            user = db.execute("SELECT * FROM users WHERE id=? AND is_active=1",
                              (data['user_id'],)).fetchone()
            if user:
                sid = str(data.get('sid') or '')
                # A token with no session cannot be revoked. Desktop till tokens
                # are not accepted on this API; the browser sign-in always has one.
                if not sid:
                    return jsonify({'error': 'This sign-in has ended. Sign in again.'}), 401
                from desktop.utils.account_sessions import web_session_active
                if not web_session_active(db, sid, user['id']):
                    return jsonify({'error': 'This sign-in has ended. Sign in again.'}), 401
                claimed = str(data.get('shop') or '')
                current_shop = shop_instance_id(db)
                if claimed and current_shop and claimed != current_shop:
                    return jsonify({'error': 'This sign-in belongs to another shop.'}), 401
                person = dict(user)
                from desktop.utils.user_identity import public_name
                person['public_name'] = public_name(person)
                person['full_name'] = person['public_name']
                g.current_user = person
                g.session_id = sid
                g.auth_provider = 'local'
        except Exception:
            g.current_user = None
        if getattr(g, 'current_user', None) and getattr(g, 'auth_provider', '') == 'local':
            return f(*args, **kwargs)
        # 2) Supabase JWT (MugoByte Platform cloud auth)
        supabase_ok = False
        try:
            from backend.cloud_backup.paths import is_cloud_configured, load_cloud_config
            if is_cloud_configured():
                from backend.cloud.net_gate import network_up
                if not network_up(1.0):
                    return jsonify({'error': 'Invalid token'}), 401
                from backend.cloud_backup.supabase_client import SupabaseClient
                cfg = load_cloud_config()
                r = SupabaseClient()._session.get(
                    f"{(cfg.get('supabase_url') or '').rstrip('/')}/auth/v1/user",
                    headers={
                        'apikey': cfg.get('anon_key') or '',
                        'Authorization': f'Bearer {token}',
                    },
                    timeout=4,
                )
                if r.status_code < 400:
                    u = r.json() or {}
                    meta = u.get('user_metadata') or {}
                    app_meta = u.get('app_metadata') or {}
                    g.current_user = {
                        'id': u.get('id'),
                        'username': (u.get('email') or '').split('@')[0] or 'cloud',
                        'full_name': meta.get('full_name') or meta.get('name') or (u.get('email') or ''),
                        'email': u.get('email') or '',
                        'email_verified': bool(u.get('email_confirmed_at') or u.get('confirmed_at')),
                        # Platform roles are server-controlled app metadata.
                        # Organization ownership is checked through org_members.
                        'role': app_meta.get('platform_role') or 'member',
                        'tab_permissions': '[]',
                        'is_active': 1,
                    }
                    g.auth_provider = 'supabase'
                    # MBT-003: a valid platform login is not membership of THIS
                    # shop. Shop-local data routes admit only the organisation
                    # linked to this shop (or a server-controlled platform
                    # admin); Portal-style routes do their own org checks.
                    from backend.cloud_authz import (
                        path_is_cloud_scoped, supabase_user_belongs_to_shop,
                    )
                    if not path_is_cloud_scoped(request.path) and not supabase_user_belongs_to_shop(
                        str(g.current_user.get('id') or ''), g.current_user.get('role') or '',
                    ):
                        g.current_user = None
                        g.auth_provider = ''
                        return jsonify({'error': 'This account does not belong to this shop.'}), 403
                    supabase_ok = True
        except Exception as e:
            logger.debug('Supabase token check: %s', e)
            supabase_ok = False
            g.current_user = None
            g.auth_provider = ''
        if supabase_ok:
            # Run the route OUTSIDE the token check. A crash in the route
            # (missing module on the cloud image, missing table, bug) must be
            # a 500 the operator can see, never a fake 401 "Invalid token"
            # that makes the Portal throw a valid admin back to the login page.
            return f(*args, **kwargs)
        return jsonify({'error': 'Invalid token'}), 401
    return decorated


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if g.current_user.get('role') not in ('admin', 'superadmin', 'platform_admin'):
            return jsonify({'error': 'Admin access required'}), 403
        return f(*args, **kwargs)
    return token_required(decorated)


def _role_is(*roles: str) -> bool:
    return g.current_user.get('role') in roles


def _actor_role() -> str:
    return g.current_user.get('role', 'cashier')


def _user_role_guard(target_role: str):
    from roles import can_assign_role
    if not can_assign_role(_actor_role(), target_role):
        return jsonify({'error': 'Only the shop owner (Super Admin) can assign the Super Admin role.'}), 403
    return None


def _load_user(db, uid: int):
    row = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return dict(row) if row else None


def _known_shop_role() -> str:
    role = (g.current_user.get('role') or '').lower()
    if role not in ('cashier', 'viewer', 'manager', 'admin', 'superadmin'):
        return ''
    return role


def _shop_can(action: str) -> bool:
    from desktop.utils.security import has_permission
    user = getattr(g, 'current_user', None) or {}
    if not user.get('role'):
        return False
    return has_permission(user, action)


def _tab_open(tab: str) -> bool:
    """The saved tab list, not the role name, opens a module."""
    import json
    from roles import visible_tabs
    user = getattr(g, 'current_user', None) or {}
    raw = user.get('tab_permissions') or []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or '[]')
        except (TypeError, ValueError):
            raw = []
    return tab in visible_tabs(user.get('role') or '', raw)


def _sees_cost() -> bool:
    from desktop.utils.security import sees_product_cost
    return sees_product_cost(getattr(g, 'current_user', None) or {})


def _redact_cost(row: dict) -> dict:
    if _sees_cost():
        return row
    for key in ('cost_price', 'unit_cost', 'cost', 'gross_profit', 'profit'):
        row.pop(key, None)
    return row


def _keep_last_superadmin(db, uid: int, target: dict, data: dict | None = None) -> bool:
    """True when this change would leave the shop with no active Super Admin."""
    from roles import is_superadmin_role
    if not target or not is_superadmin_role(target.get('role')):
        return False
    if int(target.get('is_active') or 0) != 1:
        return False
    data = data or {}
    disabling = data.get('is_active') in (0, '0', False)
    demoting = 'role' in data and not is_superadmin_role(data.get('role'))
    if data and not disabling and not demoting:
        return False
    others = db.execute(
        "SELECT COUNT(*) AS c FROM users WHERE role='superadmin' AND is_active=1 AND id!=?",
        (uid,),
    ).fetchone()
    return int(others['c'] or 0) == 0


def log_action(action, module='system', details=''):
    try:
        from desktop.utils.api_client import _audit
        user = getattr(g, 'current_user', {}) or {}
        _audit(
            user.get('id'),
            user.get('username') or 'system',
            action, module, details,
            source='web',
            ip_address=_request_client_ip(request),
        )
    except Exception as e:
        logger.error(f"Audit log error: {e}")


# ── AUTH ──────────────────────────────────────────────────────────────────────

@app.route('/api/auth/login', methods=['POST'])
def login():
    data = request.json or {}
    username = (data.get('username') or '').strip()
    password = data.get('password', '').encode()
    login_keys = _login_keys(username)
    limited, retry_after = _login_blocked(login_keys, username)
    if limited:
        return _too_many_logins(retry_after)

    db = get_db()
    # Case-insensitive username (Admin == admin == ADMIN)
    user = db.execute(
        "SELECT * FROM users WHERE LOWER(username)=LOWER(?) AND is_active=1",
        (username,),
    ).fetchone()

    if not user or not check_pw(password.decode() if isinstance(password,bytes) else data.get('password',''), user['password_hash']):
        try:
            from desktop.utils.api_client import _audit
            _audit(
                user['id'] if user else None,
                username or 'unknown',
                'LOGIN_FAIL', 'auth', 'invalid credentials', source='web',
                ip_address=_request_client_ip(request),
            )
        except Exception:
            logger.debug('login failure was not recorded', exc_info=True)
        _login_failed(login_keys)
        return jsonify({'error': 'Invalid credentials'}), 401

    _login_succeeded(login_keys, username)
    password_text = password.decode() if isinstance(password, bytes) else str(password)
    if not str(user['password_hash']).startswith(('$2b$', '$2a$', '$2y$')):
        db.execute(
            "UPDATE users SET password_hash=?, last_login=? WHERE id=?",
            (hash_pw(password_text), datetime.now().isoformat(), user['id']),
        )
    else:
        db.execute("UPDATE users SET last_login=? WHERE id=?",
                   (datetime.now().isoformat(), user['id']))
    from desktop.utils.account_sessions import open_web_session
    sid = open_web_session(db, dict(user), _request_client_ip(request))
    db.commit()

    token = jwt.encode({
        'user_id': user['id'],
        'username': user['username'],
        'role': user['role'],
        'sid': sid,
        'shop': shop_instance_id(db),
        'iat': int(time.time()),
        'exp': int(time.time()) + int(os.environ.get('MBT_JWT_TTL_SECONDS', '28800')),
    }, SECRET_KEY, algorithm='HS256')

    perms = json.loads(user['tab_permissions'] or '[]')
    from desktop.utils.security import discount_limit_pct, effective_actions
    from backend.product_requests import product_edit_level
    from desktop.utils.capability_modes import pin_or_request_actions, requested_actions
    from desktop.utils.user_identity import public_name
    shown = public_name(dict(user))
    return jsonify({
        'token': token,
        'user': {
            'id': user['id'],
            'username': user['username'],
            'full_name': shown,
            'display_name': shown,
            'identity_status': user['identity_status'] if 'identity_status' in user.keys() else 'incomplete',
            'role': user['role'],
            'tab_permissions': perms,
            'permission_grants': user['permission_grants'] if 'permission_grants' in user.keys() else '[]',
            'permission_denials': user['permission_denials'] if 'permission_denials' in user.keys() else '[]',
            'effective_permissions': sorted(effective_actions(dict(user))),
            'product_edit': product_edit_level(dict(user)),
            'request_modes': requested_actions(dict(user)),
            'pin_or_request_modes': pin_or_request_actions(dict(user)),
            'discount_max_pct': discount_limit_pct(dict(user)),
        }
    })


@app.route('/api/auth/logout', methods=['POST'])
@token_required
def logout():
    sid = str(getattr(g, 'session_id', '') or '')
    if sid:
        from desktop.utils.account_sessions import revoke_web_session
        revoke_web_session(get_db(), sid)
        get_db().commit()
    return jsonify({'success': True})


@app.route('/api/auth/me', methods=['GET'])
@token_required
def me():
    user = g.current_user or {}
    perms = user.get('tab_permissions') or '[]'
    if isinstance(perms, str):
        try:
            perms = json.loads(perms or '[]')
        except (TypeError, ValueError):
            perms = []
    from desktop.utils.security import discount_limit_pct, effective_actions
    from backend.product_requests import product_edit_level
    from desktop.utils.capability_modes import pin_or_request_actions, requested_actions
    return jsonify({
        'id': user.get('id'),
        'username': user.get('username'),
        'full_name': user.get('public_name') or user.get('full_name'),
        'display_name': user.get('public_name') or user.get('full_name'),
        'identity_status': user.get('identity_status') or 'incomplete',
        'email': user.get('email') or '',
        'role': user.get('role'),
        'permission_grants': user.get('permission_grants') or '[]',
        'permission_denials': user.get('permission_denials') or '[]',
        'effective_permissions': sorted(effective_actions(user)),
        'product_edit': product_edit_level(user),
        'request_modes': requested_actions(user),
        'pin_or_request_modes': pin_or_request_actions(user),
        'discount_max_pct': discount_limit_pct(user),
        'is_active': user.get('is_active', 1),
        'tab_permissions': perms,
    })


def _account_api():
    from desktop.utils.api_client import APIClient
    user = g.current_user or {}
    api = APIClient()
    api._user_id = user.get('id')
    api._username = user.get('username') or ''
    api._role = (user.get('role') or '').lower()
    return api


def _manage_users():
    return _role_is('admin', 'superadmin', 'manager')


@app.route('/api/account/scroll', methods=['GET', 'PUT'])
@token_required
def account_scroll():
    """One mouse-wheel interval for the signed-in account, on the till and the web."""
    api = _account_api()
    if request.method == 'GET':
        return jsonify(api.read_wheel_scroll())
    result = api.save_wheel_scroll((request.json or {}).get('wheel_scroll_interval'))
    code = 200 if result.get('success') else int(result.get('status') or 400)
    return jsonify(result), code


@app.route('/api/account/password', methods=['POST'])
@token_required
def change_own_password_http():
    data = request.json or {}
    result = _account_api().change_own_password(
        data.get('current_password') or '',
        data.get('new_password') or '',
        data.get('confirm_password') or '',
    )
    if result.get('success'):
        keep = getattr(g, 'session_id', '') or ''
        db = get_db()
        from desktop.utils.account_sessions import revoke_other_web_sessions
        revoke_other_web_sessions(db, g.current_user.get('id'), keep)
        db.commit()
        return jsonify(result)
    code = int(result.get('status') or 400)
    return jsonify(result), code


@app.route('/api/account/pin', methods=['POST'])
@token_required
def change_superadmin_pin_http():
    data = request.json or {}
    result = _account_api().change_superadmin_pin(
        data.get('current_pin') or '',
        data.get('new_pin') or '',
        data.get('confirm_pin') or '',
    )
    code = 200 if result.get('success') else int(result.get('status') or 400)
    return jsonify(result), code


@app.route('/api/sessions/open', methods=['POST'])
@token_required
def confirm_web_session():
    """Login already opened the session. This stops the dashboard from 404ing."""
    return jsonify({'success': True, 'sid': str(getattr(g, 'session_id', '') or '')})


@app.route('/api/sessions', methods=['GET'])
@token_required
def list_sessions_http():
    if not _manage_users():
        return jsonify({'error': 'Forbidden'}), 403
    from desktop.utils.account_sessions import list_web_sessions
    db = get_db()
    return jsonify({'sessions': list_web_sessions(db)})


@app.route('/api/sessions/<sid>/revoke', methods=['POST'])
@token_required
def revoke_session_http(sid):
    if not _role_is('admin', 'superadmin'):
        return jsonify({'error': 'Forbidden'}), 403
    from desktop.utils.account_sessions import revoke_web_session
    db = get_db()
    result = revoke_web_session(db, sid)
    if result.get('error'):
        return jsonify(result), 404
    db.commit()
    log_action('SESSION_REVOKED', 'users', 'web session ended')
    return jsonify(result)


@app.route('/api/till/signins', methods=['GET'])
@token_required
def list_till_signins_http():
    if not _manage_users():
        return jsonify({'error': 'Forbidden'}), 403
    from desktop.utils.account_sessions import list_till_sessions
    db = get_db()
    return jsonify({'signins': list_till_sessions(db)})


@app.route('/api/till/signins/<int:session_id>/end', methods=['POST'])
@token_required
def end_till_signin_http(session_id):
    if not _role_is('admin', 'superadmin'):
        return jsonify({'error': 'Forbidden'}), 403
    from desktop.utils.account_sessions import request_till_end
    db = get_db()
    result = request_till_end(db, session_id)
    if result.get('error'):
        return jsonify(result), 404
    db.commit()
    log_action('TILL_SIGNIN_END', 'users', f'session={session_id}')
    return jsonify(result)


# ── USERS ─────────────────────────────────────────────────────────────────────

@app.route('/api/permission-catalogue', methods=['GET'])
@token_required
def permission_catalogue_http():
    if not _shop_can('users.view'):
        return jsonify({'error': 'Forbidden'}), 403
    from desktop.utils.security import permission_catalogue
    role = (request.args.get('role') or 'cashier').strip().lower()
    return jsonify(permission_catalogue(role))


@app.route('/api/users/<int:uid>/permission-overrides', methods=['GET'])
@token_required
def user_permission_overrides_http(uid):
    if not _shop_can('users.view'):
        return jsonify({'error': 'Forbidden'}), 403
    from desktop.utils.security import user_permission_rows
    db = get_db()
    user = _load_user(db, uid)
    if not user:
        return jsonify({'error': 'User not found'}), 404
    return jsonify({
        'user_id': uid,
        'role': user.get('role'),
        'capability_customized': int(user.get('capability_customized') or 0),
        'permissions': user_permission_rows(
            user.get('role'), user.get('permission_grants'), user.get('permission_denials'),
        ),
    })


@app.route('/api/users/<int:uid>/capabilities', methods=['GET'])
@token_required
def user_capabilities_http(uid):
    if not _shop_can('users.view'):
        return jsonify({'error': 'Forbidden'}), 403
    from desktop.utils.capability_modes import screen_for
    db = get_db()
    user = _load_user(db, uid)
    if not user:
        return jsonify({'error': 'User not found'}), 404
    return jsonify(screen_for(user))


@app.route('/api/capability-defaults', methods=['GET', 'PUT'])
@token_required
def capability_defaults_http():
    from desktop.utils.capability_modes import (
        load_role_defaults, save_role_default, suggested_role_profile,
    )
    if request.method == 'GET':
        if not _shop_can('users.view'):
            return jsonify({'error': 'Forbidden'}), 403
        roles = ('cashier', 'viewer', 'manager', 'admin')
        return jsonify({
            'saved': load_role_defaults(),
            'profiles': {name: suggested_role_profile(name) for name in roles},
        })
    data = request.get_json(silent=True) or {}
    if (_actor_role() or '') != 'superadmin':
        return jsonify({'error': 'Only a Super Admin can change role defaults.'}), 403
    saved = save_role_default(_actor_role(), data.get('role'), data.get('tabs'), data.get('modes') or {})
    status = 200 if saved.get('success') else int(saved.get('status') or 400)
    return jsonify(saved), status


@app.route('/api/capability-defaults/apply', methods=['POST'])
@token_required
def apply_capability_defaults_http():
    from desktop.utils.capability_modes import apply_role_default
    data = request.json or {}
    result = apply_role_default(
        _actor_role(), data.get('role'), data.get('user_ids') or [],
        replace=bool(data.get('replace')), confirm=bool(data.get('confirm_replace')),
    )
    status = 200 if result.get('success') else int(result.get('status') or 400)
    return jsonify(result), status


@app.route('/api/capability-policy', methods=['GET', 'PUT'])
@token_required
def capability_policy_http():
    from desktop.utils.capability_modes import DEFAULT_LOCKS, direct_locks, save_direct_locks
    if request.method == 'GET':
        if not _shop_can('users.view'):
            return jsonify({'error': 'Forbidden'}), 403
        return jsonify({'locks': direct_locks(), 'builtin': DEFAULT_LOCKS})
    saved = save_direct_locks(_actor_role(), (request.json or {}).get('locks') or {})
    status = 200 if saved.get('success') else int(saved.get('status') or 400)
    return jsonify(saved), status

@app.route('/api/users', methods=['GET'])
@token_required
def list_users():
    if not _shop_can('users.view'):
        return jsonify({'error': 'Forbidden'}), 403
    from desktop.utils.user_identity import public_name
    db = get_db()
    users = db.execute("""SELECT id, username, full_name, first_name, middle_name, surname,
                          display_name, name_format, phone, identity_status, account_kind,
                          role, email, is_active,
                          tab_permissions, permission_grants, permission_denials, permission_modes,
                          capability_customized, discount_max_pct, created_at, last_login FROM users""").fetchall()
    rows = []
    for user in users:
        item = dict(user)
        item['public_name'] = public_name(item)
        rows.append(item)
    return jsonify(rows)


@app.route('/api/users', methods=['POST'])
@token_required
def create_user():
    if not _role_is('admin', 'superadmin'):
        return jsonify({'error': 'Admin only'}), 403
    from roles import default_tab_permissions, sanitize_tab_permissions
    data = request.json or {}
    new_role = data.get('role', 'cashier')
    err = _user_role_guard(new_role)
    if err:
        return err
    from desktop.utils.user_identity import email_taken, needs_reauth, prepare_create, username_taken
    username = (data.get('username') or '').strip()
    password = '' if data.get('password') is None else str(data.get('password'))
    if not username or len(password.strip()) < 6 or password != password.strip():
        return jsonify({'error': 'Username and a password of at least 6 characters are required.'}), 400
    identity = prepare_create(data)
    if identity.get('error'):
        return jsonify(identity), 400
    pw_hash = hash_pw(password)
    db = get_db()
    if new_role == 'superadmin' or needs_reauth({}, {'role': new_role}):
        actor = _load_user(db, g.current_user.get('id'))
        if not actor or not check_pw(str(data.get('current_password') or ''), actor.get('password_hash') or ''):
            return jsonify({'error': 'Re-enter your password to create a Super Admin.'}), 401
    if username_taken(db, username):
        return jsonify({'error': 'That username already exists.'}), 400
    if email_taken(db, identity.get('email')):
        return jsonify({'error': 'That email address is already used by another account.'}), 400
    raw_perms = data.get('tab_permissions')
    if raw_perms is None:
        perms = default_tab_permissions(new_role)
    else:
        perms = sanitize_tab_permissions(new_role, raw_perms)
    try:
        db.execute(
            """INSERT INTO users (username, password_hash, role, full_name, email, tab_permissions,
               first_name, middle_name, surname, display_name, name_format, phone,
               identity_status, account_kind)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (username, pw_hash, new_role, identity.get('full_name'), identity.get('email'),
             json.dumps(perms), identity.get('first_name'), identity.get('middle_name'),
             identity.get('surname'), identity.get('display_name'), identity.get('name_format'),
             identity.get('phone'), identity.get('identity_status'), identity.get('account_kind')),
        )
        db.commit()
        uid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    except sqlite3.IntegrityError:
        return jsonify({'error': 'That username already exists.'}), 400
    except (KeyError, TypeError):
        return jsonify({'error': 'Username and password are required.'}), 400
    log_action(
        'CREATE_USER', 'admin',
        f"Created user: {username} role={new_role} identity={identity.get('identity_status')}",
    )
    # Flag suspicious privilege creation
    if new_role in ('superadmin', 'admin'):
        try:
            from backend.cloud.platform_service import publish_security_event
            actor = g.current_user.get('username') or g.current_user.get('id')
            publish_security_event(
                None,
                f'Privileged account created: {data["username"]}',
                f'Role={new_role} by {actor}',
                {'username': data['username'], 'role': new_role, 'actor': str(actor), 'event': 'CREATE_USER'},
            )
        except Exception:
            pass
    return jsonify({
        'success': True,
        'id': uid,
        'display_name': identity.get('display_name') or '',
        'identity_status': identity.get('identity_status'),
    })


@app.route('/api/users/<int:uid>', methods=['PUT'])
@token_required
def update_user(uid):
    if not _role_is('admin', 'superadmin'):
        return jsonify({'error': 'Admin only'}), 403
    from roles import sanitize_tab_permissions, is_superadmin_role
    data = request.json or {}
    db = get_db()
    target = _load_user(db, uid)
    if not target:
        return jsonify({'error': 'User not found'}), 404
    new_role = data.get('role', target['role'])
    err = _user_role_guard(new_role)
    if err:
        return err
    actor = _actor_role()
    if not is_superadmin_role(actor) and is_superadmin_role(target['role']):
        return jsonify({'error': 'Only the shop owner can change a Super Admin account.'}), 403
    if _keep_last_superadmin(db, uid, target, data):
        return jsonify({'error': 'The shop must keep one active Super Admin.'}), 400
    if (
        'role' in data
        and (data.get('role') or '') != (target.get('role') or '')
        and int(uid) == int((g.current_user or {}).get('id') or 0)
    ):
        return jsonify({'error': 'You cannot change your own role.'}), 400
    if (
        not is_superadmin_role(actor)
        and (target.get('role') or '').lower() == 'admin'
        and int(uid) != int((g.current_user or {}).get('id') or 0)
    ):
        return jsonify({'error': 'Only the shop owner can change another administrator.'}), 403
    if 'is_active' in data and not _shop_can('users.delete'):
        return jsonify({'error': 'Only an administrator can remove a staff account.'}), 403
    if data.get('is_active') in (0, '0', False) and target.get('id') == g.current_user.get('id'):
        return jsonify({'error': 'You cannot deactivate your own account.'}), 400
    from desktop.utils.user_identity import (
        email_taken, identity_change_note, needs_reauth, prepare_update, username_taken,
    )
    if needs_reauth(target, data):
        actor_row = _load_user(db, g.current_user.get('id'))
        if not actor_row or not check_pw(str(data.get('current_password') or ''), actor_row.get('password_hash') or ''):
            return jsonify({'error': 'Re-enter your password to change a Super Admin.'}), 401
    if 'username' in data and not str(data.get('username') or '').strip():
        return jsonify({'error': 'Username is required.'}), 400
    if 'username' in data and username_taken(db, data.get('username'), uid):
        return jsonify({'error': 'That username already exists.'}), 400
    identity = prepare_update(target, data)
    if identity.get('error'):
        return jsonify(identity), 400
    if 'email' in (identity.get('changes') or {}) and email_taken(db, identity['changes'].get('email'), uid):
        return jsonify({'error': 'That email address is already used by another account.'}), 400
    fields = []
    values = []
    for field in ('role', 'is_active'):
        if field in data:
            fields.append(f"{field}=?")
            values.append(data[field])
    if 'username' in data:
        fields.append("username=?")
        values.append(str(data.get('username') or '').strip())
    for key, value in (identity.get('changes') or {}).items():
        fields.append(f"{key}=?")
        values.append(value)
    if 'tab_permissions' in data:
        fields.append("tab_permissions=?")
        values.append(json.dumps(
            sanitize_tab_permissions(new_role, data['tab_permissions'])
        ))
        fields.append("capability_customized=?")
        values.append(1)
    elif 'role' in data and str(data.get('role') or '') != str(target.get('role') or ''):
        from roles import default_tab_permissions
        fields.append("tab_permissions=?")
        values.append(json.dumps(default_tab_permissions(new_role)))
    if 'permission_override' in data:
        from desktop.utils.security import apply_permission_override
        if int(uid) == int((g.current_user or {}).get('id') or 0):
            return jsonify({'error': 'You cannot change your own permissions.'}), 400
        if is_superadmin_role(target['role']):
            return jsonify({'error': 'Super Admin access follows that role.'}), 400
        incoming = data.get('permission_override') or {}
        items = incoming if isinstance(incoming, list) else [incoming]
        try:
            grants = json.loads(target.get('permission_grants') or '[]')
            denials = json.loads(target.get('permission_denials') or '[]')
        except (TypeError, ValueError):
            grants, denials = [], []
        for item in items:
            if not isinstance(item, dict):
                return jsonify({'error': 'Choose one permission.'}), 400
            cleaned = apply_permission_override(
                g.current_user or {}, new_role, grants, denials,
                item.get('action'), item.get('state'),
            )
            if cleaned.get('error'):
                return jsonify(cleaned), int(cleaned.get('status') or 400)
            grants, denials = cleaned['permission_grants'], cleaned['permission_denials']
        fields.append("permission_grants=?")
        values.append(json.dumps(grants))
        fields.append("permission_denials=?")
        values.append(json.dumps(denials))
        fields.append("capability_customized=?")
        values.append(1)
    elif 'permission_modes' in data:
        from desktop.utils.capability_modes import apply_mode_change, _parse_map
        if int(uid) == int((g.current_user or {}).get('id') or 0):
            return jsonify({'error': 'You cannot change your own permissions.'}), 400
        if is_superadmin_role(target['role']):
            return jsonify({'error': 'Super Admin access follows that role.'}), 400
        modes = _parse_map(target.get('permission_modes'))
        try:
            grants = json.loads(target.get('permission_grants') or '[]')
            denials = json.loads(target.get('permission_denials') or '[]')
        except (TypeError, ValueError):
            grants, denials = [], []
        incoming = data.get('permission_modes') or {}
        if not isinstance(incoming, dict) or not incoming:
            return jsonify({'error': 'Choose an activity and an authorization.'}), 400
        from desktop.utils.capability_modes import mode_grant_denial
        for action, mode in incoming.items():
            refused = mode_grant_denial(g.current_user or {}, action, mode)
            if refused:
                return jsonify({'error': refused}), 403
        for action, mode in incoming.items():
            cleaned_modes = apply_mode_change(new_role, grants, denials, modes, action, mode)
            if cleaned_modes.get('error'):
                return jsonify(cleaned_modes), int(cleaned_modes.get('status') or 400)
            grants = cleaned_modes['permission_grants']
            denials = cleaned_modes['permission_denials']
            modes = cleaned_modes['permission_modes']
        fields.append("permission_grants=?")
        values.append(json.dumps(grants))
        fields.append("permission_denials=?")
        values.append(json.dumps(denials))
        fields.append("permission_modes=?")
        values.append(json.dumps(modes))
        fields.append("capability_customized=?")
        values.append(1)
    elif 'permission_grants' in data or 'permission_denials' in data:
        from desktop.utils.security import clean_permission_change
        if int(uid) == int((g.current_user or {}).get('id') or 0):
            return jsonify({'error': 'You cannot change your own permissions.'}), 400
        if is_superadmin_role(target['role']):
            return jsonify({'error': 'Super Admin access follows that role.'}), 400
        cleaned = clean_permission_change(
            g.current_user or {}, new_role,
            data.get('permission_grants') or [], data.get('permission_denials') or [],
        )
        if cleaned.get('error'):
            return jsonify(cleaned), int(cleaned.get('status') or 400)
        fields.append("permission_grants=?")
        values.append(json.dumps(cleaned['permission_grants']))
        fields.append("permission_denials=?")
        values.append(json.dumps(cleaned['permission_denials']))
    if 'discount_max_pct' in data:
        from desktop.utils.security import clean_discount_cap_change
        if int(uid) == int((g.current_user or {}).get('id') or 0):
            return jsonify({'error': 'You cannot change your own discount limit.'}), 400
        cap = clean_discount_cap_change(g.current_user or {}, new_role, data.get('discount_max_pct'))
        if cap.get('error'):
            return jsonify(cap), int(cap.get('status') or 400)
        fields.append("discount_max_pct=?")
        values.append(cap['value'])
    if 'password' in data:
        pw_hash = hash_pw(data['password'])
        fields.append("password_hash=?")
        values.append(pw_hash)
    if fields:
        values.append(uid)
        db.execute(f"UPDATE users SET {', '.join(fields)} WHERE id=?", values)
        critical = (
            ('role' in data and str(data.get('role') or '') != str(target.get('role') or ''))
            or 'is_active' in data
            or 'password' in data
            or 'permission_grants' in data
            or 'permission_denials' in data
            or 'permission_modes' in data
            or 'permission_override' in data
            or 'tab_permissions' in data
        )
        if critical:
            from desktop.utils.account_sessions import invalidate_user_sessions
            invalidate_user_sessions(db, int(uid))
        db.commit()
    role_changed = 'role' in data and data['role'] != target['role']
    elevated = role_changed and data.get('role') in ('admin', 'superadmin')
    bits = [f"id={uid}", f"user={target.get('username') or ''}"]
    if 'role' in data and str(data.get('role') or '') != str(target.get('role') or ''):
        bits.append(f"role {target.get('role') or ''} -> {data.get('role')}")
    if data.get('is_active') in (0, '0', False) and int(target.get('is_active') or 0) == 1:
        bits.append('deactivated')
    elif 'is_active' in data and int(target.get('is_active') or 0) == 0:
        bits.append('reactivated')
    override = data.get('permission_override')
    if isinstance(override, dict):
        bits.append(f"override {override.get('action')} {override.get('state')}")
    elif isinstance(override, list):
        bits.extend(
            f"override {o.get('action')} {o.get('state')}" for o in override if isinstance(o, dict)
        )
    if isinstance(data.get('permission_modes'), dict):
        bits.extend(f"mode {k} {v}" for k, v in data['permission_modes'].items())
    if 'discount_max_pct' in data:
        bits.append(f"discount limit {target.get('discount_max_pct')} -> {data.get('discount_max_pct')}")
    log_action('UPDATE_USER', 'admin', ' '.join(bits))
    if identity.get('before'):
        log_action(
            'IDENTITY_CHANGE', 'users',
            identity_change_note(target.get('username') or '', identity['before'], identity['after'], 'web'),
        )
    if elevated or data.get('is_active') == 0:
        try:
            from backend.cloud.platform_service import publish_security_event
            actor_name = g.current_user.get('username') or g.current_user.get('id')
            title = 'User privilege change' if elevated else 'User deactivated'
            publish_security_event(
                None,
                title,
                f'User id={uid} ({target.get("username")}) → role={new_role} by {actor_name}',
                {
                    'user_id': uid,
                    'username': target.get('username'),
                    'old_role': target.get('role'),
                    'new_role': new_role,
                    'actor': str(actor_name),
                    'event': 'UPDATE_USER',
                },
            )
        except Exception:
            pass
    return jsonify({'success': True})


@app.route('/api/users/<int:uid>', methods=['DELETE'])
@token_required
def delete_user(uid):
    if not _shop_can('users.delete'):
        return jsonify({'error': 'Only an administrator can remove a staff account.'}), 403
    from roles import is_superadmin_role
    db = get_db()
    target = _load_user(db, uid)
    if target and target.get('id') == g.current_user.get('id'):
        return jsonify({'error': 'You cannot deactivate your own account.'}), 400
    if (
        target
        and is_superadmin_role(target.get('role') or '')
        and not is_superadmin_role(_actor_role())
    ):
        return jsonify({'error': 'Only the shop owner can change a Super Admin account.'}), 403
    if target and _keep_last_superadmin(db, uid, target):
        return jsonify({'error': 'The shop must keep one active Super Admin.'}), 400
    db.execute("UPDATE users SET is_active=0 WHERE id=?", (uid,))
    from desktop.utils.account_sessions import invalidate_user_sessions
    invalidate_user_sessions(db, int(uid))
    db.commit()
    log_action('DELETE_USER', 'admin', f"Deactivated user id={uid}")
    return jsonify({'success': True})


@app.route('/api/users/<int:uid>/history', methods=['GET'])
@token_required
def user_history(uid):
    if not _shop_can('users.view') and not _shop_can('audit.view'):
        return jsonify({'error': 'Forbidden'}), 403
    db = get_db()
    person = _load_user(db, uid)
    if not person:
        return jsonify({'error': 'User not found'}), 404
    from desktop.utils.user_identity import public_name
    rows = db.execute(
        "SELECT id, user_id, username, actor_display_name, role_at_event, action, module, "
        "details, source, outcome, created_at FROM audit_log "
        "WHERE user_id=? OR details LIKE ? OR details LIKE ? OR details LIKE ? "
        "ORDER BY id DESC LIMIT 100",
        (
            uid,
            f'%id={uid}%',
            f'%{person.get("username") or ""}%',
            f'%"account": "{person.get("username") or ""}"%',
        ),
    ).fetchall()
    return jsonify({
        'account': {
            'id': person.get('id'),
            'username': person.get('username'),
            'public_name': public_name(person),
            'identity_status': person.get('identity_status') or 'incomplete',
            'role': person.get('role'),
            'is_active': person.get('is_active'),
        },
        'events': [dict(row) for row in rows],
    })


@app.route('/api/auth/recover-superadmin', methods=['POST'])
def recover_superadmin():
    """Local recovery when every Super Admin is inaccessible. Not available off this computer."""
    if request.remote_addr not in ('127.0.0.1', '::1'):
        return jsonify({'error': 'Recovery is only available on this computer.'}), 403
    from desktop.utils.user_identity import prepare_create, username_taken
    data = request.json or {}
    db = get_db()
    active = db.execute(
        "SELECT COUNT(*) AS c FROM users WHERE role='superadmin' AND is_active=1"
    ).fetchone()
    if int(active['c'] or 0) > 0:
        return jsonify({'error': 'A Super Admin can still sign in. Recovery is closed.'}), 400
    identity = prepare_create(data)
    if identity.get('error'):
        return jsonify(identity), 400
    if identity.get('identity_status') != 'complete':
        return jsonify({'error': 'First name and surname are required.'}), 400
    username = (data.get('username') or '').strip()
    password = '' if data.get('password') is None else str(data.get('password'))
    if not username or len(password.strip()) < 6:
        return jsonify({'error': 'Username and a password of at least 6 characters are required.'}), 400
    if username_taken(db, username):
        return jsonify({'error': 'That username already exists.'}), 400
    db.execute(
        """INSERT INTO users (username, password_hash, role, full_name, email, tab_permissions,
           first_name, middle_name, surname, display_name, name_format, phone,
           identity_status, account_kind)
           VALUES (?, ?, 'superadmin', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'complete', 'human')""",
        (username, hash_pw(password), identity.get('full_name'), identity.get('email'),
         json.dumps(['dashboard', 'sales', 'inventory', 'customers', 'reports', 'admin', 'security', 'license']),
         identity.get('first_name'), identity.get('middle_name'), identity.get('surname'),
         identity.get('display_name'), identity.get('name_format'), identity.get('phone')),
    )
    db.commit()
    from desktop.utils.api_client import _audit
    _audit(None, 'recovery', 'RECOVER_SUPERADMIN', 'security',
           f"user={username} name={identity.get('display_name')}", source='local-recovery')
    return jsonify({'success': True, 'display_name': identity.get('display_name')})


# ── PRODUCTS ──────────────────────────────────────────────────────────────────

@app.route('/api/products', methods=['GET'])
@token_required
def list_products():
    db = get_db()
    products = [dict(p) for p in db.execute(
        "SELECT * FROM products WHERE is_active=1 ORDER BY name"
    ).fetchall()]
    try:
        from desktop.utils.cost_health import annotate
        annotate(db, products)
    except Exception:
        logger.exception('cost health annotate')
    return jsonify([_redact_cost(p) for p in products])


@app.route('/api/products', methods=['POST'])
@token_required
def create_product():
    if not _tab_open('inventory'):
        return jsonify({'error': 'Inventory access required'}), 403
    data = request.json or {}
    user = g.current_user or {}
    from desktop.utils.api_client import APIClient
    api = APIClient()
    api._user_id = user.get('id')
    api._username = user.get('username') or user.get('full_name') or 'web'
    api._role = (user.get('role') or '').lower()
    result = api.create_product(data)
    code = 200 if result.get('success') else int(result.get('status') or 400)
    return jsonify(result), code


@app.route('/api/products/<int:pid>', methods=['PUT'])
@token_required
def update_product(pid):
    if not _tab_open('inventory'):
        return jsonify({'error': 'Inventory access required'}), 403
    data = request.json or {}
    user = g.current_user or {}
    from desktop.utils.api_client import APIClient
    api = APIClient()
    api._user_id = user.get('id')
    api._username = user.get('username') or user.get('full_name') or 'web'
    api._role = (user.get('role') or '').lower()
    result = api.update_product(pid, data)
    code = 200 if result.get('success') else int(result.get('status') or 400)
    return jsonify(result), code


@app.route('/api/products/cost-backfill/bulk', methods=['GET', 'POST'])
@token_required
def product_cost_backfill_bulk():
    """3.1.119: preview or apply saved buying prices for every eligible product."""
    if not _tab_open('inventory'):
        return jsonify({'error': 'Inventory access required'}), 403
    user = g.current_user or {}
    from desktop.utils.api_client import APIClient
    api = APIClient()
    api._user_id = user.get('id')
    api._username = user.get('username') or user.get('full_name') or 'web'
    api._role = (user.get('role') or '').lower()
    if request.method == 'GET':
        result = api.bulk_cost_backfill_preview()
    else:
        body = request.json or {}
        result = api.apply_bulk_cost_backfill(body.get('reason') or '')
    code = 200 if not result.get('error') else int(result.get('status') or 400)
    return jsonify(result), code


@app.route('/api/products/<int:pid>/cost-backfill', methods=['GET', 'POST'])
@token_required
def product_cost_backfill(pid):
    """3.1.115: past sales and shelf stock without a cost get the buying price."""
    if not _tab_open('inventory'):
        return jsonify({'error': 'Inventory access required'}), 403
    user = g.current_user or {}
    from desktop.utils.api_client import APIClient
    api = APIClient()
    api._user_id = user.get('id')
    api._username = user.get('username') or user.get('full_name') or 'web'
    api._role = (user.get('role') or '').lower()
    if request.method == 'GET':
        result = api.product_cost_backfill_preview(pid)
    else:
        body = request.json or {}
        result = api.apply_product_cost_backfill(pid, body.get('unit_cost'), body.get('reason') or '')
    code = 200 if not result.get('error') else int(result.get('status') or 400)
    return jsonify(result), code


def _category_api():
    from desktop.utils.api_client import APIClient
    user = g.current_user or {}
    api = APIClient()
    api._user_id = user.get('id')
    api._username = user.get('username') or user.get('full_name') or 'web'
    api._role = (user.get('role') or '').lower()
    return api


@app.route('/api/categories', methods=['GET'])
@token_required
def list_shop_categories():
    if not _shop_can('inventory.view'):
        return jsonify({'error': 'You cannot view shop categories.'}), 403
    active_only = request.args.get('all') != '1'
    return jsonify(_category_api().get_categories(active_only=active_only))


@app.route('/api/categories', methods=['POST'])
@token_required
def create_shop_category():
    if not _tab_open('inventory'):
        return jsonify({'error': 'Inventory access required'}), 403
    result = _category_api().create_category(request.json or {})
    if result.get('error'):
        return jsonify(result), int(result.get('status') or 400)
    return jsonify(result)


@app.route('/api/categories/<int:cid>', methods=['PUT'])
@token_required
def update_shop_category(cid):
    if not _tab_open('inventory'):
        return jsonify({'error': 'Inventory access required'}), 403
    result = _category_api().update_category(cid, request.json or {})
    if result.get('error'):
        return jsonify(result), int(result.get('status') or 400)
    return jsonify(result)


@app.route('/api/categories/<int:cid>', methods=['DELETE'])
@token_required
def delete_shop_category(cid):
    if not _tab_open('inventory'):
        return jsonify({'error': 'Inventory access required'}), 403
    payload = request.get_json(silent=True) or {}
    flag = str(request.args.get('leave_uncategorised') or '').lower() in ('1', 'true', 'yes')
    flag = flag or bool(payload.get('leave_uncategorised'))
    result = _category_api().delete_category(cid, leave_uncategorised=flag)
    code = 200 if result.get('success') else int(result.get('status') or 400)
    return jsonify(result), code


@app.route('/api/products/<int:pid>', methods=['DELETE'])
@token_required
def delete_product(pid):
    if not _tab_open('inventory'):
        return jsonify({'error': 'Inventory access required'}), 403
    user = g.current_user or {}
    from desktop.utils.api_client import APIClient
    api = APIClient()
    api._user_id = user.get('id')
    api._username = user.get('username') or user.get('full_name') or 'web'
    api._role = (user.get('role') or '').lower()
    result = api.delete_product(pid)
    code = 200 if result.get('success') else int(result.get('status') or 400)
    return jsonify(result), code


# ── SALES ─────────────────────────────────────────────────────────────────────

def _sale_day_sql(alias: str = '') -> str:
    """Same business day the till uses: sale_date, otherwise the created date."""
    prefix = f'{alias}.' if alias else ''
    return f"COALESCE(NULLIF({prefix}sale_date,''), date({prefix}created_at))"


def _cashier_dashboard_day() -> str | None:
    """Kept for callers that still want the shop's current day."""
    if _shop_can('reports.view_all') or _shop_can('sales.view_all'):
        return None
    from desktop.utils.shop_time import shop_today
    return shop_today().isoformat()


def _cashier_single_day(start: str, end: str):
    """A cashier may open one day. A range is rejected."""
    if _shop_can('reports.view_all') or _shop_can('sales.view_all'):
        return start, end, None
    start = str(start or '')[:10]
    end = str(end or start or '')[:10]
    if not start:
        from desktop.utils.shop_time import shop_today
        start = end = shop_today().isoformat()
    if start != end:
        return None, None, 'A cashier can open one day, not a date range.'
    return start, end, None


@app.route('/api/sales', methods=['GET'])
@token_required
def list_sales():
    if not (_shop_can('sales.view_all') or _shop_can('sales.view_own')):
        return jsonify({'error': 'Forbidden'}), 403
    db = get_db()
    start, end, blocked = _cashier_single_day(
        request.args.get('start', str(date.today())),
        request.args.get('end', str(date.today())),
    )
    if blocked:
        return jsonify({'error': blocked}), 403
    day = _sale_day_sql('s')
    params = [start, end]
    own = ''
    if not _shop_can('sales.view_all'):
        own = ' AND s.cashier_id=?'
        params.append(g.current_user.get('id'))
    sales = db.execute(f"""SELECT s.*, GROUP_CONCAT(si.product_name || ' x' || si.quantity) as items_summary
                          FROM sales s LEFT JOIN sale_items si ON s.id = si.sale_id
                          WHERE {day} BETWEEN ? AND ?{own}
                          GROUP BY s.id ORDER BY s.created_at DESC""",
                       params).fetchall()
    return jsonify([dict(s) for s in sales])


@app.route('/api/sales/void-request', methods=['POST'])
@app.route('/api/sales/<int:sale_id>/void', methods=['POST'])
@app.route('/api/sales/<int:sale_id>/void-request', methods=['POST'])
@token_required
def void_sale_http(sale_id=None):
    """Ask for a void. The sale stays completed until Approvals accepts it."""
    data = request.json or {}
    reason = (data.get('reason') or '').strip()
    if not reason:
        return jsonify({'error': 'Enter a reason before requesting a void.'}), 400
    user = g.current_user or {}
    from desktop.utils.api_client import APIClient
    from desktop.utils.security import has_permission
    role = (user.get('role') or '').lower()
    if not has_permission(user, 'sales.request_void'):
        return jsonify({'error': 'You cannot request a void.'}), 403
    if sale_id is None:
        raw_sale = data.get('sale_id')
        if raw_sale not in (None, ''):
            try:
                sale_id = int(raw_sale)
            except (TypeError, ValueError):
                return jsonify({'error': 'Sale was not found.'}), 404
        else:
            receipt = (data.get('receipt_number') or '').strip()
            if not receipt:
                return jsonify({'error': 'Enter the receipt number.'}), 400
            row = get_db().execute(
                "SELECT id FROM sales WHERE receipt_number=?", (receipt,)
            ).fetchone()
            if not row:
                return jsonify({'error': 'Sale was not found.'}), 404
            sale_id = row['id']
    api = APIClient()
    api._user_id = user.get('id')
    api._username = user.get('username') or user.get('full_name') or 'web'
    api._role = role
    result = api.request_sale_void(int(sale_id), reason)
    code = 200 if result.get('success') else int(result.get('status') or 400)
    return jsonify(result), code


@app.route('/api/sales/<int:sale_id>/void-now', methods=['POST'])
@token_required
def void_sale_now(sale_id):
    """Void one completed receipt. Signed-in Super Admin only. No request is created."""
    user = g.current_user or {}
    role = (user.get('role') or '').lower()
    data = request.json or {}
    reason = (data.get('reason') or '').strip()
    if role != 'superadmin':
        log_action('VOID_SALE_DENIED', 'sales', f'sale_id={sale_id} role={role}')
        return jsonify({'error': 'Only a signed-in Super Admin can void a receipt directly.'}), 403
    if len(reason) < 3:
        return jsonify({'error': 'Enter a reason before voiding this receipt.'}), 400
    from desktop.utils.api_client import APIClient
    api = APIClient()
    api._user_id = user.get('id')
    api._username = user.get('username') or user.get('full_name') or 'superadmin'
    api._role = role
    result = api.void_sale(
        int(sale_id), reason,
        force_with_payments=bool(data.get('confirm_credit_payments')),
    )
    if result.get('error') == 'credit_payments_exist':
        return jsonify(result), 409
    if not result.get('success'):
        status = 404 if result.get('error') == 'Sale not found' else 409
        return jsonify(result), status
    from backend.void_requests import close_open_for_sale
    db = get_db()
    api._ensure_approval_table(db)
    closed = close_open_for_sale(db, int(sale_id), api._username)
    db.commit()
    result['closed_requests'] = closed
    result['sale_status'] = 'voided'
    return jsonify(result)


def _sale_create_mode(data: dict):
    """(api, decision) for "Make a sale" on the web POS (3.1.117).

    decision is {'legacy': True} when nobody saved a mode (the role check
    applies), {'proceed': True}, {'queue': True}, or an error to return.
    Admin PIN mode with no PIN asks for one (428) instead of refusing.
    """
    from desktop.utils.api_client import APIClient
    from desktop.utils.capability_modes import _choice_from_request, saved_mode_decision
    user = g.current_user or {}
    api = APIClient()
    api._user_id = user.get('id')
    api._username = user.get('username') or user.get('full_name') or 'web'
    api._role = (user.get('role') or '').lower()
    sent = _choice_from_request()
    pin = str(data.get('pin') or data.get('superadmin_pin') or sent.get('pin') or '').strip()
    pin_username = str(data.get('pin_username') or sent.get('pin_username') or '').strip()
    from desktop.utils.capability_modes import load_modes, resolve_mode, role_default_mode
    from desktop.utils.security import client_actor
    role = str(client_actor(api).get('role') or '').strip().lower()
    saved = 'sales.create' in load_modes(api._user_id) or bool(role_default_mode(role, 'sales.create'))
    if saved and resolve_mode(api, 'sales.create') == 'admin_pin' and not pin:
        return api, {
            'error': 'Enter a Super Admin username and PIN to make this sale.',
            'status': 428,
            'choice_required': 'admin_pin',
            'mode': 'admin_pin',
            'action': 'sales.create',
            'can_queue': False,
            'can_pin_override': True,
            'executed': False,
        }
    decision = saved_mode_decision(api, 'sales.create', pin, pin_username, 'Make a sale')
    return api, decision


@app.route('/api/sales', methods=['POST'])
@token_required
def create_sale():
    if _actor_role() == 'viewer':
        return jsonify({'error': 'You cannot take a payment.'}), 403
    data = request.json or {}
    # 3.1.117: honour the "Make a sale" mode saved in Access, as the till and
    # returns do. With no saved mode the role check below decides, as before.
    mode_api, sale_mode = _sale_create_mode(data)
    if sale_mode.get('legacy') and not _shop_can('sales.create'):
        return jsonify({'error': 'You cannot take a payment.'}), 403
    if sale_mode.get('error'):
        reply = {k: v for k, v in sale_mode.items() if k != 'status'}
        return jsonify(reply), int(sale_mode.get('status') or 403)
    items = data.get('items') or []
    if not items:
        return jsonify({'error': 'Cart is empty — add at least one product before charging.'}), 400
    from backend.num_input import non_finite_field
    _money_keys = ('total', 'subtotal', 'discount', 'tax', 'amount_paid', 'change_amount',
                   'cash_paid', 'electronic_paid', 'credit_amount')
    _line_keys = ('quantity', 'qty', 'unit_price', 'price', 'discount', 'total', 'cost_price')
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        return jsonify({'error': 'The cart is not valid. The sale was not recorded.'}), 400
    bad = non_finite_field(data, _money_keys) or next(
        (non_finite_field(i, _line_keys) for i in items if non_finite_field(i, _line_keys)), '')
    if not bad and isinstance(data.get('payment_tenders'), list):
        bad = next((non_finite_field(t, ('amount',)) for t in data['payment_tenders']
                    if non_finite_field(t, ('amount',))), '')
    if bad:
        return jsonify({'error': f'{bad} must be a number. The sale was not recorded.'}), 400
    from desktop.utils.security import has_permission, sale_pricing_denial
    pricing_error = sale_pricing_denial(g.current_user or {}, get_db(), data)
    if pricing_error:
        return jsonify({'error': pricing_error + ' The sale was not recorded.'}), 403
    if any(item.get('layer_id') or item.get('fifo_override') for item in items):
        if not has_permission(g.current_user, 'inventory.sales.override_fifo'):
            return jsonify({'error': 'You cannot choose a batch. The sale was not recorded.'}), 403
        for item in items:
            if not (item.get('layer_id') or item.get('fifo_override')):
                continue
            if not item.get('layer_id'):
                return jsonify({'error': 'Choose the batch to sell. The sale was not recorded.'}), 400
            if len(str(item.get('override_reason') or '').strip()) < 3:
                return jsonify({'error': 'Enter a reason for selling a chosen batch. The sale was not recorded.'}), 400
    from desktop.utils.shop_time import parse_sale_date, shop_today
    from desktop.utils.security import has_permission
    raw_day = (data.get('sale_date') or data.get('business_day') or '').strip()
    requested_day = parse_sale_date(raw_day) if raw_day else shop_today()
    if raw_day and requested_day is None:
        return jsonify({'error': 'Invalid sale date. Use YYYY-MM-DD.'}), 400
    if requested_day and requested_day > shop_today():
        return jsonify({'error': 'Sale date cannot be in the future.'}), 400
    if requested_day and requested_day != shop_today() and not has_permission(g.current_user, 'sales.business_day'):
        return jsonify({'error': 'Only a manager or admin can backdate a sale.'}), 403
    # 3.1.116 (after the permission checks, so a refusal says why): the stored total, paid amount and debt follow the cart, not the client.
    from backend.sale_lines import sale_total_error
    total_error = sale_total_error(get_db(), data)
    if total_error:
        return jsonify({'error': total_error + ' The sale was not recorded.'}), 400
    from backend.sale_lines import sale_ceiling_error
    ceiling_error = sale_ceiling_error(data)
    if ceiling_error:
        return jsonify({'error': ceiling_error}), 400
    from desktop.utils.payment_tenders import sale_collection_error
    pay_error = sale_collection_error(data)
    if pay_error:
        return jsonify({'error': pay_error}), 400
    method_name = (data.get('payment_method') or 'cash').strip().lower()
    if method_name in ('credit sale', 'credit', 'part payment', 'part-payment') and not data.get('customer_id'):
        return jsonify({'error': 'Choose a customer before a credit or part payment.'}), 400
    db = get_db()
    from desktop.utils.stock_layers import batch_price_sale_review
    review = batch_price_sale_review(db, items)
    if review:
        return jsonify(review), 409
    if sale_mode.get('queue'):
        # Nothing is sold, paid or taken from stock until a reviewer approves.
        # The approval books the sale under this cashier (as on the till).
        safe = {
            key: value for key, value in data.items()
            if key not in ('pin', 'superadmin_pin', 'pin_username', 'submit_as_request', 'queue_request')
        }
        queued = mode_api._queue_capability_request(
            'sale_create', 'Sale', 'Sale waiting for approval',
            {'sale': safe}, amount=data.get('total') or 0,
        )
        if queued.get('error'):
            return jsonify(queued), int(queued.get('status') or 400)
        queued.setdefault('message', 'Sale sent to Requests. It is recorded when a manager approves it.')
        return jsonify(queued), 200
    user = g.current_user
    from desktop.utils.shop_time import (
        business_day_iso, parse_sale_date, sale_created_at_for_day, shop_today,
    )
    role = (user.get('role') or '').lower()
    raw_day = (data.get('sale_date') or data.get('business_day') or '').strip()
    requested = parse_sale_date(raw_day) if raw_day else shop_today()
    if requested is None:
        return jsonify({'error': 'Invalid sale date. Use YYYY-MM-DD.'}), 400
    if requested > shop_today():
        return jsonify({'error': 'Sale date cannot be in the future.'}), 400
    from desktop.utils.security import has_permission
    if requested != shop_today() and not has_permission(user, 'sales.business_day'):
        return jsonify({'error': 'Only a manager or admin can backdate a sale.'}), 403
    sale_date_s = business_day_iso(requested)
    created_at_s = sale_created_at_for_day(sale_date_s)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("PRAGMA foreign_keys=OFF")
        sale_token = (data.get('client_token') or '').strip()
        if sale_token:
            existing = db.execute(
                "SELECT id, receipt_number, total, sale_date FROM sales WHERE client_token=?",
                (sale_token,),
            ).fetchone()
            if existing:
                db.rollback()
                return jsonify({
                    'success': True,
                    'duplicate': True,
                    'sale_id': existing['id'],
                    'receipt_number': existing['receipt_number'],
                    'total': existing['total'],
                    'sale_date': existing['sale_date'],
                })
        day_key = sale_date_s.replace('-', '')
        count = db.execute(
            "SELECT COUNT(*) FROM sales WHERE " + _sale_day_sql() + "=?",
            (sale_date_s,),
        ).fetchone()[0]
        receipt_number = f"RCP-{day_key}-{count+1:04d}"

        notes = data.get('notes', '') or data.get('note', '') or ''
        if sale_date_s != shop_today().isoformat() and 'business day' not in notes.lower():
            notes = (notes + f' | Business day: {sale_date_s}').strip(' |')
        mpesa_ref = (data.get('mpesa_ref') or '').strip()
        method_name = (data.get('payment_method') or 'cash').strip()
        electronic_paid = round(float(data.get('electronic_paid') or 0), 2)
        cash_paid_col = round(float(data.get('cash_paid') or 0), 2)
        emethod = (data.get('electronic_method') or '').strip()
        allocation = None
        tenders = data.get('payment_tenders')
        if isinstance(tenders, list) and tenders:
            from desktop.utils.payment_tenders import allocate_sale, collected_method_label
            allocation = allocate_sale(float(data.get('total') or 0), tenders)
            if allocation.get('error'):
                db.rollback()
                return jsonify({'error': allocation['error']}), 400
            cash_paid_col = allocation['cash']
            electronic_paid = allocation['electronic']
            from desktop.utils.payment_tenders import electronic_method_label
            derived_method = electronic_method_label(allocation['tenders'], emethod)
            if derived_method:
                emethod = derived_method
            if allocation['credit'] > 0.009 and not data.get('customer_id'):
                db.rollback()
                return jsonify({'error': 'Choose a customer before leaving an amount on credit.'}), 400
            paid_as = collected_method_label(allocation['tenders'], method_name)
            method_name = 'Part Payment' if allocation['credit'] > 0.009 else paid_as
            data['amount_paid'] = allocation['collected']
            data['change_amount'] = allocation['change']
        elif method_name.lower() in ('mixed', 'split'):
            method_name = 'Mixed'
            covered = cash_paid_col + electronic_paid
            if cash_paid_col <= 0.009 and electronic_paid <= 0.009:
                db.rollback()
                return jsonify({'error': 'Add a payment for each method.'}), 400
            if covered + 0.009 < float(data.get('total') or 0):
                db.rollback()
                return jsonify({'error': 'Split payments do not cover the total.'}), 400
        if allocation:
            tenders_json = json.dumps(allocation['tenders'])
        elif isinstance(tenders, list):
            tenders_json = json.dumps(tenders)
        else:
            tenders_json = None
        if not tenders_json and electronic_paid > 0.009:
            from desktop.utils.payment_tenders import build_tenders
            tenders_json = json.dumps(build_tenders(
                cash_paid=cash_paid_col,
                electronic_paid=electronic_paid,
                electronic_method=emethod or 'M-Pesa',
            ))
        if allocation and allocation['credit'] > 0.009 and 'credit' not in notes.lower():
            notes = (notes + f" | Credit {allocation['credit']:,.2f}").strip(' |')
        if allocation:
            from desktop.utils.payment_tenders import format_tenders
            paid_rows = [
                row for row in allocation['tenders']
                if str(row.get('status') or 'confirmed').lower() == 'confirmed'
            ]
            paid_note = format_tenders(paid_rows)
            if paid_note and 'paid:' not in notes.lower():
                notes = (notes + f' | Paid: {paid_note}').strip(' |')
        elif electronic_paid > 0.009 and 'split:' not in notes.lower():
            notes = (
                notes + f' | Split: {emethod or "M-Pesa"} {electronic_paid:,.2f} + Cash {cash_paid_col:,.2f}'
            ).strip(' |')
        from backend.mpesa_service import attach_sale_mpesa, prepare_sale_mpesa, sale_uses_mpesa
        mpesa_prepared = prepare_sale_mpesa(db, data, method_name, electronic_paid)
        if mpesa_prepared.get('mpesa_ref'):
            mpesa_ref = mpesa_prepared['mpesa_ref']
        elif not sale_uses_mpesa(method_name, emethod, allocation['tenders'] if allocation else tenders):
            mpesa_ref = ''
        if mpesa_ref and 'mpesa ref' not in notes.lower():
            notes = (notes + f' | M-Pesa ref: {mpesa_ref}').strip(' |')
        if mpesa_prepared.get('note') and mpesa_prepared['note'] not in notes:
            notes = (notes + ' | ' + mpesa_prepared['note']).strip(' |')

        from desktop.utils.accounting_hooks import stored_original_total
        original_total = stored_original_total(
            data.get('original_total'), data['total'], data.get('cash_rounding_adj') or 0,
        )
        db.execute("""INSERT INTO sales (receipt_number, cashier_id, cashier_name, subtotal, discount,
                  tax, total, original_total, payment_method, amount_paid, change_amount, notes, mpesa_ref,
                  sale_date, created_at, customer_id, electronic_paid, electronic_method,
                  cash_paid, payment_tenders, client_token)
                  VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
               (receipt_number, user['id'], user['full_name'] or user['username'],
                data.get('subtotal', 0), data.get('discount', 0), data.get('tax', 0),
                data['total'], original_total, method_name,
                data.get('amount_paid', 0), data.get('change_amount', 0),
                notes, mpesa_ref or None, sale_date_s, created_at_s,
                data.get('customer_id') or None, electronic_paid, emethod or None,
                cash_paid_col, tenders_json, sale_token or None))

        sale_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        attach_sale_mpesa(db, sale_id, mpesa_prepared)

        from backend.sale_lines import fill_sale_line
        for item in items:
            line = fill_sale_line(db, item)
            pid = line['product_id']
            db.execute("""INSERT INTO sale_items (sale_id, product_id, product_name, sku, quantity, unit_price, discount, total)
                          VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                       (sale_id, pid, line['product_name'], line['sku'],
                        line['quantity'], line['unit_price'], line['discount'], line['total']))
            sale_item_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]

            if pid:
                prod_row = db.execute(
                    "SELECT id, name, stock FROM products WHERE id=?", (pid,)
                ).fetchone()
                if prod_row:
                    qty_requested = float(line['quantity'])
                    current_stock = float(prod_row['stock'])
                    # 3.1.116: float dust tolerance, as on the till.
                    if current_stock + 1e-6 < qty_requested:
                        db.rollback()
                        return jsonify({
                            'error': (
                                f"Insufficient stock for '{prod_row['name']}': "
                                f"requested {qty_requested}, available {round(current_stock, 4)}"
                            )
                        }), 400
                    new_stock = max(0.0, round(current_stock - qty_requested, 4))
                    db.execute(
                        "UPDATE products SET stock=? WHERE id=?",
                        (new_stock, pid)
                    )
                    db.execute(
                        """INSERT INTO stock_movements
                           (product_id, product_name, movement_type, qty_before, qty_change,
                            qty_after, reference, reason, user_id, username)
                           VALUES (?,?,?,?,?,?,?,?,?,?)""",
                        (pid, prod_row['name'], 'SALE',
                         current_stock, -qty_requested, new_stock,
                         receipt_number, f"Sale: {receipt_number}",
                         user['id'], user['username'])
                    )
                    from desktop.utils.stock_layers import record_sale_cost
                    layer = record_sale_cost(
                        db, pid, qty_requested, sale_id=sale_id, reference=receipt_number,
                        layer_id=item.get('layer_id'), sale_item_id=sale_item_id,
                    )
                    if item.get('layer_id'):
                        from desktop.utils.api_client import _audit
                        _audit(
                            user.get('id'), user.get('username'), 'FIFO_OVERRIDE', 'sales',
                            f"batch {item.get('layer_id')} qty {qty_requested} "
                            f"reason {item.get('override_reason') or ''}",
                            conn=db,
                        )
                    if layer.get('error'):
                        db.rollback()
                        return jsonify({'error': layer['error']}), 400

        db.execute("INSERT INTO sync_queue (action_type, payload) VALUES (?, ?)",
                   ('sale', json.dumps({
                       'receipt_number': receipt_number,
                       'total': data['total'],
                       'cashier': user['username'],
                       'created_at': datetime.now().isoformat()
                   })))
        debt = None
        method = method_name.strip().lower()
        cust_id = data.get('customer_id')
        credit_due = float(allocation['credit']) if allocation else 0.0
        if credit_due > 0.009 and cust_id:
            data['amount_paid'] = allocation['collected']
        if method in ('credit sale', 'credit', 'part payment', 'part-payment') or credit_due > 0.009:
            if not cust_id:
                db.rollback()
                return jsonify({'error': 'Choose a customer before a credit or part payment.'}), 400
            from desktop.utils.api_client import APIClient
            from desktop.utils.payment_tenders import collected_method_label
            api = APIClient()
            api._user_id = user.get('id')
            api._username = user.get('username') or user.get('full_name') or 'web'
            api._role = role
            debt = api.create_debt_invoice({
                'customer_id': cust_id,
                'sale_id': sale_id,
                'receipt_number': receipt_number,
                'total_amount': data['total'],
                'amount_paid': data.get('amount_paid') or 0,
                'payment_method': collected_method_label(
                    (allocation or {}).get('tenders'), method,
                ),
                'notes': notes,
            }, conn=db)
            if debt.get('error') or not (debt.get('success') or debt.get('invoice_id')):
                db.rollback()
                body = {
                    'error': debt.get('error') or 'Debt invoice was not created. The sale was not saved.',
                }
                if debt.get('code') == 'credit_limit':
                    for key in ('code', 'credit_limit', 'current_debt', 'new_credit'):
                        body[key] = debt.get(key)
                    return jsonify(body), 409
                return jsonify(body), 400
        try:
            from desktop.utils.accounting_hooks import post_sale_journal
            post_sale_journal(
                db, sale_id,
                user_id=user.get('id'),
                username=user.get('username') or user.get('full_name') or 'web',
                safe=True,
            )
        except Exception as journal_error:
            logger.error('sale accounting post: %s', journal_error, exc_info=True)
        db.commit()
        document_kind = ''
        document_number = ''
        try:
            from printing.sale_documents import stamp_sale_document
            stamped = stamp_sale_document(
                db, sale_id, data.get('document_kind') or '',
                can_edit_settings=_shop_can('settings.edit'),
                can_sell=_shop_can('sales.create'),
                commit=True,
            )
            document_kind = stamped.get('kind') or ''
            document_number = stamped.get('number') or ''
        except Exception as stamp_error:
            logger.warning('Sale %s saved; document type was not frozen: %s', sale_id, stamp_error)
        log_action('CREATE_SALE', 'sales',
                   f"Receipt: {receipt_number}, Total: {data['total']}")
        return jsonify({
            'success': True,
            'receipt_number': receipt_number,
            'sale_id': sale_id,
            'sale_date': sale_date_s,
            'debt': debt,
            'document_kind': document_kind,
            'document_number': document_number,
        })
    except ValueError as e:
        try:
            db.rollback()
        except Exception:
            pass
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        logger.error(f"create_sale failed: {e}", exc_info=True)
        return jsonify({'error': str(e)}), 500
    finally:
        try:
            db.execute("PRAGMA foreign_keys=ON")
        except Exception:
            pass


@app.route('/api/sales/<int:sale_id>', methods=['GET'])
@token_required
def get_sale(sale_id):
    if not (_shop_can('sales.view_all') or _shop_can('sales.view_own')):
        return jsonify({'error': 'Forbidden'}), 403
    db = get_db()
    sale = db.execute("SELECT * FROM sales WHERE id=?", (sale_id,)).fetchone()
    if not sale:
        return jsonify({'error': 'Not found'}), 404
    if not _shop_can('sales.view_all') and sale['cashier_id'] != g.current_user.get('id'):
        return jsonify({'error': 'Forbidden'}), 403
    items = db.execute(
        """SELECT si.*,
                  p.sku AS product_sku, p.barcode, p.category, p.unit,
                  p.price AS product_price, p.cost_price, p.stock AS current_stock
           FROM sale_items si
           LEFT JOIN products p ON p.id = si.product_id
           WHERE si.sale_id=?""",
        (sale_id,),
    ).fetchall()
    result = dict(sale)
    result['items'] = [_redact_cost(dict(i)) for i in items]
    from desktop.utils.payment_tenders import explain_sale_payments, parse_tenders
    result['payment_tenders'] = parse_tenders(result.get('payment_tenders'))
    result['payments'] = explain_sale_payments(result)
    if result.get('customer_id'):
        cust = db.execute(
            "SELECT name, phone FROM customers WHERE id=?",
            (result['customer_id'],),
        ).fetchone()
        if cust:
            result['customer_name'] = cust['name'] or ''
            result['customer_phone'] = cust['phone'] or ''
    try:
        debt = db.execute(
            "SELECT invoice_number, status, balance, total_amount, amount_paid "
            "FROM debt_invoices WHERE sale_id=? ORDER BY id DESC LIMIT 1",
            (sale_id,),
        ).fetchone()
        if debt:
            result['debt'] = dict(debt)
    except Exception:
        pass
    return jsonify(result)


def _document_actor_flags():
    return _shop_can('settings.edit'), _shop_can('sales.create')


@app.route('/api/sales/<int:sale_id>/document', methods=['GET'])
@token_required
def sale_document(sale_id):
    if not (_shop_can('sales.view_all') or _shop_can('sales.view_own') or _shop_can('sales.create')):
        return jsonify({'error': 'Forbidden'}), 403
    from printing.sale_documents import build_sale_document, load_settings, override_allowed
    db = get_db()
    kind = (request.args.get('kind') or '').strip().lower()
    reprint = (request.args.get('reprint') or '') in ('1', 'true', 'yes')
    doc = build_sale_document(db, sale_id, kind=kind, reprint=reprint)
    if doc.get('error'):
        return jsonify(doc), 404
    cfg = load_settings(db)
    can_edit, can_sell = _document_actor_flags()
    doc['can_override'] = override_allowed(cfg, can_edit_settings=can_edit, can_sell=can_sell)
    doc['auto_print'] = str(cfg.get('auto_print') or '1') == '1'
    doc['show_preview'] = str(cfg.get('show_document_preview') or '0') == '1'
    return jsonify(doc)


@app.route('/api/sales/<int:sale_id>/document.pdf', methods=['GET'])
@token_required
def sale_document_pdf(sale_id):
    if not (_shop_can('sales.view_all') or _shop_can('sales.view_own') or _shop_can('sales.create')):
        return jsonify({'error': 'Forbidden'}), 403
    from flask import Response
    from printing.sale_documents import build_sale_document, document_pdf
    db = get_db()
    kind = (request.args.get('kind') or '').strip().lower()
    reprint = str(request.args.get('reprint') or '').lower() in ('1', 'true', 'yes')
    doc = build_sale_document(db, sale_id, kind=kind, reprint=reprint)
    if doc.get('error'):
        return jsonify(doc), 404
    filename = f"{doc.get('number') or 'document'}.pdf"
    return Response(
        document_pdf(doc),
        mimetype='application/pdf',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'},
    )


@app.route('/api/sales/<int:sale_id>/document/print', methods=['POST'])
@token_required
def sale_document_print(sale_id):
    if not (_shop_can('sales.view_all') or _shop_can('sales.view_own') or _shop_can('sales.create')):
        return jsonify({'error': 'Forbidden'}), 403
    from printing.sale_documents import print_existing_sale
    body = request.json or {}
    if body.get('reprint') and not body.get('automatic') and not _shop_can('sales.reprint'):
        return jsonify({'error': 'Your account cannot reprint receipts. Ask a manager.', 'printed': False}), 403
    before = get_db().execute("SELECT COUNT(*) FROM sales").fetchone()[0]
    outcome = print_existing_sale(
        get_db(), sale_id,
        automatic=bool(body.get('automatic')),
        reprint=bool(body.get('reprint')),
    )
    after = get_db().execute("SELECT COUNT(*) FROM sales").fetchone()[0]
    outcome['sales_unchanged'] = before == after
    return jsonify(outcome)


@app.route('/api/sales/<int:sale_id>/document/kind', methods=['POST'])
@token_required
def sale_document_kind(sale_id):
    from printing.sale_documents import change_document_kind, load_settings, override_allowed
    db = get_db()
    cfg = load_settings(db)
    can_edit, can_sell = _document_actor_flags()
    allowed = override_allowed(cfg, can_edit_settings=can_edit, can_sell=can_sell)
    result = change_document_kind(db, sale_id, (request.json or {}).get('kind') or '', allowed=allowed)
    if result.get('error'):
        return jsonify(result), int(result.get('status') or 400)
    if result.get('changed'):
        log_action(
            'DOCUMENT_TYPE', 'sales',
            f"sale={sale_id} {result.get('old_kind')} -> {result.get('kind')} number={result.get('number')}",
        )
    return jsonify(result)


@app.route('/api/documents/payment', methods=['GET'])
@token_required
def payment_document():
    if not (_shop_can('debt.view') or _shop_can('debt.view_own') or _shop_can('debt.collect') or _shop_can('sales.view_all')):
        return jsonify({'error': 'Forbidden'}), 403
    from printing.sale_documents import build_payment_document
    doc = build_payment_document(get_db(), request.args.get('receipt') or '', reprint=(request.args.get('reprint') or '') in ('1', 'true'))
    if doc.get('error'):
        return jsonify(doc), 404
    return jsonify(doc)


@app.route('/api/documents/payment.pdf', methods=['GET'])
@token_required
def payment_document_pdf():
    if not (_shop_can('debt.view') or _shop_can('debt.view_own') or _shop_can('debt.collect') or _shop_can('sales.view_all')):
        return jsonify({'error': 'Forbidden'}), 403
    from flask import Response
    from printing.sale_documents import build_payment_document, document_pdf
    reprint = str(request.args.get('reprint') or '').lower() in ('1', 'true', 'yes')
    doc = build_payment_document(get_db(), request.args.get('receipt') or '', reprint=reprint)
    if doc.get('error'):
        return jsonify(doc), 404
    filename = f"{doc.get('number') or 'payment'}.pdf"
    return Response(
        document_pdf(doc),
        mimetype='application/pdf',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'},
    )


@app.route('/api/documents/logo', methods=['GET'])
@token_required
def document_logo():
    from backend.report_export_service import find_logo_path
    path = find_logo_path()
    if not path:
        return jsonify({'error': 'No logo is configured'}), 404
    from flask import send_file
    return send_file(path)


# ── REPORTS ───────────────────────────────────────────────────────────────────

@app.route('/api/reports/summary', methods=['GET'])
@token_required
def sales_summary():
    from desktop.utils.financials import voided_sale_return_excluded_sql
    if not (_shop_can('reports.view_basic') or _shop_can('reports.view_all')):
        return jsonify({'error': 'Forbidden'}), 403
    db = get_db()
    start, end, blocked = _cashier_single_day(
        request.args.get('start', str(date.today())),
        request.args.get('end', str(date.today())),
    )
    if blocked:
        return jsonify({'error': blocked}), 403

    own_sql = ""
    own_join = ""
    own_params = []
    if not _shop_can('sales.view_all'):
        own_sql = " AND cashier_id=?"
        own_join = " AND s.cashier_id=?"
        own_params = [g.current_user.get('id')]

    summary = db.execute("""
        SELECT
            COUNT(*) as total_transactions,
            COALESCE(SUM(total), 0) as total_revenue,
            COALESCE(AVG(total), 0) as avg_transaction,
            COALESCE(SUM(discount), 0) as total_discounts,
            COALESCE(SUM(tax), 0) as total_tax
        FROM sales WHERE """ + _sale_day_sql() + """ BETWEEN ? AND ?
          AND status IN ('completed','return') AND """ + voided_sale_return_excluded_sql() + own_sql + """
    """, (start, end, *own_params)).fetchone()

    top_products = db.execute("""
        SELECT si.product_name, SUM(si.quantity) as qty_sold, SUM(si.total) as revenue
        FROM sale_items si
        JOIN sales s ON si.sale_id = s.id
        WHERE """ + _sale_day_sql('s') + """ BETWEEN ? AND ?
          AND s.status IN ('completed','return') AND """ + voided_sale_return_excluded_sql('s') + own_join + """
        GROUP BY si.product_name ORDER BY revenue DESC LIMIT 10
    """, (start, end, *own_params)).fetchall()

    by_payment = db.execute("""
        SELECT payment_method, COUNT(*) as count, SUM(total) as total
        FROM sales WHERE """ + _sale_day_sql() + """ BETWEEN ? AND ?
          AND status IN ('completed','return') AND """ + voided_sale_return_excluded_sql() + own_sql + """
        GROUP BY payment_method
    """, (start, end, *own_params)).fetchall()

    tender_rows = db.execute("""
        SELECT payment_method, total, amount_paid, change_amount, payment_tenders
        FROM sales WHERE """ + _sale_day_sql() + """ BETWEEN ? AND ?
          AND status IN ('completed','return') AND """ + voided_sale_return_excluded_sql() + own_sql + """
    """, (start, end, *own_params)).fetchall()
    from desktop.utils.payment_tenders import collected_from_sales
    summary = dict(summary)
    summary.update(collected_from_sales(dict(row) for row in tender_rows))

    hourly = db.execute("""
        SELECT strftime('%H', created_at) as hour, COUNT(*) as count, SUM(total) as total
        FROM sales WHERE """ + _sale_day_sql() + """ BETWEEN ? AND ?
          AND status IN ('completed','return') AND """ + voided_sale_return_excluded_sql() + own_sql + """
        GROUP BY hour ORDER BY hour
    """, (start, end, *own_params)).fetchall()

    from desktop.utils.financials import compute_financials, public_financials
    from desktop.utils.security import sees_management_figures
    role = (g.current_user.get('role') or '').lower()
    figures = compute_financials(db, start, end)
    if not sees_management_figures(g.current_user):
        safe = public_financials(figures, role)
        cashier_top = db.execute("""
            SELECT si.product_name, SUM(si.quantity) as qty_sold, SUM(si.total) as revenue
            FROM sale_items si
            JOIN sales s ON si.sale_id = s.id
            WHERE """ + _sale_day_sql('s') + """ BETWEEN ? AND ?
              AND s.status IN ('completed','return') AND """ + voided_sale_return_excluded_sql('s') + own_join + """
            GROUP BY si.product_name ORDER BY revenue DESC LIMIT 10
        """, (start, end, *own_params)).fetchall()
        return jsonify({
            'summary': {
                'total_transactions': figures['completed_sale_count'],
                'total_revenue': figures['total_sales'],
                'total_sales': figures['total_sales'],
            },
            'top_products': [dict(p) for p in cashier_top],
            'by_payment': [],
            'hourly': [],
            'finance': safe,
        })
    summary['total_revenue'] = figures['total_sales']
    summary['total_sales'] = figures['total_sales']
    summary['paid_sales'] = figures['paid_sales']
    summary['new_credit'] = figures['new_credit']
    summary['collected_revenue'] = figures['total_collected']
    summary['debt_repayments'] = figures['debt_repayments']
    summary['gross_profit'] = figures['gross_profit']
    summary['realized_gross_profit'] = figures['realized_gross_profit']
    summary['unrealized_gross_profit'] = figures['unrealized_gross_profit']
    summary['expenses'] = figures['expenses']
    summary['net_operating_result'] = figures['net_operating_result']
    summary['outstanding_debt'] = figures['outstanding_debt']
    summary['inventory_cost_value'] = figures['inventory_cost_value']
    summary['cogs'] = figures['cogs']
    summary['uncosted_sales'] = figures['uncosted_sales']
    # The Reports page reads uncosted_revenue, as web_routes already sends (3.1.115).
    summary['uncosted_revenue'] = figures['uncosted_sales']
    summary['uncosted_lines'] = figures['uncosted_lines']
    summary['uncosted_units'] = figures.get('uncosted_units', 0)
    summary['uncosted_products'] = figures.get('uncosted_products', 0)
    summary['profit_note'] = figures['profit_note']
    summary['low_stock'] = figures['low_stock']
    summary['out_of_stock'] = figures['out_of_stock']
    # Method tiles include a later repayment. The sale total does not grow again.
    for key in ('cash_collected', 'mpesa_collected', 'card_collected', 'bank_collected', 'other_collected'):
        summary[key] = figures.get(key) or 0
    summary['collected'] = figures['total_collected']

    return jsonify({
        'summary': summary,
        'top_products': [dict(p) for p in top_products],
        'by_payment': [dict(p) for p in by_payment],
        'hourly': [dict(h) for h in hourly],
        'finance': figures,
    })


# ── SETTINGS ──────────────────────────────────────────────────────────────────

@app.route('/api/settings', methods=['GET'])
@token_required
def get_settings():
    db = get_db()
    rows = db.execute("SELECT key, value FROM system_settings").fetchall()
    from backend.settings_guard import public_settings
    visible = public_settings({r['key']: r['value'] for r in rows})
    role = str((getattr(g, 'current_user', {}) or {}).get('role') or '').lower()
    if role in ('cashier', 'viewer'):
        allow = {
            'currency_symbol', 'currency', 'shop_name', 'shop_address', 'shop_phone',
            'shop_email', 'tax_rate', 'tax_enabled', 'receipt_footer', 'receipt_header',
            'mpesa_business_name', 'mpesa_till', 'mpesa_paybill', 'mpesa_mode',
            'business_name', 'pin_configured',
        }
        visible = {
            key: value for key, value in visible.items()
            if key in allow or str(key).startswith('wheel_')
        }
    return jsonify(visible)


@app.route('/api/settings', methods=['PUT'])
@token_required
def update_settings():
    if not _role_is('admin', 'superadmin'):
        return jsonify({'error': 'Admin only'}), 403
    data = dict(request.json or {})
    if 'wheel_scroll_interval' in data:
        saved = _account_api().save_wheel_scroll(data.pop('wheel_scroll_interval'))
        if not saved.get('success'):
            return jsonify(saved), int(saved.get('status') or 400)
        if not data:
            return jsonify(saved)
    for key, value in data.items():
        if not str(key).startswith('wheel_'):
            continue
        if str(key) == 'wheel_scroll_interval':
            try:
                interval = int(finite_float(value))
            except (TypeError, ValueError):
                return jsonify({'error': 'Mouse Wheel Scroll Interval must be a whole number from 1 to 10.'}), 400
            if float(value) != interval or interval < 1 or interval > 10:
                return jsonify({'error': 'Mouse Wheel Scroll Interval must be a whole number from 1 to 10.'}), 400
            continue
        try:
            step = finite_float(value)
        except (TypeError, ValueError):
            return jsonify({'error': f'{key} must be a number greater than zero.'}), 400
        if step <= 0 or step > 1000:
            return jsonify({'error': f'{key} must be greater than zero and at most 1000.'}), 400
    from backend.settings_service import apply_changes
    user = getattr(g, 'current_user', {}) or {}
    db = get_db()
    result = apply_changes(
        db, data,
        role=_actor_role(),
        username=user.get('username') or '',
        source='dashboard',
        device_id=str(data.get('device_id') or ''),
    )
    if not result.get('success'):
        code = 409 if result.get('conflict') else 400
        return jsonify(result), code
    log_action('UPDATE_SETTINGS', 'settings', f"Keys: {result.get('changed') or []}")
    return jsonify(result)


@app.route('/api/settings/meta', methods=['GET'])
@token_required
def settings_meta():
    from backend.settings_service import read_meta
    return jsonify(read_meta(get_db()))


@app.route('/api/settings/history', methods=['GET'])
@token_required
def settings_history():
    if not _role_is('admin', 'superadmin'):
        return jsonify({'error': 'Admin only'}), 403
    from backend.settings_service import read_history
    try:
        limit = int(request.args.get('limit') or 80)
    except ValueError:
        return jsonify({'error': 'Limit must be a number.'}), 400
    return jsonify(read_history(get_db(), limit))


@app.route('/api/settings/category-visuals', methods=['GET'])
@token_required
def category_visuals_get():
    from backend.category_visual_store import load_prefs
    return jsonify(load_prefs())


@app.route('/api/settings/category-visuals', methods=['PUT'])
@token_required
def category_visuals_put():
    if not _role_is('admin', 'superadmin'):
        return jsonify({'error': 'Admin only'}), 403
    from backend.category_visual_store import save_prefs
    try:
        saved = save_prefs(request.json or {})
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    log_action('UPDATE_CATEGORY_VISUALS', 'settings', 'tile preferences')
    return jsonify({'success': True, 'prefs': saved})


@app.route('/api/settings/device-commands', methods=['POST'])
@token_required
def device_command_create():
    if not _role_is('admin', 'superadmin'):
        return jsonify({'error': 'Admin only'}), 403
    from backend.device_commands import enqueue
    data = request.json or {}
    user = getattr(g, 'current_user', {}) or {}
    try:
        job = enqueue(get_db(), data.get('command') or '', user.get('username') or '')
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    return jsonify({'success': True, 'command': job})


@app.route('/api/settings/device-commands/<int:command_id>', methods=['GET'])
@token_required
def device_command_get(command_id):
    from backend.device_commands import get_command
    job = get_command(get_db(), command_id)
    if not job:
        return jsonify({'error': 'That device request is not on this shop.'}), 404
    return jsonify(job)


# ── AUDIT LOG ─────────────────────────────────────────────────────────────────

def _audit_forbidden():
    if not _shop_can('audit.view'):
        return jsonify({'error': 'Forbidden'}), 403
    return None


def _audit_page_args():
    needle = (request.args.get('q') or '').strip().lower()
    try:
        limit = int(request.args.get('limit') or 100)
        offset = int(request.args.get('offset') or 0)
    except ValueError:
        return None
    return needle, limit, offset


def _audit_rows(db, needle, limit, offset):
    from backend.audit_detail import like_pattern, redact
    like = like_pattern(needle)
    logs = db.execute(
        "SELECT * FROM audit_log "
        "WHERE ? = '' OR lower(COALESCE(action,'')) LIKE ? ESCAPE '\\' "
        "OR lower(COALESCE(username,'')) LIKE ? ESCAPE '\\' "
        "OR lower(COALESCE(module,'')) LIKE ? ESCAPE '\\' "
        "OR lower(COALESCE(details,'')) LIKE ? ESCAPE '\\' "
        "OR lower(COALESCE(outcome,'')) LIKE ? ESCAPE '\\' "
        "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        (needle, like, like, like, like, like, limit, offset),
    ).fetchall()
    rows = []
    for row in logs:
        item = dict(row)
        item['details'] = redact(item.get('details') or '')
        rows.append(item)
    return rows


@app.route('/api/audit', methods=['GET'])
@token_required
def get_audit():
    denied = _audit_forbidden()
    if denied:
        return denied
    parsed = _audit_page_args()
    if parsed is None:
        return jsonify({'error': 'Page values must be numbers.'}), 400
    needle, limit, offset = parsed
    limit = min(200, max(1, limit))
    offset = max(0, offset)
    return jsonify(_audit_rows(get_db(), needle, limit, offset))


@app.route('/api/audit/export', methods=['GET'])
@token_required
def export_audit():
    denied = _audit_forbidden()
    if denied:
        return denied
    parsed = _audit_page_args()
    if parsed is None:
        return jsonify({'error': 'Page values must be numbers.'}), 400
    import csv
    import io
    needle = parsed[0]
    db = get_db()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        'id', 'created_at', 'username', 'role_at_event', 'action',
        'module', 'outcome', 'source', 'details',
    ])
    page_size = 1000
    offset = 0
    while True:
        rows = _audit_rows(db, needle, page_size, offset)
        for item in rows:
            writer.writerow([
                item.get('id'), item.get('created_at'), item.get('username'),
                item.get('role_at_event'), item.get('action'), item.get('module'),
                item.get('outcome'), item.get('source'), item.get('details'),
            ])
        if len(rows) < page_size:
            break
        offset += page_size
    response = app.response_class('\ufeff' + buffer.getvalue(), mimetype='text/csv; charset=utf-8')
    response.headers['Content-Disposition'] = 'attachment; filename=audit-history.csv'
    return response


@app.route('/api/audit/<int:event_id>', methods=['GET'])
@token_required
def get_audit_event(event_id):
    denied = _audit_forbidden()
    if denied:
        return denied
    from backend.audit_detail import (
        describe_event, entity_needles, product_id_from, receipt_from, redact,
    )
    db = get_db()
    row = db.execute("SELECT * FROM audit_log WHERE id=?", (event_id,)).fetchone()
    if not row:
        return jsonify({'error': 'That audit event is not in this shop.'}), 404
    event = dict(row)
    related = []
    clauses, params = [], []
    for token in entity_needles(event.get('details') or ''):
        clauses.append("details LIKE ?")
        params.append(f"%{token}%")
    if clauses:
        params.append(event_id)
        found = db.execute(
            "SELECT id, action, module, username, created_at, details FROM audit_log "
            f"WHERE ({' OR '.join(clauses)}) AND id != ? "
            "ORDER BY created_at DESC, id DESC LIMIT 15",
            params,
        ).fetchall()
        related = [{
            'id': item['id'],
            'action': item['action'],
            'module': item['module'],
            'username': item['username'] or 'Not recorded',
            'created_at': item['created_at'],
            'details': redact(item['details'] or ''),
        } for item in found]
    linked = None
    pid = product_id_from(event.get('details') or '')
    if pid:
        product = db.execute(
            "SELECT id, name, sku, price, stock, is_active FROM products WHERE id=?",
            (pid,),
        ).fetchone()
        linked = {
            'kind': 'product',
            'available': bool(product),
            'note': 'This is the product as it is now. It is not a copy of the values at the time of the event.',
            'record': dict(product) if product else None,
        }
    receipt = receipt_from(event.get('details') or '')
    if receipt and linked is None:
        sale = db.execute(
            "SELECT id, receipt_number, total, payment_method, status, sale_date, created_at "
            "FROM sales WHERE receipt_number=?",
            (receipt,),
        ).fetchone()
        linked = {
            'kind': 'receipt',
            'available': bool(sale),
            'note': 'This is the receipt as stored now. A later void is a separate event.',
            'record': dict(sale) if sale else None,
        }
    return jsonify(describe_event(event, related, linked))


# ── SYNC QUEUE ────────────────────────────────────────────────────────────────

@app.route('/api/sync/pending', methods=['GET'])
@token_required
def pending_sync():
    if not _role_is('admin', 'superadmin'):
        return jsonify({'error': 'Forbidden'}), 403
    db = get_db()
    items = db.execute("SELECT * FROM sync_queue WHERE status='pending' ORDER BY created_at").fetchall()
    return jsonify([dict(i) for i in items])


@app.route('/api/sync/mark-sent', methods=['POST'])
@token_required
def mark_synced():
    if not _role_is('admin', 'superadmin'):
        return jsonify({'error': 'Forbidden'}), 403
    data = request.json or {}
    ids = data.get('ids', [])
    db = get_db()
    for sid in ids:
        db.execute("UPDATE sync_queue SET status='sent', synced_at=? WHERE id=?",
                   (datetime.now().isoformat(), sid))
    db.commit()
    return jsonify({'success': True})


# ── NOTES ─────────────────────────────────────────────────────────────────────

@app.route('/api/notes', methods=['GET'])
@token_required
def list_notes():
    if not (_shop_can('notes.view_all') or _shop_can('notes.own')):
        return jsonify({'error': 'Forbidden'}), 403
    db = get_db()
    if _shop_can('notes.view_all'):
        notes = db.execute(
            "SELECT * FROM notes ORDER BY COALESCE(pinned,0) DESC, updated_at DESC"
        ).fetchall()
    else:
        notes = db.execute(
            "SELECT * FROM notes WHERE user_id=? ORDER BY COALESCE(pinned,0) DESC, updated_at DESC",
            (g.current_user['id'],),
        ).fetchall()
    return jsonify([dict(n) for n in notes])


@app.route('/api/notes', methods=['POST'])
@token_required
def create_note():
    if not _shop_can('notes.own'):
        return jsonify({'error': 'Forbidden'}), 403
    data = request.json or {}
    db = get_db()
    pinned = 1 if data.get('pinned') else 0
    cur = db.execute(
        "INSERT INTO notes (user_id, title, content, pinned) VALUES (?, ?, ?, ?)",
        (g.current_user['id'], data.get('title', ''), data.get('content', ''), pinned))
    db.commit()
    return jsonify({'success': True, 'id': cur.lastrowid})


def _note_writable(row) -> bool:
    if not row or not _shop_can('notes.own'):
        return False
    if int(row['user_id'] or 0) == int(g.current_user.get('id') or 0):
        return True
    return _shop_can('notes.view_all')


@app.route('/api/notes/<int:nid>', methods=['PUT'])
@token_required
def update_note(nid):
    data = request.json or {}
    db = get_db()
    row = db.execute("SELECT * FROM notes WHERE id=?", (nid,)).fetchone()
    if not row:
        return jsonify({'error': 'Not found'}), 404
    if not _note_writable(row):
        return jsonify({'error': 'Forbidden'}), 403
    if 'pinned' in data:
        db.execute(
            "UPDATE notes SET title=?, content=?, pinned=?, updated_at=? WHERE id=?",
            (data.get('title', ''), data.get('content', ''),
             1 if data.get('pinned') else 0,
             datetime.now().isoformat(), nid))
    else:
        db.execute(
            "UPDATE notes SET title=?, content=?, updated_at=? WHERE id=?",
            (data.get('title', ''), data.get('content', ''),
             datetime.now().isoformat(), nid))
    db.commit()
    return jsonify({'success': True})


@app.route('/api/notes/<int:nid>', methods=['DELETE'])
@token_required
def delete_note(nid):
    db = get_db()
    row = db.execute("SELECT * FROM notes WHERE id=?", (nid,)).fetchone()
    if not row:
        return jsonify({'error': 'Not found'}), 404
    if not _note_writable(row):
        return jsonify({'error': 'Forbidden'}), 403
    db.execute("DELETE FROM notes WHERE id=?", (nid,))
    db.commit()
    return jsonify({'success': True})


# ── BACKDATING REQUESTS ───────────────────────────────────────────────────────

def _backdate_actor():
    user = g.current_user or {}
    return {
        'id': user.get('id'),
        'username': user.get('username') or '',
        'full_name': user.get('full_name') or user.get('username') or '',
        'role': (user.get('role') or '').lower(),
    }


def _backdate_call(func, *args):
    from backend.backdate_requests import BackdateError
    db = get_db()
    try:
        return jsonify(func(db, _backdate_actor(), *args))
    except BackdateError as exc:
        try:
            db.rollback()
        except Exception:
            pass
        return jsonify({'error': exc.message}), exc.status


@app.route('/api/backdate-requests', methods=['GET'])
@token_required
def list_backdate_requests_http():
    from backend.backdate_requests import list_requests
    filters = {
        'status': request.args.get('status') or '',
        'business_date': request.args.get('business_date') or '',
        'q': request.args.get('q') or '',
        'cashier_id': request.args.get('cashier_id') or '',
        'date': request.args.get('date') or '',
    }
    return _backdate_call(list_requests, filters)


@app.route('/api/backdate-requests', methods=['POST'])
@token_required
def create_backdate_request_http():
    from backend.backdate_requests import create_request
    return _backdate_call(create_request, request.json or {})


@app.route('/api/backdate-requests/<int:request_id>', methods=['GET'])
@token_required
def get_backdate_request_http(request_id):
    from backend.backdate_requests import get_request
    return _backdate_call(get_request, request_id)


@app.route('/api/backdate-requests/<int:request_id>', methods=['PUT'])
@token_required
def update_backdate_request_http(request_id):
    from backend.backdate_requests import update_request
    return _backdate_call(update_request, request_id, request.json or {})


@app.route('/api/backdate-requests/<int:request_id>/submit', methods=['POST'])
@token_required
def submit_backdate_request_http(request_id):
    from backend.backdate_requests import submit_request
    return _backdate_call(submit_request, request_id, request.json or {})


@app.route('/api/backdate-requests/<int:request_id>/withdraw', methods=['POST'])
@token_required
def withdraw_backdate_request_http(request_id):
    from backend.backdate_requests import withdraw_request
    return _backdate_call(withdraw_request, request_id, request.json or {})


@app.route('/api/backdate-requests/<int:request_id>/return', methods=['POST'])
@token_required
def return_backdate_request_http(request_id):
    from backend.backdate_requests import return_request
    return _backdate_call(return_request, request_id, request.json or {})


@app.route('/api/backdate-requests/<int:request_id>/reject', methods=['POST'])
@token_required
def reject_backdate_request_http(request_id):
    from backend.backdate_requests import reject_request
    return _backdate_call(reject_request, request_id, request.json or {})


@app.route('/api/backdate-requests/<int:request_id>/approve', methods=['POST'])
@token_required
def approve_backdate_request_http(request_id):
    from backend.backdate_requests import approve_request
    return _backdate_call(approve_request, request_id, request.json or {})


@app.route('/api/backdate-requests/bulk-approve', methods=['POST'])
@token_required
def bulk_approve_backdate_http():
    from backend.backdate_requests import bulk_approve
    return _backdate_call(bulk_approve, request.json or {})


@app.route('/api/backdate-requests/<int:request_id>/disapprove', methods=['POST'])
@token_required
def disapprove_backdate_request_http(request_id):
    from backend.backdate_requests import disapprove_request
    return _backdate_call(disapprove_request, request_id, request.json or {})


def _dated_api():
    from desktop.utils.api_client import APIClient
    user = g.current_user or {}
    api = APIClient()
    api._role = (user.get('role') or '').lower()
    api._user_id = user.get('id')
    api._username = user.get('full_name') or user.get('username') or ''
    return api


def _dated_response(result: dict):
    if result.get('pending_approval'):
        return jsonify(result), 202
    if result.get('error'):
        return jsonify(result), int(result.get('status') or 400)
    return jsonify(result)


@app.route('/api/dated-actions/<int:request_id>/approve', methods=['POST'])
@token_required
def approve_dated_action_http(request_id):
    note = str((request.json or {}).get('note') or '')
    return _dated_response(_dated_api().approve_dated_action(request_id, note))


@app.route('/api/dated-actions/<int:request_id>/reject', methods=['POST'])
@token_required
def reject_dated_action_http(request_id):
    reason = str((request.json or {}).get('reason') or (request.json or {}).get('note') or '')
    return _dated_response(_dated_api().reject_dated_action(request_id, reason))


@app.route('/api/dated-actions/<int:request_id>/cancel', methods=['POST'])
@token_required
def cancel_dated_action_http(request_id):
    reason = str((request.json or {}).get('reason') or '')
    return _dated_response(_dated_api().cancel_dated_action(request_id, reason))


def _centre_response(body: dict):
    if body.get('error'):
        missing = 'not in this shop' in str(body['error']) or 'not supported' in str(body['error'])
        return jsonify(body), 404 if missing else 403
    return jsonify(body)


@app.route('/api/shop-revision', methods=['GET'])
@token_required
def shop_revision_http():
    from backend.shop_revision import read_shop_revision_readonly
    return jsonify({'revision': int(read_shop_revision_readonly(DB_PATH) or 0)})


@app.route('/api/requests-centre', methods=['GET'])
@token_required
def list_requests_centre_http():
    from backend.requests_centre import list_centre
    db = get_db()
    return _centre_response(list_centre(db, _backdate_actor(), {
        'queue': request.args.get('queue') or 'all',
        'type': request.args.get('type') or '',
        'status': request.args.get('status') or '',
        'q': request.args.get('q') or '',
    }))


def _bulk_api():
    api = _dated_api()
    user = g.current_user or {}
    api._username = user.get('username') or user.get('full_name') or ''
    return api


@app.route('/api/requests-centre/bulk-preview', methods=['POST'])
@token_required
def bulk_preview_requests_http():
    """Counts by type and high-risk warnings before a bulk approve. Changes nothing (3.1.113)."""
    result = _bulk_api().preview_bulk_approve(request.json or {})
    if result.get('error'):
        return jsonify(result), int(result.get('status') or 400)
    return jsonify(result)


@app.route('/api/requests-centre/bulk-approve', methods=['POST'])
@token_required
def bulk_approve_requests_http():
    """Approve every chosen pending request through its own single-approval path (3.1.113)."""
    result = _bulk_api().bulk_approve_requests(request.json or {})
    if result.get('error'):
        return jsonify(result), int(result.get('status') or 400)
    return jsonify(result)


@app.route('/api/requests-centre/<source>/<int:source_id>', methods=['GET'])
@token_required
def get_requests_centre_http(source, source_id):
    from backend.requests_centre import get_centre_item
    db = get_db()
    return _centre_response(get_centre_item(db, _backdate_actor(), source, source_id))


@app.route('/api/cost-reconciliation', methods=['GET'])
@token_required
def list_cost_reconciliation():
    if not _shop_can('inventory.view_cost'):
        return jsonify({'error': 'You cannot view product costs.'}), 403
    start = request.args.get('start') or str(date.today())
    end = request.args.get('end') or start
    from desktop.utils.cost_reconciliation import list_uncosted
    return jsonify(list_uncosted(get_db(), start, end))


@app.route('/api/cost-reconciliation', methods=['POST'])
@token_required
def apply_cost_reconciliation():
    if not _shop_can('accounting.reconcile_cost'):
        return jsonify({'error': 'Only an administrator can record a missing cost.'}), 403
    data = request.json or {}
    user = g.current_user or {}
    from desktop.utils.cost_reconciliation import apply_cost
    db = get_db()
    result = apply_cost(
        db,
        data.get('sale_id'),
        data.get('product_id'),
        data.get('unit_cost'),
        data.get('reason') or '',
        user.get('username') or user.get('full_name') or '',
        data.get('evidence') or '',
    )
    if result.get('error'):
        db.rollback()
        return jsonify(result), 400
    db.commit()
    return jsonify(result)


# ── HEALTH ────────────────────────────────────────────────────────────────────

@app.route('/api/health', methods=['GET'])
def health():
    return jsonify({'status': 'ok', 'time': datetime.now().isoformat(), 'system': 'MBT POS'})


from backend.mpesa_routes import register as register_mpesa_routes
register_mpesa_routes(app, token_required)

# ── Live Dashboard Blueprint (optional; used by web_launcher.py) ──────────────
# Load web_routes.py from the filesystem bundle path so HOT_APPLY can update the
# React SPA routes without a full PyInstaller rebuild (PYZ would otherwise win).
try:
    import importlib.util
    if BASE_DIR not in sys.path:
        sys.path.insert(0, BASE_DIR)
    _web_routes_py = os.path.join(BASE_DIR, 'web', 'web_routes.py')
    if os.path.isfile(_web_routes_py):
        _spec = importlib.util.spec_from_file_location('web.web_routes', _web_routes_py)
        _mod = importlib.util.module_from_spec(_spec)
        sys.modules['web.web_routes'] = _mod
        _spec.loader.exec_module(_mod)
        web_blueprint = _mod.web
    else:
        from web.web_routes import web as web_blueprint
    app.register_blueprint(web_blueprint)
    logger.info("Web dashboard blueprint registered from %s", _web_routes_py)
except Exception as _e:
    logger.warning(f"Web blueprint not loaded: {_e}")


def create_app():
    """Gunicorn application factory for the always-on Portal origin."""
    init_db()
    return app


if __name__ == '__main__':
    create_app()
    port = int(os.environ.get('PORT', os.environ.get('FLASK_PORT', 5050)))
    # Remote access is provided by the local Cloudflare tunnel.  Do not expose
    # the unauthenticated development server directly to the shop LAN.
    app.run(host=os.environ.get('FLASK_HOST', '127.0.0.1'),
            port=port, debug=False)
