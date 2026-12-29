"""
MBT POS — Live Dashboard Routes
MugoByte Technologies | mugobyte.com

Adds to the existing Flask backend:
  - Serves the React SPA (web/dashboard-ui/dist) at /
  - Adds /api/debt/* routes
  - Adds /api/customers routes
  - Adds /api/products/<id>/adjust route
  - All routes use the same token_required from backend/app.py
"""
import logging
import os
import json
import re
import hashlib
import hmac
import sqlite3
import base64
import time
import uuid
from datetime import datetime, date, timedelta
import backend.cloud_authz as _cloud_authz
from flask import Blueprint, send_from_directory, jsonify, request, g, current_app, abort, redirect
from backend.cloud.pgrest import eq_value as _pg_eq
from backend.num_input import finite_float

web = Blueprint('web', __name__)

# ── Resolve paths ─────────────────────────────────────────────────────────
_HERE     = os.path.dirname(os.path.abspath(__file__))
_BASE_DIR = os.path.dirname(_HERE)
_WEB_DIR  = _HERE
_TMPL_DIR = os.path.join(_HERE, 'templates')
_PLATFORM_DIST = os.path.join(_HERE, 'mugobyte-platform', 'dist')
_LEGACY_DIST   = os.path.join(_HERE, 'dashboard-ui', 'dist')
_DIST_DIR = _LEGACY_DIST  # default Live Dashboard (shop tunnel)
_LEGACY   = os.path.join(_TMPL_DIR, 'dashboard.legacy.html')

# Hosts that always receive the MugoByte Workspace SPA (cloud account launcher).
_PORTAL_HOSTS = frozenset({
    'portal.mugobyte.com',
    'www.portal.mugobyte.com',
})


def _public_installer_url() -> str:
    """Setup.exe on the public releases repo. Works with no token."""
    from backend.release_repos import public_installer_url
    return public_installer_url()


def _request_wants_portal() -> bool:
    """
    Decide which SPA to serve without merging the two apps.

    Portal: portal.mugobyte.com, ?app=portal, MBT_WEB_APP=portal
    Live Dashboard: shop tunnels, localhost default, ?app=live
    """
    try:
        app = (request.args.get('app') or '').strip().lower()
    except RuntimeError:
        app = ''
    if app in ('portal', 'platform'):
        return True
    if app in ('live', 'dashboard', 'pos', 'command-center'):
        return False
    env = (os.environ.get('MBT_WEB_APP') or '').strip().lower()
    if env in ('portal', 'platform'):
        return True
    if env in ('live', 'dashboard', 'pos'):
        return False
    try:
        host = (request.host or '').split(':')[0].strip().lower()
    except RuntimeError:
        host = ''
    if host in _PORTAL_HOSTS:
        return True
    # Shop tunnels and localhost → Live Dashboard (local SQLite ops)
    return False


def _dist_ready():
    return (
        os.path.isfile(os.path.join(_PLATFORM_DIST, 'index.html'))
        or os.path.isfile(os.path.join(_LEGACY_DIST, 'index.html'))
    )


def _active_dist_dir():
    """Serve Portal or Live Dashboard independently based on Host / override."""
    want_portal = _request_wants_portal()
    portal_ok = os.path.isfile(os.path.join(_PLATFORM_DIST, 'index.html'))
    live_ok = os.path.isfile(os.path.join(_LEGACY_DIST, 'index.html'))
    if want_portal and portal_ok:
        return _PLATFORM_DIST
    if live_ok:
        return _LEGACY_DIST
    if portal_ok:
        return _PLATFORM_DIST
    return _LEGACY_DIST


def _spa_app_name():
    d = _active_dist_dir()
    return 'portal' if d == _PLATFORM_DIST else 'live-dashboard'


# ── Serve SPA ─────────────────────────────────────────────────────────────

@web.route('/')
def index():
    if _dist_ready():
        return _mark_uncached(send_from_directory(_active_dist_dir(), 'index.html'))
    # Fallback to legacy single-file SPA if React dist not built yet
    if os.path.isfile(_LEGACY):
        return send_from_directory(_TMPL_DIR, 'dashboard.legacy.html')
    legacy = os.path.join(_TMPL_DIR, 'dashboard.html')
    if os.path.isfile(legacy):
        return send_from_directory(_TMPL_DIR, 'dashboard.html')
    abort(503, description='Web dashboard not built. Run web/dashboard-ui build.')


@web.route('/assets/<path:filename>')
def spa_assets(filename):
    # Hashed bundles differ per app. /assets requests have no ?app=, so look
    # in the active dist first, then the other SPA.
    for dist in (_active_dist_dir(), _PLATFORM_DIST, _LEGACY_DIST):
        assets = os.path.join(dist, 'assets')
        if os.path.isfile(os.path.join(assets, filename)):
            return _mark_hashed_asset(send_from_directory(assets, filename), filename)
    abort(404)


@web.route('/static/<path:filename>')
def static_files(filename):
    return send_from_directory(os.path.join(_HERE, 'static'), filename)


def _product_image_dir() -> str:
    from mbt_paths import get_data_dir
    folder = os.path.join(get_data_dir(), 'product-images')
    os.makedirs(folder, exist_ok=True)
    return folder


@web.route('/product-images/<path:filename>')
@web.route('/api/product-images/<path:filename>')
def product_image_file(filename):
    """Local product photograph. The filename is the saved basename only."""
    from desktop.utils.product_photo import ensure_thumbnail_file, unsafe_filename
    safe = os.path.basename(str(filename or '').replace('\\', '/'))
    if not safe or safe != filename or unsafe_filename(safe):
        abort(404)
    folder = _product_image_dir()
    path = os.path.join(folder, safe)
    if not os.path.isfile(path) and '.thumb.' in safe:
        ensure_thumbnail_file(folder, safe)
    if not os.path.isfile(path):
        abort(404)
    response = send_from_directory(folder, safe)
    response.headers['Cache-Control'] = 'public, max-age=86400'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@web.route('/licenses')
@web.route('/licenses/')
def licenses_alias_redirect():
    """Deep-link alias — bookmarks historically used /licenses (plural)."""
    return redirect('/license', code=302)


@web.route('/<path:spa_path>')
def spa_fallback(spa_path):
    """Client-side routes (pos, inventory, …) — never steal /api/*."""
    if spa_path.startswith('api/') or spa_path == 'api':
        abort(404)
    # Prefer real files from dist (favicon, etc.)
    dist_dir = _active_dist_dir()
    candidate = os.path.join(dist_dir, spa_path)
    if _dist_ready() and os.path.isfile(candidate):
        response = send_from_directory(dist_dir, spa_path)
        if spa_path.startswith('assets/'):
            return _mark_hashed_asset(response, os.path.basename(spa_path))
        return _mark_uncached(response)
    if _dist_ready():
        return _mark_uncached(send_from_directory(_active_dist_dir(), 'index.html'))
    abort(404)


# ══════════════════════════════════════════════════════════════════════════
# CUSTOMERS API
# ══════════════════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════════════════
# MUGOBYTE PLATFORM API
# ══════════════════════════════════════════════════════════════════════════


def _platform_demo_orgs(user=None):
    """No fake orgs in production — empty until a real organization exists."""
    return []


def _named_shop_org():
    """Local shop only when system_settings actually has a shop name.

    A missing name used to become "My Business", which made every Portal
    account look like it owned a shop.
    """
    try:
        db = _get_db()
        row = db.execute(
            "SELECT value FROM system_settings WHERE key = ?",
            ('shop_name',),
        ).fetchone()
    except Exception:
        return None
    if row is None:
        return None
    try:
        shop = str(row['value'] if hasattr(row, 'keys') else row[0] or '').strip()
    except Exception:
        shop = ''
    if not shop:
        return None
    return {
        'id': 'local-primary',
        'name': shop,
        'slug': 'local',
        'role': 'owner',
        'is_primary': True,
    }


def _platform_live_orgs(user=None):
    """Prefer live Supabase organizations; fall back to a named local shop."""
    try:
        from backend.cloud_backup.paths import is_cloud_configured, load_identity
        from backend.cloud.platform_service import list_organizations_for_user
        if is_cloud_configured():
            uid = None
            u = user or getattr(g, 'current_user', None) or {}
            if u.get('id') and not isinstance(u.get('id'), int):
                uid = str(u['id'])
            if not uid:
                ident = load_identity()
                uid = ident.get('user_id') or None
            orgs = list_organizations_for_user(uid, allow_create=False) if uid else []
            if orgs:
                return orgs
    except Exception:
        pass
    shop = _named_shop_org()
    if shop:
        return [shop]
    return _platform_demo_orgs(user)


def _platform_demo_apps(user=None):
    """Product registry for Portal My Products — unlimited future apps (sectioned)."""
    role = ((user or getattr(g, 'current_user', None) or {}).get('role') or 'cashier').lower()
    can_admin = role in ('admin', 'superadmin', 'manager', 'owner')
    try:
        ver = _app_version_info().get('version')
    except Exception:
        ver = None
    company = 'MugoByte Technologies'
    return [
        {
            'id': 'mbt-pos',
            'name': 'MBT POS',
            'company': company,
            'description': 'Cloud licenses, devices, backups, reports history and account tools. Live shop ops open via your tunnel dashboard.',
            'icon': 'pos',
            'status': 'active',
            'launch_url': '/pos',
            'permission': 'owner' if can_admin else 'employee',
            'category': 'Retail',
            'section': 'Point of Sale',
            'version': ver,
            'download_url': _public_installer_url(),
        },
        {
            'id': 'pulse',
            'name': 'Pulse',
            'company': company,
            'description': 'Desktop command center for CPU, GPU, memory and system health — same MugoByte Account as POS.',
            'icon': 'pulse',
            'status': 'active',
            'launch_url': '/downloads#pulse',
            'permission': 'owner' if can_admin else 'employee',
            'category': 'System tools',
            'section': 'Desktop utilities',
            'version': '1.0.x',
            'download_url': '',
        },
        {
            'id': 'exam-hub',
            'name': 'Exam Hub',
            'company': company,
            'description': 'Students, teachers, exams, results and school reports.',
            'icon': 'exam',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'Education',
            'section': 'Education',
        },
        {
            'id': 'erp',
            'name': 'ERP',
            'company': company,
            'description': 'Enterprise resource planning for operations and finance.',
            'icon': 'erp',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'Operations',
            'section': 'Business operations',
        },
        {
            'id': 'crm',
            'name': 'CRM',
            'company': company,
            'description': 'Customer relationships, pipelines and follow-ups.',
            'icon': 'crm',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'Sales',
            'section': 'Business operations',
        },
        {
            'id': 'hr',
            'name': 'HR',
            'company': company,
            'description': 'People, attendance and payroll preparation.',
            'icon': 'hr',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'People',
            'section': 'Business operations',
        },
        {
            'id': 'inventory',
            'name': 'Inventory Cloud',
            'company': company,
            'description': 'Multi-branch stock visibility and replenishment planning.',
            'icon': 'inventory',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'Operations',
            'section': 'Business operations',
        },
        {
            'id': 'accounting',
            'name': 'Accounting',
            'company': company,
            'description': 'Cloud ledgers, periods and financial statements.',
            'icon': 'accounting',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'Finance',
            'section': 'Finance',
        },
        {
            'id': 'payroll',
            'name': 'Payroll',
            'company': company,
            'description': 'Salaries, statutory deductions and payslips.',
            'icon': 'payroll',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'Finance',
            'section': 'Finance',
        },
        {
            'id': 'school',
            'name': 'School',
            'company': company,
            'description': 'Admissions, fees and school administration.',
            'icon': 'school',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'Education',
            'section': 'Education',
        },
        {
            'id': 'hospital',
            'name': 'Hospital',
            'company': company,
            'description': 'Clinics, patient records and billing.',
            'icon': 'hospital',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'Health',
            'section': 'Industry',
        },
        {
            'id': 'farm',
            'name': 'Farm Management',
            'company': company,
            'description': 'Farms, harvests, inventory and cooperative trading.',
            'icon': 'agriculture',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'Agriculture',
            'section': 'Industry',
        },
        {
            'id': 'trading',
            'name': 'Trading Platform',
            'company': company,
            'description': 'Wholesale trading, pricing and partner networks.',
            'icon': 'trading',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'Commerce',
            'section': 'Industry',
        },
        {
            'id': 'media',
            'name': 'MB Media',
            'company': company,
            'description': 'Brand assets, campaigns and content for your businesses.',
            'icon': 'media',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'Marketing',
            'section': 'Marketing & insights',
        },
        {
            'id': 'ai',
            'name': 'AI Hub',
            'company': company,
            'description': 'Insights, forecasting and assistants across products.',
            'icon': 'ai',
            'status': 'active',
            'launch_url': '/ai',
            'permission': 'owner' if can_admin else 'employee',
            'category': 'Insights',
            'section': 'Marketing & insights',
            'version': 'Beta',
        },
        {
            'id': 'marketplace',
            'name': 'Marketplace',
            'company': company,
            'description': 'Discover and install additional MugoByte products.',
            'icon': 'marketplace',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'Platform',
            'section': 'Platform',
        },
        {
            'id': 'developer',
            'name': 'Developer Console',
            'company': company,
            'description': 'API keys, webhooks and integration tooling.',
            'icon': 'developer',
            'status': 'coming_soon',
            'launch_url': '#',
            'permission': 'disabled',
            'category': 'Platform',
            'section': 'Platform',
        },
    ]


@web.route('/api/platform/spa', methods=['GET'])
def platform_spa_info():
    """Debug / health: which SPA this host would receive."""
    return jsonify({
        'app': _spa_app_name(),
        'portal_host': _request_wants_portal(),
        'host': (request.host or '').split(':')[0],
        'portal_dist_ready': os.path.isfile(os.path.join(_PLATFORM_DIST, 'index.html')),
        'live_dist_ready': os.path.isfile(os.path.join(_LEGACY_DIST, 'index.html')),
    })


@web.route('/api/platform/organizations', methods=['GET'])
def platform_organizations():
    from backend.app import token_required
    @token_required
    def _inner():
        return jsonify({'organizations': _platform_live_orgs(getattr(g, 'current_user', None))})
    return _inner()


@web.route('/api/platform/applications', methods=['GET'])
def platform_applications():
    """Product registry. Ownership is /api/platform/entitlements, not this list."""
    from backend.app import token_required
    @token_required
    def _inner():
        return jsonify({'applications': _platform_demo_apps()})
    return _inner()


def _account_product_payload():
    from backend.cloud.portal_products import attach_local_shop, load_account_entitlements
    payload = load_account_entitlements(getattr(g, 'current_user', None))
    entitled = {p.get('id') for p in payload.get('products') or [] if p.get('entitled')}
    if 'mbt-pos' not in entitled:
        shop = _named_shop_org()
        if shop:
            payload = attach_local_shop(payload, shop)
    return payload


@web.route('/api/platform/entitlements', methods=['GET'])
def platform_entitlements():
    """Products this signed-in account actually has. Ignores any user_id query."""
    from backend.app import token_required

    @token_required
    def _inner():
        try:
            return jsonify(_account_product_payload())
        except Exception as e:
            return _cloud_exception(e, 502)
    return _inner()


@web.route('/api/platform/marketplace', methods=['GET'])
def platform_marketplace():
    from backend.app import token_required
    @token_required
    def _inner():
        entitled = set()
        error = ''
        try:
            payload = _account_product_payload()
            entitled = {p['id'] for p in payload.get('products') or [] if p.get('entitled')}
        except Exception as e:
            error = 'Could not load account products'
            current_app.logger.warning('marketplace entitlements failed: %s', e)
        body = {'marketplace': [
            {**app, 'installed': app['id'] in entitled, 'entitled': app['id'] in entitled,
             'update_available': False}
            for app in _platform_demo_apps()
        ]}
        if error:
            body['error'] = error
        return jsonify(body)
    return _inner()


# ── MBT Cloud Auth + Licensing APIs ───────────────────────────────────────────

_REFRESH_COOKIE = 'mbt_refresh'


def _secure_cookie() -> bool:
    return (
        request.is_secure
        or request.headers.get('X-Forwarded-Proto') == 'https'
        or request.host.split(':', 1)[0] not in {'localhost', '127.0.0.1'}
    )


@web.route('/api/cloud/config', methods=['GET'])
def cloud_config_public():
    try:
        from backend.cloud.platform_service import cloud_public_config
        return jsonify(cloud_public_config())
    except Exception as e:
        return jsonify({'configured': False, 'error': str(e)})


@web.route('/api/cloud/auth/login', methods=['POST'])
def cloud_auth_login():
    data = request.json or {}
    email = (data.get('email') or data.get('username') or '').strip().lower()
    password = data.get('password') or ''
    if not email or not password:
        return jsonify({'error': 'Email and password required'}), 400
    from backend.app import (
        _login_blocked, _login_failed, _login_keys, _login_succeeded, _too_many_logins,
    )
    login_keys = _login_keys(email, scope='cloud')
    limited, retry_after = _login_blocked(login_keys, email, scope='cloud')
    if limited:
        return _too_many_logins(retry_after)
    try:
        from backend.cloud.platform_service import cloud_sign_in
        from backend.cloud_backup.paths import is_cloud_configured
        if not is_cloud_configured():
            return jsonify({'error': 'Cloud not configured'}), 503
        result = cloud_sign_in(email, password)
        refresh_token = result.pop('refresh_token', '')
        response = jsonify(result)
        if refresh_token:
            response.set_cookie(
                _REFRESH_COOKIE,
                refresh_token,
                httponly=True,
                secure=_secure_cookie(),
                samesite='Lax',
                max_age=60 * 60 * 24 * 30,
                path='/api/cloud/auth',
            )
        _login_succeeded(login_keys, email, scope='cloud')
        return response
    except Exception as e:
        from backend.cloud_backup.supabase_client import SupabaseError

        msg = str(e) or ''
        low = msg.lower()
        status = getattr(e, 'status', 0) or 401
        if isinstance(e, SupabaseError) and 400 <= status < 500 and status != 402:
            _login_failed(login_keys)  # wrong credentials, not an outage
        # Infra outages: don't blame credentials, and don't leak vendor/quota details to visitors.
        if status == 402 or 'exceed_storage' in low or 'payment required' in low or 'restricted' in low:
            current_app.logger.error('cloud auth login blocked by supabase: %s', msg)
            return jsonify({
                'error': 'Sign-in is temporarily unavailable. Please try again shortly.',
            }), 503
        if 'email not confirmed' in low or 'not confirmed' in low:
            return jsonify({'error': 'Email not verified. Open Verify account and resend the link.'}), 401
        if isinstance(e, SupabaseError) and status in (400, 401):
            return jsonify({'error': 'Invalid email or password.'}), 401
        current_app.logger.warning('cloud auth login failed: %s', msg)
        return jsonify({'error': 'Invalid email, password, or unverified account'}), 401


@web.route('/api/cloud/auth/session', methods=['POST'])
def cloud_auth_session_from_tokens():
    """Accept Auth redirect tokens (email verify / magic link) and create Portal session."""
    data = request.json or {}
    access_token = (data.get('access_token') or data.get('token') or '').strip()
    refresh_token = (data.get('refresh_token') or '').strip()
    if not access_token:
        return jsonify({'error': 'access_token required'}), 400
    try:
        from backend.cloud.platform_service import cloud_session_from_tokens
        from backend.cloud_backup.paths import is_cloud_configured
        if not is_cloud_configured():
            return jsonify({'error': 'Cloud not configured'}), 503
        result = cloud_session_from_tokens(access_token, refresh_token)
        refresh = result.pop('refresh_token', '') or refresh_token
        response = jsonify(result)
        if refresh:
            response.set_cookie(
                _REFRESH_COOKIE,
                refresh,
                httponly=True,
                secure=_secure_cookie(),
                samesite='Lax',
                max_age=60 * 60 * 24 * 30,
                path='/api/cloud/auth',
            )
        return response
    except Exception as e:
        current_app.logger.exception('cloud auth session: %s', e)
        return jsonify({'error': 'Invalid or expired verification link'}), 401


@web.route('/api/cloud/auth/register', methods=['POST'])
def cloud_auth_register():
    data = request.json or {}
    email = (data.get('email') or '').strip().lower()
    password = data.get('password') or ''
    full_name = data.get('full_name') or data.get('name') or ''
    business_name = data.get('business_name') or data.get('organization') or 'My Business'
    if not email or not password:
        return jsonify({'error': 'Email and password required'}), 400
    if len(password) < 12:
        return jsonify({'error': 'Password must be at least 12 characters'}), 400
    try:
        from backend.cloud.platform_service import cloud_sign_up
        from backend.cloud_backup.paths import is_cloud_configured
        if not is_cloud_configured():
            return jsonify({'error': 'Cloud not configured'}), 503
        result = cloud_sign_up(email, password, full_name, business_name)
        return jsonify(result), 201
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@web.route('/api/cloud/auth/forgot-password', methods=['POST'])
def cloud_auth_forgot():
    data = request.json or {}
    email = (data.get('email') or '').strip().lower()
    if not email:
        return jsonify({'error': 'Email required'}), 400
    try:
        from backend.cloud.platform_service import cloud_forgot_password
        ok = cloud_forgot_password(email)
        # Always return success to avoid email enumeration
        return jsonify({'ok': True, 'sent': ok, 'message': 'If that email exists, a reset link was sent.'})
    except Exception as e:
        return jsonify({'ok': True, 'sent': False, 'message': 'If that email exists, a reset link was sent.'})


def _recovery_test_developer() -> bool:
    """Loopback test session for disposable QA. Dead in release builds (MBT-023)."""
    from backend.dev_auth import test_developer_request_ok
    if not test_developer_request_ok(request):
        return False
    g.current_user = {
        'id': 'developer',
        'username': 'developer',
        'role': 'platform_admin',
        'email': '',
    }
    g.auth_provider = 'test-developer'
    return True


def _recovery_denied():
    from backend.emergency_recovery import developer_recovery_decision
    user = getattr(g, 'current_user', None) or {}
    decision = developer_recovery_decision(
        str(user.get('role') or ''),
        str(getattr(g, 'auth_provider', '') or ''),
    )
    if decision.get('allowed'):
        return None
    return jsonify({'error': decision['error']}), int(decision['status'])


def _recovery_developer_call(body):
    if _recovery_test_developer():
        return body()
    from backend.app import token_required

    @token_required
    def _inner():
        return body()

    return _inner()


@web.route('/api/cloud/mbt-pos/recovery/lookup', methods=['GET'])
def developer_recovery_lookup():
    """MBT POS developer search by the shop's real device identity."""
    def _body():
        denied = _recovery_denied()
        if denied:
            return denied
        from backend.emergency_recovery import lookup_recovery_target, public_recovery_profile
        device_id = (request.args.get('device_id') or '').strip()
        try:
            profile = lookup_recovery_target(device_id)
        except PermissionError as exc:
            return jsonify({'error': str(exc)}), 403
        except LookupError as exc:
            return jsonify({'error': str(exc)}), 404
        return jsonify(public_recovery_profile(profile, developer=True))

    return _recovery_developer_call(_body)


@web.route('/api/cloud/mbt-pos/recovery/issue', methods=['POST'])
def developer_recovery_issue():
    """Sign a single-use code. This does not change the shop password."""
    def _body():
        denied = _recovery_denied()
        if denied:
            return denied
        from backend.emergency_recovery import (
            RecoveryError,
            issue_for_target,
            lookup_recovery_target,
        )
        data = request.json or {}
        if data.get('confirm') is not True:
            return jsonify({
                'error': 'Confirm the shop, device, licence, and Super Admin before generating a code.',
            }), 400
        device_id = (data.get('device_id') or '').strip()
        try:
            user_id = int(data.get('user_id') or 0)
        except (TypeError, ValueError):
            user_id = 0
        try:
            profile = lookup_recovery_target(device_id)
            if str(data.get('shop_id') or '') != str(profile.get('shop_id') or ''):
                return jsonify({
                    'error': 'Search this shop again before generating a code.',
                }), 409
            issued = issue_for_target(profile, user_id)
        except PermissionError as exc:
            return jsonify({'error': str(exc)}), 403
        except LookupError as exc:
            return jsonify({'error': str(exc)}), 404
        except RecoveryError as exc:
            status = 403 if exc.code == 'key' and 'not configured' in exc.message else 400
            if exc.code == 'key' and 'not configured' in exc.message:
                status = 503
            return jsonify({'error': exc.message}), status
        return jsonify({
            'token_id': issued['token_id'],
            'expires_at': issued['expires_at'],
            'shop_id': issued['shop_id'],
            'device_id': issued['device_id'],
            'username': issued['username'],
            'shop_name': issued.get('shop_name') or '',
            'licence_state': issued.get('licence_state') or '',
            'portal_changes_password': False,
            'token': issued['token'],
            'note': (
                'Read this short code to the shop once. The owner types it on the till or '
                'Live Dashboard, with or without the dashes. This portal has not changed '
                'the password. The reference id is not a code and cannot be typed in again.'
            ),
        })

    return _recovery_developer_call(_body)


@web.route('/api/auth/recovery/context', methods=['GET'])
def shop_recovery_context():
    """Public login-screen facts. No passwords, keys, or licence secrets."""
    from backend.emergency_recovery import local_recovery_profile, public_recovery_profile
    try:
        return jsonify(public_recovery_profile(local_recovery_profile(), developer=False))
    except Exception:
        current_app.logger.exception('shop recovery context')
        return jsonify({'error': 'This computer could not show its shop identity.'}), 400


@web.route('/api/auth/recovery/redeem', methods=['POST'])
def shop_recovery_redeem():
    """Same local check and single-use record as the till. No developer authority."""
    from backend.app import get_db
    from backend.emergency_recovery import redeem_superadmin
    data = request.json or {}
    result = redeem_superadmin(
        get_db(),
        data.get('token') or '',
        data.get('new_password') or '',
        data.get('confirm_password') or '',
        via='web',
    )
    if result.get('success'):
        return jsonify({
            'success': True,
            'username': result.get('username') or '',
            'token_id': result.get('token_id') or '',
        })
    code = 400
    return jsonify({'success': False, 'error': result.get('error') or 'Recovery failed.'}), code


@web.route('/api/cloud/auth/resend-verification', methods=['POST'])
def cloud_auth_resend_verification():
    data = request.json or {}
    email = (data.get('email') or '').strip().lower()
    if not email or '@' not in email:
        return jsonify({'error': 'Email required'}), 400
    try:
        from backend.cloud.platform_service import cloud_resend_verification
        from backend.cloud_backup.paths import is_cloud_configured
        if not is_cloud_configured():
            return jsonify({'error': 'Cloud not configured'}), 503
        ok = cloud_resend_verification(email)
        # Always return success to avoid email enumeration
        return jsonify({
            'ok': True,
            'sent': ok,
            'message': 'If that email needs verification, a new link was sent.',
        })
    except Exception:
        return jsonify({
            'ok': True,
            'sent': False,
            'message': 'If that email needs verification, a new link was sent.',
        })


@web.route('/api/cloud/auth/refresh', methods=['POST'])
def cloud_auth_refresh():
    refresh_token = request.cookies.get(_REFRESH_COOKIE, '')
    if not refresh_token:
        return jsonify({'error': 'Refresh session required'}), 401
    try:
        from backend.cloud.platform_service import cloud_refresh_session, cloud_session_from_tokens
        session = cloud_refresh_session(refresh_token)
        access = session.get('access_token') or ''
        rotated = session.get('refresh_token') or refresh_token
        payload = {'token': access, 'expires_in': session.get('expires_in')}
        if access:
            try:
                # Keep Portal role in sync with Supabase app_metadata after elevation.
                live = cloud_session_from_tokens(access, rotated)
                payload['user'] = live.get('user')
                payload['organizations'] = live.get('organizations')
            except Exception:
                pass
        response = jsonify(payload)
        if rotated:
            response.set_cookie(
                _REFRESH_COOKIE,
                rotated,
                httponly=True,
                secure=_secure_cookie(),
                samesite='Lax',
                max_age=60 * 60 * 24 * 30,
                path='/api/cloud/auth',
            )
        return response
    except Exception:
        # A parallel refresh can fail after another request already rotated the
        # cookie. Deleting it here would sign the browser out of that new session.
        return jsonify({'error': 'Session expired'}), 401


@web.route('/api/cloud/auth/me', methods=['GET'])
def cloud_auth_me():
    """Return the current Portal user (including live platform_role)."""
    from backend.app import token_required

    @token_required
    def _inner():
        user = getattr(g, 'current_user', None) or {}
        if not user.get('id'):
            return jsonify({'error': 'Not authenticated'}), 401
        return jsonify({
            'user': {
                'id': user.get('id'),
                'username': user.get('username'),
                'full_name': user.get('full_name'),
                'email': user.get('email'),
                'role': user.get('role') or 'member',
                'tab_permissions': [],
            }
        })

    return _inner()


_FARM_HANDOFF_TTL_SECONDS = 120
_FARM_ALLOWED_REDIRECTS = frozenset({
    'https://farm.mugobyte.com/auth/portal',
    'mugobytefarm://auth-callback',
})


def _farm_handoff_segment(value):
    if isinstance(value, dict):
        value = json.dumps(value, separators=(',', ':'), sort_keys=True).encode('utf-8')
    elif isinstance(value, str):
        value = value.encode('utf-8')
    return base64.urlsafe_b64encode(value).decode('ascii').rstrip('=')


def _mint_farm_handoff(user, redirect_uri, bridge_secret, *, now=None):
    """Create the narrowly scoped Portal-to-Farm JWT."""
    if redirect_uri not in _FARM_ALLOWED_REDIRECTS:
        raise ValueError('invalid redirect')
    if not isinstance(bridge_secret, str) or len(bridge_secret) < 32:
        raise ValueError('missing bridge secret')

    subject = str((user or {}).get('id') or '').strip()
    email = str((user or {}).get('email') or '').strip().lower()
    try:
        subject = str(uuid.UUID(subject))
    except (ValueError, TypeError, AttributeError):
        raise ValueError('invalid subject') from None
    if not email or '@' not in email or not (user or {}).get('email_verified'):
        raise ValueError('unverified email')

    issued_at = int(time.time() if now is None else now)
    claims = {
        'sub': subject,
        'email': email,
        'email_verified': True,
        'jti': str(uuid.uuid4()),
        'aud': 'farm-bridge',
        'iat': issued_at,
        'exp': issued_at + _FARM_HANDOFF_TTL_SECONDS,
        'redirect_uri': redirect_uri,
        'product': 'farm',
    }
    header = _farm_handoff_segment({'alg': 'HS256', 'typ': 'JWT'})
    payload = _farm_handoff_segment(claims)
    signing_input = f'{header}.{payload}'.encode('ascii')
    signature = hmac.new(
        bridge_secret.encode('utf-8'),
        signing_input,
        hashlib.sha256,
    ).digest()
    return f'{header}.{payload}.{_farm_handoff_segment(signature)}'


@web.route('/api/cloud/farm/handoff', methods=['POST'])
def cloud_farm_handoff():
    """Mint a short-lived, one-time Farm bridge token for a Portal account."""
    from backend.app import token_required

    @token_required
    def _inner():
        body = request.get_json(silent=True) or {}
        redirect_uri = str(body.get('redirect_uri') or '').strip()
        if redirect_uri not in _FARM_ALLOWED_REDIRECTS:
            return jsonify({'error': 'Farm handoff could not be completed'}), 400

        bridge_secret = os.environ.get('PORTAL_FARM_BRIDGE_SECRET', '')
        if len(bridge_secret) < 32:
            current_app.logger.error('PORTAL_FARM_BRIDGE_SECRET is not configured')
            return jsonify({'error': 'Farm handoff could not be completed'}), 503

        user = getattr(g, 'current_user', None) or {}
        if getattr(g, 'auth_provider', None) != 'supabase':
            return jsonify({'error': 'Farm handoff could not be completed'}), 401
        try:
            handoff = _mint_farm_handoff(user, redirect_uri, bridge_secret)
        except ValueError:
            return jsonify({'error': 'Farm handoff could not be completed'}), 403

        return jsonify({
            'ok': True,
            'handoff': handoff,
            'expires_in': _FARM_HANDOFF_TTL_SECONDS,
        })

    return _inner()


@web.route('/api/cloud/auth/logout', methods=['POST'])
def cloud_auth_logout():
    response = jsonify({'ok': True})
    response.delete_cookie(_REFRESH_COOKIE, path='/api/cloud/auth')
    return response


@web.route('/api/cloud/auth/update-password', methods=['POST'])
def cloud_auth_update_password():
    data = request.json or {}
    recovery_token = (data.get('recovery_token') or '').strip()
    password = data.get('password') or ''
    if not recovery_token or len(password) < 12:
        return jsonify({
            'error': 'Recovery token and a password of at least 12 characters are required'
        }), 400
    try:
        from backend.cloud.platform_service import cloud_update_password
        cloud_update_password(recovery_token, password)
        return jsonify({'ok': True})
    except Exception:
        return jsonify({'error': 'Recovery link is invalid or expired'}), 400


def _cloud_user_id():
    """Cloud identity for THIS request's session (MBT-002).

    A Supabase session is its own identity. A local till session borrows the
    shop's stored cloud identity only if the local account holds an explicit
    permission (see backend.cloud_authz); a cashier gets no identity at all.
    """
    return _cloud_authz.cloud_identity_for_session(g)


def _cloud_local_gate(permission: str):
    """403 response when a LOCAL session lacks `permission`; None otherwise."""
    message = _cloud_authz.local_action_denied(g, permission)
    if message:
        return jsonify({'error': message}), 403
    return None


def _resolve_request_org_id(explicit: str = '', *, admin: bool = False) -> str:
    """Resolve and authorize an org before any service-role Supabase access."""
    uid = _cloud_user_id()
    platform_role = _cloud_authz.trusted_platform_role(g)
    if not uid and platform_role.lower() != 'platform_admin':
        raise PermissionError('Organization access denied')
    if explicit:
        from backend.cloud.platform_service import require_org_access
        require_org_access(uid, explicit, admin=admin, platform_role=platform_role)
        return explicit
    try:
        from backend.cloud.platform_service import list_organizations_for_user
        orgs = list_organizations_for_user(uid or None)
        if orgs:
            org_id = orgs[0]['id']
            if admin:
                from backend.cloud.platform_service import require_org_access
                require_org_access(uid, org_id, admin=True, platform_role=platform_role)
            return org_id
    except Exception:
        raise
    return ''


def _cloud_exception(error: Exception, fallback_status: int = 400):
    status = 403 if isinstance(error, PermissionError) else fallback_status
    if isinstance(error, LookupError):
        status = 404
    if isinstance(error, ValueError):
        status = 400
    try:
        from backend.cloud_backup.supabase_client import SupabaseError
        if isinstance(error, SupabaseError):
            status = int(getattr(error, 'status', 0) or fallback_status)
            if status < 400:
                status = fallback_status
    except Exception:
        pass
    message = str(error) if status in (400, 403, 404) else (
        str(error) if status >= 500 and str(error) else 'Cloud request failed'
    )
    if status >= 500 and not str(error):
        message = 'Cloud request failed'
    elif status >= 500:
        # Prefer stable client message; keep detail for known Supabase failures.
        message = str(error) if 'failed' in str(error).lower() else 'Cloud request failed'
    return jsonify({'error': message}), status


