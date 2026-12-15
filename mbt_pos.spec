# -*- mode: python ; coding: utf-8 -*-
# MBT POS - PyInstaller Spec (onedir — reliable updates, no python DLL extract errors)
# MugoByte Technologies | mugobyte.com
# Build with: python -m PyInstaller mbt_pos.spec

import json
import os
HERE = os.path.abspath(SPECPATH)

_cf_bin = os.path.join(HERE, 'tools', 'cloudflared.exe')
_extra_binaries = [(_cf_bin, '.')] if os.path.isfile(_cf_bin) else []


def _runtime_version_manifest():
    """Create the packaged manifest without a self-referential installer hash."""
    source = os.path.join(HERE, 'version.json')
    with open(source, encoding='utf-8-sig') as f:
        payload = json.load(f)
    payload['checksum_sha256'] = ''
    target = os.path.join(HERE, 'build', '_release_manifest', 'version.json')
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(payload, f, indent=4)
        f.write('\n')
    return target

def _web_datas_without_node_modules():
    """Ship web/ for Flask routes + dashboard-ui/dist only (skip node_modules/src)."""
    web_root = os.path.join(HERE, 'web')
    out = []
    skip_dirs = {'node_modules', '.git', '__pycache__', 'src'}
    for root, dirs, files in os.walk(web_root):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        rel_root = os.path.relpath(root, HERE)
        for f in files:
            if f.endswith(('.map', '.ts', '.tsx')) and 'dashboard-ui' in rel_root and 'dist' not in rel_root:
                continue
            src = os.path.join(root, f)
            out.append((src, rel_root))
    return out


def _safe_config_datas():
    """Bundle config code and public templates only.

    Runtime vendor credentials belong in the per-machine AppData configuration
    or a server-side proxy. A local deploy file must never enter an installer.
    """
    config_root = os.path.join(HERE, 'config')
    allowed_files = {
        '__init__.py',
        'deploy.py',
        'cloud_config.example.json',
        'deploy.local.json.example',
        'web_config.json',
    }
    return [
        (os.path.join(config_root, name), 'config')
        for name in sorted(allowed_files)
        if os.path.isfile(os.path.join(config_root, name))
    ]

a = Analysis(
    [os.path.join(HERE, 'launcher.py')],
    pathex=[HERE],
    binaries=_extra_binaries,
    datas=[
        (os.path.join(HERE, 'assets'),      'assets'),
        (os.path.join(HERE, 'printing'),    'printing'),
        (os.path.join(HERE, 'diagnostics'), 'diagnostics'),
        (_runtime_version_manifest(), '.'),
    ] + _safe_config_datas() + _web_datas_without_node_modules() + (
        [(os.path.join(HERE, 'web_launcher.py'), '.')]
        if os.path.exists(os.path.join(HERE, 'web_launcher.py')) else []
    ),
    hiddenimports=[
        'PyQt5', 'PyQt5.QtWidgets', 'PyQt5.QtCore', 'PyQt5.QtGui', 'PyQt5.sip',
        'PyQt5.QtSvg',
        'jwt', 'jwt.algorithms',
        'bcrypt', 'cffi', '_cffi_backend',
        'requests', 'urllib3', 'charset_normalizer', 'certifi', 'idna',
        'openpyxl', 'openpyxl.styles', 'openpyxl.utils',
        'openpyxl.chart', 'openpyxl.chart.bar_chart', 'et_xmlfile',
        'pypdf', 'pypdf._writer', 'pypdf._encryption',
        # pycryptodomex is the pip name; its import name is Cryptodome (used by
        # pyzipper for AES report zips). The pip name logged 'Hidden import not found'.
        'pyzipper', 'Cryptodome',
        'msoffcrypto', 'msoffcrypto.format.ooxml', 'msoffcrypto.method.ecma376_agile',
        'olefile',
        'flask', 'flask_cors', 'werkzeug', 'werkzeug.utils',
        'werkzeug.routing', 'werkzeug.exceptions', 'werkzeug.serving',
        'click',
        'serial', 'serial.tools', 'serial.tools.list_ports',
        'sqlite3', '_sqlite3',
        'hashlib', 'hmac', 'base64', 'json', 'threading',
        'logging', 'logging.handlers',
        'email', 'email.mime', 'email.mime.text',
        'mbt_paths',
        'roles',
        'licensing.activation_ui',
        'licensing.license_engine',
        'licensing.license_service',
        'licensing.license_service',
        'backend.cloud.notification_engine',
        'backend.cloud.report_engine',
        'backend.cloud.device_service',
        'backend.cloud.command_center',
        'backend.export_engine',
        'backend.internet_monitor',
        'diagnostics.diagnostic_engine',
        'printing.printer_engine',
        'desktop.wizard.setup_wizard',
        'desktop.utils.theme',
        'desktop.utils.widgets',
        'desktop.utils.api_client',
        'desktop.utils.log_config',
        'desktop.tabs.admin_tab',
        'desktop.tabs.dashboard_tab',
        'desktop.tabs.sales_tab',
        'desktop.tabs.inventory_tab',
        'desktop.tabs.consumption_tab',
        'desktop.tabs.debt_tab',
        'desktop.tabs.finance_tab',
        'desktop.tabs.reports_tab',
        'desktop.tabs.notes_tab',
        'desktop.tabs.settings_tab',
        'desktop.tabs.diagnostics_tab',
        'desktop.tabs.ai_ops_tab',
        'desktop.tabs.license_tab',
        'desktop.tabs.security_tab',
        'desktop.utils.payment_tenders',
        'desktop.utils.stock_layers',
        'backend.void_requests',
        'backend.backdate_requests',
        'backend.sale_lines',
        'backend.audit_detail',
        'backend.cloud_backup',
        'backend.local_db_backup',
        'desktop.pos',
        'desktop.pos.layout_ids',
        'desktop.pos.panel_factory',
        'desktop.pos.layouts',
        'desktop.pos.layouts.shells',
        'backend.app',
        'backend.web_service',
        'backend.cloudflare_setup',
        'backend.updater',
        'config.deploy',
        'backend.db_backup',
        'web', 'web.web_routes',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter', 'matplotlib', 'numpy', 'pandas',
        'scipy', 'PIL', 'cv2', 'tensorflow',
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='MBT_POS',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    manifest=os.path.join(HERE, 'mbt_pos.manifest'),
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(HERE, 'assets', 'mbt_icon.ico')
         if os.path.exists(os.path.join(HERE, 'assets', 'mbt_icon.ico'))
         else None,
    version=os.path.join(HERE, 'file_version_info.txt')
         if os.path.exists(os.path.join(HERE, 'file_version_info.txt'))
         else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='MBT_POS',
)