def _analytics_authorize(finance: bool = False):
    """Validate org membership and analytics role before any service-role query.

    A LOCAL session additionally needs reports.view_all (and
    accounting.view_reports for finance views); cost/profit visibility is
    limited to accounts that may see product cost (MBT-002).
    """
    org_id = (request.args.get('org_id') or '').strip()
    if not org_id:
        raise ValueError('org_id is required')
    from backend.cloud.platform_service import analytics_require_role, require_org_access

    return _analytics_check(org_id, finance=finance)


def _analytics_check(org_id: str, finance: bool = False):
    from backend.cloud.platform_service import analytics_require_role, require_org_access
    uid = _cloud_user_id()
    platform_role = _cloud_authz.trusted_platform_role(g)
    if not uid and platform_role.lower() != 'platform_admin':
        raise PermissionError('Organization access denied')
    local = _cloud_authz.is_local_session(g)
    if local:
        if not _perm(_cloud_authz.ANALYTICS_PERMISSION):
            raise PermissionError('Your account cannot view management analytics')
        if finance and not _perm(_cloud_authz.FINANCE_ANALYTICS_PERMISSION):
            raise PermissionError('Your account cannot view finance analytics')
    membership = require_org_access(uid, org_id, platform_role=platform_role)
    role, can_see_finance = analytics_require_role(membership)
    if local:
        can_see_finance = bool(can_see_finance and _sees_cost())
    return org_id, role, can_see_finance


def _analytics_default_range() -> tuple[str, str]:
    """Inclusive Nairobi calendar day (today) when the client omits start/end."""
    try:
        from backend.cloud.platform_service import NAIROBI_TZ
        today = datetime.now(NAIROBI_TZ).date()
    except Exception:
        today = datetime.utcnow().date()
    return today.isoformat(), today.isoformat()


def _analytics_common_args():
    from backend.cloud.platform_service import analytics_parse_page

    page, page_size = analytics_parse_page(request.args)
    return {
        'start': (request.args.get('start') or '').strip()[:10],
        'end': (request.args.get('end') or '').strip()[:10],
        'page': page,
        'page_size': page_size,
        'sort': (request.args.get('sort') or '').strip(),
        'order': (request.args.get('order') or 'desc').strip(),
        'q': (request.args.get('q') or '').strip(),
        'status': (request.args.get('status') or '').strip(),
        'payment': (request.args.get('payment') or '').strip(),
        'cashier': (request.args.get('cashier') or '').strip(),
        'customer': (request.args.get('customer') or '').strip(),
        'stock': (
            request.args.get('stock')
            or request.args.get('stock_status')
            or ''
        ).strip(),
        'age': (request.args.get('age') or '').strip().lower(),
        'format': (request.args.get('format') or 'json').strip().lower(),
        'report': (request.args.get('report') or 'sales').strip().lower(),
    }


def _authorize_license(license_id: str, *, admin: bool = False) -> str:
    from backend.cloud.platform_service import license_org_id

    org_id = license_org_id(license_id)
    if not org_id:
        raise LookupError('License not found')
    _resolve_request_org_id(org_id, admin=admin)
    return org_id


def _is_platform_admin() -> bool:
    # platform_admin is only trusted from server-validated sessions (MBT-002);
    # a local account's stored role string can never confer it.
    return _cloud_authz.trusted_platform_role(g).lower() == 'platform_admin'


_LICENCE_ISSUER_DENIED = (
    'Only MugoByte can issue, extend or restore licences. '
    'Buy or renew from portal.mugobyte.com, or contact MugoByte support.'
)


# Remote commands that only reduce access or read state; an organisation
# whose licence has lapsed can still send these to its own tills.
_COMMANDS_ALLOWED_WITHOUT_ENTITLEMENT = frozenset({
    'revoke_license', 'suspend_license', 'refresh_license', 'force_validate',
    'disable_user', 'run_backup', 'collect_logs', 'verify_database',
})


def _cloud_entitlement_denied(org_id: str, device_id: str = ''):
    """MBT-001: shared server-side entitlement gate for paid cloud writes.

    Decided on the Portal host (service role) from the Portal's own licence
    rows via org_has_entitlement, never from anything the client sends.
    Platform admins (vendor support) pass. A shop host has no service role
    and cannot read other licence rows, so the gate is skipped there and the
    database (RLS) decides. If the check itself fails, the write is refused.
    """
    try:
        from backend.cloud.platform_service import has_service_role
        if not has_service_role():
            return None
    except Exception:
        return None
    if _is_platform_admin():
        return None
    try:
        from backend.cloud.license_server import get_license_server
        entitled, why = get_license_server().org_has_entitlement(org_id, device_id)
    except Exception:
        logging.getLogger('web').warning('entitlement check failed; refusing the write', exc_info=True)
        return jsonify({'error': 'Could not confirm the licence for this organisation. Try again.',
                        'code': 'entitlement_unavailable'}), 503
    if not entitled:
        return jsonify({'error': why, 'code': 'not_entitled'}), 403
    return None


def _licence_issuer_denied():
    """MBT-001: creating, renewing, unsuspending licences is vendor-only.

    Needs a server-validated platform_admin session (Supabase app_metadata,
    which customers cannot edit) on the Portal host (service role). Org owners
    and admins, and every local till session, get 403.
    """
    try:
        from backend.cloud.platform_service import has_service_role
        portal_host = has_service_role()
    except Exception:
        portal_host = False
    if _is_platform_admin() and portal_host:
        return None
    return jsonify({'error': _LICENCE_ISSUER_DENIED}), 403


# Local POS shop roles + cloud org managers who may view license details.
_LICENSE_VIEW_ROLES = frozenset({
    'admin', 'superadmin', 'manager', 'owner', 'platform_admin',
})


def _can_view_license_details() -> bool:
    """True for shop managers and cloud org owners/managers/platform admins.

    Portal JWTs often use platform_role=member while org membership is owner/manager —
    check org admin access when the JWT role alone is insufficient.
    """
    role = str((getattr(g, 'current_user', {}) or {}).get('role') or '').lower()
    if role in _LICENSE_VIEW_ROLES:
        return True
    uid = _cloud_user_id()
    if not uid:
        return False
    try:
        from backend.cloud.platform_service import list_organizations_for_user, require_org_access
        for org in list_organizations_for_user(uid) or []:
            oid = str((org or {}).get('id') or '')
            if not oid:
                continue
            try:
                require_org_access(uid, oid, admin=True, platform_role=role)
                return True
            except PermissionError:
                continue
    except Exception:
        return False
    return False


@web.route('/api/cloud/admin/users', methods=['GET'])
def cloud_admin_users_list():
    """Portal admin console: every Portal account and its platform role.

    The old admin page called the shop-local /api/users, which lists one
    shop's till accounts and does not exist on the cloud Portal image.
    """
    from backend.app import token_required

    @token_required
    def _inner():
        if not _is_platform_admin():
            return jsonify({'error': 'Platform admin only'}), 403
        try:
            from backend.cloud.platform_service import list_platform_users
            users = list_platform_users()
            return jsonify({
                'users': users,
                'platform_admin_count': sum(1 for u in users if u.get('platform_role') == 'platform_admin'),
            })
        except Exception as e:
            return _cloud_exception(e, 502)
    return _inner()


@web.route('/api/cloud/admin/organizations', methods=['GET'])
def cloud_admin_organizations_list():
    """Every organization. Platform admin only — not a shop role."""
    from backend.app import token_required

    @token_required
    def _inner():
        if not _is_platform_admin():
            return jsonify({'error': 'Platform admin only'}), 403
        try:
            from backend.cloud.platform_service import list_platform_organizations
            orgs = list_platform_organizations()
            return jsonify({'organizations': orgs, 'count': len(orgs)})
        except Exception as e:
            return _cloud_exception(e, 502)
    return _inner()


@web.route('/api/cloud/admin/devices', methods=['GET'])
def cloud_admin_devices_list():
    """Devices across organizations, without hardware fingerprints."""
    from backend.app import token_required

    @token_required
    def _inner():
        if not _is_platform_admin():
            return jsonify({'error': 'Platform admin only'}), 403
        try:
            from backend.cloud.platform_service import list_platform_devices
            devices = list_platform_devices()
            return jsonify({'devices': devices, 'count': len(devices), 'scope': 'all'})
        except Exception as e:
            return _cloud_exception(e, 502)
    return _inner()


@web.route('/api/cloud/admin/health', methods=['GET'])
def cloud_admin_health():
    """Portal process health. Shop /api/health/detail stays on shop roles."""
    from backend.app import token_required

    @token_required
    def _inner():
        if not _is_platform_admin():
            return jsonify({'error': 'Platform admin only'}), 403
        from backend.cloud.platform_service import has_service_role
        from backend.cloud.portal_products import portal_health_snapshot
        from backend.cloud_backup.paths import is_cloud_configured
        version = {}
        try:
            info = _app_version_info()
            if isinstance(info, dict):
                version = info
        except Exception:
            version = {}
        try:
            cloud_configured = bool(is_cloud_configured())
        except Exception:
            cloud_configured = False
        try:
            service_role = bool(has_service_role())
        except Exception:
            service_role = False
        return jsonify(portal_health_snapshot(
            cloud_configured=cloud_configured,
            service_role=service_role,
            version=version,
        ))
    return _inner()


@web.route('/api/cloud/licenses', methods=['GET'])
def cloud_licenses_list():
    from backend.app import token_required
    @token_required
    def _inner():
        org_id = request.args.get('org_id') or ''
        try:
            from backend.cloud.platform_service import list_licenses_for_org, list_all_licenses
            if not _can_view_license_details():
                return jsonify({'error': 'You cannot view licences.'}), 403
            if _is_platform_admin() and (request.args.get('all') in ('1', 'true', 'yes') or not org_id):
                return jsonify({'licenses': list_all_licenses(), 'scope': 'all'})
            org_id = _resolve_request_org_id(org_id)
            if not org_id:
                return jsonify({'licenses': []})
            return jsonify({'licenses': list_licenses_for_org(org_id), 'org_id': org_id})
        except Exception as e:
            return _cloud_exception(e, 502)
    return _inner()


@web.route('/api/cloud/licenses', methods=['POST'])
def cloud_licenses_create():
    from backend.app import token_required
    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.LICENCE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        _denied = _licence_issuer_denied()
        if _denied:
            return _denied
        data = request.json or {}
        org_id = data.get('org_id') or ''
        plan = data.get('plan') or 'monthly'
        notes = data.get('notes') or ''
        assigned_email = (data.get('assigned_email') or data.get('email') or '').strip()
        reserved_device_id = (data.get('reserved_device_id') or data.get('device_id') or '').strip()
        product_id = (data.get('product_id') or data.get('product') or 'mbt-pos').strip()
        try:
            from backend.cloud.license_server import get_license_server, normalize_product_id
            org_id = _resolve_request_org_id(org_id, admin=True)
            if not org_id:
                return jsonify({'error': 'No organization'}), 400
            actor = ''
            try:
                actor = (getattr(g, 'current_user', None) or {}).get('id') or ''
            except Exception:
                actor = ''
            lic = get_license_server().create_license(
                org_id,
                plan=plan,
                notes=notes,
                created_by=actor or None,
                assigned_email=assigned_email,
                reserved_device_id=reserved_device_id,
                product_id=normalize_product_id(product_id),
            )
            return jsonify({'ok': True, 'license': lic}), 201
        except Exception as e:
            return _cloud_exception(e)
    return _inner()


@web.route('/api/cloud/licenses/activate', methods=['POST'])
def cloud_licenses_activate():
    """Activate a license after authenticated organization authorization."""
    from backend.app import token_required

    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.DELEGATE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        data = request.json or {}
        license_key = (data.get('license_key') or data.get('key') or '').strip()
        device_id = (data.get('device_id') or '').strip()
        if not license_key:
            return jsonify({'error': 'license_key required'}), 400
        if not device_id:
            try:
                from backend.cloud_backup.device_manager import get_or_create_device_id
                device_id = get_or_create_device_id()
            except Exception:
                return jsonify({'error': 'device_id required'}), 400
        try:
            from backend.cloud.platform_service import (
                activate_license_on_device,
                license_key_org_id,
                service_select,
            )
            from urllib.parse import quote as _q
            org_id = license_key_org_id(license_key)
            if not org_id:
                return jsonify({'error': 'License not found'}), 404

            actor_email = ''
            try:
                u = getattr(g, 'current_user', None) or {}
                actor_email = (u.get('email') or '').strip()
            except Exception:
                actor_email = ''
            if not actor_email:
                actor_email = (data.get('email') or '').strip()

            is_admin = False
            org_authorized = False
            try:
                _resolve_request_org_id(org_id, admin=True)
                is_admin = True
                org_authorized = True
            except Exception:
                try:
                    _resolve_request_org_id(org_id, admin=False)
                    org_authorized = True
                except Exception:
                    org_authorized = False

            # Shop owners may activate a key reserved for their email (or an
            # unassigned key they were given) without prior org membership.
            if not org_authorized and not _is_platform_admin():
                rows = service_select(
                    'licenses',
                    f'license_key=eq.{_q(license_key, safe="")}&select=assigned_email&limit=1',
                ) or []
                assigned = str((rows[0] if rows else {}).get('assigned_email') or '').strip().lower()
                actor = (actor_email or '').strip().lower()
                if assigned and assigned != actor:
                    return jsonify({
                        'error': (
                            f'This key is reserved for {assigned}. '
                            'Sign in with that account, or ask Portal admin to reassign it.'
                        ),
                    }), 403
                if assigned and not actor:
                    return jsonify({
                        'error': (
                            f'This key is reserved for {assigned}. '
                            'Sign in with that MugoByte account, then activate.'
                        ),
                    }), 401

            result = activate_license_on_device(
                license_key,
                device_id,
                org_id,
                actor_email=actor_email,
                actor_is_admin=bool(is_admin or _is_platform_admin()),
                product_id=(data.get('product_id') or data.get('product') or '').strip() or None,
            )
            return jsonify(result)
        except Exception as e:
            return _cloud_exception(e)

    return _inner()


# MBT-015: the public activation endpoint must not tell a stranger whether a
# key exists or whom it is reserved for, and must slow guessing down.
_PUBLIC_ACTIVATION_DENIED = (
    'This key could not be activated with these details. Check the key, or '
    'sign in with the account it was issued to (Option A).'
)


def _public_activation_rules() -> list:
    def _env(name, default):
        try:
            return max(1, int(os.environ.get(name, str(default))))
        except ValueError:
            return default
    return [
        ('ipkey', _env('MBT_LICACT_IP_KEY_MAX_FAILURES', 5), 900),
        ('ip', _env('MBT_LICACT_IP_MAX_FAILURES', 10), 900),
        ('key', _env('MBT_LICACT_KEY_MAX_FAILURES', 10), 3600),
    ]


def _public_activation_keys(license_key: str) -> dict:
    from backend.request_ip import client_ip
    ip = client_ip(request)
    key_id = hashlib.sha256(license_key.strip().upper().encode()).hexdigest()[:32]
    return {
        'ipkey': f'licact:ipkey:{ip}:{key_id}',
        'ip': f'licact:ip:{ip}',
        'key': f'licact:key:{key_id}',
    }


@web.route('/api/public/licenses/activate', methods=['POST'])
def public_licenses_activate():
    """
    Shop Option B: paste an MBT-… key without a prior org membership.

    The license key is the credential. When assigned_email is set, the request
    must include that email (or the caller must already be signed in elsewhere).
    Unknown key and wrong email get the same answer; failures are counted per
    visitor IP and per key (MBT-015).
    """
    data = request.json or {}
    license_key = (data.get('license_key') or data.get('key') or '').strip()
    device_id = (data.get('device_id') or '').strip()
    actor_email = (data.get('email') or '').strip()
    product_id = (data.get('product_id') or data.get('product') or '').strip() or None
    if not license_key:
        return jsonify({'error': 'license_key required'}), 400
    if not device_id:
        return jsonify({'error': 'device_id required'}), 400
    if not license_key.upper().startswith('MBT-') or len(license_key) > 64:
        return jsonify({'error': 'Online MBT-… license key required'}), 400
    if len(device_id) > 128 or len(actor_email) > 254:
        return jsonify({'error': 'Invalid activation details'}), 400

    from backend import login_limiter
    from backend.app import _login_failures_path
    limit_path = _login_failures_path()
    limit_keys = _public_activation_keys(license_key)
    limit_rules = _public_activation_rules()
    blocked, retry_after = login_limiter.check(limit_path, limit_keys, limit_rules)
    if blocked:
        response = jsonify({'error': 'Too many activation attempts. Try again later.'})
        response.headers['Retry-After'] = str(retry_after)
        return response, 429

    def _denied():
        login_limiter.record_failure(limit_path, limit_keys)
        return jsonify({'error': _PUBLIC_ACTIVATION_DENIED}), 403

    try:
        from backend.cloud.platform_service import (
            activate_license_on_device,
            has_service_role,
            service_select,
        )
        from urllib.parse import quote as _q
        if not has_service_role():
            return jsonify({
                'error': 'Portal license service is not configured on this host',
            }), 503
        rows = service_select(
            'licenses',
            f'license_key=eq.{_q(license_key, safe="")}'
            '&select=id,org_id,assigned_email,status,reserved_device_id,product_id&limit=1',
        ) or []
        if not rows:
            # Pre-migration select without product_id
            rows = service_select(
                'licenses',
                f'license_key=eq.{_q(license_key, safe="")}'
                '&select=id,org_id,assigned_email,status,reserved_device_id&limit=1',
            ) or []
        if not rows:
            return _denied()
        lic = rows[0]
        assigned = str(lic.get('assigned_email') or '').strip().lower()
        actor = actor_email.lower()
        if assigned and not hmac.compare_digest(assigned.encode(), actor.encode()):
            return _denied()
        result = activate_license_on_device(
            license_key,
            device_id,
            str(lic.get('org_id') or '') or None,
            actor_email=actor_email,
            actor_is_admin=False,
            product_id=product_id,
        )
        login_limiter.clear_success(limit_path, limit_keys)
        return jsonify(result)
    except Exception as e:
        status = getattr(e, 'status', 0) or 0
        if isinstance(e, (LookupError, PermissionError)) or status == 404 or '@' in str(e):
            return _denied()
        if status and 400 <= status < 500:
            login_limiter.record_failure(limit_path, limit_keys)
        return _cloud_exception(e)

def _lease_rate_keys(license_key: str) -> dict:
    keys = _public_activation_keys(license_key)
    return {name: 'lease:' + value for name, value in keys.items()}


@web.route('/api/public/licenses/lease', methods=['POST'])
def public_licenses_lease():
    """MBT-033: Portal signs a short-lived lease for a seat it already holds.

    Credential: the licence key plus a device that has a seat on it (the same
    proof the old validate path used). The till sends no plan, expiry or
    entitlement; everything in the lease comes from the server's own rows.
    Portal host only (service role + MBT_LICENSE_SIGNING_KEY).
    """
    data = request.json or {}
    license_key = str(data.get('license_key') or data.get('key') or '').strip()
    device_id = str(data.get('device_id') or '').strip()
    client_nonce = str(data.get('client_nonce') or '').strip()
    aliases = data.get('device_aliases') or []
    if not isinstance(aliases, list):
        aliases = []
    aliases = [str(a).strip() for a in aliases[:8] if str(a or '').strip() and len(str(a)) <= 128]
    if not license_key or not device_id:
        return jsonify({'error': 'license_key and device_id required'}), 400
    if (not license_key.upper().startswith('MBT-') or len(license_key) > 64
            or len(device_id) > 128 or len(client_nonce) > 64):
        return jsonify({'error': 'Invalid lease request'}), 400
    try:
        from backend.cloud.platform_service import has_service_role
        if not has_service_role():
            return jsonify({'error': 'Portal license service is not configured on this host'}), 503
    except Exception:
        return jsonify({'error': 'Portal license service is not configured on this host'}), 503

    from backend import login_limiter
    from backend.app import _login_failures_path
    limit_path = _login_failures_path()
    limit_keys = _lease_rate_keys(license_key)
    limit_rules = _public_activation_rules()
    blocked, retry_after = login_limiter.check(limit_path, limit_keys, limit_rules)
    if blocked:
        response = jsonify({'error': 'Too many requests. Try again later.'})
        response.headers['Retry-After'] = str(retry_after)
        return response, 429
    try:
        from backend.cloud.license_server import get_license_server
        status, body = get_license_server().lease_for_device(
            license_key, device_id, aliases, client_nonce,
        )
    except Exception as e:
        current_app.logger.warning('lease issue failed: %s', e)
        return jsonify({'error': 'Lease service error'}), 502
    if status == 403:
        login_limiter.record_failure(limit_path, limit_keys)
    elif status == 200:
        login_limiter.clear_success(limit_path, limit_keys)
    return jsonify(body), status


@web.route('/api/cloud/licenses/<license_id>/assign', methods=['POST'])
def cloud_licenses_assign(license_id):
    """Admin: link a license key to a customer email and/or reserved device id."""
    from backend.app import token_required

    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.LICENCE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        data = request.json or {}
        clear = bool(data.get('clear'))
        assigned_email = (data.get('assigned_email') or data.get('email') or '').strip()
        reserved_device_id = (data.get('reserved_device_id') or data.get('device_id') or '').strip()
        try:
            from backend.cloud.platform_service import assign_license_to_email, service_select
            from urllib.parse import quote as _q
            rows = service_select('licenses', f'id=eq.{_q(license_id, safe="")}&select=org_id')
            if not rows:
                return jsonify({'error': 'License not found'}), 404
            org_id = str(rows[0].get('org_id') or '')
            if org_id:
                _resolve_request_org_id(org_id, admin=True)
            elif not _is_platform_admin():
                return jsonify({'error': 'Admin required'}), 403
            actor = ''
            try:
                actor = (getattr(g, 'current_user', None) or {}).get('id') or ''
            except Exception:
                actor = ''
            result = assign_license_to_email(
                license_id,
                assigned_email=assigned_email,
                reserved_device_id=reserved_device_id,
                clear=clear,
                actor=actor or None,
            )
            return jsonify(result)
        except Exception as e:
            return _cloud_exception(e)

    return _inner()


@web.route('/api/cloud/licenses/claim', methods=['POST'])
def cloud_licenses_claim():
    """Customer: claim a license reserved for the signed-in email onto this device."""
    from backend.app import token_required

    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.DELEGATE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        data = request.json or {}
        device_id = (data.get('device_id') or '').strip()
        org_id = data.get('org_id') or ''
        product_id = (data.get('product_id') or data.get('product') or '').strip() or None
        if not device_id:
            try:
                from backend.cloud_backup.device_manager import get_or_create_device_id
                device_id = get_or_create_device_id()
            except Exception:
                return jsonify({'error': 'device_id required'}), 400
        try:
            from backend.cloud.platform_service import claim_license_for_identity
            u = getattr(g, 'current_user', None) or {}
            email = (u.get('email') or data.get('email') or '').strip()
            if not email:
                return jsonify({'error': 'Signed-in email required'}), 400
            if org_id:
                org_id = _resolve_request_org_id(org_id, admin=False) or org_id
            aliases = data.get('device_aliases') or data.get('aliases') or []
            if not isinstance(aliases, list):
                aliases = []
            result = claim_license_for_identity(
                email=email,
                device_id=device_id,
                org_id=org_id or None,
                product_id=product_id,
                device_aliases=aliases,
            )
            return jsonify(result)
        except Exception as e:
            return _cloud_exception(e)

    return _inner()


@web.route('/api/cloud/licenses/validate', methods=['POST'])
def cloud_licenses_validate():
    """Signed-in computer asks whether it still holds this product.

    A moved, suspended, or revoked seat returns 403. No paid seat returns 200
    so a free Pulse account is not locked. Missing this route used to let the
    old computer refresh its offline grace forever.
    """
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        device_id = (data.get('device_id') or '').strip()
        product_id = (data.get('product_id') or data.get('product') or '').strip() or None
        if not device_id:
            return jsonify({'error': 'device_id required'}), 400
        user = getattr(g, 'current_user', None) or {}
        email = (user.get('email') or data.get('email') or '').strip()
        if not email:
            return jsonify({'error': 'Signed-in email required'}), 400
        try:
            from backend.cloud.license_server import get_license_server
            status, body = get_license_server().validate_account_device(email, device_id, product_id)
            return jsonify(body), status
        except Exception as e:
            return _cloud_exception(e)

    return _inner()


@web.route('/api/cloud/devices', methods=['GET'])
def cloud_devices_list():
    from backend.app import token_required
    @token_required
    def _inner():
        org_id = request.args.get('org_id') or ''
        try:
            from backend.cloud.platform_service import list_devices_for_org
            org_id = _resolve_request_org_id(org_id)
            if not org_id:
                return jsonify({'devices': []})
            return jsonify({'devices': list_devices_for_org(org_id), 'org_id': org_id})
        except Exception as e:
            return _cloud_exception(e, 502)
    return _inner()


@web.route('/api/cloud/devices/register', methods=['POST'])
def cloud_devices_register():
    """Desktop self-registration: org members auto-approve new/pending devices."""
    from backend.app import token_required

    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.DELEGATE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        data = request.json or {}
        org_id = (data.get('org_id') or '').strip()
        device_id = (data.get('device_id') or '').strip()
        try:
            if not device_id:
                from backend.cloud_backup.device_manager import get_or_create_device_id
                device_id = get_or_create_device_id()
            org_id = _resolve_request_org_id(org_id)
            if not org_id:
                return jsonify({'error': 'org_id required'}), 400
            from backend.cloud.platform_service import register_or_refresh_device
            current = getattr(g, 'current_user', {}) or {}
            actor = str(current.get('id') or '')
            platform_role = _cloud_authz.trusted_platform_role(g)
            row = register_or_refresh_device(
                org_id,
                device_id=device_id,
                business_id=(data.get('business_id') or None),
                computer_name=data.get('computer_name') or data.get('hostname') or '',
                hostname=data.get('hostname') or '',
                platform_str=data.get('platform') or '',
                mbt_version=data.get('mbt_version') or '',
                os_info=data.get('os_info') or '',
                hardware_fingerprint=data.get('hardware_fingerprint') or '',
                branch=data.get('branch') or '',
                actor_user_id=actor or None,
                platform_role=platform_role,
                verify_org_access=True,
            )
            return jsonify({'ok': True, 'device': row})
        except Exception as e:
            return _cloud_exception(e)
    return _inner()


def _device_action_target():
    data = request.json or {}
    org_id = (data.get('org_id') or request.args.get('org_id') or '').strip()
    device_id = (
        data.get('device_id')
        or data.get('id')
        or request.args.get('device_id')
        or ''
    ).strip()
    return org_id, device_id, data


@web.route('/api/cloud/devices/<device_id>/approve', methods=['POST'])
def cloud_device_approve(device_id):
    from backend.app import token_required

    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.DELEGATE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        try:
            org_id, _, data = _device_action_target()
            org_id = _resolve_request_org_id(org_id, admin=True)
            # Approving a till adds a working seat: needs a live licence.
            _denied = _cloud_entitlement_denied(org_id)
            if _denied:
                return _denied
            from backend.cloud.platform_service import set_device_approval
            actor = str((getattr(g, 'current_user', {}) or {}).get('id') or '')
            row = set_device_approval(
                org_id,
                device_id,
                approve=True,
                actor_user_id=actor or None,
                reason=(data.get('reason') or ''),
            )
            return jsonify({'ok': True, 'device': row})
        except Exception as e:
            return _cloud_exception(e)
    return _inner()


@web.route('/api/cloud/devices/<device_id>/reject', methods=['POST'])
def cloud_device_reject(device_id):
    from backend.app import token_required

    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.DELEGATE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        try:
            org_id, _, data = _device_action_target()
            org_id = _resolve_request_org_id(org_id, admin=True)
            from backend.cloud.platform_service import set_device_approval
            actor = str((getattr(g, 'current_user', {}) or {}).get('id') or '')
            row = set_device_approval(
                org_id,
                device_id,
                approve=False,
                actor_user_id=actor or None,
                reason=(data.get('reason') or ''),
            )
            return jsonify({'ok': True, 'device': row})
        except Exception as e:
            return _cloud_exception(e)
    return _inner()


@web.route('/api/cloud/devices/<device_id>/rename', methods=['POST'])
def cloud_device_rename(device_id):
    from backend.app import token_required

    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.DELEGATE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        try:
            org_id, _, data = _device_action_target()
            org_id = _resolve_request_org_id(org_id, admin=True)
            from backend.cloud.platform_service import rename_device
            actor = str((getattr(g, 'current_user', {}) or {}).get('id') or '')
            row = rename_device(
                org_id,
                device_id,
                data.get('computer_name') or data.get('name') or '',
                actor_user_id=actor or None,
            )
            return jsonify({'ok': True, 'device': row})
        except Exception as e:
            return _cloud_exception(e)
    return _inner()


@web.route('/api/cloud/devices/<device_id>/deactivate', methods=['POST'])
def cloud_device_deactivate(device_id):
    from backend.app import token_required

    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.DELEGATE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        try:
            org_id, _, data = _device_action_target()
            org_id = _resolve_request_org_id(org_id, admin=True)
            from backend.cloud.platform_service import deactivate_device
            actor = str((getattr(g, 'current_user', {}) or {}).get('id') or '')
            row = deactivate_device(
                org_id,
                device_id,
                actor_user_id=actor or None,
                reason=(data.get('reason') or ''),
            )
            return jsonify({'ok': True, 'device': row})
        except Exception as e:
            return _cloud_exception(e)
    return _inner()


@web.route('/api/cloud/devices/events', methods=['GET'])
def cloud_device_events():
    from backend.app import token_required

    @token_required
    def _inner():
        try:
            org_id = _resolve_request_org_id(request.args.get('org_id') or '')
            if not org_id:
                return jsonify({'events': []})
            from backend.cloud.platform_service import list_device_events
            limit = request.args.get('limit') or 50
            return jsonify({'events': list_device_events(org_id, limit=int(limit)), 'org_id': org_id})
        except Exception as e:
            return _cloud_exception(e, 502)
    return _inner()


@web.route('/api/cloud/sync/batch', methods=['POST'])
def cloud_sync_batch():
    """Ingest one authenticated, idempotent desktop outbox batch."""
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        org_id = (data.get('org_id') or '').strip()
        device_id = (data.get('device_id') or '').strip()
        idempotency_key = (data.get('idempotency_key') or '').strip()
        entities = data.get('entities')
        if not org_id or not device_id or len(idempotency_key) < 8:
            return jsonify({
                'error': 'org_id, device_id and idempotency_key are required'
            }), 400
        if not isinstance(entities, list) or not 1 <= len(entities) <= 500:
            return jsonify({'error': 'entities must contain 1 to 500 items'}), 400
        try:
            # Sync batches come from the till's own cloud session (Supabase JWT).
            # A local till/dashboard session never ingests entities (MBT-002/016).
            if _cloud_authz.is_local_session(g):
                return jsonify({'error': 'Sync batches require a cloud session.'}), 403
            _resolve_request_org_id(org_id, admin=True)
            from backend.cloud.platform_service import ingest_sync_batch, has_service_role
            # Server-side entitlement (MBT-033/MBT-001): decided from the
            # Portal's own licence rows, never from a plan sent by the client.
            _denied = _cloud_entitlement_denied(org_id, device_id)
            if _denied:
                return _denied
            return jsonify(ingest_sync_batch(
                org_id,
                device_id,
                idempotency_key,
                entities,
            ))
        except Exception as e:
            return _cloud_exception(e, 502)

    return _inner()


@web.route('/api/cloud/bootstrap', methods=['POST'])
def cloud_bootstrap():
    """Ensure an unlicensed organization exists for the cloud identity."""
    from backend.app import token_required
    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.DELEGATE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        try:
            from backend.cloud_backup.paths import is_cloud_configured
            from backend.cloud.platform_service import (
                list_organizations_for_user, ensure_org_for_business, service_select, service_insert,
            )
            if not is_cloud_configured():
                return jsonify({'error': 'Cloud not configured'}), 503
            uid = _cloud_user_id()
            if not uid:
                return jsonify({'error': 'Not logged into cloud'}), 401
            from urllib.parse import quote
            user = getattr(g, 'current_user', {}) or {}
            biz = service_select('businesses', f'owner_user_id=eq.{quote(uid, safe="")}&select=*&limit=1')
            if not biz:
                name = (user.get('full_name') or user.get('email') or 'My Business').split('@')[0]
                biz_row = service_insert('businesses', {
                    'name': f"{name}'s Business",
                    'owner_user_id': uid,
                })
                biz = [biz_row] if isinstance(biz_row, dict) else biz_row
            if biz:
                ensure_org_for_business(biz[0] if isinstance(biz, list) else biz, uid)
            orgs = list_organizations_for_user(uid)
            return jsonify({'ok': True, 'organizations': orgs})
        except Exception as e:
            return jsonify({'error': str(e)}), 400
    return _inner()


@web.route('/api/cloud/licenses/<license_id>/revoke', methods=['POST'])
def cloud_license_revoke(license_id):
    from backend.app import token_required
    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.LICENCE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        try:
            from backend.cloud.platform_service import admin_revoke_license
            _authorize_license(license_id, admin=True)
            actor = str((getattr(g, 'current_user', {}) or {}).get('id') or '')
            return jsonify(admin_revoke_license(license_id, actor))
        except Exception as e:
            return _cloud_exception(e)
    return _inner()


@web.route('/api/cloud/licenses/<license_id>/suspend', methods=['POST'])
def cloud_license_suspend(license_id):
    from backend.app import token_required
    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.LICENCE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        try:
            from backend.cloud.platform_service import admin_suspend_license
            _authorize_license(license_id, admin=True)
            actor = str((getattr(g, 'current_user', {}) or {}).get('id') or '')
            return jsonify(admin_suspend_license(license_id, actor))
        except Exception as e:
            return _cloud_exception(e)
    return _inner()


@web.route('/api/cloud/licenses/<license_id>/unsuspend', methods=['POST'])
def cloud_license_unsuspend(license_id):
    from backend.app import token_required
    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.LICENCE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        _denied = _licence_issuer_denied()
        if _denied:
            return _denied
        try:
            from backend.cloud.platform_service import admin_unsuspend_license
            _authorize_license(license_id, admin=True)
            actor = str((getattr(g, 'current_user', {}) or {}).get('id') or '')
            return jsonify(admin_unsuspend_license(license_id, actor))
        except Exception as e:
            return _cloud_exception(e)
    return _inner()


@web.route('/api/cloud/licenses/<license_id>/renew', methods=['POST'])
def cloud_license_renew(license_id):
    from backend.app import token_required
    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.LICENCE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        _denied = _licence_issuer_denied()
        if _denied:
            return _denied
        data = request.json or {}
        try:
            days = max(1, min(3650, int(data.get('days') or 30)))
        except (TypeError, ValueError):
            return jsonify({'error': 'days must be a whole number'}), 400
        try:
            from backend.cloud.platform_service import admin_renew_license
            _authorize_license(license_id, admin=True)
            actor = str((getattr(g, 'current_user', {}) or {}).get('id') or '')
            return jsonify(admin_renew_license(license_id, days=days, actor=actor))
        except Exception as e:
            return _cloud_exception(e)
    return _inner()


@web.route('/api/cloud/licenses/<license_id>/force-validate', methods=['POST'])
def cloud_license_force_validate(license_id):
    from backend.app import token_required
    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.LICENCE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        try:
            from backend.cloud.platform_service import admin_force_validate
            _authorize_license(license_id, admin=True)
            actor = str((getattr(g, 'current_user', {}) or {}).get('id') or '')
            return jsonify(admin_force_validate(license_id, actor))
        except Exception as e:
            return _cloud_exception(e)
    return _inner()


@web.route('/api/cloud/licenses/<license_id>/transfer', methods=['POST'])
def cloud_license_transfer(license_id):
    from backend.app import token_required
    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.LICENCE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        data = request.json or {}
        old_id = (data.get('old_device_id') or '').strip()
        new_id = (data.get('new_device_id') or '').strip()
        if not old_id or not new_id:
            return jsonify({'error': 'old_device_id and new_device_id required'}), 400
        try:
            from backend.cloud.platform_service import admin_transfer_license
            org_id = _authorize_license(license_id, admin=True)
            _denied = _cloud_entitlement_denied(org_id)
            if _denied:
                return _denied
            actor = str((getattr(g, 'current_user', {}) or {}).get('id') or '')
            return jsonify(admin_transfer_license(license_id, old_id, new_id, actor))
        except Exception as e:
            return _cloud_exception(e)
    return _inner()


@web.route('/api/cloud/licenses/<license_id>/history', methods=['GET'])
def cloud_license_history(license_id):
    from backend.app import token_required
    @token_required
    def _inner():
        try:
            from backend.cloud.platform_service import list_license_history
            _authorize_license(license_id)
            return jsonify({'history': list_license_history(license_id)})
        except Exception as e:
            return _cloud_exception(e, 502)
    return _inner()


@web.route('/api/cloud/commands', methods=['POST'])
def cloud_issue_command():
    from backend.app import token_required
    @token_required
    def _inner():
        _denied = _cloud_local_gate(_cloud_authz.DELEGATE_ADMIN_PERMISSION)
        if _denied:
            return _denied
        data = request.json or {}
        device_id = (data.get('device_id') or '').strip()
        command = (data.get('command') or '').strip()
        params = data.get('params') or {}
        try:
            from backend.cloud.command_center import get_command_center, COMMANDS
            org_id = _resolve_request_org_id(data.get('org_id') or '', admin=True)
            if not org_id or not device_id or not command:
                return jsonify({'error': 'org_id, device_id, command required'}), 400
            if command not in COMMANDS:
                return jsonify({'error': f'Unknown command', 'allowed': list(COMMANDS.keys())}), 400
            if command not in _COMMANDS_ALLOWED_WITHOUT_ENTITLEMENT:
                # Org-level only: a lapsed seat must still be lockable.
                _denied = _cloud_entitlement_denied(org_id)
                if _denied:
                    return _denied
            actor = str((getattr(g, 'current_user', {}) or {}).get('id') or '')
            row = get_command_center().issue_command(org_id, device_id, command, params, actor)
            return jsonify({'ok': True, 'command': row}), 201
        except Exception as e:
            return _cloud_exception(e)
    return _inner()


@web.route('/api/cloud/security-events', methods=['GET'])
def cloud_security_events():
    from backend.app import token_required
    @token_required
    def _inner():
        try:
            from backend.cloud.platform_service import service_select
            from urllib.parse import quote
            org_id = _resolve_request_org_id(request.args.get('org_id') or '')
            if not org_id and not _is_platform_admin():
                # MBT-004: no organisation => no rows, never an unfiltered service-role query.
                return jsonify({'audit_logs': [], 'license_history': [], 'org_id': ''})
            q = 'select=*&order=created_at.desc&limit=100'
            if org_id:
                q = f'org_id=eq.{quote(org_id, safe="")}&{q}'
            rows = service_select('audit_logs', q) or []
            # Also license history for org licenses
            history = []
            if org_id:
                lics = service_select('licenses', f'org_id=eq.{quote(org_id, safe="")}&select=id,license_key') or []
                for lic in lics[:10]:
                    hist = service_select(
                        'license_history',
                        f'license_id=eq.{quote(lic["id"], safe="")}&select=*&order=created_at.desc&limit=20',
                    ) or []
                    for h in hist:
                        # MBT-008: history readers get a hint, never the raw key.
                        from licensing.license_engine import mask_license_key
                        h['license_key'] = mask_license_key(lic.get('license_key') or '')
                        history.append(h)
            return jsonify({'audit_logs': rows, 'license_history': history, 'org_id': org_id})
        except Exception as e:
            return _cloud_exception(e, 502)
    return _inner()


@web.route('/api/cloud/updates', methods=['GET'])
def cloud_updates_list():
    """List published app updates (Portal Admin / desktop check)."""
    from backend.app import token_required
    @token_required
    def _inner():
        current = (request.args.get('current_version') or '').strip()
        from backend.cloud.portal_products import canonical_product_id, product_spec
        requested = (request.args.get('product_id') or request.args.get('product') or '').strip()
        pid = canonical_product_id(requested) if requested else 'mbt-pos'
        spec = product_spec(pid)
        # app_updates is the MBT POS feed. Other products must not inherit those rows.
        if requested and (spec is None or not spec.get('release_feed')):
            name = (spec or {}).get('name') or pid
            return jsonify({
                'updates': [],
                'latest': None,
                'latest_for_client': None,
                'update_available': False,
                'product_id': pid,
                'release_feed': False,
                'message': f'{name} has no release feed in the portal yet.',
            })
        try:
            from backend.cloud.update_center import get_update_center
            from backend.cloud.platform_service import service_select
            center = get_update_center()
            latest_for_client = center.check_for_update(current) if current else None
            rows = service_select(
                'app_updates',
                'select=*&order=published_at.desc&limit=50',
            ) or []
            # Always expose newest published row as `latest` (Downloads badge).
            # service_select may be empty under RLS — fall back to service-role tip.
            latest_row = rows[0] if rows else center.get_latest()
            if latest_row and not rows:
                rows = [latest_row]
            return jsonify({
                'updates': rows,
                'latest': latest_row,
                'latest_for_client': latest_for_client,
                'update_available': bool(latest_for_client),
                'product_id': 'mbt-pos',
                'release_feed': True,
            })
        except Exception as e:
            return jsonify({'updates': [], 'latest': None, 'latest_for_client': None,
                            'update_available': False, 'error': str(e)})
    return _inner()


@web.route('/api/cloud/updates', methods=['POST'])
def cloud_updates_publish():
    """Publish a new desktop version (superadmin)."""
    from backend.app import token_required
    @token_required
    def _inner():
        user = getattr(g, 'current_user', None) or {}
        # Publishing an update reaches every shop: platform operators only,
        # judged from the server-validated session, never a shop role string.
        if not _is_platform_admin():
            return jsonify({'error': 'Platform administrator only'}), 403
        data = request.json or {}
        version = (data.get('version') or '').strip()
        url = (data.get('download_url') or '').strip()
        checksum = (data.get('checksum') or data.get('checksum_sha256') or '').strip()
        if not version or not url:
            return jsonify({'error': 'version and download_url required'}), 400
        try:
            from backend.cloud.update_center import get_update_center
            row = get_update_center().publish_update(
                version, url, checksum,
                release_notes=data.get('release_notes') or '',
                is_mandatory=bool(data.get('is_mandatory')),
                published_by=str(user.get('id') or user.get('username') or ''),
            )
            if not row:
                return jsonify({'error': 'Publish failed'}), 500
            return jsonify({'ok': True, 'update': row}), 201
        except Exception as e:
            return jsonify({'error': str(e)}), 400
    return _inner()


@web.route('/api/cloud/reports', methods=['GET'])
def cloud_reports_history():
    """Cloud-stored report history (Portal Report Center). Not live POS sales."""
    from backend.app import token_required
    @token_required
    def _inner():
        org_id = ''
        try:
            org_id = _resolve_request_org_id(request.args.get('org_id') or '')
            if not org_id and not _is_platform_admin():
                # MBT-004: no organisation => no rows, never an unfiltered service-role query.
                return jsonify({'reports': [], 'org_id': ''})
            from backend.cloud.platform_service import service_select
            from urllib.parse import quote
            q = 'select=*&order=created_at.desc&limit=100'
            if org_id:
                q = f'org_id=eq.{quote(org_id, safe="")}&{q}'
            rows = service_select('reports', q) or []
            return jsonify({'reports': rows, 'org_id': org_id})
        except PermissionError as e:
            return _cloud_exception(e)
        except Exception as e:
            return jsonify({'reports': [], 'org_id': org_id, 'error': str(e)})
    return _inner()


@web.route('/api/cloud/reports', methods=['POST'])
def cloud_reports_upload():
    """Store a POS-generated report in the cloud so it stays visible on the
    Portal even when the shop PC is later powered off or offline."""
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        try:
            org_id = _resolve_request_org_id((data.get('org_id') or '').strip())
        except Exception as e:
            return _cloud_exception(e, 403)
        if not org_id:
            return jsonify({'error': 'No organization is linked to this account'}), 400
        _denied = _cloud_entitlement_denied(org_id)
        if _denied:
            return _denied

        report = data.get('report') or {}
        if not isinstance(report, dict):
            return jsonify({'error': 'report must be an object'}), 400

        rtype = str(report.get('type') or report.get('report_type') or 'daily').strip() or 'daily'
        pstart = report.get('period_start') or None
        pend = report.get('period_end') or None
        summary_in = report.get('summary') if isinstance(report.get('summary'), dict) else {}
        shop = str(report.get('shop_name') or '').strip()
        title = str(data.get('title') or '').strip() or (
            f"{rtype.title()} Report" + (f" — {shop}" if shop else '')
        )
        summary = {
            'currency': report.get('currency') or 'KES',
            'revenue': summary_in.get('revenue', 0),
            'transactions': summary_in.get('transactions', 0),
            'discounts': summary_in.get('discounts', 0),
            'tax': summary_in.get('tax', 0),
            'subtotal': summary_in.get('subtotal', 0),
            'avg_ticket': summary_in.get('avg_ticket', 0),
            'min_ticket': summary_in.get('min_ticket', 0),
            'max_ticket': summary_in.get('max_ticket', 0),
            'items_sold': summary_in.get('items_sold', 0),
            'line_items': summary_in.get('line_items', 0),
            'void_transactions': summary_in.get('void_transactions', 0),
            'void_revenue': summary_in.get('void_revenue', 0),
            'cost_of_goods': summary_in.get('cost_of_goods', 0),
            'gross_profit': summary_in.get('gross_profit', 0),
            'gross_margin_pct': summary_in.get('gross_margin_pct', 0),
            'top_products': report.get('top_products') or [],
            'by_category': report.get('by_category') or [],
            'payment_methods': report.get('payment_methods') or [],
            'staff_performance': report.get('staff_performance') or [],
            'low_stock': report.get('low_stock') or [],
            'by_hour': report.get('by_hour') or [],
            'by_day': report.get('by_day') or [],
            'generated_at': report.get('generated_at'),
        }
        row = {
            'org_id': org_id,
            'report_type': rtype,
            'period_start': pstart,
            'period_end': pend,
            'title': title,
            'format': 'json',
            'summary': summary,
        }
        uid = _cloud_user_id()
        if uid:
            row['generated_by'] = uid

        try:
            from backend.cloud.platform_service import (
                service_select, service_insert, service_update,
            )
            from urllib.parse import quote
            q = (
                f"org_id=eq.{quote(org_id, safe='')}"
                f"&report_type=eq.{quote(rtype, safe='')}"
                + (f"&period_start=eq.{_pg_eq(pstart)}" if pstart else "&period_start=is.null")
                + (f"&period_end=eq.{_pg_eq(pend)}" if pend else "&period_end=is.null")
                + "&select=id&limit=1"
            )
            existing = service_select('reports', q) or []
            if existing:
                rid = existing[0]['id']
                service_update('reports', f"id=eq.{_pg_eq(rid)}", {
                    'title': title, 'summary': summary, 'format': 'json',
                })
                return jsonify({'ok': True, 'id': rid, 'updated': True})
            saved = service_insert('reports', row)
            rid = saved.get('id') if isinstance(saved, dict) else None
            return jsonify({'ok': True, 'id': rid, 'updated': False})
        except Exception as e:
            return _cloud_exception(e, 502)

    return _inner()


# ── Portal cloud analytics (typed projection tables) ──────────────────────────

@web.route('/api/cloud/analytics/overview', methods=['GET'])
def cloud_analytics_overview():
    from backend.app import token_required

    @token_required
    def _inner():
        try:
            org_id, role, can_see_finance = _analytics_authorize()
            args = _analytics_common_args()
            default_start, default_end = _analytics_default_range()
            start = args['start'] or default_start
            end = args['end'] or default_end
            from backend.cloud.platform_service import (
                analytics_overview,
                analytics_redact_payload,
            )
            payload = analytics_overview(org_id, start=start, end=end)
            return jsonify(analytics_redact_payload(
                payload, can_see_finance=can_see_finance, role=role,
            ))
        except Exception as e:
            return _cloud_exception(e, 502)

    return _inner()


@web.route('/api/cloud/analytics/finance', methods=['GET'])
def cloud_analytics_finance():
    from backend.app import token_required

    @token_required
    def _inner():
        try:
            org_id, role, can_see_finance = _analytics_authorize(finance=True)
            args = _analytics_common_args()
            default_start, default_end = _analytics_default_range()
            from backend.cloud.platform_service import analytics_finance, analytics_redact_payload
            payload = analytics_finance(
                org_id,
                start=args['start'] or default_start,
                end=args['end'] or default_end,
            )
            return jsonify(analytics_redact_payload(
                payload, can_see_finance=can_see_finance, role=role,
            ))
        except Exception as e:
            return _cloud_exception(e, 502)

    return _inner()


@web.route('/api/cloud/analytics/sales', methods=['GET'])
def cloud_analytics_sales():
    from backend.app import token_required

    @token_required
    def _inner():
        try:
            org_id, role, can_see_finance = _analytics_authorize()
            args = _analytics_common_args()
            default_start, default_end = _analytics_default_range()
            start = args['start'] or default_start
            end = args['end'] or default_end
            from backend.cloud.platform_service import (
                analytics_list_sales,
                analytics_redact_payload,
            )
            payload = analytics_list_sales(
                org_id,
                start=start,
                end=end,
                page=args['page'],
                page_size=args['page_size'],
                sort=args['sort'] or 'created_at',
                order=args['order'],
                status=args['status'],
                payment=args['payment'],
                cashier=args['cashier'],
                customer=args['customer'],
                q=args['q'],
            )
            return jsonify(analytics_redact_payload(
                payload, can_see_finance=can_see_finance, role=role,
            ))
        except Exception as e:
            return _cloud_exception(e, 502)

    return _inner()


@web.route('/api/cloud/analytics/sales/<device_id>/<source_id>', methods=['GET'])
def cloud_analytics_sale_detail(device_id, source_id):
    from backend.app import token_required

    @token_required
    def _inner():
        try:
            org_id, role, can_see_finance = _analytics_authorize()
            from backend.cloud.platform_service import (
                analytics_redact_payload,
                analytics_sale_detail,
            )
            sale = analytics_sale_detail(org_id, device_id, source_id)
            return jsonify({
                'org_id': org_id,
                'sale': analytics_redact_payload(
                    sale, can_see_finance=can_see_finance, role=role,
                ),
            })
        except Exception as e:
            return _cloud_exception(e, 502)

    return _inner()


@web.route('/api/cloud/analytics/debts', methods=['GET'])
def cloud_analytics_debts():
    from backend.app import token_required

    @token_required
    def _inner():
        try:
            org_id, role, can_see_finance = _analytics_authorize()
            args = _analytics_common_args()
            from backend.cloud.platform_service import (
                analytics_list_debts,
                analytics_redact_payload,
            )
            payload = analytics_list_debts(
                org_id,
                start=args['start'],
                end=args['end'],
                page=args['page'],
                page_size=args['page_size'],
                sort=args['sort'] or 'created_at',
                order=args['order'],
                status=args['status'],
                customer=args['customer'],
                q=args['q'],
                age=args.get('age') or '',
            )
            return jsonify(analytics_redact_payload(
                payload, can_see_finance=can_see_finance, role=role,
            ))
        except Exception as e:
            return _cloud_exception(e, 502)

    return _inner()


@web.route('/api/cloud/analytics/debt-payments', methods=['GET'])
def cloud_analytics_debt_payments():
    from backend.app import token_required

    @token_required
    def _inner():
        try:
            org_id, role, can_see_finance = _analytics_authorize()
            args = _analytics_common_args()
            default_start, default_end = _analytics_default_range()
            start = args['start'] or default_start
            from backend.cloud.platform_service import (
                analytics_list_debt_payments,
                analytics_redact_payload,
            )
            payload = analytics_list_debt_payments(
                org_id,
                start=start,
                end=args['end'] or default_end,
                page=args['page'],
                page_size=args['page_size'],
                sort=args['sort'] or 'created_at',
                order=args['order'],
                payment=args['payment'],
                customer=args['customer'],
                q=args['q'],
            )
            return jsonify(analytics_redact_payload(
                payload, can_see_finance=can_see_finance, role=role,
            ))
        except Exception as e:
            return _cloud_exception(e, 502)

    return _inner()


@web.route('/api/cloud/analytics/inventory', methods=['GET'])
def cloud_analytics_inventory():
    from backend.app import token_required

    @token_required
    def _inner():
        try:
            org_id, role, can_see_finance = _analytics_authorize()
            args = _analytics_common_args()
            from backend.cloud.platform_service import (
                analytics_list_inventory,
                analytics_redact_payload,
            )
            payload = analytics_list_inventory(
                org_id,
                page=args['page'],
                page_size=args['page_size'],
                sort=args['sort'] or 'name',
                order=args['order'] or 'asc',
                q=args['q'],
                stock=args['stock'] or args['status'],
            )
            return jsonify(analytics_redact_payload(
                payload, can_see_finance=can_see_finance, role=role,
            ))
        except Exception as e:
            return _cloud_exception(e, 502)

    return _inner()


@web.route('/api/cloud/analytics/filters', methods=['GET'])
def cloud_analytics_filters():
    from backend.app import token_required

    @token_required
    def _inner():
        try:
            org_id, _role, _can_see_finance = _analytics_authorize()
            from backend.cloud.platform_service import analytics_filter_options
            return jsonify(analytics_filter_options(org_id))
        except Exception as e:
            return _cloud_exception(e, 502)

    return _inner()


@web.route('/api/cloud/analytics/export', methods=['GET'])
def cloud_analytics_export():
    from backend.app import token_required
    from flask import Response

    @token_required
    def _inner():
        try:
            org_id, role, can_see_finance = _analytics_authorize()
            args = _analytics_common_args()
            fmt = args['format'] if args['format'] in ('csv', 'json') else 'csv'
            default_start, default_end = _analytics_default_range()
            start = args['start'] or default_start
            end = args['end'] or default_end
            from backend.cloud.platform_service import (
                analytics_export_rows,
                analytics_redact_payload,
                analytics_rows_to_csv,
            )
            rows, fields = analytics_export_rows(
                org_id,
                report=args['report'],
                start=start,
                end=end,
                status=args['status'],
                payment=args['payment'],
                cashier=args['cashier'],
                customer=args['customer'],
                q=args['q'],
                stock=args['stock'],
                sort=args['sort'],
                order=args['order'],
            )
            rows = analytics_redact_payload(
                rows, can_see_finance=can_see_finance, role=role,
            )
            if not can_see_finance:
                fields = [f for f in fields if f not in (
                    'cost_price', 'unit_cost', 'cost', 'gross_profit', 'profit',
                )]
            stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            stem = f"mbt-{(args['report'] or 'analytics')}-{start}-{stamp}"
            if fmt == 'json':
                body = json.dumps({
                    'org_id': org_id,
                    'report': args['report'],
                    'start': start,
                    'end': end,
                    'total': len(rows),
                    'rows': rows,
                }, default=str)
                return Response(
                    body,
                    mimetype='application/json; charset=utf-8',
                    headers={
                        'Content-Disposition': f'attachment; filename="{stem}.json"',
                    },
                )
            csv_body = analytics_rows_to_csv(rows, fields)
            return Response(
                csv_body.encode('utf-8'),
                mimetype='text/csv; charset=utf-8',
                headers={
                    'Content-Disposition': f'attachment; filename="{stem}.csv"',
                },
            )
        except Exception as e:
            return _cloud_exception(e, 502)

    return _inner()


def _analytics_detail_response(loader):
    from backend.app import token_required

    @token_required
    def _inner():
        try:
            org_id, role, can_see_finance = _analytics_authorize()
            from backend.cloud.platform_service import analytics_redact_payload
            payload = loader(org_id)
            return jsonify(analytics_redact_payload(
                payload, can_see_finance=can_see_finance, role=role,
            ))
        except Exception as e:
            return _cloud_exception(e, 502)

    return _inner()


@web.route('/api/cloud/analytics/debt-ageing', methods=['GET'])
def cloud_analytics_debt_ageing():
    from backend.cloud.platform_service import analytics_debt_ageing
    return _analytics_detail_response(analytics_debt_ageing)


@web.route('/api/cloud/analytics/debts/<device_id>/<source_id>', methods=['GET'])
def cloud_analytics_debt_detail(device_id, source_id):
    from backend.cloud.platform_service import analytics_debt_detail
    return _analytics_detail_response(
        lambda org_id: {'debt': analytics_debt_detail(org_id, device_id, source_id)}
    )


@web.route('/api/cloud/analytics/debt-payments/<device_id>/<source_id>', methods=['GET'])
def cloud_analytics_payment_detail(device_id, source_id):
    from backend.cloud.platform_service import analytics_payment_detail
    return _analytics_detail_response(
        lambda org_id: {'payment': analytics_payment_detail(org_id, device_id, source_id)}
    )


@web.route('/api/cloud/analytics/products/<device_id>/<source_id>', methods=['GET'])
def cloud_analytics_product_detail(device_id, source_id):
    from backend.cloud.platform_service import analytics_product_detail
    return _analytics_detail_response(
        lambda org_id: {'product': analytics_product_detail(org_id, device_id, source_id)}
    )


@web.route('/api/cloud/analytics/suppliers', methods=['GET'])
def cloud_analytics_suppliers():
    from backend.cloud.platform_service import analytics_list_suppliers
    return _analytics_detail_response(analytics_list_suppliers)


@web.route('/api/cloud/analytics/activity', methods=['GET'])
def cloud_analytics_activity():
    from backend.cloud.platform_service import analytics_activity
    return _analytics_detail_response(analytics_activity)


@web.route('/api/cloud/analytics/custom-report', methods=['POST'])
def cloud_analytics_custom_report():
    """Selected sections only. A password encrypts PDF or Excel, never a plain CSV."""
    from backend.app import token_required
    from flask import Response

    @token_required
    def _inner():
        try:
            org_id = (request.args.get('org_id') or (request.json or {}).get('org_id') or '').strip()
            if not org_id:
                raise ValueError('org_id is required')
            from backend.cloud.platform_service import analytics_require_role, require_org_access
            org_id, role, can_see_finance = _analytics_check(org_id)
            body = request.json or {}
            sections = body.get('sections') or []
            fmt = str(body.get('format') or 'pdf').strip().lower()
            start = str(body.get('start') or '')[:10]
            end = str(body.get('end') or '')[:10]
            password = body.get('password') or ''
            confirm = body.get('confirm')
            if fmt not in ('pdf', 'xlsx', 'csv'):
                raise ValueError('Choose PDF, Excel, or CSV.')
            if password and fmt == 'csv':
                raise ValueError(
                    'A CSV file cannot be password-protected. It is plain text. '
                    'Choose PDF or Excel to lock the report.'
                )
            if password and confirm is None:
                raise ValueError('Confirm the report password before downloading.')
            from backend.cloud.platform_service import compose_custom_report
            from backend.cloud.owner_profit import build_text_pdf
            report = compose_custom_report(
                org_id, start=start or _analytics_default_range()[0],
                end=end or _analytics_default_range()[1],
                sections=sections, can_see_finance=can_see_finance,
            )
            if role == 'manager' and not can_see_finance:
                report['lines'] = [
                    line for line in report['lines']
                    if 'profit' not in line.lower() and 'cost of goods' not in line.lower()
                ]
            stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            period = report['period'].replace(' ', '_')
            if fmt == 'csv':
                body_text = '\n'.join(report['lines'])
                note = 'This CSV is not encrypted.\n'
                return Response(
                    (note + body_text).encode('utf-8'),
                    mimetype='text/csv; charset=utf-8',
                    headers={
                        'Content-Disposition': f'attachment; filename="mbt-owner-{stamp}.csv"',
                        'X-Report-Protected': '0',
                    },
                )
            if fmt == 'pdf':
                raw = build_text_pdf(report['lines'])
                filename = f'mbt-owner-{stamp}.pdf'
                if password:
                    from backend.report_file_encryption import check_export_password, seal_pdf
                    sealed = seal_pdf(raw, check_export_password(str(password), None if confirm is None else str(confirm)))
                    payload, protected = sealed, '1'
                else:
                    payload, protected = raw, '0'
                return Response(
                    payload,
                    mimetype='application/pdf',
                    headers={
                        'Content-Disposition': f'attachment; filename="{filename}"',
                        'X-Report-Protected': protected,
                    },
                )
            import tempfile
            from openpyxl import Workbook
            book = Workbook()
            sheet = book.active
            sheet.title = 'Owner report'
            for line in report['lines']:
                sheet.append([line])
            tmp = tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False)
            tmp.close()
            book.save(tmp.name)
            filename = f'mbt-owner-{stamp}.xlsx'
            if password:
                from backend.report_file_encryption import check_export_password, seal_xlsx_file
                payload = seal_xlsx_file(
                    tmp.name,
                    check_export_password(str(password), None if confirm is None else str(confirm)),
                )
                protected = '1'
            else:
                with open(tmp.name, 'rb') as handle:
                    payload = handle.read()
                protected = '0'
            try:
                os.remove(tmp.name)
            except OSError:
                pass
            return Response(
                payload,
                mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                headers={
                    'Content-Disposition': f'attachment; filename="{filename}"',
                    'X-Report-Protected': protected,
                },
            )
        except Exception as e:
            return _cloud_exception(e, 502)

    return _inner()


# ── Mobile-ready cloud API surface (no mobile UI yet) ─────────────────────────

@web.route('/api/cloud/v1/health', methods=['GET'])
def cloud_v1_health():
    email_ok = False
    cloud_ok = False
    try:
        from backend.cloud_backup.paths import is_cloud_configured
        cloud_ok = bool(is_cloud_configured())
    except Exception:
        pass
    try:
        from backend.cloud.email_service import _resend_api_key
        email_ok = bool(_resend_api_key())
    except Exception:
        email_ok = bool(os.environ.get('RESEND_API_KEY'))
    return jsonify({
        'ok': True,
        'service': 'mugobyte-cloud-v1',
        'cloudConfigured': cloud_ok,
        'emailConfigured': email_ok,
        'spa': _spa_app_name(),
    })


@web.route('/api/cloud/v1/licenses', methods=['GET'])
def cloud_v1_licenses():
    return cloud_licenses_list()


@web.route('/api/cloud/v1/devices', methods=['GET'])
def cloud_v1_devices():
    return cloud_devices_list()


@web.route('/api/cloud/v1/notifications', methods=['GET'])
def cloud_v1_notifications():
    """Portal/mobile notification feed — prefers cloud table, else empty."""
    from backend.app import token_required
    @token_required
    def _inner():
        org_id = ''
        try:
            org_id = _resolve_request_org_id(request.args.get('org_id') or '')
            if not org_id and not _is_platform_admin():
                # MBT-004: no organisation => no rows, never an unfiltered service-role query.
                return jsonify({'notifications': [], 'unread': 0})
            from backend.cloud.platform_service import service_select
            from urllib.parse import quote
            q = 'select=*&order=created_at.desc&limit=100'
            if org_id:
                q = f'org_id=eq.{quote(org_id, safe="")}&{q}'
            rows = service_select('notifications', q) or []
            return jsonify({'notifications': rows, 'unread': sum(
                1 for r in rows if not r.get('is_read') and not r.get('read_at')
            )})
        except Exception as e:
            return jsonify({'notifications': [], 'unread': 0, 'error': str(e)})
    return _inner()


def _get_db():
    """Get DB from Flask g (reuse backend connection if available)."""
    if 'db' not in g:
        from backend.app import DB_PATH
        g.db = sqlite3.connect(DB_PATH, timeout=3.0)
        g.db.row_factory = sqlite3.Row
        try:
            from mbt_paths import configure_sqlite_connection
            configure_sqlite_connection(g.db)
        except Exception:
            g.db.execute("PRAGMA journal_mode=WAL")
            g.db.execute("PRAGMA foreign_keys=ON")
            g.db.execute("PRAGMA busy_timeout=3000")
        try:
            from backend.shop_revision import ensure_shop_revision
            ensure_shop_revision(g.db)
        except Exception:
            pass
    return g.db


def _tr(row):
    return dict(row) if row else None


def _trs(rows):
    return [dict(r) for r in rows]


def _user_tabs(user=None):
    user = user or getattr(g, 'current_user', None) or {}
    raw = user.get('tab_permissions')
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or '[]')
        except Exception:
            raw = []
    if not isinstance(raw, list):
        raw = []
    role = (user.get('role') or '').lower()
    from roles import visible_tabs
    return set(visible_tabs(role, raw))


def _user_can(module, user=None):
    """Permission gate for AI / search surfaces (mirrors desktop tab access)."""
    user = user or getattr(g, 'current_user', None) or {}
    role = (user.get('role') or 'cashier').lower()
    if module == 'inventory_value':
        from desktop.utils.security import sees_product_cost
        return sees_product_cost(user)
    if role == 'superadmin':
        return True
    tabs = _user_tabs(user)
    # Keep POS ops usable for cashiers (sales → product lookup) without granting
    # finance/management tabs via loose aliases (reports←dashboard, etc.).
    aliases = {
        'sales': {'dashboard', 'sales', 'pos'},
        'inventory': {'inventory', 'sales'},  # product search for POS only; use inventory_value for $
        'inventory_value': {'inventory', 'accounting', 'reports'},
        'debt': {'debt', 'customers'},
        'reports': {'reports'},
        'users': {'users'},
        'audit': {'security', 'users'},
        'backup': {'backup', 'settings', 'diagnostics'},
        'customers': {'debt', 'customers'},
        'payments': {'sales', 'reports', 'debt'},
    }
    need = aliases.get(module, {module})
    return bool(tabs & need)


def _perm(action: str) -> bool:
    """Shop permission for the signed-in account. An unknown action is denied."""
    from desktop.utils.security import has_permission
    return has_permission(getattr(g, 'current_user', None) or {}, action)


def _sees_cost() -> bool:
    from desktop.utils.security import sees_product_cost
    return sees_product_cost(getattr(g, 'current_user', None) or {})


class _WebPosApi:
    """API shim so desktop AI context builder can read live POS data over Flask."""

    def get_settings(self):
        db = _get_db()
        try:
            rows = db.execute("SELECT key, value FROM system_settings").fetchall()
            from backend.settings_guard import public_settings
            return public_settings({r['key']: r['value'] for r in rows})
        except Exception:
            return {}

    def get_sales(self, start=None, end=None):
        db = _get_db()
        q = (
            "SELECT id, receipt_number, cashier_id, cashier_name, total, discount, tax, "
            "payment_method, status, created_at "
            "FROM sales WHERE COALESCE(status,'completed')='completed'"
        )
        params = []
        if start:
            q += " AND date(created_at)>=?"
            params.append(str(start)[:10])
        if end:
            q += " AND date(created_at)<=?"
            params.append(str(end)[:10])
        user = getattr(g, 'current_user', None) or {}
        role = (user.get('role') or '').lower()
        if role == 'cashier' and user.get('id'):
            q += " AND cashier_id=?"
            params.append(user['id'])
        q += " ORDER BY created_at DESC LIMIT 500"
        rows = db.execute(q, params).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d['receipt_no'] = d.get('receipt_number')
            d['cashier'] = d.get('cashier_name')
            d['user_id'] = d.get('cashier_id')
            out.append(d)
        return out

    def get_products(self):
        if not _user_can('inventory'):
            return []
        db = _get_db()
        try:
            rows = db.execute(
                "SELECT id, name, sku, barcode, category, price, cost_price, stock, min_stock, "
                "quantity, reorder_level, unit, is_active "
                "FROM products WHERE COALESCE(is_active,1)=1"
            ).fetchall()
        except Exception:
            rows = db.execute(
                "SELECT id, name, sku, barcode, stock, min_stock, is_active "
                "FROM products WHERE COALESCE(is_active,1)=1"
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if 'quantity' not in d or d.get('quantity') is None:
                d['quantity'] = d.get('stock')
            if 'reorder_level' not in d or d.get('reorder_level') is None:
                d['reorder_level'] = d.get('min_stock')
            if not _sees_cost():
                d.pop('cost_price', None)
            out.append(d)
        return out

    def get_customers(self, q=None):
        if not _user_can('customers'):
            return []
        db = _get_db()
        if q:
            like = f'%{q}%'
            rows = db.execute(
                "SELECT id, name, phone, email FROM customers "
                "WHERE name LIKE ? OR phone LIKE ? OR email LIKE ? LIMIT 50",
                (like, like, like),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT id, name, phone, email FROM customers ORDER BY name LIMIT 100"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_debt_summary(self):
        if not _user_can('debt'):
            return {}
        db = _get_db()
        row = _tr(db.execute(
            "SELECT COUNT(*) as open_invoices, COALESCE(SUM(balance),0) as outstanding "
            "FROM debt_invoices WHERE status NOT IN ('paid','cancelled')"
        ).fetchone()) or {}
        return row


def _cfg_currency(db=None):
    db = db or _get_db()
    try:
        row = db.execute(
            "SELECT value FROM system_settings WHERE key='currency_symbol'"
        ).fetchone()
        return (row[0] if row and row[0] else 'KES')
    except Exception:
        return 'KES'


def _sale_business_day(alias=''):
    """Reporting day. A backdated sale stays on its business date."""
    prefix = f'{alias}.' if alias else ''
    return f"COALESCE(NULLIF({prefix}sale_date,''), date({prefix}created_at))"


def _cc_today_snapshot(user=None):
    """Authoritative today stats for Live Dashboard AI (never invent numbers)."""
    from desktop.utils.financials import voided_sale_return_excluded_sql
    db = _get_db()
    today = str(date.today())
    user = user or getattr(g, 'current_user', None) or {}
    role = (user.get('role') or '').lower()
    net_clause = f"{_sale_business_day()} = ? AND COALESCE(status,'completed') IN ('completed','return') AND " + voided_sale_return_excluded_sql()
    completed_clause = f"{_sale_business_day()} = ? AND COALESCE(status,'completed')='completed'"
    params = [today]
    if role == 'cashier' and user.get('id'):
        net_clause += " AND cashier_id=?"
        completed_clause += " AND cashier_id=?"
        params.append(user['id'])

    sales_n = int(db.execute(
        f"SELECT COUNT(*) FROM sales WHERE {completed_clause}", params,
    ).fetchone()[0])
    rev = float((db.execute(
        f"SELECT COALESCE(SUM(total),0) FROM sales WHERE {net_clause}", params,
    ).fetchone() or [0])[0])
    try:
        low = int(db.execute(
            "SELECT COUNT(*) FROM products WHERE COALESCE(is_active,1)=1 "
            "AND stock>0 AND COALESCE(min_stock,0)>0 AND stock<=min_stock"
        ).fetchone()[0]) if _user_can('inventory', user) else 0
    except Exception:
        low = 0

    profit_detail = _profit_detail(db, today) if _user_can('reports', user) else None
    profit = None if profit_detail is None else profit_detail.get('profit')
    inv_val = _inventory_value(db) if _user_can('inventory_value', user) else None
    debt_out = None
    overdue = 0
    from desktop.utils.financials import management_view
    if management_view(role) and _user_can('debt', user):
        debt_out = float((db.execute(
            "SELECT COALESCE(SUM(balance),0) FROM debt_invoices "
            "WHERE status NOT IN ('paid','cancelled')"
        ).fetchone() or [0])[0])
        overdue = int(db.execute(
            "SELECT COUNT(*) FROM debt_invoices WHERE status NOT IN ('paid','cancelled') "
            "AND due_date IS NOT NULL AND due_date < date('now')"
        ).fetchone()[0])

    by_pay = []
    if management_view(role) and (_user_can('payments', user) or _user_can('sales', user)):
        by_pay = _trs(db.execute(
            f"SELECT payment_method, COUNT(*) as count, COALESCE(SUM(total),0) as total "
            f"FROM sales WHERE {net_clause} GROUP BY payment_method ORDER BY total DESC",
            params,
        ).fetchall())

    top = []
    if management_view(role) and (_user_can('reports', user) or _user_can('sales', user)):
        top = _trs(db.execute(f"""
            SELECT si.product_name, SUM(si.quantity) as qty_sold, SUM(si.total) as revenue
            FROM sale_items si JOIN sales s ON si.sale_id=s.id
            WHERE {_sale_business_day('s')}=? AND COALESCE(s.status,'completed') IN ('completed','return') AND {voided_sale_return_excluded_sql('s')}
            GROUP BY si.product_name ORDER BY revenue DESC LIMIT 5
        """, (today,)).fetchall())

    low_names = []
    if _user_can('inventory', user) and low:
        low_names = [
            r[0] for r in db.execute(
                "SELECT name FROM products WHERE COALESCE(is_active,1)=1 "
                "AND stock>0 AND COALESCE(min_stock,0)>0 AND stock<=min_stock "
                "ORDER BY stock ASC LIMIT 8"
            ).fetchall()
        ]

    return {
        'today': today,
        'sales_count': sales_n,
        'revenue': rev,
        'low_stock': low,
        'low_stock_names': low_names,
        'currency': _cfg_currency(db),
        'profit': profit,
        'cogs': None if profit_detail is None else profit_detail.get('cogs'),
        'uncosted_revenue': None if profit_detail is None else profit_detail.get('uncosted_revenue'),
        'uncosted_lines': None if profit_detail is None else profit_detail.get('uncosted_lines'),
        'uncosted_units': None if profit_detail is None else profit_detail.get('uncosted_units'),
        'uncosted_products': None if profit_detail is None else profit_detail.get('uncosted_products'),
        'inventory_value': inv_val,
        'outstanding_debt': debt_out,
        'overdue_invoices': overdue,
        'by_payment': by_pay,
        'top_products': top,
        'monthly_revenue': _month_revenue(db) if _user_can('reports', user) else None,
        'scope': 'own_sales' if role == 'cashier' else 'shop',
    }


def _authorized_context_text(snap=None, user=None):
    """Permission-filtered ground truth block for AI prompts."""
    snap = snap or _cc_today_snapshot(user)
    cur = snap.get('currency') or 'KES'
    lines = [
        f"GROUND TRUTH for {snap['today']} (authoritative SQLite; do not invent numbers):",
        f"- Scope: {snap.get('scope', 'shop')}",
        f"- Sales count: {snap['sales_count']}",
        f"- Revenue: {cur} {float(snap['revenue']):,.2f}",
    ]
    if snap.get('profit') is not None:
        lines.append(f"- Est. profit: {cur} {float(snap['profit']):,.2f}")
    if snap.get('monthly_revenue') is not None:
        lines.append(f"- Month revenue: {cur} {float(snap['monthly_revenue']):,.2f}")
    if snap.get('inventory_value') is not None:
        lines.append(f"- Inventory value: {cur} {float(snap['inventory_value']):,.2f}")
        lines.append(f"- Low-stock SKUs: {snap.get('low_stock') or 0}")
        names = snap.get('low_stock_names') or []
        if names:
            lines.append(f"- Low-stock examples: {', '.join(names[:6])}")
    if snap.get('outstanding_debt') is not None:
        lines.append(f"- Outstanding debt: {cur} {float(snap['outstanding_debt']):,.2f}")
        lines.append(f"- Overdue invoices: {snap.get('overdue_invoices') or 0}")
    for p in (snap.get('by_payment') or [])[:6]:
        lines.append(
            f"- Pay {p.get('payment_method') or 'cash'}: "
            f"{int(p.get('count') or 0)} tx · {cur} {float(p.get('total') or 0):,.2f}"
        )
    for t in (snap.get('top_products') or [])[:5]:
        lines.append(
            f"- Top {t.get('product_name')}: qty {float(t.get('qty_sold') or 0):g} · "
            f"{cur} {float(t.get('revenue') or 0):,.2f}"
        )
    return '\n'.join(lines)


@web.route('/api/customers', methods=['GET'])
def list_customers():
    from backend.app import token_required
    @token_required
    def _inner():
        if not _user_can('customers') and not _user_can('debt') and not _user_can('sales'):
            return jsonify({'error': 'Forbidden'}), 403
        db = _get_db()
        q  = request.args.get('q', '').strip()
        if q:
            like = f'%{q}%'
            rows = db.execute(
                "SELECT c.*, COALESCE(SUM(di.balance),0) as total_outstanding, "
                "COUNT(di.id) as open_invoices, "
                "COALESCE((SELECT balance FROM customer_wallet cw WHERE cw.customer_id=c.id),0) as wallet_balance "
                "FROM customers c "
                "LEFT JOIN debt_invoices di ON c.id=di.customer_id "
                "AND di.status NOT IN ('paid','cancelled') "
                "WHERE c.is_active=1 AND (c.name LIKE ? OR c.phone LIKE ? OR c.email LIKE ?) "
                "GROUP BY c.id ORDER BY c.name LIMIT 20",
                (like, like, like)
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT c.*, COALESCE(SUM(di.balance),0) as total_outstanding, "
                "COUNT(di.id) as open_invoices, "
                "COALESCE((SELECT balance FROM customer_wallet cw WHERE cw.customer_id=c.id),0) as wallet_balance "
                "FROM customers c "
                "LEFT JOIN debt_invoices di ON c.id=di.customer_id "
                "AND di.status NOT IN ('paid','cancelled') "
                "WHERE c.is_active=1 GROUP BY c.id ORDER BY c.name"
            ).fetchall()
        # Cashiers may look up customers for sales, but hide shop-wide debt totals
        out = _trs(rows)
        if not _user_can('debt') and not _user_can('reports'):
            for row in out:
                row.pop('total_outstanding', None)
                row.pop('open_invoices', None)
                row.pop('wallet_balance', None)
        return jsonify(out)
    return _inner()


def _customer_write_denied(data, *, creating: bool):
    """403 response when the signed-in account may not write this customer (MBT-003)."""
    from desktop.utils.security import customer_write_denial
    message = customer_write_denial(getattr(g, 'current_user', None) or {}, data or {}, creating=creating)
    if message:
        return jsonify({'error': message}), 403
    return None


@web.route('/api/customers', methods=['POST'])
def create_customer():
    from backend.app import token_required
    @token_required
    def _inner():
        data = request.json or {}
        denied = _customer_write_denied(data, creating=True)
        if denied:
            return denied
        if not data.get('name', '').strip():
            return jsonify({'error': 'Name is required'}), 400
        try:
            credit_limit = finite_float(data.get('credit_limit', 0) or 0)
        except (TypeError, ValueError):
            return jsonify({'error': 'Credit limit must be a number.'}), 400
        db = _get_db()
        try:
            db.execute(
                "INSERT INTO customers (name,phone,email,address,credit_limit,notes) "
                "VALUES (?,?,?,?,?,?)",
                (data['name'].strip(), data.get('phone',''), data.get('email',''),
                 data.get('address',''), credit_limit,
                 data.get('notes',''))
            )
            db.commit()
            cid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            return jsonify({'success': True, 'customer_id': cid})
        except sqlite3.IntegrityError:
            return jsonify({'error': 'Customer already exists'}), 400
    return _inner()


@web.route('/api/customers/<int:cid>', methods=['PUT'])
def update_customer(cid):
    from backend.app import token_required
    @token_required
    def _inner():
        data = request.json or {}
        denied = _customer_write_denied(data, creating=False)
        if denied:
            return denied
        db   = _get_db()
        fields, values = [], []
        for f in ('name','phone','email','address','credit_limit','notes','is_active'):
            if f in data:
                fields.append(f"{f}=?"); values.append(data[f])
        if fields:
            values.append(cid)
            db.execute(f"UPDATE customers SET {','.join(fields)} WHERE id=?", values)
            db.commit()
        return jsonify({'success': True})
    return _inner()


# ══════════════════════════════════════════════════════════════════════════
# DEBT INVOICES API
# ══════════════════════════════════════════════════════════════════════════

def _next_inv_num(db):
    today = datetime.now().strftime('%Y%m%d')
    count = db.execute(
        "SELECT COUNT(*) FROM debt_invoices WHERE date(created_at)=date('now')"
    ).fetchone()[0]
    return f"INV-{today}-{count+1:04d}"


def _next_pay_receipt(db):
    today = datetime.now().strftime('%Y%m%d')
    count = db.execute(
        "SELECT COUNT(*) FROM debt_payments WHERE date(created_at)=date('now')"
    ).fetchone()[0]
    return f"PAY-{today}-{count+1:04d}"


@web.route('/api/debt/summary', methods=['GET'])
def debt_summary():
    from backend.app import token_required
    @token_required
    def _inner():
        own = _perm('debt.view_own') and not _perm('debt.view')
        if not _perm('debt.view') and not own:
            return jsonify({'error': 'Forbidden'}), 403
        db    = _get_db()
        today = str(date.today())
        scope = " AND cashier_id=?" if own else ""
        scope_params = (g.current_user.get('id'),) if own else ()
        out   = _tr(db.execute(
            "SELECT COALESCE(SUM(balance),0) as total, COUNT(*) as count FROM debt_invoices "
            "WHERE status NOT IN ('paid','cancelled','written_off')" + scope, scope_params
        ).fetchone())
        over  = _tr(db.execute(
            "SELECT COALESCE(SUM(balance),0) as total, COUNT(*) as count FROM debt_invoices "
            "WHERE status NOT IN ('paid','cancelled','written_off') AND due_date IS NOT NULL AND due_date < date('now')"
            + scope, scope_params
        ).fetchone())
        col   = _tr(db.execute(
            "SELECT COALESCE(SUM(amount),0) as total, COUNT(*) as count FROM debt_payments "
            "WHERE date(created_at)=? AND COALESCE(reversed,0)=0" + scope, (today,) + scope_params
        ).fetchone())
        debtors = _trs(db.execute(
            "SELECT customer_name, COALESCE(SUM(balance),0) as total_balance FROM debt_invoices "
            "WHERE status NOT IN ('paid','cancelled','written_off')" + scope
            + " GROUP BY customer_id ORDER BY total_balance DESC LIMIT 5",
            scope_params,
        ).fetchall())
        cust_count = db.execute(
            "SELECT COUNT(DISTINCT customer_id) FROM debt_invoices "
            "WHERE status NOT IN ('paid','cancelled','written_off')" + scope, scope_params
        ).fetchone()[0]
        return jsonify({'outstanding': out, 'overdue': over, 'today_collected': col, 'top_debtors': debtors, 'customers_with_debt': cust_count})
    return _inner()


@web.route('/api/debt/invoices', methods=['GET'])
def list_debt_invoices():
    from backend.app import token_required
    @token_required
    def _inner():
        own = _perm('debt.view_own') and not _perm('debt.view')
        if not _perm('debt.view') and not own:
            return jsonify({'error': 'Forbidden'}), 403
        db     = _get_db()
        status = request.args.get('status','')
        start  = request.args.get('start','')
        end    = request.args.get('end','')
        clauses, params = [], []
        if status:
            if status == 'overdue':
                clauses.append("di.status NOT IN ('paid','cancelled') AND di.due_date IS NOT NULL AND di.due_date < date('now')")
            else:
                clauses.append("di.status=?"); params.append(status)
        if start: clauses.append("date(di.created_at)>=?"); params.append(start)
        if end:   clauses.append("date(di.created_at)<=?"); params.append(end)
        if own:
            clauses.append("di.cashier_id=?")
            params.append(g.current_user.get('id'))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = db.execute(
            f"SELECT di.*, c.phone as c_phone, s.sale_date FROM debt_invoices di "
            f"JOIN customers c ON di.customer_id=c.id "
            f"LEFT JOIN sales s ON s.id=di.sale_id "
            f"{where} ORDER BY di.created_at DESC", params
        ).fetchall()
        return jsonify(_trs(rows))
    return _inner()


@web.route('/api/debt/invoices', methods=['POST'])
def create_debt_invoice():
    from backend.app import token_required
    @token_required
    def _inner():
        if not _perm('debt.create'):
            return jsonify({'error': 'Forbidden'}), 403
        data = request.json or {}
        user = g.current_user or {}
        from desktop.utils.api_client import APIClient
        api = APIClient()
        api._role = (user.get('role') or '').lower()
        api._user_id = user.get('id')
        api._username = user.get('username') or user.get('full_name') or 'web'
        result = api.create_debt_invoice(data)
        if result.get('error'):
            return jsonify(result), 400
        return jsonify(result)
    return _inner()


@web.route('/api/debt/invoices/<int:inv_id>/pay', methods=['POST'])
def pay_debt_invoice(inv_id):
    from backend.app import token_required
    @token_required
    def _inner():
        if not _perm('debt.collect'):
            return jsonify({'error': 'Forbidden'}), 403
        data = request.json or {}
        db = _get_db()
        inv = _tr(db.execute("SELECT cashier_id FROM debt_invoices WHERE id=?", (inv_id,)).fetchone())
        if not inv:
            return jsonify({'error': 'Invoice not found'}), 404
        if _perm('debt.view_own') and not _perm('debt.view'):
            if int(inv.get('cashier_id') or 0) != int(g.current_user.get('id') or 0):
                return jsonify({'error': 'Forbidden'}), 403
        user = g.current_user or {}
        from desktop.utils.api_client import APIClient
        api = APIClient()
        api._role = (user.get('role') or '').lower()
        api._user_id = user.get('id')
        api._username = user.get('username') or user.get('full_name') or 'web'
        result = api.record_debt_payment(
            inv_id,
            data.get('amount') or 0,
            str(data.get('payment_method') or 'cash'),
            str(data.get('notes') or ''),
            str(data.get('payment_reference') or ''),
            payment_date=str(data.get('payment_date') or ''),
            offline=bool(data.get('offline')),
            backdate_reason=str(data.get('backdate_reason') or ''),
        )
        if result.get('pending_approval'):
            return jsonify(result), 202
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)
    return _inner()


def _debt_api():
    from desktop.utils.api_client import APIClient
    user = g.current_user or {}
    api = APIClient()
    api._role = (user.get('role') or '').lower()
    api._user_id = user.get('id')
    api._username = user.get('username') or user.get('full_name') or 'web'
    return api


@web.route('/api/debt/customers/<int:customer_id>/preview', methods=['POST'])
def preview_customer_debt_payment(customer_id):
    from backend.app import token_required
    @token_required
    def _inner():
        if not _perm('debt.collect') and not _perm('debt.view'):
            return jsonify({'error': 'Forbidden'}), 403
        data = request.json or {}
        result = _debt_api().preview_customer_payment(
            customer_id,
            data.get('amount') or 0,
            str(data.get('mode') or 'auto'),
            data.get('allocations') or [],
            data.get('methods') or [],
        )
        if result.get('error'):
            return jsonify(result), 400
        return jsonify(result)
    return _inner()


@web.route('/api/debt/customers/<int:customer_id>/collect', methods=['POST'])
def collect_customer_debt_payment(customer_id):
    from backend.app import token_required
    @token_required
    def _inner():
        if not _perm('debt.collect'):
            return jsonify({'error': 'Forbidden'}), 403
        data = request.json or {}
        result = _debt_api().collect_customer_payment(
            customer_id,
            data.get('amount') or 0,
            mode=str(data.get('mode') or 'auto'),
            allocations=data.get('allocations') or [],
            methods=data.get('methods') or [],
            notes=str(data.get('notes') or ''),
            client_token=str(data.get('client_token') or ''),
            from_credit=bool(data.get('from_credit')),
        )
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)
    return _inner()


@web.route('/api/debt/collections/<int:collection_id>/reverse', methods=['POST'])
def reverse_customer_debt_collection(collection_id):
    from backend.app import token_required
    @token_required
    def _inner():
        data = request.json or {}
        result = _debt_api().reverse_debt_collection(
            collection_id,
            str(data.get('reason') or ''),
            client_token=str(data.get('client_token') or ''),
        )
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)
    return _inner()


@web.route('/api/debt/customers/<int:customer_id>/statement', methods=['GET'])
def customer_debt_statement(customer_id):
    from backend.app import token_required
    @token_required
    def _inner():
        if not _perm('debt.view') and not _perm('debt.view_own'):
            return jsonify({'error': 'Forbidden'}), 403
        result = _debt_api().get_customer_statement(customer_id)
        if result.get('error'):
            return jsonify(result), 404
        return jsonify(result)
    return _inner()


@web.route('/api/debt/payments', methods=['GET'])
def list_debt_payments():
    from backend.app import token_required
    @token_required
    def _inner():
        own = _perm('debt.view_own') and not _perm('debt.view')
        if not _perm('debt.view') and not own:
            return jsonify({'error': 'Forbidden'}), 403
        db    = _get_db()
        start = request.args.get('start','')
        end   = request.args.get('end','')
        clauses, params = [], []
        if own:
            # A cashier sees only invoices they raised or payments they collected.
            clauses.append("(di.cashier_id=? OR dp.cashier_id=?)")
            params.extend([g.current_user.get('id')] * 2)
        if start: clauses.append("date(dp.created_at)>=?"); params.append(start)
        if end:   clauses.append("date(dp.created_at)<=?"); params.append(end)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = db.execute(
            f"SELECT dp.*, di.invoice_number, di.receipt_number, "
            f"c.name as customer_name, c.phone "
            f"FROM debt_payments dp "
            f"JOIN debt_invoices di ON dp.invoice_id=di.id "
            f"JOIN customers c ON dp.customer_id=c.id "
            f"{where} ORDER BY dp.created_at DESC", params
        ).fetchall()
        return jsonify(_trs(rows))
    return _inner()


def stock_receipt_rows(db, limit=300):
    """Supplier deliveries stored as PURCHASE stock movements."""
    try:
        from desktop.utils.supplier_payables import ensure_schema
        ensure_schema(db)
    except Exception:
        pass
    try:
        rows = db.execute(
            """
            SELECT m.id, m.product_id, m.product_name,
                   m.qty_before, m.qty_change, m.qty_after,
                   m.reference, m.reason, m.username, m.created_at,
                   p.sku AS sku, p.barcode AS barcode, p.category AS category,
                   p.unit AS unit, p.price AS price, p.cost_price AS cost_price,
                   p.stock AS current_stock, p.min_stock AS min_stock,
                   CASE
                     WHEN m.reference LIKE 'RECEIVE_sup=%'
                     THEN CAST(substr(m.reference, 13) AS INTEGER)
                     ELSE NULL
                   END AS supplier_id
            FROM stock_movements m
            LEFT JOIN products p ON p.id = m.product_id
            WHERE m.movement_type = 'PURCHASE'
            ORDER BY m.id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    suppliers = {}
    try:
        for s in db.execute(
            "SELECT id, name, phone, notes FROM suppliers"
        ).fetchall():
            suppliers[s['id']] = dict(s)
    except sqlite3.OperationalError:
        suppliers = {}
    grouped = []
    try:
        headers = db.execute(
            """
            SELECT id, receipt_number, supplier_id, reference_note, notes,
                   grand_total, username, created_at,
                   COALESCE(status, 'posted') AS status,
                   due_date, effective_date
            FROM stock_receipts
            ORDER BY id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
        for header in headers:
            header = dict(header)
            lines = [
                dict(line) for line in db.execute(
                    """
                    SELECT l.product_id, l.product_name, l.quantity, l.unit_cost,
                           l.line_total, COALESCE(l.returned_qty,0) AS returned_qty,
                           p.sku, p.unit, p.price, p.cost_price,
                           p.stock AS current_stock,
                           m.qty_before AS old_stock, m.qty_after AS new_stock
                    FROM stock_receipt_lines l
                    LEFT JOIN products p ON p.id = l.product_id
                    LEFT JOIN stock_movements m ON m.id = l.movement_id
                    WHERE l.receipt_id=?
                    ORDER BY l.id
                    """,
                    (header['id'],),
                ).fetchall()
            ]
            supplier = suppliers.get(header.get('supplier_id')) or {}
            names = [line.get('product_name') or 'Product' for line in lines]
            grouped.append({
                'id': header['id'],
                'receipt_number': header.get('receipt_number'),
                'product_name': names[0] if len(names) == 1 else f"{len(names)} products",
                'qty_change': sum(float(line.get('quantity') or 0) for line in lines),
                'reason': header.get('reference_note') or header.get('notes') or '',
                'username': header.get('username') or '',
                'created_at': header.get('created_at'),
                'supplier_id': header.get('supplier_id'),
                'supplier_name': (supplier.get('name') or '').strip(),
                'supplier_phone': supplier.get('phone') or '',
                'supplier_notes': supplier.get('notes') or '',
                'grand_total': header.get('grand_total') or 0,
                'reference': header.get('reference_note') or '',
                'notes': header.get('notes') or '',
                'status': header.get('status') or 'posted',
                'lines': lines,
                'grouped': True,
                'due_date': header.get('due_date'),
                'effective_date': header.get('effective_date'),
            })
        from desktop.utils.supplier_payables import annotate_receipts
        grouped = annotate_receipts(db, grouped)
    except sqlite3.OperationalError:
        grouped = []
    seen = {
        str(item.get('receipt_number') or '')
        for item in grouped if item.get('receipt_number')
    }
    out = list(grouped)
    for row in rows:
        item = dict(row)
        supplier = suppliers.get(item.get('supplier_id')) or {}
        name = (supplier.get('name') or '').strip()
        reason = item.get('reason') or ''
        if not name and 'Received from Supplier:' in reason:
            rest = reason.split('Received from Supplier:', 1)[1].strip()
            name = rest.split('—', 1)[0].split(' - ', 1)[0].strip()
        item['supplier_name'] = name
        item['supplier_phone'] = supplier.get('phone') or ''
        item['supplier_notes'] = supplier.get('notes') or ''
        reference = str(item.get('reference') or '')
        receipt_no = reference.split('RCV=', 1)[1].strip() if 'RCV=' in reference else ''
        if receipt_no and receipt_no in seen:
            continue
        item['receipt_number'] = receipt_no
        out.append(item)
    return out


_RECEIPT_MONEY_FIELDS = (
    'grand_total', 'outstanding', 'amount_paid', 'subtotal', 'total_cost', 'extra_cost',
    'line_cost', 'purchase_unit_cost', 'extra_unit_cost', 'payments',
)


def _hide_receipt_cost(payload, user=None):
    """Delivery cost hidden from people without the cost right (3.1.116).

    Unit costs were removed, but a delivery total divided by its quantity is the
    buying price, so totals go too unless the person may see supplier balances.
    """
    if _sees_cost():
        return payload
    from desktop.utils.security import has_permission, redact_cost_fields
    redact_cost_fields(payload)
    if has_permission(user or getattr(g, 'current_user', None) or {}, 'supplier.view'):
        return payload

    def strip(item):
        if isinstance(item, list):
            for row in item:
                strip(row)
        elif isinstance(item, dict):
            for key in _RECEIPT_MONEY_FIELDS:
                item.pop(key, None)
            for key in ('lines', 'items', 'receipts'):
                if isinstance(item.get(key), list):
                    strip(item[key])
    strip(payload)
    return payload


@web.route('/api/cloud/analytics/stock-receipts', methods=['GET'])
def cloud_analytics_stock_receipts():
    """Supplier receipts for the owner portal. This till returns its own saved receipts."""
    from backend.app import token_required

    @token_required
    def _inner():
        org_id = (request.args.get('org_id') or '').strip()
        if org_id:
            try:
                org_id, role, can_see_finance = _analytics_authorize()
                from backend.cloud.platform_service import (
                    analytics_list_deliveries,
                    analytics_redact_payload,
                )
                payload = analytics_list_deliveries(org_id)
                return jsonify(analytics_redact_payload(
                    payload, can_see_finance=can_see_finance, role=role,
                ))
            except Exception as e:
                return _cloud_exception(e, 502)
        if 'inventory' not in _user_tabs():
            return jsonify({'error': 'Inventory access required'}), 403
        return jsonify({
            'receipts': _hide_receipt_cost(stock_receipt_rows(_get_db())),
            'source': 'till',
        })

    return _inner()


@web.route('/api/stock-receipts', methods=['GET'])
def list_stock_receipts():
    from backend.app import token_required

    @token_required
    def _inner():
        if 'inventory' not in _user_tabs():
            return jsonify({'error': 'Inventory access required'}), 403
        rows = stock_receipt_rows(_get_db())
        return jsonify(_hide_receipt_cost(rows))

    return _inner()


# ══════════════════════════════════════════════════════════════════════════
# INTERNAL CONSUMPTION
# ══════════════════════════════════════════════════════════════════════════

def _consumption_api():
    from desktop.utils.api_client import APIClient
    user = g.current_user or {}
    api = APIClient()
    api._role = (user.get('role') or '').lower()
    api._user_id = user.get('id')
    api._username = user.get('username') or user.get('full_name') or 'web'
    return api


@web.route('/api/departments', methods=['GET'])
def list_departments_http():
    from backend.app import token_required

    @token_required
    def _inner():
        if not (_perm('consumption.create') or _perm('consumption.view_report')):
            return jsonify({'error': 'Consumption access required'}), 403
        return jsonify(_consumption_api().get_departments() or [])

    return _inner()


@web.route('/api/departments', methods=['POST'])
def create_department_http():
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        result = _consumption_api().save_department(data.get('name') or '')
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)

    return _inner()


@web.route('/api/products/<int:product_id>/cost-quote', methods=['GET'])
def product_cost_quote(product_id):
    """FIFO cost of a quantity. Read only. Cost stays hidden from cashiers."""
    from backend.app import token_required

    @token_required
    def _inner():
        if not _sees_cost():
            return jsonify({'error': 'Forbidden'}), 403
        try:
            qty = finite_float(request.args.get('qty') or 0)
        except (TypeError, ValueError):
            return jsonify({'error': 'Quantity must be a number.'}), 400
        from desktop.utils.stock_layers import quote_available_cost
        return jsonify(quote_available_cost(_get_db(), int(product_id), qty))

    return _inner()


@web.route('/api/consumptions', methods=['GET'])
def list_consumptions_http():
    from backend.app import token_required

    @token_required
    def _inner():
        if not (_perm('consumption.view_report') or _perm('consumption.create')):
            return jsonify({'error': 'Consumption access required'}), 403
        filters = _report_filters()
        rows = _consumption_api().get_consumptions(
            filters['start'],
            filters['end'],
            department_id=filters['department_id'],
            reason=filters['reason'],
            include_voided=True,
        )
        return jsonify(rows or [])

    return _inner()


@web.route('/api/consumptions', methods=['POST'])
def create_consumption_http():
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        result = _consumption_api().create_consumption(data)
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)

    return _inner()


@web.route('/api/consumptions/<int:cid>', methods=['PUT'])
def edit_consumption_http(cid):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        result = _consumption_api().edit_consumption(cid, data)
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)

    return _inner()


@web.route('/api/consumptions/<int:cid>', methods=['GET'])
def get_consumption_http(cid):
    from backend.app import token_required

    @token_required
    def _inner():
        if not (_perm('consumption.create') or _perm('consumption.view_report')):
            return jsonify({'error': 'Consumption access required'}), 403
        row = _consumption_api().get_consumption(cid)
        if not row:
            return jsonify({'error': 'Consumption not found.'}), 404
        return jsonify(row)

    return _inner()


@web.route('/api/consumptions/<int:cid>/void', methods=['POST'])
def void_consumption_http(cid):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        result = _consumption_api().void_consumption(cid, data.get('reason') or '')
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)

    return _inner()


@web.route('/api/consumptions/<int:cid>/void-request', methods=['POST'])
def request_consumption_void_http(cid):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        result = _consumption_api().request_consumption_void(cid, data.get('reason') or '')
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)

    return _inner()


def _report_filters():
    def _int(name):
        raw = (request.args.get(name) or '').strip()
        return int(raw) if raw.isdigit() else None

    return {
        'start': request.args.get('start') or None,
        'end': request.args.get('end') or None,
        'department_id': _int('department_id'),
        'user_id': _int('user_id'),
        'product_id': _int('product_id'),
        'reason': (request.args.get('reason') or '').strip() or None,
    }


@web.route('/api/consumptions/report', methods=['GET'])
def consumption_report_http():
    from backend.app import token_required
    from desktop.utils.security import has_permission

    @token_required
    def _inner():
        api = _consumption_api()
        if not has_permission(g.current_user, 'consumption.view_report'):
            return jsonify({'error': 'You cannot view the consumption report.'}), 403
        filters = _report_filters()
        return jsonify(api.get_consumption_report(
            filters['start'] or str(date.today()),
            filters['end'] or str(date.today()),
            department_id=filters['department_id'],
            user_id=filters['user_id'],
            product_id=filters['product_id'],
            reason=filters['reason'],
            include_voided=True,
        ))

    return _inner()


@web.route('/api/consumptions/report/export', methods=['GET', 'POST'])
def consumption_report_export_http():
    from backend.app import token_required
    from desktop.utils.security import has_permission
    from flask import send_file

    @token_required
    def _inner():
        api = _consumption_api()
        if not has_permission(g.current_user, 'consumption.export'):
            return jsonify({'error': 'You cannot export the consumption report.'}), 403
        export_password, password_error = _take_export_password()
        if password_error:
            return password_error
        filters = _report_filters()
        start = filters['start'] or str(date.today())
        end = filters['end'] or start
        data = api.get_consumption_report(
            start, end,
            department_id=filters['department_id'],
            user_id=filters['user_id'],
            product_id=filters['product_id'],
            reason=filters['reason'],
            include_voided=True,
        )
        from backend.report_export_service import export_consumption_report
        user = g.current_user or {}
        import tempfile
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx')
        tmp.close()
        path = export_consumption_report(
            data.get('rows') or [],
            shop_name='Shop',
            start_date=start,
            end_date=end,
            generated_by=user.get('full_name') or user.get('username') or 'web',
            filters=f'Date range {start} to {end}',
            totals=data.get('totals') or {},
            output_path=tmp.name,
        )
        return _sealed_attachment(
            'xlsx', f'consumption-{start}-to-{end}.xlsx', export_password,
            path=path, report='consumption', period=f'{start} to {end}',
        )

    return _inner()


# ══════════════════════════════════════════════════════════════════════════
# STOCK ADJUSTMENT (web-accessible)
# ══════════════════════════════════════════════════════════════════════════

@web.route('/api/inventory-valuation', methods=['GET'])
def inventory_valuation_http():
    from backend.app import token_required

    @token_required
    def _inner():
        if not _sees_cost():
            return jsonify({'error': 'Inventory valuation is not available for this login.'}), 403
        from desktop.utils.stock_layers import inventory_valuation
        return jsonify(inventory_valuation(_get_db()))

    return _inner()


@web.route('/api/products/<int:pid>/history', methods=['GET'])
def product_history_http(pid):
    from backend.app import token_required

    @token_required
    def _inner():
        if 'inventory' not in _user_tabs():
            return jsonify({'error': 'Inventory access required'}), 403
        return jsonify(_inventory_api().get_product_history(int(pid)))

    return _inner()


@web.route('/api/products/<int:pid>/sell-quote', methods=['GET'])
def product_sell_quote_http(pid):
    """Prices a quantity from its batches before payment."""
    from backend.app import token_required

    @token_required
    def _inner():
        if 'sales' not in _user_tabs() and 'inventory' not in _user_tabs():
            return jsonify({'error': 'Sales access required'}), 403
        try:
            qty = finite_float(request.args.get('qty') or 0)
        except (TypeError, ValueError):
            return jsonify({'error': 'Enter a valid quantity.'}), 400
        result = _inventory_api().quote_product_sale(pid, qty)
        if result.get('error'):
            return jsonify(result), 400
        return jsonify(result)

    return _inner()


@web.route('/api/products/<int:pid>/batch-allocation', methods=['POST'])
def product_batch_allocation_http(pid):
    """Preview selling named batches instead of the oldest stock."""
    from backend.app import token_required

    @token_required
    def _inner():
        if 'sales' not in _user_tabs():
            return jsonify({'error': 'Sales access required'}), 403
        data = request.json or {}
        result = _inventory_api().quote_batch_override(
            pid, data.get('picks') or [], data.get('reason') or '',
        )
        if result.get('error'):
            status = 403 if 'cannot' in result['error'].lower() else 400
            return jsonify(result), status
        return jsonify(result)

    return _inner()


@web.route('/api/security/superadmin-pin', methods=['POST'])
def set_superadmin_pin_http():
    """The logged-in Super Admin replaces their own PIN. The PIN is not returned."""
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        result = _inventory_api().set_my_superadmin_pin(data.get('pin') or '')
        if result.get('error'):
            return jsonify(result), 400
        return jsonify({'success': True})

    return _inner()


@web.route('/api/security/authorise', methods=['POST'])
def authorise_superadmin_pin_http():
    """Check one Super Admin PIN for the action on screen. This does not run the action."""
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        result = _inventory_api().authorise_with_superadmin_pin(
            data.get('username') or '', data.get('pin') or '', data.get('action') or '',
        )
        if result.get('error'):
            status = int(result.get('status') or (429 if result.get('locked') else 403))
            return jsonify({
                'error': result['error'],
                'locked': bool(result.get('locked')),
                'executed': False,
                'verified': bool(result.get('verified')),
            }), status
        return jsonify(result)

    return _inner()


@web.route('/api/requests-centre/pending-count', methods=['GET'])
def pending_reviews_http():
    from backend.app import token_required

    @token_required
    def _inner():
        return jsonify(_inventory_api().pending_reviews())

    return _inner()


@web.route('/api/batches', methods=['GET'])
def list_batches_http():
    """Shop-wide batch list. Same records as product history."""
    from backend.app import token_required

    @token_required
    def _inner():
        if 'inventory' not in _user_tabs():
            return jsonify({'error': 'Inventory access required'}), 403
        return jsonify(_inventory_api().list_batches(request.args.get('q') or ''))

    return _inner()


@web.route('/api/cost-layers/<int:layer_id>/sell-price', methods=['POST'])
def set_batch_sell_price_http(layer_id):
    """Same batch selling-price change the till history screen uses."""
    from backend.app import token_required

    @token_required
    def _inner():
        if 'inventory' not in _user_tabs():
            return jsonify({'error': 'Inventory access required'}), 403
        data = request.json or {}
        if 'sell_price' not in data:
            return jsonify({'error': 'Enter a selling price, or leave it blank to use the normal product price.'}), 400
        result = _inventory_api().set_batch_selling_price(layer_id, data.get('sell_price'))
        if result.get('error'):
            status = 403 if 'cannot' in result['error'].lower() else 400
            return jsonify(result), status
        return jsonify(result)

    return _inner()


@web.route('/api/products/<int:pid>/adjust', methods=['POST'])
def adjust_stock(pid):
    """Same adjustment rules as the till. This route does not write stock itself."""
    from backend.app import token_required
    @token_required
    def _inner():
        if 'inventory' not in _user_tabs():
            return jsonify({'error': 'Inventory access required'}), 403
        data = request.json or {}
        result = _inventory_api().adjust_stock(
            pid,
            data.get('new_qty', 0),
            str(data.get('reason') or ''),
            pin=data.get('pin') or None,
            pin_username=data.get('pin_username') or '',
            expected_stock=data.get('expected_stock'),
            idempotency_key=str(data.get('client_token') or ''),
            business_date=str(data.get('business_date') or ''),
            offline=bool(data.get('offline')),
            backdate_reason=str(data.get('backdate_reason') or ''),
        )
        if result.get('pending_approval'):
            return jsonify(result), 202
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code
    return _inner()


def _web_superadmin_pin(db, data):
    """A signed-in Super Admin is already authorized. Other roles are refused."""
    if (g.current_user or {}).get('role') != 'superadmin':
        return jsonify({'error': 'Super-Admin access required'}), 403
    from desktop.utils.api_client import _audit
    _audit(
        (g.current_user or {}).get('id'),
        (g.current_user or {}).get('username'),
        'SUPERADMIN_SESSION_AUTH', 'security',
        'pin_skipped=session',
    )
    return None


@web.route('/api/suppliers', methods=['GET'])
def list_suppliers_http():
    from backend.app import token_required

    @token_required
    def _inner():
        if 'inventory' not in _user_tabs():
            return jsonify({'error': 'Inventory access required'}), 403
        from desktop.utils.api_client import APIClient
        return jsonify(APIClient().get_suppliers() or [])

    return _inner()


@web.route('/api/suppliers', methods=['POST'])
def create_supplier_http():
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        user = g.current_user or {}
        role = (user.get('role') or '').lower()
        if role not in ('cashier', 'manager', 'admin', 'superadmin'):
            return jsonify({'error': 'You cannot add a supplier.'}), 403
        from desktop.utils.api_client import APIClient
        api = APIClient()
        api._role = role
        api._user_id = user.get('id')
        api._username = user.get('username') or user.get('full_name') or 'web'
        result = api.create_supplier({
            'name': data.get('name') or '',
            'phone': data.get('phone') or '',
            'email': data.get('email') or '',
            'address': data.get('address') or '',
            'contact_name': data.get('contact_name') or '',
            'tax_pin': data.get('tax_pin') or '',
            'notes': data.get('notes') or '',
        })
        if result.get('error'):
            return jsonify(result), 400
        return jsonify(result)

    return _inner()


@web.route('/api/suppliers/<int:sid>', methods=['PUT'])
def update_supplier_http(sid):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        user = g.current_user or {}
        from desktop.utils.security import has_permission
        if not has_permission(user, 'supplier.manage'):
            return jsonify({'error': 'You cannot edit a supplier.'}), 403
        from desktop.utils.api_client import APIClient
        api = APIClient()
        api._role = (user.get('role') or '').lower()
        api._user_id = user.get('id')
        api._username = user.get('username') or user.get('full_name') or 'web'
        result = api.update_supplier(int(sid), {
            'name': data.get('name'),
            'phone': data.get('phone'),
            'notes': data.get('notes'),
        } if any(key in data for key in ('name', 'phone', 'notes')) else data)
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)

    return _inner()


@web.route('/api/products/<int:pid>/receive', methods=['POST'])
def receive_stock_http(pid):
    """Receive a supplier delivery. Same movement the till writes."""
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        user = g.current_user or {}
        role = (user.get('role') or '').lower()
        from desktop.utils.security import has_permission
        if 'inventory' not in _user_tabs(user):
            return jsonify({'error': 'Inventory access required'}), 403
        if not has_permission(user, 'inventory.receive'):
            return jsonify({'error': 'You cannot receive supplier stock.'}), 403
        try:
            raw_qty = data.get('quantity') if data.get('quantity') is not None else data.get('qty')
            if raw_qty in (None, ''):
                raise ValueError('quantity required')
            qty = finite_float(raw_qty)
        except (TypeError, ValueError):
            return jsonify({'error': 'Enter the quantity received'}), 400
        supplier_id = data.get('supplier_id')
        try:
            supplier_id = int(supplier_id) if supplier_id not in (None, '', 0, '0') else None
        except (TypeError, ValueError):
            return jsonify({'error': 'Select a supplier'}), 400
        unit_raw = data.get('unit_cost', data.get('cost_price'))
        try:
            unit_cost = None if unit_raw in (None, '') else finite_float(unit_raw)
        except (TypeError, ValueError):
            return jsonify({'error': 'Enter a valid unit cost'}), 400
        from desktop.utils.api_client import APIClient
        api = APIClient()
        api._role = role
        api._user_id = user.get('id')
        api._username = user.get('username') or user.get('full_name') or 'web'
        result = api.receive_stock(
            int(pid), qty,
            supplier_id=supplier_id,
            notes=str(data.get('notes') or '').strip(),
            unit_cost=unit_cost,
            client_token=str(data.get('client_token') or '').strip(),
        )
        if result.get('error'):
            return jsonify(result), 400
        return jsonify(result)

    return _inner()


@web.route('/api/sales/<int:sale_id>/return', methods=['POST'])
def return_sale_http(sale_id):
    """Return sale lines through the same rules the till uses."""
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        user = g.current_user or {}
        role = (user.get('role') or '').lower()
        from desktop.utils.api_client import APIClient
        api = APIClient()
        api._role = role
        api._user_id = user.get('id')
        api._username = user.get('username') or user.get('full_name') or 'web'
        result = api.return_sale(
            int(sale_id),
            data.get('items') or [],
            str(data.get('reason') or ''),
            refund_method=str(data.get('refund_method') or 'cash'),
            client_token=str(data.get('client_token') or ''),
            business_date=str(data.get('business_date') or ''),
            offline=bool(data.get('offline')),
            backdate_reason=str(data.get('backdate_reason') or ''),
            pin=str(data.get('pin') or ''),
            pin_username=str(data.get('pin_username') or ''),
            condition=str(data.get('condition') or 'sellable'),
        )
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)

    return _inner()


@web.route('/api/debts/<int:invoice_id>/resolution', methods=['GET'])
def debt_resolution_preview_http(invoice_id):
    from backend.app import token_required

    @token_required
    def _inner():
        from desktop.utils.api_client import APIClient
        user = g.current_user or {}
        api = APIClient()
        api._role = (user.get('role') or '').lower()
        api._user_id = user.get('id')
        api._username = user.get('username') or 'web'
        result = api.debt_resolution_preview(int(invoice_id))
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)

    return _inner()


@web.route('/api/debts/<int:invoice_id>/cancel-sale', methods=['POST'])
def cancel_sale_resolve_debt_http(invoice_id):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        from desktop.utils.api_client import APIClient
        user = g.current_user or {}
        api = APIClient()
        api._role = (user.get('role') or '').lower()
        api._user_id = user.get('id')
        api._username = user.get('username') or 'web'
        restore = data.get('restore')
        result = api.cancel_sale_resolve_debt(
            int(invoice_id),
            str(data.get('reason') or ''),
            refund_status=str(data.get('refund_status') or 'none'),
            refund_method=str(data.get('refund_method') or ''),
            refund_reference=str(data.get('refund_reference') or ''),
            refund_amount=data.get('refund_amount'),
            restore=restore if isinstance(restore, list) else None,
            client_token=str(data.get('client_token') or ''),
        )
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)

    return _inner()


@web.route('/api/debt-payments/<int:payment_id>/reverse', methods=['POST'])
def reverse_debt_payment_http(payment_id):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        from desktop.utils.api_client import APIClient
        user = g.current_user or {}
        api = APIClient()
        api._role = (user.get('role') or '').lower()
        api._user_id = user.get('id')
        api._username = user.get('username') or 'web'
        result = api.reverse_debt_payment(
            int(payment_id),
            str(data.get('reason') or ''),
            money_outcome=str(data.get('money_outcome') or 'never_received'),
            client_token=str(data.get('client_token') or ''),
        )
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)

    return _inner()


@web.route('/api/debt-payments/<int:payment_id>/reallocate', methods=['POST'])
def reallocate_debt_payment_http(payment_id):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        from desktop.utils.api_client import APIClient
        user = g.current_user or {}
        api = APIClient()
        api._role = (user.get('role') or '').lower()
        api._user_id = user.get('id')
        api._username = user.get('username') or 'web'
        result = api.reallocate_debt_payment(
            int(payment_id),
            int(data.get('target_invoice_id') or 0),
            str(data.get('reason') or ''),
            client_token=str(data.get('client_token') or ''),
        )
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)

    return _inner()


@web.route('/api/debts/<int:invoice_id>/write-off', methods=['POST'])
def write_off_debt_http(invoice_id):
    """Write off a debt. No cash receipt is created."""
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        user = g.current_user or {}
        role = (user.get('role') or '').lower()
        from desktop.utils.api_client import APIClient
        api = APIClient()
        api._role = role
        api._user_id = user.get('id')
        api._username = user.get('username') or user.get('full_name') or 'web'
        result = api.write_off_debt(
            int(invoice_id),
            data.get('amount'),
            str(data.get('reason') or ''),
            pin=str(data.get('pin') or ''),
            client_token=str(data.get('client_token') or ''),
        )
        if result.get('error'):
            return jsonify(result), int(result.get('status') or 400)
        return jsonify(result)

    return _inner()


@web.route('/api/stock-receipts', methods=['POST'])
def create_stock_receipt():
    """Save one supplier delivery with every product line. No extra PIN."""
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        user = g.current_user or {}
        from desktop.utils.security import has_permission
        if 'inventory' not in _user_tabs(user):
            return jsonify({'error': 'Inventory access required'}), 403
        if not has_permission(user, 'inventory.receive'):
            return jsonify({'error': 'You cannot receive supplier stock.'}), 403
        from desktop.utils.api_client import APIClient
        api = APIClient()
        api._role = (user.get('role') or '').lower()
        api._user_id = user.get('id')
        api._username = user.get('username') or user.get('full_name') or 'web'
        result = api.receive_delivery(
            data.get('supplier_id'),
            data.get('lines') or [],
            reference=str(data.get('reference') or ''),
            notes=str(data.get('notes') or ''),
            client_token=str(data.get('client_token') or ''),
            payment_amount=data.get('payment_amount') or 0,
            payment_method=str(data.get('payment_method') or ''),
            payment_reference=str(data.get('payment_reference') or ''),
            due_date=str(data.get('due_date') or ''),
            effective_date=str(data.get('effective_date') or ''),
            delivery_extra=data.get('delivery_extra'),
            offline=bool(data.get('offline')),
            backdate_reason=str(data.get('backdate_reason') or ''),
        )
        if result.get('pending_approval'):
            return jsonify(result), 202
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/stock-receipts/<int:rid>/reverse', methods=['POST'])
def reverse_stock_receipt_http(rid):
    """Reverse one supplier delivery once. Stock moves back by the received quantities."""
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        api = _inventory_api()
        result = api.reverse_stock_receipt(
            int(rid),
            reason=str(data.get('reason') or ''),
            pin=str(data.get('pin') or ''),
            client_token=str(data.get('client_token') or ''),
        )
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/stock-receipts/<int:rid>/lines/<int:pid>', methods=['POST'])
def correct_stock_receipt_line_http(rid, pid):
    """Correct one line. Stock changes by the difference, not the full quantity."""
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        api = _inventory_api()
        result = api.correct_stock_receipt_line(
            int(rid), int(pid), data.get('quantity'),
            unit_cost=data.get('unit_cost'),
            pin=str(data.get('pin') or ''),
            reason=str(data.get('reason') or ''),
        )
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/stock-receipts/<int:rid>/document', methods=['GET'])
def stock_receipt_document_http(rid):
    """Goods-received note text. Printing does not post stock again."""
    from backend.app import token_required

    @token_required
    def _inner():
        if not _user_can('inventory'):
            return jsonify({'error': 'Inventory access required'}), 403
        api = _inventory_api()
        receipt = api.get_stock_receipt(int(rid))
        if receipt.get('error'):
            return jsonify(receipt), int(receipt.get('status') or 404)
        from desktop.utils.security import sees_product_cost
        show_cost = sees_product_cost(g.current_user or {})
        from printing.sheet import goods_received_lines
        text = "\n".join(goods_received_lines(receipt, 48, show_cost=show_cost))
        return jsonify({
            'receipt_id': receipt.get('id'),
            'receipt_number': receipt.get('receipt_number'),
            'text': text,
        })

    return _inner()


@web.route('/api/stock-receipts/<int:rid>', methods=['GET'])
def get_stock_receipt_http(rid):
    from backend.app import token_required

    @token_required
    def _inner():
        # 3.1.116: this had no access check, so any login could read a delivery.
        user = g.current_user or {}
        from desktop.utils.security import has_permission
        if 'inventory' not in _user_tabs(user) and not has_permission(user, 'supplier.view'):
            return jsonify({'error': 'Inventory access required'}), 403
        api = _inventory_api()
        result = api.get_stock_receipt(int(rid))
        code = 200 if not result.get('error') else int(result.get('status') or 404)
        if not result.get('error'):
            _hide_receipt_cost(result, user)
        return jsonify(result), code

    return _inner()


@web.route('/api/supplier-payables', methods=['GET'])
def supplier_payables_http():
    from backend.app import token_required

    @token_required
    def _inner():
        user = g.current_user or {}
        from desktop.utils.security import has_permission
        if not has_permission(user, 'supplier.view'):
            return jsonify({'error': 'Supplier balances are not available for this login.'}), 403
        api = _inventory_api()
        return jsonify(api.supplier_payable_summary(
            request.args.get('start') or '',
            request.args.get('end') or '',
        ))

    return _inner()


@web.route('/api/supplier-payments', methods=['POST'])
def supplier_payment_http():
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        api = _inventory_api()
        result = api.record_supplier_payment(
            data.get('supplier_id'),
            data.get('amount'),
            method=str(data.get('method') or 'cash'),
            reference=str(data.get('reference') or ''),
            notes=str(data.get('notes') or ''),
            mode=str(data.get('mode') or 'oldest'),
            allocations=data.get('allocations') or [],
            client_token=str(data.get('client_token') or ''),
            paid_at=str(data.get('paid_at') or ''),
            offline=bool(data.get('offline')),
            backdate_reason=str(data.get('backdate_reason') or ''),
            allow_overpay=bool(data.get('allow_overpay') or data.get('confirm_overpay')),
        )
        if result.get('pending_approval'):
            return jsonify(result), 202
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/suppliers/<int:sid>/statement', methods=['GET'])
def supplier_statement_http(sid):
    from backend.app import token_required

    @token_required
    def _inner():
        user = g.current_user or {}
        from desktop.utils.security import has_permission
        if not has_permission(user, 'supplier.view'):
            return jsonify({'error': 'Supplier balances are not available for this login.'}), 403
        api = _inventory_api()
        result = api.supplier_statement(int(sid))
        code = 200 if not result.get('error') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/stock-receipts/<int:rid>/backdate', methods=['POST'])
def backdate_stock_receipt_http(rid):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        api = _inventory_api()
        result = api.backdate_stock_receipt(
            int(rid), str(data.get('effective_date') or ''), str(data.get('reason') or ''),
        )
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/stock-receipts/<int:rid>/header', methods=['POST'])
def update_stock_receipt_header_http(rid):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        api = _inventory_api()
        result = api.update_stock_receipt_header(
            int(rid),
            reference=data.get('reference') if 'reference' in data else None,
            notes=data.get('notes') if 'notes' in data else None,
            due_date=data.get('due_date') if 'due_date' in data else None,
        )
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/stock-receipts/<int:rid>/requests', methods=['POST'])
def request_delivery_action_http(rid):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        api = _inventory_api()
        result = api.request_delivery_action(
            int(rid), str(data.get('kind') or ''), str(data.get('reason') or ''),
            str(data.get('requested_date') or ''),
        )
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/supplier-delivery-requests', methods=['GET'])
def list_delivery_requests_http():
    from backend.app import token_required

    @token_required
    def _inner():
        api = _inventory_api()
        return jsonify(api.list_delivery_requests(request.args.get('status') or 'pending'))

    return _inner()


@web.route('/api/supplier-delivery-requests/<int:request_id>', methods=['POST'])
def review_delivery_request_http(request_id):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        api = _inventory_api()
        result = api.review_delivery_request(
            int(request_id), str(data.get('decision') or ''),
            str(data.get('note') or ''), str(data.get('pin') or ''),
        )
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/stock-receipts/<int:rid>/lines/<int:pid>/return', methods=['POST'])
def return_receipt_line_http(rid, pid):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        api = _inventory_api()
        result = api.return_receipt_line(
            int(rid), int(pid), data.get('quantity'),
            reason=str(data.get('reason') or ''),
            pin=str(data.get('pin') or ''),
            client_token=str(data.get('client_token') or ''),
            business_date=str(data.get('business_date') or ''),
            offline=bool(data.get('offline')),
            backdate_reason=str(data.get('backdate_reason') or ''),
        )
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


def _inventory_api():
    from desktop.utils.api_client import APIClient
    user = g.current_user or {}
    api = APIClient()
    api._role = (user.get('role') or '').lower()
    api._user_id = user.get('id')
    api._username = user.get('username') or user.get('full_name') or 'web'
    # 3.1.116: delivery void/return send a Super Admin PIN; each Super Admin has
    # their own, so whose PIN it is comes with it (as on receipts and requests).
    try:
        body = request.get_json(silent=True) if request.method == 'POST' else None
        if isinstance(body, dict) and body.get('pin_username'):
            api._authoriser_username = str(body.get('pin_username') or '').strip()
    except Exception:
        pass
    return api


def _receipts_tab_allowed(user) -> bool:
    """Receipts opens only when that tab is saved on the account. Super Admin keeps it."""
    return 'receipts' in _user_tabs(user)


@web.route('/api/receipts', methods=['GET'])
def list_receipts_http():
    from backend.app import token_required

    @token_required
    def _inner():
        from backend.receipts_centre import list_receipts
        user = g.current_user or {}
        if not _receipts_tab_allowed(user):
            return jsonify({'error': 'You cannot open receipts.'}), 403
        role = (user.get('role') or '').lower()
        try:
            limit = int(request.args.get('limit') or 50)
            offset = int(request.args.get('offset') or 0)
        except (TypeError, ValueError):
            return jsonify({'error': 'Page size is not a number.'}), 400
        data = list_receipts(
            _get_db(),
            can_sales=_user_can('sales', user),
            can_consumption=role in ('manager', 'admin', 'superadmin') or _user_can('consumption', user),
            can_inventory=role in ('manager', 'admin', 'superadmin'),
            can_adjustments=_user_can('inventory', user) or _user_can('sales', user),
            can_debt=_user_can('debt', user),
            can_finance=role in ('manager', 'admin', 'superadmin') or _user_can('reports', user),
            can_approvals=_user_can('sales', user),
            username=user.get('username') or '',
            kind=request.args.get('type') or request.args.get('kind') or '',
            status=request.args.get('status') or '',
            query=request.args.get('q') or '',
            start=request.args.get('start') or '',
            end=request.args.get('end') or '',
            limit=limit,
            offset=offset,
        )
        return jsonify(data)

    return _inner()


@web.route('/api/receipts/<kind>/<int:record_id>', methods=['GET'])
def receipt_detail_http(kind, record_id):
    from backend.app import token_required

    @token_required
    def _inner():
        from backend.receipts_centre import receipt_detail
        user = g.current_user or {}
        if not _receipts_tab_allowed(user):
            return jsonify({'error': 'You cannot open receipts.'}), 403
        role = (user.get('role') or '').lower()
        gates = {
            'sale': _user_can('sales', user),
            'consumption': role in ('manager', 'admin', 'superadmin'),
            'supplier': role in ('manager', 'admin', 'superadmin'),
            'debt_payment': _user_can('debt', user) or _user_can('sales', user),
            'expense': role in ('manager', 'admin', 'superadmin'),
            'supplier_payment': role in ('manager', 'admin', 'superadmin') or _user_can('reports', user),
            'stock_adjustment': _user_can('sales', user) or role in ('manager', 'admin', 'superadmin'),
            'approval': _user_can('sales', user),
        }
        if not gates.get((kind or '').lower()):
            return jsonify({'error': 'You cannot open this receipt.'}), 403
        detail = receipt_detail(
            _get_db(), kind, record_id,
            show_cost=role in ('admin', 'superadmin', 'manager'),
        )
        if not detail:
            return jsonify({'error': 'Receipt not found.'}), 404
        return jsonify(detail)

    return _inner()


@web.route('/api/receipts/<kind>/<int:record_id>/restore', methods=['POST'])
def restore_receipt_http(kind, record_id):
    from backend.app import token_required

    @token_required
    def _inner():
        user = g.current_user or {}
        role = (user.get('role') or '').lower()
        if role != 'superadmin':
            return jsonify({'error': 'Only a signed-in Super Admin can restore a receipt.'}), 403
        data = request.json or {}
        reason = (data.get('reason') or '').strip()
        from desktop.utils.api_client import APIClient
        client = APIClient()
        client._role = role
        client._user_id = user.get('id')
        client._username = user.get('username') or user.get('full_name') or ''
        kind_name = (kind or '').lower()
        if kind_name == 'sale':
            result = client.unvoid_sale(record_id, reason)
        elif kind_name == 'consumption':
            result = client.unvoid_consumption(record_id, reason)
        else:
            return jsonify({
                'error': (
                    'This receipt type cannot be voided, so there is no restoration. '
                    'Supplier deliveries, expenses, debt repayments, and stock adjustments '
                    'keep their original records.'
                ),
            }), 409
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/products/<int:pid>/image', methods=['POST'])
def upload_product_image(pid):
    from backend.app import token_required

    @token_required
    def _inner():
        user = g.current_user or {}
        role = (user.get('role') or '').lower()
        from desktop.utils.security import has_permission
        known = ('cashier', 'viewer', 'manager', 'admin', 'superadmin')
        if role not in known or not has_permission(user, 'inventory.edit_info'):
            return jsonify({'error': 'You cannot change a product photograph.'}), 403
        from desktop.utils.product_photo import MAX_IMAGE_BYTES
        from desktop.utils.api_client import APIClient
        upload = request.files.get('image')
        if not upload or not upload.filename:
            return jsonify({'error': 'Choose a photograph.'}), 400
        data = upload.read(MAX_IMAGE_BYTES + 1)
        client = APIClient()
        client._role = role
        client._user_id = user.get('id')
        client._username = user.get('username') or user.get('full_name') or ''
        result = client.save_product_image_bytes(pid, data, upload_name=upload.filename)
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/products/<int:pid>/image', methods=['DELETE'])
def clear_product_image_http(pid):
    from backend.app import token_required

    @token_required
    def _inner():
        user = g.current_user or {}
        from desktop.utils.api_client import APIClient
        client = APIClient()
        client._role = (user.get('role') or '').lower()
        client._user_id = user.get('id')
        client._username = user.get('username') or user.get('full_name') or ''
        result = client.clear_product_image(pid)
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/stock-adjustment-requests', methods=['GET', 'POST'])
def stock_adjustment_requests():
    """Cashiers ask for a stock change. The request does not change stock."""
    from backend.app import token_required

    @token_required
    def _inner():
        api = _inventory_api()
        if request.method == 'GET':
            if api._role not in ('cashier', 'manager', 'admin', 'superadmin'):
                return jsonify({'error': 'You cannot view adjustment requests.'}), 403
            status = (request.args.get('status') or '').strip()
            return jsonify(api.list_stock_adjustment_requests(status))
        if api._role not in ('cashier', 'manager', 'admin', 'superadmin'):
            return jsonify({'error': 'You cannot request a stock adjustment.'}), 403
        data = request.json or {}
        result = api.request_stock_adjustment(
            data.get('product_id'), data.get('requested_qty'), data.get('reason') or '',
        )
        code = 200 if result.get('success') else 400
        return jsonify(result), code

    return _inner()


@web.route('/api/stocktakes', methods=['GET', 'POST'])
def stocktakes_http():
    from backend.app import token_required

    @token_required
    def _inner():
        api = _inventory_api()
        if request.method == 'GET':
            result = api.list_stocktakes()
            code = 200 if 'stocktakes' in result else int(result.get('status') or 400)
            return jsonify(result), code
        result = api.start_stocktake((request.json or {}).get('name') or '')
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/stocktakes/<int:stocktake_id>', methods=['GET'])
def stocktake_detail_http(stocktake_id):
    from backend.app import token_required

    @token_required
    def _inner():
        result = _inventory_api().get_stocktake(stocktake_id)
        code = 200 if result.get('id') else int(result.get('status') or 404)
        return jsonify(result), code

    return _inner()


@web.route('/api/stocktakes/<int:stocktake_id>/counts', methods=['POST'])
def stocktake_count_http(stocktake_id):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        result = _inventory_api().record_stocktake_count(
            stocktake_id, data.get('product_id'), data.get('counted_qty'),
        )
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/stocktakes/<int:stocktake_id>/apply', methods=['POST'])
def stocktake_apply_http(stocktake_id):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        result = _inventory_api().apply_stocktake(
            stocktake_id, str(data.get('business_date') or ''),
            backdate_reason=str(data.get('backdate_reason') or ''),
        )
        code = 200 if result.get('success') else int(result.get('status') or 400)
        return jsonify(result), code

    return _inner()


@web.route('/api/sync/status', methods=['GET'])
def sync_status_http():
    from backend.app import token_required

    @token_required
    def _inner():
        return jsonify(_inventory_api().sync_status())

    return _inner()


@web.route('/api/stock-adjustment-requests/<int:request_id>/review', methods=['POST'])
def review_stock_adjustment_request(request_id):
    from backend.app import token_required

    @token_required
    def _inner():
        api = _inventory_api()
        data = request.json or {}
        result = api.review_stock_adjustment(
            request_id, data.get('decision') or '', data.get('note') or '',
            pin=str(data.get('pin') or ''),
        )
        code = 200 if result.get('success') else 400
        if 'Super-Admin' in (result.get('error') or ''):
            code = 403
        return jsonify(result), code

    return _inner()


# ══════════════════════════════════════════════════════════════════════════
# HTML DAILY REPORT (trading-bot style — standalone shareable file)
# ══════════════════════════════════════════════════════════════════════════

@web.route('/api/reports/html', methods=['GET'])
def html_report():
    from backend.app import token_required
    @token_required
    def _inner():
        from flask import Response
        import json as _json
        if not _perm('reports.view_all'):
            return jsonify({'error': 'Forbidden'}), 403

        rdate = request.args.get('date', str(date.today()))
        try:
            # MBT-014: the date is echoed into the report; accept real dates only.
            rdate = date.fromisoformat(str(rdate).strip()).isoformat()
        except ValueError:
            return jsonify({'error': 'date must be YYYY-MM-DD'}), 400
        db    = _get_db()

        # ── Gather data ────────────────────────────────────────────────────
        summary = _tr(db.execute(
            "SELECT COUNT(*) as cnt, COALESCE(SUM(total),0) as rev, "
            "COALESCE(SUM(discount),0) as disc, COALESCE(SUM(tax),0) as tax "
            f"FROM sales WHERE {_sale_business_day()}=? AND status='completed'",
            (rdate,)).fetchone()) or {}

        # Top products
        top = _trs(db.execute(
            "SELECT si.product_name, SUM(si.quantity) as qty, "
            "SUM(si.total) as revenue "
            "FROM sale_items si JOIN sales s ON si.sale_id=s.id "
            f"WHERE {_sale_business_day('s')}=? AND s.status='completed' "
            "GROUP BY si.product_name ORDER BY revenue DESC LIMIT 10",
            (rdate,)).fetchall())

        # Payment breakdown
        by_pay = _trs(db.execute(
            "SELECT payment_method, COUNT(*) as cnt, SUM(total) as rev "
            "FROM sales WHERE date(created_at)=? AND status='completed' "
            "GROUP BY payment_method ORDER BY rev DESC",
            (rdate,)).fetchall())

        # Hourly sales
        hourly = _trs(db.execute(
            "SELECT strftime('%H',created_at) as hr, COUNT(*) as cnt, SUM(total) as rev "
            "FROM sales WHERE date(created_at)=? AND status='completed' "
            "GROUP BY hr ORDER BY hr",
            (rdate,)).fetchall())

        # Low stock
        low_stock = _trs(db.execute(
            "SELECT name, stock, min_stock, unit FROM products "
            "WHERE stock>0 AND COALESCE(min_stock,0)>0 AND stock<=min_stock AND is_active=1 "
            "ORDER BY stock ASC LIMIT 10"
        ).fetchall())

        # Settings
        cfg_rows = db.execute(
            "SELECT key, value FROM system_settings WHERE key IN "
            "('shop_name','currency_symbol','shop_phone','shop_address')"
        ).fetchall()
        cfg = {r['key']: r['value'] for r in cfg_rows}
        db.close()

        shop     = cfg.get('shop_name', 'MBT POS')
        currency = cfg.get('currency_symbol', 'KES')
        phone    = cfg.get('shop_phone', '')
        address  = cfg.get('shop_address', '')

        # ── Build HTML ─────────────────────────────────────────────────────
        import secrets as _secrets
        from html import escape as _esc

        def _js(value) -> str:
            """JSON safe inside <script>: no '</script>', '<!--' or line-separator breakouts."""
            return (_json.dumps(value)
                    .replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
                    .replace('\u2028', '\\u2028').replace('\u2029', '\\u2029'))

        nonce       = _secrets.token_urlsafe(16)
        top_json    = _js(top)
        hourly_json = _js(hourly)
        pay_json    = _js(by_pay)
        currency_js = _js(str(currency))
        # Every database-sourced string is HTML-escaped before it reaches markup.
        shop_h, rdate_h = _esc(str(shop)), _esc(str(rdate))
        address_h, phone_h = _esc(str(address)), _esc(str(phone))
        currency_h = _esc(str(currency))

        rev   = float(summary.get('rev', 0))
        cnt   = int(summary.get('cnt', 0))
        disc  = float(summary.get('disc', 0))
        tax   = float(summary.get('tax', 0))
        avg   = round(rev / cnt, 2) if cnt > 0 else 0

        low_rows = ''.join(
            f'<tr><td>{_esc(str(r["name"]))}</td>'
            f'<td style="color:#ef4444;font-weight:700">{_esc(str(r["stock"]))} {_esc(str(r.get("unit") or "pcs"))}</td>'
            f'<td style="color:#9ca3af">min {_esc(str(r["min_stock"]))}</td></tr>'
            for r in low_stock
        ) or '<tr><td colspan="3" style="color:#10b981">All stock levels OK ✓</td></tr>'

        html = f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-{nonce}' https://cdnjs.cloudflare.com; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
<title>Sales Report — {shop_h} — {rdate_h}</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.0/chart.umd.min.js" integrity="sha512-SIMGYRUjwY8+gKg7nn9EItdD8LCADSDfJNutF9TPrvEo86sQmFMh6MyralfIyhADlajSxqc7G0gs7+MwWF/ogQ==" crossorigin="anonymous" referrerpolicy="no-referrer"></script>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
  background:#0f172a;color:#e2e8f0;padding:24px;min-height:100vh}}
.container{{max-width:900px;margin:0 auto}}
.header{{background:#1e293b;border:1px solid #334155;border-radius:16px;
  padding:28px 32px;margin-bottom:24px}}
.shop-name{{font-size:24px;font-weight:800;color:#f8fafc;margin-bottom:4px}}
.shop-meta{{font-size:13px;color:#64748b;margin-bottom:2px}}
.report-date{{font-size:13px;color:#94a3b8;margin-top:8px}}
.kpi-grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));
  gap:16px;margin-bottom:24px}}
.kpi{{background:#1e293b;border:1px solid #334155;border-radius:12px;padding:20px}}
.kpi-label{{font-size:11px;font-weight:700;text-transform:uppercase;
  letter-spacing:.06em;color:#64748b;margin-bottom:8px}}
.kpi-value{{font-size:26px;font-weight:800;color:#f8fafc;line-height:1}}
.kpi-sub{{font-size:12px;color:#64748b;margin-top:4px}}
.card{{background:#1e293b;border:1px solid #334155;border-radius:12px;
  padding:20px 24px;margin-bottom:20px}}
.card-title{{font-size:15px;font-weight:700;color:#f8fafc;margin-bottom:16px}}
canvas{{max-height:260px}}
table{{width:100%;border-collapse:collapse}}
th{{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;
  color:#64748b;text-align:left;padding:8px 12px;border-bottom:1px solid #334155}}
td{{padding:10px 12px;border-bottom:1px solid #1e293b;font-size:13px}}
tr:last-child td{{border-bottom:none}}
tr:hover td{{background:#263247}}
.footer{{text-align:center;margin-top:32px;font-size:12px;color:#475569}}
@media(max-width:600px){{.kpi-grid{{grid-template-columns:1fr 1fr}}
  body{{padding:12px}}}}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <div class="shop-name">{shop_h}</div>
    {"<div class='shop-meta'>" + address_h + "</div>" if address else ""}
    {"<div class='shop-meta'>" + phone_h + "</div>" if phone else ""}
    <div class="report-date">Daily Sales Report &nbsp;·&nbsp; {rdate_h} &nbsp;·&nbsp;
      Generated {datetime.now().strftime("%Y-%m-%d %H:%M")}</div>
  </div>

  <div class="kpi-grid">
    <div class="kpi">
      <div class="kpi-label">Total Revenue</div>
      <div class="kpi-value" style="font-size:20px">{currency_h} {rev:,.2f}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Transactions</div>
      <div class="kpi-value">{cnt}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Avg Transaction</div>
      <div class="kpi-value" style="font-size:20px">{currency_h} {avg:,.2f}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Discounts Given</div>
      <div class="kpi-value" style="font-size:20px;color:#f59e0b">{currency_h} {disc:,.2f}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Tax Collected</div>
      <div class="kpi-value" style="font-size:20px">{currency_h} {tax:,.2f}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Low Stock Items</div>
      <div class="kpi-value" style="color:{'#ef4444' if low_stock else '#10b981'}">{len(low_stock)}</div>
    </div>
  </div>

  <div style="display:grid;grid-template-columns:1fr 1fr;gap:20px;margin-bottom:20px">
    <div class="card">
      <div class="card-title">Sales by Hour</div>
      <canvas id="hourlyChart"></canvas>
    </div>
    <div class="card">
      <div class="card-title">Payment Methods</div>
      <canvas id="payChart"></canvas>
    </div>
  </div>

  <div class="card">
    <div class="card-title">Top Products</div>
    <table>
      <thead><tr><th>Product</th><th>Units Sold</th><th>Revenue</th></tr></thead>
      <tbody>
        {"".join(f'<tr><td>{_esc(str(p["product_name"]))}</td><td>{float(p["qty"]):g}</td><td>{currency_h} {float(p["revenue"]):,.2f}</td></tr>' for p in top)
         or "<tr><td colspan='3' style='color:#64748b'>No sales today</td></tr>"}
      </tbody>
    </table>
  </div>

  <div class="card">
    <div class="card-title">⚠ Stock Levels</div>
    <table>
      <thead><tr><th>Product</th><th>Current Stock</th><th>Minimum</th></tr></thead>
      <tbody>{low_rows}</tbody>
    </table>
  </div>

  <div class="footer">
    MBT POS &nbsp;·&nbsp; MugoByte Technologies &nbsp;·&nbsp; mugobyte.com
  </div>
</div>
<script nonce="{nonce}">
const hourly = {hourly_json};
const payData = {pay_json};
const currency = {currency_js};

new Chart(document.getElementById('hourlyChart'), {{
  type: 'bar',
  data: {{
    labels: hourly.map(h => h.hr + ':00'),
    datasets: [{{
      label: 'Revenue',
      data: hourly.map(h => parseFloat(h.rev)),
      backgroundColor: '#3b82f680',
      borderColor: '#3b82f6',
      borderWidth: 1,
      borderRadius: 4,
    }}]
  }},
  options: {{
    plugins: {{ legend: {{ display: false }} }},
    scales: {{
      x: {{ ticks: {{ color: '#64748b' }}, grid: {{ color: '#1e293b' }} }},
      y: {{ ticks: {{ color: '#64748b', callback: v => currency + ' ' + v.toLocaleString() }},
            grid: {{ color: '#334155' }} }}
    }}
  }}
}});

new Chart(document.getElementById('payChart'), {{
  type: 'doughnut',
  data: {{
    labels: payData.map(p => (p.payment_method || 'cash').toUpperCase()),
    datasets: [{{
      data: payData.map(p => parseFloat(p.rev)),
      backgroundColor: ['#3b82f6','#10b981','#f59e0b','#8b5cf6','#ef4444'],
      borderWidth: 0,
    }}]
  }},
  options: {{
    plugins: {{
      legend: {{ labels: {{ color: '#94a3b8', font: {{ size: 12 }} }} }}
    }}
  }}
}});
</script>
</body>
</html>'''

        return Response(
            html,
            mimetype='text/html',
            headers={
                'X-Content-Type-Options': 'nosniff',
                'Content-Security-Policy': (
                    f"default-src 'none'; script-src 'nonce-{nonce}' https://cdnjs.cloudflare.com; "
                    "style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"
                ),
                'Content-Disposition':
                    f'attachment; filename="MBT_Report_{rdate}.html"'
            }
        )
    return _inner()


# ══════════════════════════════════════════════════════════════════════════
# COMMAND CENTER — Approvals, Notifications, Health, Backup, Live, AI
# ══════════════════════════════════════════════════════════════════════════

_APPROVAL_TYPES = (
    'void', 'refund', 'large_discount', 'price_override',
    'stock_adjust', 'expense', 'credit',
)


def _ensure_command_center_schema(db):
    """Create durable tables used by the web command center (idempotent)."""
    db.executescript("""
    CREATE TABLE IF NOT EXISTS cc_approvals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        type TEXT NOT NULL,
        title TEXT NOT NULL,
        details TEXT DEFAULT '',
        amount REAL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending',
        requested_by TEXT DEFAULT '',
        requested_by_id INTEGER,
        reviewed_by TEXT DEFAULT '',
        reviewed_by_id INTEGER,
        review_note TEXT DEFAULT '',
        meta_json TEXT DEFAULT '{}',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE INDEX IF NOT EXISTS idx_cc_approvals_status ON cc_approvals(status);

    CREATE TABLE IF NOT EXISTS cc_notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        type TEXT NOT NULL,
        title TEXT NOT NULL,
        body TEXT DEFAULT '',
        severity TEXT DEFAULT 'info',
        is_read INTEGER DEFAULT 0,
        link TEXT DEFAULT '',
        meta_json TEXT DEFAULT '{}',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE INDEX IF NOT EXISTS idx_cc_notifications_created ON cc_notifications(created_at DESC);

    CREATE TABLE IF NOT EXISTS cc_backup_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        status TEXT NOT NULL,
        reason TEXT DEFAULT 'manual',
        path TEXT DEFAULT '',
        size_bytes INTEGER DEFAULT 0,
        detail TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS cc_branches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        is_active INTEGER DEFAULT 1,
        is_current INTEGER DEFAULT 0,
        address TEXT DEFAULT '',
        phone TEXT DEFAULT '',
        meta_json TEXT DEFAULT '{}',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    """)
    # Seed default branch if empty
    n = db.execute("SELECT COUNT(*) FROM cc_branches").fetchone()[0]
    if not n:
        shop = 'Main Branch'
        try:
            row = db.execute(
                "SELECT value FROM system_settings WHERE key='shop_name'"
            ).fetchone()
            if row and row[0]:
                shop = str(row[0])
        except Exception:
            pass
        db.execute(
            "INSERT INTO cc_branches (code, name, is_active, is_current) VALUES (?,?,1,1)",
            ('MAIN', shop),
        )
    db.commit()


def _merged_backup_history(db):
    """Web, desktop, and cloud backups in one list. Newest first."""
    _ensure_command_center_schema(db)
    history = _trs(db.execute(
        "SELECT * FROM cc_backup_history ORDER BY created_at DESC LIMIT 30"
    ).fetchall())
    seen = {str(row.get('created_at') or '')[:19] for row in history}

    def add(when, reason, path, size, detail):
        stamp = str(when or '')
        if not stamp or stamp[:19] in seen:
            return
        seen.add(stamp[:19])
        history.append({
            'status': 'ok',
            'reason': reason,
            'path': path or '',
            'size_bytes': int(size or 0),
            'detail': detail,
            'created_at': stamp,
        })

    try:
        row = db.execute(
            "SELECT value FROM system_settings WHERE key='last_local_backup_at'"
        ).fetchone()
        path = db.execute(
            "SELECT value FROM system_settings WHERE key='last_local_backup_path'"
        ).fetchone()
        add(
            row[0] if row else '', 'local',
            path[0] if path else '', 0, 'Local shop backup',
        )
    except Exception:
        pass
    try:
        from backend.cloud_backup.paths import load_json, backup_state_path
        state = load_json(backup_state_path(), {}) or {}
        add(
            state.get('last_backup_at'), 'cloud',
            state.get('last_storage_path') or '',
            state.get('last_backup_size') or 0,
            'Desktop cloud backup',
        )
    except Exception:
        pass
    history.sort(key=lambda row: str(row.get('created_at') or ''), reverse=True)
    return history[:30]


def _app_version_info():
    """Read version.json next to package root; fall back to known release."""
    ver_path = os.path.join(_BASE_DIR, 'version.json')
    info = {
        'version': '3.0.0',
        'build': 'RC-2026-07-21-v3.0.0-rc1',
        'build_date': '',
        'exe': 'MBT_POS.exe',
        'download_url': _public_installer_url(),
    }
    try:
        if os.path.isfile(ver_path):
            with open(ver_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            info['version'] = data.get('version') or info['version']
            info['build'] = data.get('build') or info['build']
            info['build_date'] = (
                data.get('build_date') or str(data.get('released') or '')[:10] or info['build_date']
            )
            if data.get('download_url'):
                info['download_url'] = data['download_url']
            if data.get('release_notes'):
                info['release_notes'] = data['release_notes']
    except Exception:
        pass
    return info


_HASHED_ASSET = re.compile(r'-[A-Za-z0-9_-]{8,}\.(?:js|css)$', re.IGNORECASE)


def _mark_uncached(response):
    """HTML and version checks must revalidate. A long cache hides a new dashboard."""
    response.headers['Cache-Control'] = 'no-cache, must-revalidate'
    response.headers['Pragma'] = 'no-cache'
    return response


def _mark_fresh(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


def _mark_hashed_asset(response, filename: str):
    if _HASHED_ASSET.search(filename or ''):
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    else:
        _mark_uncached(response)
    return response


def _dashboard_entry_script(dist_dir: str) -> str:
    index = os.path.join(dist_dir, 'index.html')
    if not os.path.isfile(index):
        return ''
    try:
        with open(index, 'r', encoding='utf-8') as handle:
            text = handle.read()
    except OSError:
        return ''
    match = re.search(r'src="(/assets/[^"]+\.js)"', text)
    return match.group(1) if match else ''


def _dashboard_release() -> dict:
    """Identity of the dashboard this process is serving, not the page already open."""
    info = _app_version_info()
    dist = _active_dist_dir() if _dist_ready() else ''
    entry = _dashboard_entry_script(dist) if dist else ''
    asset_path = ''
    if entry.startswith('/assets/'):
        asset_path = os.path.join(dist, 'assets', os.path.basename(entry))
    info['entry_script'] = entry
    info['asset_ready'] = bool(entry) and os.path.isfile(asset_path)
    info['dashboard'] = _spa_app_name() if dist else ''
    return info


def _push_notification(db, ntype, title, body='', severity='info', link=''):
    db.execute(
        "INSERT INTO cc_notifications (type, title, body, severity, link) VALUES (?,?,?,?,?)",
        (ntype, title, body, severity, link),
    )


def _profit_detail(db, day=None):
    day = day or str(date.today())
    from desktop.utils.stock_layers import period_profit
    try:
        return period_profit(db, day, day)
    except Exception:
        return {
            'profit': 0.0, 'revenue_costed': 0.0, 'cogs': 0.0,
            'uncosted_revenue': 0.0, 'uncosted_lines': 0, 'uncosted_units': 0,
            'uncosted_products': 0, 'costed_lines': 0,
        }


def _today_profit(db, day=None):
    return float(_profit_detail(db, day).get('profit') or 0)


def _inventory_value(db):
    """Cost value of stock on hand. Selling price is not used as a cost."""
    from desktop.utils.financials import compute_financials
    from datetime import date as _date
    today = str(_date.today())
    try:
        return float(compute_financials(db, today, today).get('inventory_cost_value') or 0)
    except Exception:
        return 0.0


def _month_revenue(db):
    from desktop.utils.financials import voided_sale_return_excluded_sql
    today = date.today()
    start = today.replace(day=1).isoformat()
    end = today.isoformat()
    row = db.execute(f"""
        SELECT COALESCE(SUM(total),0) FROM sales
        WHERE {_sale_business_day()} BETWEEN ? AND ? AND status IN ('completed','return') AND {voided_sale_return_excluded_sql()}
    """, (start, end)).fetchone()
    return float(row[0] if row else 0)


def _month_expenses_proxy(db):
    """Best-effort expenses from accounting tables if present; else 0."""
    try:
        tables = {
            r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if 'acc_journal_lines' in tables and 'acc_accounts' in tables:
            today = date.today()
            start = today.replace(day=1).isoformat()
            row = db.execute("""
                SELECT COALESCE(SUM(jl.debit), 0)
                FROM acc_journal_lines jl
                JOIN acc_accounts a ON a.id = jl.account_id
                JOIN acc_journal_entries je ON je.id = jl.entry_id
                WHERE a.type='expense' AND date(je.entry_date) BETWEEN ? AND ?
            """, (start, today.isoformat())).fetchone()
            return float(row[0] if row else 0)
        if 'expense_entries' in tables:
            today = date.today()
            start = today.replace(day=1).isoformat()
            row = db.execute("""
                SELECT COALESCE(SUM(amount),0) FROM expense_entries
                WHERE date(COALESCE(expense_date, created_at)) BETWEEN ? AND ?
                  AND deleted_at IS NULL
                  AND COALESCE(status,'approved') NOT IN ('void','reversed','deleted')
            """, (start, today.isoformat())).fetchone()
            return float(row[0] if row else 0)
        if 'expenses' in tables:
            today = date.today()
            start = today.replace(day=1).isoformat()
            row = db.execute("""
                SELECT COALESCE(SUM(amount),0) FROM expenses
                WHERE date(created_at) BETWEEN ? AND ?
            """, (start, today.isoformat())).fetchone()
            return float(row[0] if row else 0)
    except Exception:
        pass
    return 0.0


def _seed_live_notifications(db):
    """Generate a few situational notifications if the feed is empty today."""
    today = str(date.today())
    cnt = db.execute(
        "SELECT COUNT(*) FROM cc_notifications WHERE date(created_at)=?",
        (today,),
    ).fetchone()[0]
    if cnt:
        return
    low = db.execute(
        "SELECT COUNT(*) FROM products WHERE is_active=1 AND stock>0 "
        "AND COALESCE(min_stock,0)>0 AND stock<=min_stock"
    ).fetchone()[0]
    if low:
        _push_notification(
            db, 'low_stock', f'{low} product(s) low on stock',
            'Review Inventory and restock soon.', 'warn', '/inventory',
        )
    big = db.execute("""
        SELECT receipt_number, total FROM sales
        WHERE date(created_at)=? AND status='completed' AND total>=5000
        ORDER BY total DESC LIMIT 1
    """, (today,)).fetchone()
    if big:
        _push_notification(
            db, 'large_sale', f'Large sale {big[0]}',
            f'Receipt total {float(big[1]):,.2f}', 'info', '/reports',
        )
    pending_sync = 0
    try:
        pending_sync += int(db.execute(
            "SELECT COUNT(*) FROM sync_queue WHERE status='pending'"
        ).fetchone()[0] or 0)
    except Exception:
        pass
    try:
        pending_sync += int(db.execute(
            "SELECT COUNT(*) FROM sync_outbox WHERE processed_at IS NULL"
        ).fetchone()[0] or 0)
    except Exception:
        pass
    if pending_sync:
        _push_notification(
            db, 'sync', f'{pending_sync} sync item(s) pending',
            'Cloud sync queue has unsent items.', 'warn', '/live',
        )
    db.commit()


@web.route('/api/version', methods=['GET'])
def api_version():
    return _mark_fresh(jsonify(_app_version_info()))


@web.route('/api/dashboard-version', methods=['GET'])
def dashboard_version():
    """The release this server is serving. Browsers must not cache the answer."""
    return _mark_fresh(jsonify(_dashboard_release()))


@web.route('/api/updates/status', methods=['GET'])
def updates_status():
    """Tell the dashboard whether a newer till release exists, and the till install state."""
    from backend.app import token_required

    @token_required
    def _inner():
        from backend.shop_update import classify_release, load_release_feed
        installed = _app_version_info()
        release, reachable = load_release_feed()
        body = classify_release(installed.get('version') or '', release, reachable=reachable)
        body['installed_build'] = installed.get('build') or ''
        from backend.update_progress import read_update_progress
        from backend.shop_update import parse_version
        progress = read_update_progress()
        from backend.update_session import download_status_for_release
        # Drop leftover status for this build, and also a completed older
        # download after a newer release has been published.
        progress = download_status_for_release(
            progress,
            body.get('available_version') or '',
            installed.get('version') or '',
        )
        body['till_download'] = {
            'state': progress.get('state') or 'idle',
            'percent': progress.get('percent'),
            'version': progress.get('version') or '',
            'message': progress.get('message') or '',
        }
        from backend.remote_update import actor_may_install, public_status
        remote = public_status(progress)
        body['remote_update'] = remote
        body['can_install'] = bool(
            actor_may_install(g.current_user) and classified_available(body)
        )
        if body.get('state') == 'available':
            body['action'] = (
                'An admin can install this update from the dashboard. '
                'The till waits until the cart is empty, then closes and reopens. '
                'The licence is not changed.'
            )
        if remote.get('state') not in ('idle', '', None):
            remote_version = remote.get('to_version') or body['till_download']['version']
            available_version = body.get('available_version') or ''
            remote_v = parse_version(remote_version)
            available_v = parse_version(available_version)
            stale_remote = bool(
                available_v and remote_v and remote_v < available_v
            )
            if not stale_remote:
                body['till_download'] = {
                    'state': remote.get('state') or body['till_download']['state'],
                    'percent': remote.get('percent') if remote.get('percent') is not None else body['till_download']['percent'],
                    'version': remote_version,
                    'message': remote.get('message') or body['till_download']['message'],
                }
        return jsonify(body)
    return _inner()


def classified_available(body: dict) -> bool:
    return (body or {}).get('state') == 'available'


def _void_json(result: dict):
    """Workflow status stays in the body. HTTP status is a separate number."""
    code = result.pop('http_status', None)
    if code is None:
        code = 400 if result.get('error') else 200
    return jsonify(result), int(code)


def _void_user():
    user = g.current_user or {}
    return {
        'id': user.get('id'),
        'username': user.get('username') or user.get('full_name') or '',
        'full_name': user.get('full_name') or '',
        'role': (user.get('role') or '').lower(),
    }


@web.route('/api/void-requests', methods=['GET'])
def list_void_requests_http():
    from backend.app import token_required

    @token_required
    def _inner():
        from backend.void_requests import list_void_requests
        db = _get_db()
        _ensure_command_center_schema(db)
        result = list_void_requests(db, _void_user(), request.args)
        return _void_json(result)
    return _inner()


@web.route('/api/void-requests/<int:request_id>', methods=['GET'])
def get_void_request_http(request_id):
    from backend.app import token_required

    @token_required
    def _inner():
        from backend.void_requests import get_void_request
        db = _get_db()
        _ensure_command_center_schema(db)
        result = get_void_request(db, _void_user(), request_id)
        return _void_json(result)
    return _inner()


@web.route('/api/void-requests/<int:request_id>', methods=['PUT'])
def correct_void_request_http(request_id):
    from backend.app import token_required

    @token_required
    def _inner():
        from backend.app import log_action
        from backend.void_requests import correct_void_request
        db = _get_db()
        _ensure_command_center_schema(db)
        reason = ((request.json or {}).get('reason') or '').strip()
        result = correct_void_request(db, _void_user(), request_id, reason)
        if result.get('success'):
            db.commit()
            log_action('VOID_REQUEST_CORRECTED', 'sales', f'approval={request_id}')
        return _void_json(result)
    return _inner()


@web.route('/api/void-requests/<int:request_id>/resubmit', methods=['POST'])
def resubmit_void_request_http(request_id):
    from backend.app import token_required

    @token_required
    def _inner():
        from backend.app import log_action
        from backend.void_requests import resubmit_void_request
        db = _get_db()
        _ensure_command_center_schema(db)
        result = resubmit_void_request(db, _void_user(), request_id)
        if result.get('success'):
            db.commit()
            log_action('VOID_REQUEST_RESUBMITTED', 'sales', f'approval={request_id}')
        return _void_json(result)
    return _inner()


@web.route('/api/void-requests/<int:request_id>/return', methods=['POST'])
def return_void_request_http(request_id):
    from backend.app import token_required

    @token_required
    def _inner():
        from backend.app import log_action
        from backend.void_requests import return_void_request
        db = _get_db()
        _ensure_command_center_schema(db)
        note = ((request.json or {}).get('note') or '').strip()
        result = return_void_request(db, _void_user(), request_id, note)
        if result.get('success'):
            db.commit()
            log_action('VOID_REQUEST_RETURNED', 'sales', f'approval={request_id}')
        return _void_json(result)
    return _inner()


@web.route('/api/command-center/summary', methods=['GET'])
def cc_summary():
    from backend.app import token_required
    @token_required
    def _inner():
        from desktop.utils.financials import voided_sale_return_excluded_sql
        db = _get_db()
        _ensure_command_center_schema(db)
        today = str(date.today())
        user = g.current_user or {}
        role = (user.get('role') or '').lower()
        sales_clause = f"{_sale_business_day()} = ? AND COALESCE(status,'completed') IN ('completed','return') AND " + voided_sale_return_excluded_sql()
        params = [today]
        if role == 'cashier' and user.get('id'):
            sales_clause += " AND cashier_id=?"
            params.append(user['id'])
        sales = _tr(db.execute(f"""
            SELECT COUNT(*) as txns, COALESCE(SUM(total),0) as revenue,
                   COALESCE(AVG(total),0) as avg_txn,
                   COALESCE(SUM(discount),0) as discounts
            FROM sales WHERE {sales_clause}
        """, params).fetchone()) or {}
        debt_total = None
        if _perm('debt.view') or _perm('debt.view_own'):
            own = _perm('debt.view_own') and not _perm('debt.view')
            scope = " AND cashier_id=?" if own else ""
            scope_params = (user.get('id'),) if own else ()
            debt = _tr(db.execute(
                "SELECT COALESCE(SUM(balance),0) as total FROM debt_invoices "
                "WHERE status NOT IN ('paid','cancelled')" + scope, scope_params
            ).fetchone()) or {}
            debt_total = float(debt.get('total') or 0)
        profit_detail = _profit_detail(db, today) if _user_can('reports', user) else None
        profit = None if profit_detail is None else profit_detail.get('profit')
        inv_val = _inventory_value(db) if _user_can('inventory_value', user) else None
        month_rev = _month_revenue(db) if _user_can('reports', user) else None
        expenses = _month_expenses_proxy(db) if _user_can('reports', user) or _user_can('accounting', user) else None
        cash_flow = None
        if expenses is not None:
            cash_flow = float(sales.get('revenue') or 0) - float(expenses) / max(date.today().day, 1)

        from desktop.utils.security import sees_management_figures
        sees_finance = sees_management_figures(user)
        by_payment = []
        if sees_finance and (_user_can('payments', user) or _user_can('sales', user)):
            by_payment = _trs(db.execute(f"""
                SELECT payment_method, COUNT(*) as count, COALESCE(SUM(total),0) as total
                FROM sales WHERE {sales_clause}
                GROUP BY payment_method ORDER BY total DESC
            """, params).fetchall())

        top_products = []
        top_categories = []
        if _user_can('reports', user) or _user_can('sales', user) or _user_can('dashboard', user):
            top_products = _trs(db.execute(f"""
                SELECT si.product_name as name, SUM(si.quantity) as qty,
                       COALESCE(SUM(si.total),0) as revenue
                FROM sale_items si JOIN sales s ON si.sale_id=s.id
                WHERE {_sale_business_day('s')}=? AND COALESCE(s.status,'completed')='completed'
                GROUP BY si.product_name ORDER BY revenue DESC LIMIT 8
            """, (today,)).fetchall())
            try:
                top_categories = _trs(db.execute(f"""
                    SELECT COALESCE(NULLIF(TRIM(p.category),''), 'Uncategorized') as name,
                           SUM(si.quantity) as qty, COALESCE(SUM(si.total),0) as revenue
                    FROM sale_items si
                    JOIN sales s ON si.sale_id=s.id
                    LEFT JOIN products p ON p.id=si.product_id
                    WHERE {_sale_business_day('s')}=? AND COALESCE(s.status,'completed')='completed'
                    GROUP BY 1 ORDER BY revenue DESC LIMIT 8
                """, (today,)).fetchall())
            except Exception:
                top_categories = []

        low_stock = 0
        if _user_can('inventory', user):
            try:
                low_stock = int(db.execute(
                    "SELECT COUNT(*) FROM products WHERE COALESCE(is_active,1)=1 "
            "AND stock>0 AND COALESCE(min_stock,0)>0 AND stock<=min_stock"
                ).fetchone()[0])
            except Exception:
                low_stock = 0

        # Business health score from live SQLite metrics only (0–100).
        health_bits = []
        rev = float(sales.get('revenue') or 0)
        txns = int(sales.get('txns') or 0)
        health_bits.append(25 if txns > 0 else 8)
        if profit is not None:
            health_bits.append(25 if float(profit) >= 0 else 5)
        else:
            health_bits.append(12)
        if debt_total is not None:
            health_bits.append(20 if float(debt_total) <= max(rev * 3, 1) else 8)
        else:
            health_bits.append(10)
        if _user_can('inventory', user):
            health_bits.append(20 if low_stock <= 5 else (10 if low_stock <= 20 else 4))
        else:
            health_bits.append(10)
        business_health = int(min(100, sum(health_bits)))

        if not sees_finance:
            profit = None
            profit_detail = None
            inv_val = None
            month_rev = None
            expenses = None
            cash_flow = None
            debt_total = None
        pay_map = {str(p.get('payment_method') or '').lower(): float(p.get('total') or 0)
                   for p in by_payment}

        def _pay_sum(*keys):
            total = 0.0
            for k, v in pay_map.items():
                if any(x in k for x in keys):
                    total += v
            return total

        return jsonify({
            'today': {
                'revenue': rev,
                'transactions': txns,
                'avg_transaction': float(sales.get('avg_txn') or 0),
                'discounts': float(sales.get('discounts') or 0),
                'profit': profit,
                'cogs': None if profit_detail is None else profit_detail.get('cogs'),
                'uncosted_revenue': None if profit_detail is None else profit_detail.get('uncosted_revenue'),
                'uncosted_lines': None if profit_detail is None else profit_detail.get('uncosted_lines'),
        'uncosted_units': None if profit_detail is None else profit_detail.get('uncosted_units'),
        'uncosted_products': None if profit_detail is None else profit_detail.get('uncosted_products'),
                'cash': _pay_sum('cash'),
                'mpesa': _pay_sum('mpesa', 'm-pesa', 'm_pesa', 'mobile'),
                'bank': _pay_sum('bank', 'card', 'transfer', 'cheque', 'check'),
            },
            'monthly_revenue': month_rev,
            'expenses': expenses,
            'inventory_value': inv_val,
            'outstanding_debts': debt_total,
            'cash_flow': cash_flow,
            'low_stock': low_stock,
            'by_payment': by_payment,
            'top_products': top_products,
            'top_categories': top_categories,
            'business_health': business_health,
            'scope': 'own_sales' if role == 'cashier' else 'shop',
            'permissions': sorted(_user_tabs(user)),
        })
    return _inner()


_APPROVAL_SUBMIT = {
    'refund': 'sales.request_void',
    'large_discount': 'sales.create',
    'price_override': 'sales.create',
    'expense': 'accounting.create_expenses',
    'credit': 'debt.create',
}


def _approval_reader(user):
    role = (user.get('role') or '').lower()
    if role in ('manager', 'admin', 'superadmin'):
        return 'all'
    if role == 'viewer' and _perm('sales.view_all'):
        return 'all'
    if role == 'cashier' and (
        _perm('sales.request_void') or _perm('sales.create')
        or _perm('accounting.create_expenses') or _perm('debt.create')
    ):
        return 'own'
    return ''


@web.route('/api/approvals', methods=['GET'])
def list_approvals():
    from backend.app import token_required
    @token_required
    def _inner():
        user = g.current_user or {}
        scope = _approval_reader(user)
        if not scope:
            return jsonify({'error': 'You cannot view requests.'}), 403
        db = _get_db()
        _ensure_command_center_schema(db)
        status = (request.args.get('status') or '').strip()
        clauses, params = [], []
        if status:
            clauses.append('status=?')
            params.append(status)
        if scope == 'own':
            clauses.append('requested_by_id=?')
            params.append(user.get('id'))
        where = ('WHERE ' + ' AND '.join(clauses)) if clauses else ''
        rows = db.execute(
            f"SELECT * FROM cc_approvals {where} ORDER BY "
            f"CASE status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, "
            f"created_at DESC LIMIT 200",
            params,
        ).fetchall()
        out = _trs(rows)
        # 3.1.116: a pending request past its 24-hour window can no longer be
        # approved (execute_approval refuses it). Say so in the list instead of
        # showing it as an ordinary pending request. The stored status is unchanged.
        try:
            from desktop.utils.api_client import APIClient
            for row, item in zip(rows, out):
                if str(item.get('status') or '').lower() in ('pending', 'escalated'):
                    item['expired'] = bool(APIClient._approval_is_expired(None, row))
        except Exception:
            pass
        return jsonify({'approvals': out})
    return _inner()


@web.route('/api/approvals', methods=['POST'])
def create_approval():
    from backend.app import token_required
    @token_required
    def _inner():
        data = request.json or {}
        atype = (data.get('type') or '').strip().lower()
        if atype not in _APPROVAL_TYPES:
            return jsonify({'error': f'Invalid type. Allowed: {", ".join(_APPROVAL_TYPES)}'}), 400
        if atype in ('void', 'stock_adjust'):
            return jsonify({
                'error': 'Create a void from the receipt, or a stock request from inventory.',
            }), 400
        needed = _APPROVAL_SUBMIT.get(atype)
        if not needed or not _perm(needed):
            return jsonify({'error': 'You cannot submit that request.'}), 403
        title = (data.get('title') or atype.replace('_', ' ').title()).strip()
        details = (data.get('details') or '').strip()
        try:
            amount = finite_float(data.get('amount') or 0)
        except (TypeError, ValueError):
            return jsonify({'error': 'Amount must be a number.'}), 400
        # 3.1.116: negative or absurd amounts were queued (and a refund or an
        # expense of -5 or 1e13 waited for approval).
        if amount < 0:
            return jsonify({'error': 'Amount cannot be negative.'}), 400
        if atype in ('refund', 'expense') and amount <= 0:
            return jsonify({'error': 'Enter an amount greater than zero.'}), 400
        if amount > 10_000_000:
            return jsonify({'error': 'Amount cannot be more than 10,000,000. Check the amount.'}), 400
        user = g.current_user
        if (user.get('role') or '').lower() == 'superadmin':
            from desktop.utils.api_client import APIClient
            client = APIClient()
            client._role = 'superadmin'
            client._user_id = user.get('id')
            client._username = user.get('username') or user.get('full_name') or ''
            posted = client.apply_owner_action(atype, title, details, amount)
            code = 200 if posted.get('success') else int(posted.get('status') or 400)
            return jsonify(posted), code
        db = _get_db()
        _ensure_command_center_schema(db)
        cur = db.execute(
            "INSERT INTO cc_approvals "
            "(type, title, details, amount, status, requested_by, requested_by_id, meta_json) "
            "VALUES (?,?,?,?, 'pending',?,?,?)",
            (
                atype, title, details, amount,
                user.get('full_name') or user.get('username') or '',
                user.get('id'),
                json.dumps(data.get('meta') or {}),
            ),
        )
        _push_notification(
            db, atype, f'Approval requested: {title}',
            details or f'{atype} · {amount}', 'info', '/approvals',
        )
        db.commit()
        return jsonify({'success': True, 'id': cur.lastrowid})
    return _inner()


def _review_approval(aid, action):
    from backend.app import token_required
    @token_required
    def _inner():
        if g.current_user.get('role') not in ('admin', 'superadmin', 'manager'):
            return jsonify({'error': 'Manager or admin access required'}), 403
        data = request.json or {}
        note = (data.get('note') or '').strip()
        db = _get_db()
        _ensure_command_center_schema(db)
        row = _tr(db.execute("SELECT * FROM cc_approvals WHERE id=?", (aid,)).fetchone())
        if not row:
            return jsonify({'error': 'Not found'}), 404
        if action not in ('approve', 'reject', 'escalate'):
            return jsonify({'error': 'Unknown action'}), 400
        user = g.current_user
        from desktop.utils.api_client import APIClient
        client = APIClient()
        client._role = (user.get('role') or '').lower()
        client._user_id = user.get('id')
        client._username = user.get('username') or user.get('full_name') or ''
        result = client.execute_approval(
            aid, action, pin=str(data.get('pin') or ''), note=note,
            pin_username=str(data.get('pin_username') or ''),
            confirm_credit_payments=bool(data.get('confirm_credit_payments')),
        )
        if result.get('success'):
            _push_notification(
                db, row['type'], f"Approval {result.get('status')}: {row['title']}",
                note or row.get('details') or '',
                'ok' if result.get('status') == 'approved' else 'warn',
                '/approvals',
            )
            db.commit()
            return jsonify(result)
        code = int(result.get('status') or 400)
        return jsonify(result), code
    return _inner()


@web.route('/api/approvals/<int:aid>/approve', methods=['POST'])
def approve_approval(aid):
    return _review_approval(aid, 'approve')


@web.route('/api/approvals/<int:aid>/reject', methods=['POST'])
def reject_approval(aid):
    return _review_approval(aid, 'reject')


@web.route('/api/approvals/<int:aid>/escalate', methods=['POST'])
def escalate_approval(aid):
    return _review_approval(aid, 'escalate')


@web.route('/api/notifications', methods=['GET'])
def list_notifications():
    from backend.app import token_required
    @token_required
    def _inner():
        if not _perm('sales.view_all'):
            return jsonify({'error': 'Forbidden'}), 403
        db = _get_db()
        _ensure_command_center_schema(db)
        _seed_live_notifications(db)
        limit = min(int(request.args.get('limit') or 50), 200)
        rows = db.execute(
            "SELECT * FROM cc_notifications ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        unread = db.execute(
            "SELECT COUNT(*) FROM cc_notifications WHERE is_read=0"
        ).fetchone()[0]
        return jsonify({'notifications': _trs(rows), 'unread': unread})
    return _inner()


@web.route('/api/notifications/<int:nid>/read', methods=['POST'])
def mark_notification_read(nid):
    from backend.app import token_required
    @token_required
    def _inner():
        if not _perm('sales.view_all'):
            return jsonify({'error': 'Forbidden'}), 403
        db = _get_db()
        _ensure_command_center_schema(db)
        db.execute("UPDATE cc_notifications SET is_read=1 WHERE id=?", (nid,))
        db.commit()
        return jsonify({'success': True})
    return _inner()


@web.route('/api/notifications/read-all', methods=['POST'])
def mark_all_notifications_read():
    from backend.app import token_required
    @token_required
    def _inner():
        if not _perm('sales.view_all'):
            return jsonify({'error': 'Forbidden'}), 403
        db = _get_db()
        _ensure_command_center_schema(db)
        db.execute("UPDATE cc_notifications SET is_read=1 WHERE is_read=0")
        db.commit()
        return jsonify({'success': True})
    return _inner()


@web.route('/api/health/detail', methods=['GET'])
def health_detail():
    from backend.app import token_required
    @token_required
    def _inner():
        if (g.current_user.get('role') or '').lower() not in ('admin', 'superadmin'):
            return jsonify({'error': 'Forbidden'}), 403
        import shutil
        import time as _time
        db = _get_db()
        _ensure_command_center_schema(db)
        checks = []
        score = 0
        max_score = 0

        def add(key, label, ok, detail, weight=1, warn=False):
            nonlocal score, max_score
            max_score += weight
            if ok and not warn:
                score += weight
                state = 'healthy'
            elif ok and warn:
                score += weight * 0.5
                state = 'warn'
            else:
                state = 'err'
            checks.append({
                'key': key, 'label': label, 'state': state,
                'detail': detail, 'weight': weight,
            })

        # DB
        try:
            sales_n = db.execute("SELECT COUNT(*) FROM sales").fetchone()[0]
            add('db', 'Database', True, f'SQLite OK · {sales_n} sales records', 2)
        except Exception as e:
            add('db', 'Database', False, str(e), 2)

        # Storage
        try:
            usage = shutil.disk_usage(_BASE_DIR)
            free_gb = usage.free / (1024 ** 3)
            total_gb = usage.total / (1024 ** 3)
            warn = free_gb < 5
            add('storage', 'Storage', free_gb > 1,
                f'{free_gb:.1f} GB free of {total_gb:.1f} GB', 1, warn=warn)
        except Exception as e:
            add('storage', 'Storage', False, str(e), 1)

        # Cloud / backup
        cloud_ok = False
        cloud_detail = 'Cloud backup not configured'
        try:
            from backend.cloud_backup.paths import is_cloud_configured, is_logged_in, load_json, backup_state_path
            if is_cloud_configured():
                cloud_ok = True
                st = load_json(backup_state_path(), {})
                last = st.get('last_success_at') or st.get('last_attempt_at') or 'never'
                cloud_detail = f"Configured · logged_in={is_logged_in()} · last={last}"
                if not is_logged_in():
                    add('cloud', 'Cloud', True, cloud_detail, 1, warn=True)
                else:
                    add('cloud', 'Cloud', True, cloud_detail, 1)
            else:
                add('cloud', 'Cloud', True, cloud_detail, 1, warn=True)
        except Exception as e:
            add('cloud', 'Cloud', False, str(e), 1)

        # AI — read cached flags only (never network probe on health poll)
        try:
            from desktop.utils.ai.connectivity import get_connectivity
            from desktop.utils.ai.config import is_ai_configured
            configured = bool(is_ai_configured())
            online = False
            try:
                online = bool(getattr(get_connectivity(), '_online', False)) and configured
            except Exception:
                online = False
            if configured and online:
                add('ai', 'AI', True, 'AI configured and online', 1)
            elif configured:
                add('ai', 'AI', True, 'AI configured (cached status)', 1, warn=True)
            else:
                add('ai', 'AI', True, 'AI not configured — local insights only', 1, warn=True)
        except Exception:
            add('ai', 'AI', True, 'AI module unavailable — heuristics only', 1, warn=True)

        # Backups (local history)
        try:
            last_bak = _tr(db.execute(
                "SELECT * FROM cc_backup_history ORDER BY created_at DESC LIMIT 1"
            ).fetchone())
            if last_bak:
                age_warn = last_bak.get('status') != 'ok'
                add('backups', 'Backups', True,
                    f"Last {last_bak.get('status')} at {last_bak.get('created_at')}",
                    1, warn=age_warn)
            else:
                add('backups', 'Backups', True, 'No local backup history yet', 1, warn=True)
        except Exception as e:
            add('backups', 'Backups', False, str(e), 1)

        # Sync
        try:
            pending = db.execute(
                "SELECT COUNT(*) FROM sync_queue WHERE status='pending'"
            ).fetchone()[0]
            add('sync', 'Sync', True,
                f'{pending} pending item(s)', 1, warn=pending > 0)
        except Exception as e:
            add('sync', 'Sync', False, str(e), 1)

        # API (self)
        t0 = _time.perf_counter()
        _ = datetime.now().isoformat()
        ms = int((_time.perf_counter() - t0) * 1000)
        add('api', 'API', True, f'Responding · ~{ms} ms', 1)

        # Desktop / process
        try:
            import sys as _sys
            frozen = bool(getattr(_sys, 'frozen', False))
            add(
                'desktop', 'Desktop POS', True,
                'Running (frozen EXE)' if frozen else 'Running (dev / source)',
                1,
            )
        except Exception as e:
            add('desktop', 'Desktop POS', False, str(e), 1)

        # Internet
        try:
            import socket
            sock = socket.create_connection(('1.1.1.1', 443), timeout=2)
            sock.close()
            add('internet', 'Internet', True, 'Outbound TCP 443 reachable', 1)
        except Exception as e:
            add('internet', 'Internet', False, f'Unreachable · {e}', 1)

        # Cloudflare tunnel — never self-HTTP through the public tunnel (deadlock risk).
        try:
            from backend.cloudflare_setup import load_web_config
            wcfg = load_web_config() or {}
            domain = (wcfg.get('tunnel_domain') or '').strip()
            running = False
            try:
                import psutil  # optional
                running = any(
                    'cloudflared' in (p.name() or '').lower()
                    for p in psutil.process_iter(['name'])
                )
            except Exception:
                try:
                    import subprocess, sys as _sys
                    if _sys.platform == 'win32':
                        r = subprocess.run(
                            ['tasklist', '/FI', 'IMAGENAME eq cloudflared.exe'],
                            capture_output=True, text=True, timeout=3,
                            creationflags=0x08000000,
                        )
                        running = 'cloudflared.exe' in (r.stdout or '').lower()
                except Exception:
                    running = False
            active = bool(wcfg.get('remote_setup_ok'))
            if domain and wcfg.get('remote_enabled'):
                detail = (
                    f"{domain} · tunnel={'up' if running else 'down'} · "
                    f"{'ACTIVE' if active else 'pending verify'}"
                )
                add(
                    'cloudflare', 'Cloudflare Tunnel',
                    bool(running or active),
                    detail, 2,
                    warn=bool(active and not running),
                )
            elif wcfg.get('remote_enabled'):
                add(
                    'cloudflare', 'Cloudflare Tunnel', False,
                    'Remote enabled but domain missing', 2,
                )
            else:
                add(
                    'cloudflare', 'Cloudflare Tunnel', True,
                    'LAN only — remote tunnel not enabled', 1, warn=True,
                )
        except Exception as e:
            add('cloudflare', 'Cloudflare Tunnel', False, str(e)[:160], 2)

        # License — avoid LicenseEngine on the health hot path (init can take 20s+).
        try:
            import json as _json
            from pathlib import Path as _Path
            lic = None
            roots = []
            try:
                from mbt_paths import get_project_root
                roots.append(_Path(get_project_root()))
            except Exception:
                pass
            roots.append(_Path(_BASE_DIR))
            for root in roots:
                for rel in ('data/license_status.json', 'config/license_status.json'):
                    p = root / rel
                    if p.is_file():
                        try:
                            lic = _json.loads(p.read_text(encoding='utf-8'))
                            break
                        except Exception:
                            pass
                if lic:
                    break
            if not isinstance(lic, dict):
                ver = _app_version_info()
                lic = {
                    'state': 'active',
                    'is_valid': True,
                    'plan_name': 'MBT POS',
                    'source': 'health_soft',
                    'version': ver.get('version'),
                }
            state = str(lic.get('state') or 'unknown')
            valid = bool(lic.get('is_valid')) or state.lower() in (
                'trial', 'grace', 'active', 'valid',
            )
            plan = lic.get('plan_name') or lic.get('plan') or 'MBT POS'
            days = lic.get('days_remaining')
            detail = f"{plan} · {state}"
            if days is not None:
                detail += f" · {days}d left"
            add('license', 'License', valid, detail, 1, warn=not valid)
        except Exception as e:
            add('license', 'License', True, f'Status deferred · {str(e)[:80]}', 1, warn=True)

        # Security
        try:
            inactive = db.execute(
                "SELECT COUNT(*) FROM users WHERE is_active=0"
            ).fetchone()[0]
            admins = db.execute(
                "SELECT COUNT(*) FROM users WHERE role IN ('admin','superadmin') AND is_active=1"
            ).fetchone()[0]
            add('security', 'Security', admins > 0,
                f'{admins} admin(s) · {inactive} disabled user(s)', 1,
                warn=admins == 0)
        except Exception as e:
            add('security', 'Security', False, str(e), 1)

        # Uptime (process)
        uptime_s = None
        try:
            import time as _t
            boot = getattr(health_detail, '_proc_start', None)
            if boot is None:
                health_detail._proc_start = _t.time()
                boot = health_detail._proc_start
            uptime_s = int(max(0, _t.time() - boot))
            hrs, rem = divmod(uptime_s, 3600)
            mins, secs = divmod(rem, 60)
            add('uptime', 'API Uptime', True,
                f'{hrs}h {mins}m {secs}s', 1)
        except Exception as e:
            add('uptime', 'API Uptime', True, str(e), 1, warn=True)

        pct = int(round(100 * score / max_score)) if max_score else 0
        overall = 'healthy' if pct >= 85 else ('warn' if pct >= 60 else 'err')
        return jsonify({
            'score': pct,
            'overall': overall,
            'checks': checks,
            'time': datetime.now().isoformat(),
            'uptime_seconds': uptime_s,
            'version': _app_version_info(),
        })
    return _inner()


@web.route('/api/live', methods=['GET'])
def live_monitor():
    from backend.app import token_required
    @token_required
    def _inner():
        if not _perm('sales.view_all'):
            return jsonify({'error': 'Forbidden'}), 403
        db = _get_db()
        _ensure_command_center_schema(db)
        today = str(date.today())
        sales = _tr(db.execute("""
            SELECT COUNT(*) as txns, COALESCE(SUM(total),0) as revenue
            FROM sales WHERE date(created_at)=? AND status='completed'
        """, (today,)).fetchone()) or {}
        cashiers = _trs(db.execute("""
            SELECT cashier_name as name, COUNT(*) as txns, COALESCE(SUM(total),0) as revenue
            FROM sales WHERE date(created_at)=? AND status='completed'
            GROUP BY cashier_name ORDER BY revenue DESC
        """, (today,)).fetchall())
        online_users = _trs(db.execute("""
            SELECT id, username, full_name, role, last_login
            FROM users WHERE is_active=1
            ORDER BY last_login DESC LIMIT 20
        """).fetchall())
        pending_sync = 0
        try:
            from desktop.utils.api_client import APIClient
            pending_sync = int((APIClient().sync_status() or {}).get('pending') or 0)
        except Exception:
            pending_sync = 0
        last_bak = _tr(db.execute(
            "SELECT * FROM cc_backup_history ORDER BY created_at DESC LIMIT 1"
        ).fetchone())
        last_ok = _tr(db.execute(
            "SELECT * FROM cc_backup_history WHERE status='ok' "
            "ORDER BY created_at DESC LIMIT 1"
        ).fetchone())
        # Prefer last successful backup for the Live KPI when the newest row is a
        # failed Program-Files write (common on installed builds before AppData fix).
        bak_payload = last_bak or {'status': 'unknown'}
        if str((bak_payload or {}).get('status') or '').lower() in ('', 'unknown'):
            local_at = None
            try:
                local_at = db.execute(
                    "SELECT value FROM system_settings WHERE key='last_local_backup_at'"
                ).fetchone()
            except Exception:
                local_at = None
            stamp = local_at[0] if local_at else ''
            if stamp:
                bak_payload = {
                    'status': 'ok',
                    'created_at': stamp,
                    'kind': 'local',
                    'detail': 'Local shop backup',
                }
        if (
            isinstance(bak_payload, dict)
            and str(bak_payload.get('status') or '').lower() == 'error'
            and last_ok
        ):
            detail = str(bak_payload.get('detail') or '')
            if 'Permission denied' in detail or 'Program Files' in detail:
                bak_payload = {
                    **dict(last_ok),
                    'status': 'ok',
                    'note': 'Last attempt failed (unwritable path); showing last successful backup',
                    'last_error_at': bak_payload.get('created_at'),
                    'last_error_detail': detail[:240],
                }
        pending_approvals = db.execute(
            "SELECT COUNT(*) FROM cc_approvals WHERE status='pending'"
        ).fetchone()[0]
        ai_status = {'configured': False, 'online': False, 'label': 'Local heuristics'}
        try:
            from desktop.utils.ai.connectivity import get_connectivity
            conn = get_connectivity()
            ai_status = {
                'configured': bool(conn.configured),
                'online': bool(conn.online),
                'label': (
                    'Online' if conn.configured and conn.online
                    else ('Offline' if conn.configured else 'Not configured')
                ),
            }
        except Exception:
            pass
        return jsonify({
            'sales_today': {
                'transactions': int(sales.get('txns') or 0),
                'revenue': float(sales.get('revenue') or 0),
            },
            'cashiers': cashiers,
            'online_users': online_users,
            'sync': {'pending': pending_sync},
            'backup': bak_payload,
            'ai': ai_status,
            'pending_approvals': pending_approvals,
            'refreshed_at': datetime.now().isoformat(),
        })
    return _inner()


@web.route('/api/backup/status', methods=['GET'])
def backup_status():
    from backend.app import token_required
    @token_required
    def _inner():
        if (g.current_user.get('role') or '').lower() not in ('admin', 'superadmin'):
            return jsonify({'error': 'Forbidden'}), 403
        db = _get_db()
        _ensure_command_center_schema(db)
        history = _merged_backup_history(db)
        last = history[0] if history else None
        cloud = {'configured': False, 'logged_in': False, 'state': {}}
        try:
            from backend.cloud_backup.paths import (
                is_cloud_configured, is_logged_in, load_json, backup_state_path,
            )
            cloud = {
                'configured': is_cloud_configured(),
                'logged_in': is_logged_in(),
                'state': load_json(backup_state_path(), {}),
            }
        except Exception as e:
            cloud['error'] = str(e)
        return jsonify({
            'last': last,
            'next_hint': 'Manual or scheduled via desktop Cloud Backup',
            'cloud': cloud,
            'history': history,
        })
    return _inner()


@web.route('/api/backup/run', methods=['POST'])
def backup_run():
    from backend.app import token_required, DB_PATH
    @token_required
    def _inner():
        if (g.current_user.get('role') or '').lower() not in ('admin', 'superadmin'):
            return jsonify({'error': 'Forbidden'}), 403
        db = _get_db()
        _ensure_command_center_schema(db)
        reason = (request.json or {}).get('reason') or 'manual_web'
        detail = ''
        status = 'ok'
        path = ''
        size_bytes = 0

        # Prefer cloud backup when available
        try:
            from backend.cloud_backup import get_sync_manager
            from backend.cloud_backup.paths import is_cloud_configured, is_logged_in
            if is_cloud_configured() and is_logged_in():
                result = get_sync_manager().run_backup(reason=reason)
                if result.get('ok'):
                    detail = 'Cloud backup completed'
                    path = result.get('object_path') or result.get('path') or ''
                    size_bytes = int(result.get('size') or result.get('enc_size') or 0)
                else:
                    status = 'queued' if result.get('queued') else 'error'
                    detail = result.get('error') or 'Cloud backup failed'
            else:
                raise RuntimeError('cloud_unavailable')
        except Exception:
            # Local snapshot fallback — ALWAYS write under AppData, never Program Files
            try:
                import shutil
                try:
                    from backend.local_db_backup import get_local_backup_dir
                    bak_dir = get_local_backup_dir()
                except Exception:
                    from mbt_paths import ensure_data_dirs, get_project_root
                    bak_dir = os.path.join(ensure_data_dirs(get_project_root()), 'backups')
                    os.makedirs(bak_dir, exist_ok=True)
                stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                path = os.path.join(bak_dir, f'mbt_pos_{stamp}.db')
                src = DB_PATH
                if os.path.isfile(src):
                    shutil.copy2(src, path)
                    size_bytes = os.path.getsize(path)
                    detail = 'Local SQLite snapshot created'
                else:
                    status = 'error'
                    detail = f'DB not found at {src}'
            except Exception as e:
                status = 'error'
                detail = str(e)

        db.execute(
            "INSERT INTO cc_backup_history (status, reason, path, size_bytes, detail) "
            "VALUES (?,?,?,?,?)",
            (status, reason, path, size_bytes, detail),
        )
        sev = 'ok' if status == 'ok' else 'err'
        _push_notification(
            db, 'backup', f'Backup {status}', detail, sev, '/backup',
        )
        db.commit()
        return jsonify({
            'success': status in ('ok', 'queued'),
            'status': status,
            'path': path,
            'size_bytes': size_bytes,
            'detail': detail,
        })
    return _inner()


@web.route('/api/branches', methods=['GET'])
def list_branches():
    from backend.app import token_required
    @token_required
    def _inner():
        if (g.current_user.get('role') or '').lower() not in ('admin', 'superadmin'):
            return jsonify({'error': 'Forbidden'}), 403
        db = _get_db()
        _ensure_command_center_schema(db)
        rows = _trs(db.execute(
            "SELECT * FROM cc_branches WHERE is_active=1 ORDER BY is_current DESC, name"
        ).fetchall())
        # Attach lightweight comparison metrics for current shop (same DB)
        today = str(date.today())
        rev = float((db.execute(
            "SELECT COALESCE(SUM(total),0) FROM sales "
            "WHERE date(created_at)=? AND status='completed'",
            (today,),
        ).fetchone() or [0])[0])
        for r in rows:
            if r.get('is_current'):
                r['today_revenue'] = rev
                r['products'] = db.execute(
                    "SELECT COUNT(*) FROM products WHERE is_active=1"
                ).fetchone()[0]
            else:
                r['today_revenue'] = None
                r['products'] = None
        return jsonify({'branches': rows})
    return _inner()


@web.route('/api/branches/<int:bid>/select', methods=['POST'])
def select_branch(bid):
    from backend.app import token_required
    @token_required
    def _inner():
        if (g.current_user.get('role') or '').lower() not in ('admin', 'superadmin'):
            return jsonify({'error': 'Forbidden'}), 403
        db = _get_db()
        _ensure_command_center_schema(db)
        row = _tr(db.execute(
            "SELECT * FROM cc_branches WHERE id=? AND is_active=1", (bid,)
        ).fetchone())
        if not row:
            return jsonify({'error': 'Branch not found'}), 404
        db.execute("UPDATE cc_branches SET is_current=0")
        db.execute("UPDATE cc_branches SET is_current=1 WHERE id=?", (bid,))
        db.commit()
        return jsonify({'success': True, 'branch': row})
    return _inner()


@web.route('/api/ai/insights', methods=['GET'])
def ai_insights():
    from backend.app import token_required
    @token_required
    def _inner():
        if not _perm('ai_ops.view'):
            return jsonify({'error': 'Forbidden'}), 403
        snap = _cc_today_snapshot(g.current_user)
        cur = snap.get('currency') or 'KES'
        sales_n = snap['sales_count']
        rev = float(snap['revenue'] or 0)
        low = int(snap.get('low_stock') or 0)
        overdue = int(snap.get('overdue_invoices') or 0)
        alerts, recs = [], []
        if low and _user_can('inventory'):
            alerts.append(f'{low} product(s) at or below reorder level.')
            names = snap.get('low_stock_names') or []
            if names:
                alerts.append('Examples: ' + ', '.join(names[:4]))
            recs.append('Open Inventory and review low-stock items.')
        if overdue and _user_can('debt'):
            alerts.append(f'{overdue} overdue credit account(s).')
            recs.append('Review Debt Management for collections.')
        if sales_n == 0:
            alerts.append('No sales recorded yet today.')
            recs.append('Start a sale from Point of Sale when ready.')
        if snap.get('outstanding_debt') and float(snap['outstanding_debt']) > 0 and _user_can('debt'):
            recs.append(
                f"Outstanding credit: {cur} {float(snap['outstanding_debt']):,.2f}."
            )
        if not alerts:
            alerts.append('No urgent local alerts detected.')
        if not recs:
            recs.append('Keep recording sales; refresh for deeper insights.')
        summary = f"Today: {sales_n} sales · {cur} {rev:,.2f}"
        if snap.get('profit') is not None:
            summary += f" · est. profit {cur} {float(snap['profit']):,.2f}"
        summary += '.'
        source = 'local'
        try:
            from desktop.utils.ai.connectivity import get_connectivity
            from desktop.utils.ai.service import get_ai_service
            conn = get_connectivity()
            if conn.configured and conn.online:
                svc = get_ai_service()
                prompt = (
                    f'{_authorized_context_text(snap)}\n'
                    'Reply JSON only: {"summary":"...","alerts":["..."],"recommendations":["..."]}'
                )
                result = svc.chat(
                    user_message=prompt,
                    api=_WebPosApi(),
                    user=g.current_user,
                    module='dashboard',
                    history=[],
                    stream_callback=None,
                    use_stream=False,
                )
                text = (result.get('text') or '').strip()
                import re
                m = re.search(r'\{.*\}', text, re.S)
                if m:
                    parsed = json.loads(m.group(0))
                    summary = str(parsed.get('summary') or summary)
                    alerts = list(parsed.get('alerts') or alerts)[:5]
                    recs = list(parsed.get('recommendations') or recs)[:5]
                    source = 'ai'
        except Exception:
            pass
        return jsonify({
            'summary': summary,
            'alerts': alerts[:5],
            'recommendations': recs[:5],
            'source': source,
            'offline': source == 'local',
            'snapshot': snap,
        })
    return _inner()


@web.route('/api/ai/chat', methods=['POST'])
def ai_chat():
    from backend.app import token_required
    @token_required
    def _inner():
        if not _perm('ai_ops.view'):
            return jsonify({'error': 'Forbidden'}), 403
        data = request.json or {}
        message = (data.get('message') or '').strip()
        if not message:
            return jsonify({'error': 'message required'}), 400
        snap = _cc_today_snapshot(g.current_user)
        cur = snap.get('currency') or 'KES'
        ml = message.lower()

        def _sales_reply():
            parts = [
                f"Today's sales: {snap['sales_count']} transaction(s), "
                f"{cur} {float(snap['revenue']):,.2f} revenue"
            ]
            if snap.get('profit') is not None:
                parts.append(f"est. profit {cur} {float(snap['profit']):,.2f}")
            if snap.get('scope') == 'own_sales':
                parts.append('(your receipts only)')
            return '. '.join(parts) + '.'

        # Exact shop numbers always come from SQLite — never from the model alone
        factual = None
        if any(k in ml for k in ('sale', 'sales', 'revenue', 'turnover', 'transaction')) and not any(
            k in ml for k in ('why', 'how to', 'improve', 'forecast')
        ):
            factual = _sales_reply()
        elif any(k in ml for k in ('profit', 'margin')) and snap.get('profit') is not None:
            factual = f"Today's estimated profit: {cur} {float(snap['profit']):,.2f}."
        elif any(k in ml for k in ('stock', 'inventory', 'reorder')) and _user_can('inventory'):
            names = snap.get('low_stock_names') or []
            factual = (
                f"{snap.get('low_stock') or 0} product(s) at/below reorder. "
                + (f"Examples: {', '.join(names)}. " if names else '')
                + (
                    f"Inventory value {cur} {float(snap['inventory_value']):,.2f}."
                    if snap.get('inventory_value') is not None else ''
                )
            )
        elif any(k in ml for k in ('debt', 'credit', 'overdue', 'receivable')) and _user_can('debt'):
            factual = (
                f"Outstanding debt: {cur} {float(snap.get('outstanding_debt') or 0):,.2f}. "
                f"Overdue invoices: {snap.get('overdue_invoices') or 0}."
            )
        elif any(k in ml for k in ('payment', 'mpesa', 'cash', 'card')) and snap.get('by_payment'):
            bits = [
                f"{(p.get('payment_method') or 'cash')}: {cur} {float(p.get('total') or 0):,.2f}"
                for p in snap['by_payment']
            ]
            factual = 'Today by payment — ' + '; '.join(bits) + '.'
        elif any(k in ml for k in ('top product', 'best sell', 'bestseller', 'top sell')) and snap.get('top_products'):
            bits = [
                f"{t.get('product_name')} ({cur} {float(t.get('revenue') or 0):,.2f})"
                for t in snap['top_products'][:5]
            ]
            factual = 'Top products today: ' + '; '.join(bits) + '.'
        elif 'month' in ml and snap.get('monthly_revenue') is not None:
            factual = f"This month's revenue: {cur} {float(snap['monthly_revenue']):,.2f}."

        if factual:
            return jsonify({'reply': factual.strip(), 'source': 'local', 'snapshot': snap})

        ground = f"{_authorized_context_text(snap)}\n\nOperator question: {message}"
        reply = None
        source = 'local'
        try:
            from desktop.utils.ai.connectivity import get_connectivity
            from desktop.utils.ai.service import get_ai_service
            conn = get_connectivity()
            if conn.configured and conn.online:
                svc = get_ai_service()
                result = svc.chat(
                    user_message=ground,
                    api=_WebPosApi(),
                    user=g.current_user,
                    module=data.get('module') or 'dashboard',
                    history=data.get('history') or [],
                    stream_callback=None,
                    use_stream=False,
                )
                reply = (result.get('text') or '').strip()
                if reply and not result.get('error'):
                    source = 'ai'
                else:
                    reply = None
        except Exception:
            reply = None
        if not reply:
            if 'backup' in ml:
                reply = 'Open Backup Center to view last backup status or trigger a manual backup.'
            elif 'health' in ml or 'sync' in ml:
                reply = 'Open System Health for scored checks (DB, storage, cloud, sync, AI).'
            else:
                reply = (
                    f"{_sales_reply()} "
                    f"Ask about sales, profit, stock, debt, payments, or top products."
                )
            source = 'local'
        return jsonify({
            'reply': reply,
            'source': source,
            'snapshot': snap,
        })
    return _inner()


# ══════════════════════════════════════════════════════════════════════════
# REPORTS DATA / EXPORT / SEARCH / LICENSE
# ══════════════════════════════════════════════════════════════════════════

def _report_filters_from_request():
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        body = {}

    def pick(key, default=''):
        raw = request.args.get(key)
        if raw is None or raw == '':
            raw = body.get(key, default)
        return raw

    start = str(pick('start', str(date.today())) or date.today())[:10]
    end = str(pick('end', start) or start)[:10]
    return {
        'start': start,
        'end': end,
        'employee': str(pick('employee') or '').strip(),
        'payment': str(pick('payment') or '').strip(),
        'category': str(pick('category') or '').strip(),
        'customer': str(pick('customer') or '').strip(),
        'q': str(pick('q') or '').strip(),
    }


# Saved payment names differ by screen: the web till saves "Credit Sale",
# "Bank Transfer" and "Part Payment", the Main Till saves "Credit", and refunds
# save lowercase "cash". Reports group them without changing old rows (3.1.112).
_PAYMENT_GROUPS = (
    ('Cash', ('cash',)),
    ('Credit', ('credit', 'credit sale', 'credit account', 'on account')),
    ('Bank', ('bank', 'bank transfer', 'bank payment')),
    ('Part Payment', ('part payment', 'part pay', 'part-payment', 'part_payment')),
    ('M-Pesa', ('m-pesa', 'mpesa', 'm pesa', 'mobile money')),
    ('Card', ('card',)),
)


def _payment_group(name):
    key = ' '.join(str(name or '').strip().lower().split())
    for label, names in _PAYMENT_GROUPS:
        if key in names:
            return label, names
    return None, None


def _payment_filter_names(name):
    """Every saved spelling that means the chosen payment method."""
    _label, names = _payment_group(name)
    if names:
        return list(names)
    return [' '.join(str(name or '').strip().lower().split())]


def _payment_dropdown(raw_names):
    """One dropdown entry per payment method, whatever spelling was saved."""
    out = []
    seen = set()
    for raw in raw_names:
        if raw is None or str(raw).strip() == '':
            continue
        label, _names = _payment_group(raw)
        shown = label or str(raw).strip()
        if shown.lower() in seen:
            continue
        seen.add(shown.lower())
        out.append(shown)
    return sorted(out, key=lambda x: x.lower())


def _sales_where(filt, alias='s'):
    """Build WHERE for completed sales with optional filters. Returns (sql, params)."""
    from desktop.utils.financials import voided_sale_return_excluded_sql
    p = alias + '.' if alias else ''
    day = f"COALESCE(NULLIF({p}sale_date,''), date({p}created_at))"
    clauses = [
        f"{day} BETWEEN ? AND ?",
        f"COALESCE({p}status,'completed') IN ('completed','return')",
        voided_sale_return_excluded_sql(alias),
    ]
    params = [filt['start'], filt['end']]
    # Cashiers only see their own receipts unless they have reports tab
    try:
        user = getattr(g, 'current_user', None) or {}
        role = (user.get('role') or '').lower()
        if role == 'cashier' and user.get('id') and not _user_can('reports', user):
            clauses.append(f"{p}cashier_id=?")
            params.append(user['id'])
    except Exception:
        pass
    if filt.get('employee'):
        clauses.append(f"({p}cashier_name LIKE ? OR CAST({p}cashier_id AS TEXT)=?)")
        params.extend([f"%{filt['employee']}%", filt['employee']])
    if filt.get('payment'):
        names = _payment_filter_names(filt['payment'])
        marks = ','.join('?' for _ in names)
        clauses.append(f"LOWER(TRIM(COALESCE({p}payment_method,''))) IN ({marks})")
        params.extend(names)
    if filt.get('q'):
        clauses.append(f"({p}receipt_number LIKE ? OR {p}cashier_name LIKE ?)")
        like = f"%{filt['q']}%"
        params.extend([like, like])
    return ' AND '.join(clauses), params


def _query_report_bundle(db, filt):
    where, params = _sales_where(filt, 's')
    sales = _trs(db.execute(f"""
        SELECT s.id, s.receipt_number, s.cashier_id, s.cashier_name, s.total, s.discount,
               s.tax, s.payment_method, s.status, s.created_at, s.customer_id,
               s.amount_paid, s.change_amount, s.payment_tenders
        FROM sales s WHERE {where}
        ORDER BY s.created_at DESC LIMIT 5000
    """, params).fetchall())

    if filt.get('category'):
        cat = filt['category']
        ids = {
            r[0] for r in db.execute("""
                SELECT DISTINCT s.id FROM sales s
                JOIN sale_items si ON si.sale_id=s.id
                LEFT JOIN products p ON p.id=si.product_id
                WHERE """ + where.replace('s.', 's.') + """
                AND (LOWER(COALESCE(p.category,''))=LOWER(?)
                     OR LOWER(COALESCE(si.product_name,'')) LIKE ?)
            """, params + [cat, f'%{cat.lower()}%']).fetchall()
        }
        sales = [s for s in sales if s['id'] in ids]

    if filt.get('customer'):
        like = f"%{filt['customer']}%"
        cust_ids = {
            r[0] for r in db.execute(
                "SELECT id FROM customers WHERE name LIKE ? OR phone LIKE ?",
                (like, like),
            ).fetchall()
        }
        sales = [s for s in sales if s.get('customer_id') in cust_ids]

    summary = {
        'total_transactions': len(sales),
        'total_revenue': sum(float(s.get('total') or 0) for s in sales),
        'total_discounts': sum(float(s.get('discount') or 0) for s in sales),
        'total_tax': sum(float(s.get('tax') or 0) for s in sales),
        'avg_transaction': 0.0,
    }
    if summary['total_transactions']:
        summary['avg_transaction'] = summary['total_revenue'] / summary['total_transactions']
    from desktop.utils.financials import repayment_method_totals
    from desktop.utils.payment_tenders import (
        add_collected_amounts, collected_from_sales, collection_by_method,
        credit_issued_from_sales,
    )
    rolled = collected_from_sales(sales)
    extra = repayment_method_totals(db, filt['start'], filt['end'])
    for key, amount in extra.items():
        rolled[f'{key}_collected'] = round(float(rolled.get(f'{key}_collected') or 0) + amount, 2)
    rolled['collected'] = round(sum(
        float(rolled.get(f'{key}_collected') or 0)
        for key in ('cash', 'mpesa', 'card', 'bank', 'other')
    ), 2)
    summary.update(rolled)
    summary['credit_issued'] = credit_issued_from_sales(sales)
    summary['outstanding_on_sales'] = 0.0
    summary['sales_value'] = summary['total_revenue']
    if _user_can('reports') and not filt.get('category') and not filt.get('customer'):
        from desktop.utils.financials import compute_financials
        figures = compute_financials(db, filt['start'], filt['end'])
        summary['profit'] = figures['gross_profit']
        summary['gross_profit'] = figures['gross_profit']
        summary['cogs'] = figures['cogs']
        summary['paid_sales'] = figures['paid_sales']
        summary['total_revenue'] = figures['total_sales']
        summary['sales_value'] = figures['total_sales']
        summary['uncosted_revenue'] = figures['uncosted_sales']
        summary['uncosted_lines'] = figures['uncosted_lines']
        summary['uncosted_units'] = figures.get('uncosted_units', 0)
        summary['uncosted_products'] = figures.get('uncosted_products', 0)

    # Rebuild aggregates from filtered sales ids when category/customer filters applied
    sale_ids = [s['id'] for s in sales]
    top_products, by_payment, hourly, cashiers = [], [], [], []
    if sale_ids:
        placeholders = ','.join('?' * len(sale_ids))
        top_products = _trs(db.execute(f"""
            SELECT si.product_name, SUM(si.quantity) as qty_sold, SUM(si.total) as revenue
            FROM sale_items si WHERE si.sale_id IN ({placeholders})
            GROUP BY si.product_name ORDER BY revenue DESC LIMIT 50
        """, sale_ids).fetchall())
        pay_map, hour_map, cash_map = {}, {}, {}
        for s in sales:
            pm = (s.get('payment_method') or 'cash').lower()
            pay_map.setdefault(pm, {'payment_method': pm, 'count': 0, 'total': 0.0})
            pay_map[pm]['count'] += 1
            pay_map[pm]['total'] += float(s.get('total') or 0)
            hr = str(s.get('created_at') or '')[11:13] or '00'
            hour_map.setdefault(hr, {'hour': hr, 'count': 0, 'total': 0.0})
            hour_map[hr]['count'] += 1
            hour_map[hr]['total'] += float(s.get('total') or 0)
            cn = s.get('cashier_name') or '—'
            cash_map.setdefault(cn, {'cashier_name': cn, 'count': 0, 'total': 0.0})
            cash_map[cn]['count'] += 1
            cash_map[cn]['total'] += float(s.get('total') or 0)
        owed = db.execute(
            f"""SELECT COALESCE(SUM(balance),0) FROM debt_invoices
                WHERE sale_id IN ({placeholders})
                  AND status NOT IN ('cancelled')""",
            sale_ids,
        ).fetchone()
        summary['outstanding_on_sales'] = round(float(owed[0] or 0), 2)
        method_rows = add_collected_amounts(collection_by_method(sales), extra)
        by_payment = [
            {
                'payment_method': row['method'],
                'count': row['count'],
                'total': row['collected'],
            }
            for row in method_rows
        ]
        hourly = [hour_map[k] for k in sorted(hour_map.keys())]
        cashiers = sorted(cash_map.values(), key=lambda x: -x['total'])
    else:
        where2, params2 = _sales_where(filt, '')
        top_products = _trs(db.execute(f"""
            SELECT si.product_name, SUM(si.quantity) as qty_sold, SUM(si.total) as revenue
            FROM sale_items si JOIN sales ON si.sale_id=sales.id
            WHERE {where2.replace('created_at', 'sales.created_at').replace('status', 'sales.status')}
            GROUP BY si.product_name ORDER BY revenue DESC LIMIT 50
        """, params2).fetchall()) if False else []

    employees = [r[0] for r in db.execute(
        "SELECT DISTINCT cashier_name FROM sales WHERE cashier_name IS NOT NULL "
        "AND cashier_name!='' ORDER BY cashier_name"
    ).fetchall()]
    payments = _payment_dropdown([r[0] for r in db.execute(
        "SELECT DISTINCT payment_method FROM sales WHERE payment_method IS NOT NULL "
        "ORDER BY payment_method"
    ).fetchall()])
    categories = []
    try:
        categories = [r[0] for r in db.execute(
            "SELECT DISTINCT category FROM products WHERE category IS NOT NULL AND category!='' "
            "ORDER BY category"
        ).fetchall()]
    except Exception:
        pass

    shop = 'MBT POS'
    try:
        row = db.execute("SELECT value FROM system_settings WHERE key='shop_name'").fetchone()
        if row and row[0]:
            shop = row[0]
    except Exception:
        pass

    return {
        'filters': filt,
        'shop_name': shop,
        'currency': _cfg_currency(db),
        'summary': summary,
        'sales': sales,
        'top_products': top_products,
        'by_payment': by_payment,
        'collected_methods': add_collected_amounts(collection_by_method(sales), extra),
        'hourly': hourly,
        'cashiers': cashiers,
        'meta': {
            'employees': employees,
            'payment_methods': payments,
            'categories': categories,
        },
    }


def _take_export_password():
    """Password from the JSON body only. A password in the URL is refused."""
    from backend.report_file_encryption import ExportPasswordError, check_export_password
    if request.args.get('password') or request.args.get('confirm') or request.args.get('pin'):
        return None, (jsonify({
            'error': 'Send the export password in the request body, not the address.',
        }), 400)
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        body = {}
    try:
        return check_export_password(body.get('password'), body.get('confirm', body.get('password'))), None
    except ExportPasswordError as exc:
        return None, (jsonify({'error': str(exc)}), 400)


def _sealed_attachment(fmt, download_name, password, *, raw=None, path=None, report='sales', period=''):
    """Encrypt, delete any plaintext workbook, and return the download."""
    import hashlib
    from flask import Response
    from backend.report_file_encryption import export_audit_text, seal_csv, seal_pdf, seal_xlsx_file
    body = b''
    name = download_name
    mime = 'application/octet-stream'
    try:
        if fmt == 'pdf':
            body = seal_pdf(raw or b'', password)
            mime = 'application/pdf'
        elif fmt == 'csv':
            inner = download_name if str(download_name).lower().endswith('.csv') else f'{download_name}.csv'
            body = seal_csv(raw or b'', inner, password)
            mime = 'application/zip'
            name = inner[:-4] + '.zip' if inner.lower().endswith('.csv') else inner + '.zip'
        else:
            body = seal_xlsx_file(path, password)
            mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    finally:
        if path:
            try:
                os.remove(path)
            except OSError:
                pass
    digest = hashlib.sha256(body).hexdigest()
    try:
        from backend.app import log_action
        log_action(
            'report_export', 'reports',
            export_audit_text(report=report, fmt=fmt, period=period, ok=True, sha256=digest),
        )
    except Exception:
        pass
    return Response(
        body, mimetype=mime,
        headers={
            'Content-Disposition': f'attachment; filename="{name}"',
            'Cache-Control': 'no-store',
            'X-Report-Encrypted': 'aes-256',
        },
    )


def _build_simple_pdf(title, shop, period, lines, currency='KES'):
    """Minimal branded PDF (no extra deps) — valid PDF 1.4 text document."""
    import io

    def esc(s):
        return str(s).replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')

    content_lines = [
        'BT',
        '/F1 16 Tf',
        '50 780 Td',
        f'({esc(shop)}) Tj',
        '0 -24 Td',
        '/F1 12 Tf',
        f'({esc(title)}) Tj',
        '0 -16 Td',
        f'({esc(period)}) Tj',
        '0 -28 Td',
        '/F1 10 Tf',
    ]
    y_steps = 0
    for line in lines[:70]:
        content_lines.append(f'({esc(line[:110])}) Tj')
        content_lines.append('0 -13 Td')
        y_steps += 1
    content_lines.append('ET')
    stream = '\n'.join(content_lines).encode('latin-1', 'replace')

    objs = []
    objs.append(b'1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n')
    objs.append(b'2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n')
    objs.append(
        b'3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] '
        b'/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>endobj\n'
    )
    objs.append(
        f'4 0 obj<< /Length {len(stream)} >>stream\n'.encode()
        + stream + b'\nendstream\nendobj\n'
    )
    objs.append(b'5 0 obj<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>endobj\n')

    out = io.BytesIO()
    out.write(b'%PDF-1.4\n')
    offsets = [0]
    for obj in objs:
        offsets.append(out.tell())
        out.write(obj)
    xref = out.tell()
    out.write(f'xref\n0 {len(offsets)}\n'.encode())
    out.write(b'0000000000 65535 f \n')
    for off in offsets[1:]:
        out.write(f'{off:010d} 00000 n \n'.encode())
    out.write(
        f'trailer<< /Size {len(offsets)} /Root 1 0 R >>\n'
        f'startxref\n{xref}\n%%EOF\n'.encode()
    )
    return out.getvalue()


@web.route('/api/reports/data', methods=['GET'])
def reports_data():
    from backend.app import token_required
    @token_required
    def _inner():
        if not _perm('reports.view_all'):
            return jsonify({'error': 'Forbidden'}), 403
        db = _get_db()
        filt = _report_filters_from_request()
        bundle = _query_report_bundle(db, filt)
        # Cap sales in JSON for UI; full set available via export
        ui_sales = bundle['sales'][:500]
        return jsonify({
            **{k: v for k, v in bundle.items() if k != 'sales'},
            'sales': ui_sales,
            'sales_truncated': len(bundle['sales']) > 500,
            'sales_total': len(bundle['sales']),
        })
    return _inner()


@web.route('/api/reports/export', methods=['GET', 'POST'])
def reports_export():
    from backend.app import token_required
    from flask import Response, send_file
    import io
    import tempfile

    @token_required
    def _inner():
        fmt = (request.args.get('format') or (request.get_json(silent=True) or {}).get('format') or 'xlsx').lower().strip()
        if fmt not in ('xlsx', 'csv', 'pdf', 'html'):
            return jsonify({'error': 'format must be xlsx, csv, pdf, or html'}), 400
        export_password = None
        if fmt != 'html':
            export_password, password_error = _take_export_password()
            if password_error:
                return password_error
        db = _get_db()
        who = (g.current_user or {}).get('full_name') or (g.current_user or {}).get('username') or 'Web'
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')

        body = request.get_json(silent=True) or {}
        inventory_flag = str(request.args.get('inventory') or (body.get('inventory') if isinstance(body, dict) else '') or '')
        if inventory_flag in ('1', 'true', 'yes'):
            if not _user_can('inventory'):
                return jsonify({'error': 'Forbidden'}), 403
            products = _WebPosApi().get_products()
            shop = 'MBT POS'
            try:
                row = db.execute(
                    "SELECT value FROM system_settings WHERE key='shop_name'"
                ).fetchone()
                if row and row[0]:
                    shop = row[0]
            except Exception:
                pass
            cur = _cfg_currency(db)
            see_cost = _sees_cost()
            if fmt == 'csv':
                buf = io.StringIO()
                import csv as _csv
                w = _csv.writer(buf)
                headers = ['Name', 'SKU', 'Category', 'Price']
                if see_cost:
                    headers.append('Cost')
                headers.extend(['Stock', 'Min', 'Unit'])
                w.writerow(headers)
                for p in products:
                    row = [
                        p.get('name'), p.get('sku'), p.get('category'),
                        p.get('price'),
                    ]
                    if see_cost:
                        row.append(p.get('cost_price'))
                    row.extend([p.get('stock'), p.get('min_stock'), p.get('unit') or 'pcs'])
                    w.writerow(row)
                data = ('\ufeff' + buf.getvalue()).encode('utf-8')
                return _sealed_attachment(
                    'csv', f'MBT_Inventory_{stamp}.csv', export_password,
                    raw=data, report='inventory', period=stamp,
                )
            try:
                from backend.report_export_service import export_inventory_snapshot
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx')
                tmp.close()
                path = export_inventory_snapshot(
                    products, shop_name=shop, currency=cur,
                    generated_by=who, output_path=tmp.name,
                )
            except Exception:
                from backend.report_export_service import export_tabular_xlsx
                rows = [
                    [
                        p.get('name'), p.get('sku'), p.get('category'),
                        float(p.get('price') or 0), float(p.get('cost_price') or 0),
                        float(p.get('stock') or 0), float(p.get('min_stock') or 0),
                        p.get('unit') or 'pcs',
                    ]
                    for p in products
                ]
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx')
                tmp.close()
                path = export_tabular_xlsx(
                    title='Inventory',
                    headers=['Name', 'SKU', 'Category', 'Price', 'Cost', 'Stock', 'Min', 'Unit'],
                    rows=rows,
                    kinds=['text', 'text', 'text', 'currency', 'currency', 'qty', 'qty', 'text'],
                    shop_name=shop, generated_by=who, currency=cur, output_path=tmp.name,
                )
            return _sealed_attachment(
                'xlsx', f'MBT_Inventory_{stamp}.xlsx', export_password,
                path=path, report='inventory', period=stamp,
            )

        if not _perm('reports.view_all'):
            return jsonify({'error': 'Forbidden'}), 403
        filt = _report_filters_from_request()
        bundle = _query_report_bundle(db, filt)
        shop = bundle['shop_name']
        cur = bundle['currency']
        period = f"{filt['start']} to {filt['end']}"
        filt_desc = ', '.join(
            f'{k}={v}' for k, v in filt.items()
            if v and k not in ('start', 'end')
        ) or 'All sales'
        summary = bundle['summary']
        sales = bundle['sales']

        if fmt == 'html':
            # MBT-014: this page is served inline on the app origin, so every
            # database- or request-derived value is HTML-escaped and scripts
            # are limited to one nonced block by CSP.
            import secrets as _secrets
            from html import escape as _e
            _nonce = _secrets.token_urlsafe(16)
            shop_h, cur_h, period_h, filt_h, who_h = (
                _e(str(shop)), _e(str(cur)), _e(str(period)), _e(str(filt_desc)), _e(str(who)))
            rows_html = ''.join(
                f"<tr><td>{_e(str(s.get('receipt_number') or ''))}</td><td>{_e((s.get('created_at') or '')[:16])}</td>"
                f"<td>{_e(str(s.get('cashier_name') or ''))}</td><td>{_e(str(s.get('payment_method') or ''))}</td>"
                f"<td style='text-align:right'>{cur_h} {float(s.get('total') or 0):,.2f}</td></tr>"
                for s in sales[:2000]
            )
            html = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>Sales Report — {shop_h}</title>
<style>
body{{font-family:Segoe UI,sans-serif;background:#0f172a;color:#e2e8f0;padding:24px}}
h1{{color:#f8fafc}} table{{width:100%;border-collapse:collapse;margin-top:16px}}
th,td{{padding:8px 10px;border-bottom:1px solid #334155;font-size:13px}}
th{{text-align:left;color:#94a3b8;font-size:11px;text-transform:uppercase}}
.kpi{{display:inline-block;margin:8px 16px 8px 0}} .kpi b{{display:block;font-size:20px;color:#fbbf24}}
@media print{{body{{background:#fff;color:#111}} th,td{{border-color:#ccc}}}}
</style></head><body>
<h1>{shop_h}</h1>
<div style="margin:12px 0;padding:10px 12px;border:1px solid #b45309;background:#451a03;color:#fde68a">
This printout is not encrypted. Anyone who can see the paper or this page can read it.
Sale value is not the same as money collected. Credit is not cash.
</div>
<div>Sales Report · {period_h} · {filt_h}</div>
<div class="kpi"><span>Revenue</span><b>{cur_h} {summary['total_revenue']:,.2f}</b></div>
<div class="kpi"><span>Transactions</span><b>{summary['total_transactions']}</b></div>
<div class="kpi"><span>Avg</span><b>{cur_h} {summary['avg_transaction']:,.2f}</b></div>
<table><thead><tr><th>Receipt</th><th>When</th><th>Cashier</th><th>Pay</th><th>Total</th></tr></thead>
<tbody>{rows_html or '<tr><td colspan=5>No sales</td></tr>'}</tbody></table>
<p style="margin-top:24px;font-size:12px;opacity:.6">MBT POS · Generated {datetime.now().isoformat(timespec='seconds')} · {who_h}</p>
<script nonce="{_nonce}">window.onload=function(){{if(location.search.indexOf('print=1')>=0)window.print()}}</script>
</body></html>"""
            return Response(
                html, mimetype='text/html',
                headers={
                    'Content-Disposition': f'inline; filename="MBT_Report_{stamp}.html"',
                    'Content-Security-Policy': (
                        f"default-src 'none'; script-src 'nonce-{_nonce}'; "
                        "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
                    ),
                    'X-Content-Type-Options': 'nosniff',
                },
            )

        if fmt == 'csv':
            buf = io.StringIO()
            import csv as _csv
            w = _csv.writer(buf)
            w.writerow(['MBT POS Sales Report', shop, period, filt_desc])
            w.writerow([])
            w.writerow(['Receipt', 'Date', 'Cashier', 'Payment', 'Discount', 'Tax', 'Total', 'Status'])
            for s in sales:
                w.writerow([
                    s.get('receipt_number'), s.get('created_at'), s.get('cashier_name'),
                    s.get('payment_method'), s.get('discount'), s.get('tax'),
                    s.get('total'), s.get('status'),
                ])
            w.writerow([])
            w.writerow(['TOTAL', '', '', '', summary['total_discounts'], summary['total_tax'],
                        summary['total_revenue'], f"{summary['total_transactions']} txns"])
            data = ('\ufeff' + buf.getvalue()).encode('utf-8')
            return _sealed_attachment(
                'csv', f'MBT_Sales_{stamp}.csv', export_password,
                raw=data, report='sales', period=period,
            )

        if fmt == 'pdf':
            lines = [
                f"Revenue: {cur} {summary['total_revenue']:,.2f}",
                f"Transactions: {summary['total_transactions']}",
                f"Average: {cur} {summary['avg_transaction']:,.2f}",
                f"Discounts: {cur} {summary['total_discounts']:,.2f}",
                f"Filters: {filt_desc}",
                '',
                'Top products:',
            ]
            for t in (bundle.get('top_products') or [])[:15]:
                lines.append(
                    f"  {t.get('product_name')}: qty {float(t.get('qty_sold') or 0):g} · "
                    f"{cur} {float(t.get('revenue') or 0):,.2f}"
                )
            lines.append('')
            lines.append('Recent receipts:')
            for s in sales[:40]:
                lines.append(
                    f"  {s.get('receipt_number')}  {(s.get('created_at') or '')[:16]}  "
                    f"{s.get('cashier_name') or ''}  {cur} {float(s.get('total') or 0):,.2f}"
                )
            lines.append('')
            lines.append(f'Generated by {who} · MBT POS')
            pdf = _build_simple_pdf('Sales Report', shop, period, lines, cur)
            return _sealed_attachment(
                'pdf', f'MBT_Sales_{stamp}.pdf', export_password,
                raw=pdf, report='sales', period=period,
            )

        # xlsx — prefer shared export engine when possible
        try:
            from backend.export_engine import export_sales_report
            items_by_sale = {}
            if sales:
                ids = [s['id'] for s in sales]
                # chunk IN queries
                for i in range(0, len(ids), 400):
                    chunk = ids[i:i + 400]
                    ph = ','.join('?' * len(chunk))
                    for row in db.execute(
                        f"SELECT * FROM sale_items WHERE sale_id IN ({ph})", chunk
                    ).fetchall():
                        d = dict(row)
                        items_by_sale.setdefault(d['sale_id'], []).append(d)
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx')
            tmp.close()
            sections = (request.get_json(silent=True) or {}).get('sections')
            open_invoices = []
            try:
                open_invoices = [
                    dict(row) for row in db.execute(
                        """SELECT di.invoice_number, di.balance, di.status, di.due_date,
                                  di.created_at, c.name AS customer_name
                           FROM debt_invoices di
                           LEFT JOIN customers c ON c.id = di.customer_id
                           WHERE COALESCE(di.status,'') NOT IN ('paid','cancelled')
                             AND COALESCE(di.balance,0) > 0.009"""
                    ).fetchall()
                ]
            except Exception:
                open_invoices = []
            outstanding = sum(float(row.get('balance') or 0) for row in open_invoices)
            names = {row.get('customer_name') for row in open_invoices if row.get('customer_name')}
            path = export_sales_report(
                sales, items_by_sale, shop_name=shop,
                start_date=filt['start'], end_date=filt['end'],
                output_path=tmp.name, currency=cur,
                products_data=_WebPosApi().get_products() if _user_can('inventory') else None,
                debt_summary={
                    'outstanding': {'total': outstanding},
                    'overdue': {'total': 0},
                    'today_collected': {'total': 0},
                    'customers_with_debt': len(names),
                },
                debt_invoices=open_invoices,
                generated_by=who, filters=filt_desc,
                sections=sections,
            )
            return _sealed_attachment(
                'xlsx', f'MBT_Sales_{stamp}.xlsx', export_password,
                path=path, report='sales', period=period,
            )
        except Exception:
            from backend.report_export_service import export_tabular_xlsx
            rows = [
                [
                    s.get('receipt_number'), s.get('created_at'), s.get('cashier_name'),
                    s.get('payment_method'), float(s.get('discount') or 0),
                    float(s.get('tax') or 0), float(s.get('total') or 0),
                    s.get('status'),
                ]
                for s in sales
            ]
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx')
            tmp.close()
            path = export_tabular_xlsx(
                title='Sales Report',
                headers=['Receipt', 'Date', 'Cashier', 'Payment', 'Discount', 'Tax', 'Total', 'Status'],
                rows=rows,
                kinds=['text', 'datetime', 'text', 'text', 'currency', 'currency', 'currency', 'text'],
                shop_name=shop, period=period, generated_by=who, filters=filt_desc,
                currency=cur, output_path=tmp.name,
                total_cols={5: (summary['total_discounts'], 'currency'),
                            6: (summary['total_tax'], 'currency'),
                            7: (summary['total_revenue'], 'currency')},
            )
            return _sealed_attachment(
                'xlsx', f'MBT_Sales_{stamp}.xlsx', export_password,
                path=path, report='sales', period=period,
            )
    return _inner()


@web.route('/api/search', methods=['GET'])
def global_search():
    from backend.app import token_required
    @token_required
    def _inner():
        q = (request.args.get('q') or '').strip()
        if len(q) < 2:
            return jsonify({'results': [], 'q': q})
        like = f'%{q}%'
        db = _get_db()
        results = []
        ql = q.lower()

        # Settings / navigation shortcuts (always available)
        nav_hits = [
            ('Dashboard', 'Overview & KPIs', '/', ('dashboard', 'home', 'overview', 'kpi')),
            ('Point of Sale', 'Create a sale', '/pos', ('pos', 'sale', 'checkout')),
            ('Inventory', 'Products & stock', '/inventory', ('inventory', 'stock', 'product')),
            ('Debt Management', 'Invoices & credit', '/debt', ('debt', 'credit', 'invoice')),
            ('Reports', 'Sales analytics', '/reports', ('report', 'analytics')),
            ('Notifications', 'Alerts inbox', '/notifications', ('notif', 'alert')),
            ('System Health', 'Infrastructure status', '/health', ('health', 'status', 'tunnel')),
            ('Backup', 'Local & cloud backup', '/backup', ('backup', 'restore')),
            ('Settings', 'Shop & appearance', '/settings', ('setting', 'theme', 'config')),
            ('Users & Access', 'Staff accounts', '/users', ('user', 'staff', 'employee')),
            ('License', 'Plan & activation', '/license', ('license', 'plan')),
        ]
        for title, subtitle, href, keys in nav_hits:
            if ql in title.lower() or ql in subtitle.lower() or any(ql in k for k in keys):
                results.append({
                    'type': 'setting', 'id': href,
                    'title': title, 'subtitle': subtitle, 'href': href,
                })

        if _user_can('sales') or _user_can('reports'):
            for r in db.execute("""
                SELECT id, receipt_number, total, cashier_name, created_at
                FROM sales WHERE receipt_number LIKE ? OR cashier_name LIKE ?
                ORDER BY created_at DESC LIMIT 8
            """, (like, like)).fetchall():
                results.append({
                    'type': 'sale', 'id': r['id'],
                    'title': r['receipt_number'] or f"Sale #{r['id']}",
                    'subtitle': f"{r['cashier_name'] or ''} · {r['created_at']}",
                    'meta': float(r['total'] or 0),
                    'href': '/reports',
                })
        if _user_can('inventory'):
            for r in db.execute("""
                SELECT id, name, sku, stock, price FROM products
                WHERE COALESCE(is_active,1)=1 AND (name LIKE ? OR sku LIKE ? OR barcode LIKE ?)
                ORDER BY name LIMIT 8
            """, (like, like, like)).fetchall():
                results.append({
                    'type': 'product', 'id': r['id'],
                    'title': r['name'],
                    'subtitle': f"SKU {r['sku'] or '—'} · stock {r['stock']}",
                    'meta': float(r['price'] or 0),
                    'href': '/inventory',
                })
        if _user_can('customers') or _user_can('debt'):
            for r in db.execute("""
                SELECT id, name, phone FROM customers
                WHERE name LIKE ? OR phone LIKE ? OR email LIKE ?
                ORDER BY name LIMIT 8
            """, (like, like, like)).fetchall():
                results.append({
                    'type': 'customer', 'id': r['id'],
                    'title': r['name'],
                    'subtitle': r['phone'] or '',
                    'href': '/debt',
                })
            try:
                for r in db.execute("""
                    SELECT di.id, di.invoice_no, di.balance, di.status, c.name as customer
                    FROM debt_invoices di
                    LEFT JOIN customers c ON c.id=di.customer_id
                    WHERE di.invoice_no LIKE ? OR c.name LIKE ? OR c.phone LIKE ?
                    ORDER BY di.created_at DESC LIMIT 8
                """, (like, like, like)).fetchall():
                    results.append({
                        'type': 'debt', 'id': r['id'],
                        'title': r['invoice_no'] or f"Invoice #{r['id']}",
                        'subtitle': f"{r['customer'] or '—'} · {r['status']}",
                        'meta': float(r['balance'] or 0),
                        'href': '/debt',
                    })
            except Exception:
                pass
        if _user_can('users'):
            for r in db.execute("""
                SELECT id, username, full_name, role FROM users
                WHERE username LIKE ? OR full_name LIKE ?
                LIMIT 5
            """, (like, like)).fetchall():
                results.append({
                    'type': 'user', 'id': r['id'],
                    'title': r['full_name'] or r['username'],
                    'subtitle': f"{r['role']} · @{r['username']}",
                    'href': '/users',
                })
        # Deduplicate by type+id while preserving order
        seen, uniq = set(), []
        for item in results:
            key = (item.get('type'), item.get('id'))
            if key in seen:
                continue
            seen.add(key)
            uniq.append(item)
        return jsonify({'results': uniq[:40], 'q': q})
    return _inner()


@web.route('/api/license/status', methods=['GET'])
def license_status():
    from backend.app import token_required
    @token_required
    def _inner():
        role = (g.current_user.get('role') or '').lower()
        if role in ('cashier', 'viewer', 'manager', 'admin', 'superadmin'):
            if not _perm('license.manage'):
                return jsonify({'error': 'Forbidden'}), 403
        elif not _can_view_license_details():
            return jsonify({'error': 'Forbidden'}), 403
        info = {
            'state': 'unknown',
            'is_valid': False,
            'plan': '—',
            'plan_name': 'Unavailable',
            'days_remaining': None,
            'expiry_date': None,
            'device_id': None,
            'source': 'fallback',
        }
        try:
            from licensing.license_engine import LicenseEngine
            engine = LicenseEngine(_BASE_DIR)
            engine.revalidate()
            info = engine.get_status_dict()
            info['source'] = 'license_engine'
        except Exception as e:
            info['error'] = str(e)
            # Soft fallback from version / settings
            ver = _app_version_info()
            info.update({
                'plan_name': 'MBT POS',
                'state': 'unknown',
                'version': ver.get('version'),
            })
        return jsonify(info)
    return _inner()


def _finance_api():
    from backend.app import g
    from desktop.utils.api_client import APIClient
    user = g.current_user or {}
    api = APIClient()
    api._role = (user.get('role') or '').lower()
    api._user_id = user.get('id')
    api._username = user.get('username') or user.get('full_name') or ''
    return api


def _finance_post_status(result) -> int:
    """3.1.116: a past-dated expense, transfer or journal parked for approval
    is not an error. It used to come back as HTTP 400 with a pending body."""
    if isinstance(result, dict):
        if result.get('success'):
            return 201
        if result.get('pending_approval') and not result.get('error'):
            return 202
    return 400


def _finance_json(result, ok_status=200):
    from flask import jsonify
    if isinstance(result, dict) and result.get('error') and not result.get('success'):
        code = 403 if 'permission' in str(result.get('error')).lower() else 400
        return jsonify(result), code
    return jsonify(result), ok_status


@web.route('/api/finance/summary', methods=['GET'])
def finance_summary_http():
    from backend.app import token_required

    @token_required
    def _inner():
        api = _finance_api()
        summary = api.accounting_dashboard()
        if isinstance(summary, dict) and summary.get('error'):
            return _finance_json(summary)
        return _finance_json({
            'summary': summary,
            'cash': api.accounting_cash_position(),
            'currency': api.accounting_currency(),
        })

    return _inner()


@web.route('/api/finance/expenses', methods=['GET', 'POST'])
def finance_expenses_http():
    from backend.app import token_required

    @token_required
    def _inner():
        api = _finance_api()
        if request.method == 'GET':
            return _finance_json(api.accounting_expenses(
                request.args.get('start'), request.args.get('end'),
            ))
        result = api.accounting_create_expense(request.json or {})
        return _finance_json(result, _finance_post_status(result))

    return _inner()


@web.route('/api/finance/expenses/<int:expense_id>/reverse', methods=['POST'])
def finance_reverse_expense_http(expense_id):
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.json or {}
        result = _finance_api().accounting_reverse_expense(
            expense_id, str(data.get('reason') or ''),
        )
        return _finance_json(result)

    return _inner()


@web.route('/api/finance/transfers', methods=['POST'])
def finance_transfer_http():
    from backend.app import token_required

    @token_required
    def _inner():
        result = _finance_api().accounting_create_transfer(request.json or {})
        return _finance_json(result, _finance_post_status(result))

    return _inner()


@web.route('/api/finance/sale-journals/backfill', methods=['GET', 'POST'])
def finance_sale_journal_backfill_http():
    from backend.app import token_required

    @token_required
    def _inner():
        api = _finance_api()
        if request.method == 'GET':
            result = api.sale_journal_backfill_preview()
        else:
            result = api.apply_sale_journal_backfill()
        if isinstance(result, dict) and result.get('error') and not result.get('success'):
            code = int(result.get('status') or 400)
            return jsonify(result), code
        return jsonify(result), 200

    return _inner()


@web.route('/api/finance/duplicate-cogs/repair', methods=['GET', 'POST'])
def finance_duplicate_cogs_repair_http():
    from backend.app import token_required

    @token_required
    def _inner():
        api = _finance_api()
        if request.method == 'GET':
            result = api.duplicate_cogs_repair_preview()
        else:
            result = api.apply_duplicate_cogs_repair()
        if isinstance(result, dict) and result.get('error') and not result.get('success'):
            code = int(result.get('status') or 400)
            return jsonify(result), code
        return jsonify(result), 200

    return _inner()


@web.route('/api/finance/cost-corrections/redate', methods=['GET', 'POST'])
def finance_cost_correction_redate_http():
    from backend.app import token_required

    @token_required
    def _inner():
        api = _finance_api()
        if request.method == 'GET':
            result = api.cost_correction_redate_preview()
        else:
            result = api.apply_cost_correction_redate()
        if isinstance(result, dict) and result.get('error') and not result.get('success'):
            code = int(result.get('status') or 400)
            return jsonify(result), code
        return jsonify(result), 200

    return _inner()


@web.route('/api/finance/journals', methods=['GET', 'POST'])
def finance_journals_http():
    from backend.app import token_required

    @token_required
    def _inner():
        api = _finance_api()
        if request.method == 'GET':
            return _finance_json(api.accounting_journals(
                request.args.get('start'), request.args.get('end'),
            ))
        result = api.accounting_post_manual(request.json or {})
        return _finance_json(result, _finance_post_status(result))

    return _inner()


@web.route('/api/finance/reports/trial-balance', methods=['GET'])
def finance_trial_balance_http():
    from backend.app import token_required

    @token_required
    def _inner():
        return _finance_json(_finance_api().accounting_trial_balance(
            request.args.get('as_of'), request.args.get('start'),
        ))

    return _inner()


@web.route('/api/finance/reports/pnl', methods=['GET'])
def finance_pnl_http():
    from backend.app import token_required

    @token_required
    def _inner():
        return _finance_json(_finance_api().accounting_pnl(
            request.args.get('start'), request.args.get('end'),
        ))

    return _inner()


def _print_api():
    """The signed-in shop user. The browser does not choose the printer bytes."""
    from desktop.utils.api_client import APIClient
    user = g.current_user or {}
    api = APIClient()
    api._user_id = user.get('id')
    api._username = user.get('username')
    api._role = user.get('role')
    return api


@web.route('/api/print/direct', methods=['POST'])
def print_direct_http():
    """Print a saved receipt on the shop printer. No browser print dialog."""
    from backend.app import token_required

    @token_required
    def _inner():
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({'error': 'The printer does not accept that request.'}), 400
        blocked = {'payload', 'escpos', 'bytes', 'commands', 'raw', 'printer_host'}
        if blocked.intersection(data):
            return jsonify({'error': 'The printer does not accept raw commands from the browser.'}), 400
        kind = data.get('kind')
        record_id = data.get('id')
        if record_id in (None, ''):
            return jsonify({'error': 'Choose a saved receipt first.'}), 400
        result = _print_api().print_saved_document(kind, record_id, reprint=bool(data.get('reprint')))
        if result.get('status') == 403:
            return jsonify(result), 403
        if result.get('error') and not result.get('printed'):
            return jsonify(result), 400
        return jsonify(result)

    return _inner()


@web.route('/api/print/pdf', methods=['GET'])
def print_pdf_http():
    """Save the same receipt text as a PDF. Nothing is sent to a printer."""
    from backend.app import token_required

    @token_required
    def _inner():
        from flask import Response
        from printing.direct import render_text
        from printing.sale_documents import lines_to_pdf
        kind = request.args.get("kind")
        record_id = request.args.get("id")
        if record_id in (None, ""):
            return jsonify({"error": "Choose a saved receipt first."}), 400
        db = _get_db()
        try:
            reprint = str(request.args.get("reprint") or "").lower() in ("1", "true", "yes")
            rendered = render_text(db, kind, record_id, _print_api()._print_actor(), reprint=reprint)
        finally:
            db.close()
        if rendered.get("error"):
            status = 403 if rendered.get("status") == 403 else 400
            return jsonify(rendered), status
        paper = str(request.args.get("paper") or rendered.get("paper") or "80")
        blob = lines_to_pdf((rendered.get("text") or "").splitlines(), paper)
        name = rendered.get("reference") or "receipt"
        return Response(
            blob,
            mimetype="application/pdf",
            headers={"Content-Disposition": f"attachment; filename={name}.pdf"},
        )

    return _inner()


@web.route('/api/print/status', methods=['GET'])
def print_status_http():
    """Printer diagnostics for an admin. Cashiers cannot change this."""
    from backend.app import token_required

    @token_required
    def _inner():
        role = str((g.current_user or {}).get('role') or '').lower()
        if role not in ('admin', 'superadmin'):
            return jsonify({'error': 'You cannot change printer settings.'}), 403
        from printing.printer_engine import list_installed_printers, probe_printer
        from printing.sale_documents import load_settings
        db = _get_db()
        cfg = load_settings(db)
        probe = probe_printer(cfg)
        last = None
        try:
            row = db.execute(
                "SELECT label, status, reason, created_at FROM print_jobs ORDER BY id DESC LIMIT 1"
            ).fetchone()
            last = dict(row) if row else None
        except Exception:
            last = None
        return jsonify({
            'printer_name': cfg.get('printer_name') or '',
            'printer_connection': cfg.get('printer_connection') or '',
            'printer_host': cfg.get('printer_host') or '',
            'paper_size': cfg.get('paper_size') or '80',
            'printer_language': cfg.get('printer_language') or '',
            'available': bool(probe.get('available')),
            'reason': probe.get('reason') or '',
            'installed': list_installed_printers(),
            'last_job': last,
        })

    return _inner()


try:
    from backend.issues_routes import register_issue_routes
    register_issue_routes(web)
except Exception:
    import logging
    logging.getLogger('web').exception('Issues Centre routes were not registered')

try:
    from backend.restock_http import register_restock_routes
    register_restock_routes(web)
except Exception:
    import logging
    logging.getLogger('web').exception('Restock list routes were not registered')

try:
    from backend.ops_routes import register_ops_routes
    register_ops_routes(web)
except Exception:
    import logging
    logging.getLogger('web').exception('Shop operations routes were not registered')
