"""
MBT POS — Auto Update Engine
MugoByte Technologies | mugobyte.com

Checks the public releases repository for a newer version, downloads it
silently in the background, verifies SHA-256, and installs when POS is idle.
The source repository is only a fallback, so tills keep updating after
MugoJnr/mbt-pos is made private.

Flow:
  1. 60s after startup → check the public releases feed, then the legacy one
  2. If newer → download installer (resumable) to TEMP / updates folder
  3. Verify SHA-256 (release metadata or sidecar asset)
  4. When idle (no cart/modal/critical UI) → silent install via elevated
     scheduled task helper, then restart only on success
  5. Manual Update button remains as fallback (legacy PCs / missing checksum)

Elevation: installer registers least-privilege task MBT_POS_UpdateHelper
(SYSTEM/Highest, on-demand). Unattended path never prompts UAC.
Legacy installs without the task: one-time UAC on manual install, then
helper can be staged for future silent updates (see docs/UNATTENDED_UPDATES.md).

Never blocks the UI. Never interrupts a sale.
The privileged helper never executes arbitrary commands.
"""
import os
import sys
import json
import re
import time
import uuid
import shutil
import logging
import hashlib
import tempfile
import threading
import urllib.request
import urllib.error
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# Public installer feed first, legacy source repo second. See release_repos.py.
from backend.release_repos import (  # noqa: E402
    ASSET_NAME,
    CHECKSUM_ASSET_NAMES,
    PUBLIC_RELEASE_REPO,
    RELEASE_REPOS,
    latest_installer_url,
    pick_best_release,
    release_api_url,
)

GITHUB_REPO = PUBLIC_RELEASE_REPO
GITHUB_API = release_api_url(PUBLIC_RELEASE_REPO)
GITHUB_LATEST_DOWNLOAD = latest_installer_url(PUBLIC_RELEASE_REPO)
# A private repo, or a public repo with no releases yet, answers 404.
# 403 is also used for rate limits, so it is retried like any other error.
_MISSING_RELEASE_STATUS = frozenset({404})
# Broken onefile release — never offer or install (Python DLL error on update)
BLOCKED_VERSIONS = frozenset({'2.3.5'})

# ── Retry / interval settings ─────────────────────────────────────────────────
# First look is one minute after the till is open. Later looks are every few
# minutes, on a background thread, so the sale screen does not wait.
from backend.update_session import (  # noqa: E402
    DOWNLOAD_RETRY_INTERVAL,
    FIRST_CHECK_DELAY,
    MAX_INSTALLER_BYTES,
    MIN_INSTALLER_BYTES,
    RECHECK_INTERVAL,
    RETRY_INTERVAL,
    cached_installer_action,
    is_newer_release,
)
DOWNLOAD_TIMEOUT  = 3600        # 1 hour — tolerate very slow shop networks (~12 KB/s)
REQUEST_TIMEOUT   = 8           # API call timeout (fail-open when GitHub/Portal down)
FETCH_RETRIES     = 3
EXPECTED_INSTALLER_BYTES = 40_000_000  # ~45 MB; used for resume detection
DOWNLOAD_CHUNK = 65536
MAX_DOWNLOAD_ATTEMPTS = 5
INSTALL_FAIL_COOLDOWN_SEC = 6 * 3600
MAX_AUTO_FAILS = 3
HELPER_TASK_NAME = 'MBT_POS_UpdateHelper'
UPDATER_MUTEX_NAME = 'Global\\MBT_POS_UpdateEngine'
INSTALLER_NAME_RE = re.compile(r'^MBT_POS_Setup(_v[\d.]+)?\.exe$', re.IGNORECASE)


class _DownloadSuperseded(Exception):
    """The in-flight download is no longer the newest requested release."""


def _ensure_ssl_certs():
    """PyInstaller builds need certifi path for HTTPS (GitHub API)."""
    try:
        import certifi
        bundle = certifi.where()
        os.environ.setdefault('SSL_CERT_FILE', bundle)
        os.environ.setdefault('REQUESTS_CA_BUNDLE', bundle)
    except Exception:
        pass


# ── Version comparison helper (no external dep needed) ────────────────────────
def _parse_version(v: str) -> tuple:
    """Parse 'v1.2.3' or '1.2.3' into (1, 2, 3) tuple for comparison."""
    v = v.lstrip('v').strip()
    try:
        parts = [int(x) for x in v.split('.')[:3]]
        while len(parts) < 3:
            parts.append(0)
        return tuple(parts)
    except Exception:
        return (0, 0, 0)


def _version_gt(a: str, b: str) -> bool:
    """Return True if version a is greater than version b."""
    return _parse_version(a) > _parse_version(b)


def _version_lt(a: str, b: str) -> bool:
    """Return True if version a is less than version b."""
    return _parse_version(a) < _parse_version(b)


UPDATE_LOG = os.path.join(tempfile.gettempdir(), 'mbt_update.log')

_MUTEX_HANDLE = None
_MUTEX_HANDLES = []


def _log_update(msg: str):
    try:
        with open(UPDATE_LOG, 'a', encoding='utf-8') as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")
    except Exception:
        pass


def read_last_install_result() -> str:
    try:
        with open(UPDATE_LOG, encoding='utf-8') as f:
            lines = f.readlines()
        for line in reversed(lines):
            if 'Install OK' in line:
                return 'OK'
            if 'Install FAILED' in line:
                return 'FAILED'
    except Exception:
        pass
    return ''


def read_last_install_error() -> str:
    """Return the most recent install failure detail from mbt_update.log."""
    try:
        with open(UPDATE_LOG, encoding='utf-8') as f:
            lines = f.readlines()
        for line in reversed(lines):
            if 'Install FAILED' in line:
                return line.strip()
    except Exception:
        pass
    return ''


def _read_update_log_tail(n: int = 40) -> list:
    try:
        with open(UPDATE_LOG, encoding='utf-8', errors='replace') as f:
            return f.readlines()[-n:]
    except Exception:
        return []


def _file_has_motw(path: str) -> bool:
    """True if Windows Mark-of-the-Web is still on the file."""
    if sys.platform != 'win32' or not path:
        return False
    try:
        zone = path + ':Zone.Identifier'
        return os.path.exists(zone)
    except Exception:
        return False


def _free_disk_bytes(folder: str) -> int:
    try:
        import shutil
        return shutil.disk_usage(folder).free
    except Exception:
        return 0


def _is_admin() -> bool:
    if sys.platform != 'win32':
        return True
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def diagnose_download_error(exc: Exception, is_online: bool) -> dict:
    """Classify a failed update download and suggest what to do."""
    msg = str(exc).lower()
    if not is_online:
        return {
            'category': 'offline',
            'title': 'No internet connection',
            'message': (
                'MBT POS is offline, so the update could not download.\n\n'
                'Connect this PC to the internet. The app will retry automatically '
                'when the connection returns.'),
            'retry': True,
        }
    if 'timed out' in msg or 'timeout' in msg:
        return {
            'category': 'timeout',
            'title': 'Slow internet — still downloading',
            'message': (
                'The shop internet is slow, so the update is taking longer than usual.\n\n'
                'No action needed. MBT POS keeps trying in the background every '
                '30 minutes and continues where it left off.\n\n'
                'Sales are not affected. The gold Update button appears when the '
                'download is complete.'),
            'retry': True,
        }
    if '403' in msg or '404' in msg or 'github' in msg:
        return {
            'category': 'github_blocked',
            'title': 'Cannot reach GitHub',
            'message': (
                'This PC cannot download updates from GitHub.\n\n'
                'The shop network or antivirus may be blocking github.com.\n'
                'Ask your IT person to allow github.com, or install the update '
                'manually from a USB stick.'),
            'retry': True,
        }
    if 'ssl' in msg or 'certificate' in msg:
        return {
            'category': 'ssl',
            'title': 'Secure connection failed',
            'message': (
                'The update server connection failed (security / SSL error).\n\n'
                'Check the shop internet connection and try again later.'),
            'retry': True,
        }
    if 'permission' in msg or 'access' in msg:
        return {
            'category': 'disk_permission',
            'title': 'Cannot save update file',
            'message': (
                'Windows would not let MBT POS save the update to the temp folder.\n\n'
                'Free some disk space or ask an administrator to check this PC.'),
            'retry': True,
        }
    return {
        'category': 'download_unknown',
        'title': 'Update download failed',
        'message': (
            f'The update could not download.\n\nDetails: {exc}\n\n'
            'MBT POS will retry automatically.'),
        'retry': True,
    }


# One short line per install failure, shown on the till's update strip and
# the dashboard notice instead of a generic "Install failed".
INSTALL_FAILURE_LINES = {
    'uac_denied': 'Windows permission was declined. Click Try again and choose Yes.',
    'damaged': 'Download was damaged. Trying a fresh download.',
    'missing_file': (
        'The update file is missing, maybe removed by antivirus. '
        'Downloading it again.'),
    'blocked_folder': (
        'The update file was in a folder MBT POS does not trust. '
        'Downloading it again.'),
    'installer_exit': 'The installer stopped with error code {code}. Click Try again.',
    'helper_timeout': 'The update helper did not finish in time. Click Try again.',
    'helper_failed': (
        'The update helper could not install the update. '
        'Click Try again and choose Yes if Windows asks.'),
    'low_disk': 'Not enough free disk space. Free about 200 MB, then click Try again.',
    'smartscreen': (
        'Windows blocked the installer. Click Try again. If Windows warns you, '
        'choose More info, then Run anyway.'),
    'access_denied': (
        'Windows did not let the update change Program Files. '
        'Click Try again and choose Yes.'),
    'checksum_missing': (
        'This release has no security checksum yet. '
        'Wait a few minutes, then click Try again.'),
    'not_signed': (
        'This release cannot install on its own. '
        'Click Install now and choose Yes when Windows asks.'),
    'helper_missing': (
        'Automatic install needs one approval first. '
        'Click Install now and choose Yes when Windows asks.'),
    'deferred': 'Automatic install was put off. Click Install now to install it.',
    'busy': 'An update install is already running. Wait for it to finish.',
    'launch_failed': 'The installer could not be started. Click Try again.',
    'install_unknown': 'The update did not install. Click Try again.',
    'superseded': (
        'A newer update is available. The older installer will not be used. '
        'Downloading the newest release.'),
}

# Not real failures: the update is still ready and the cashier can install it.
SOFT_INSTALL_CATEGORIES = frozenset({'deferred', 'not_signed', 'helper_missing', 'busy'})

# The cached installer cannot be trusted or is gone, so download it again.
REDOWNLOAD_INSTALL_CATEGORIES = frozenset({
    'damaged', 'missing_file', 'blocked_folder', 'superseded',
})


def install_failure_line(category: str, code=None) -> str:
    """Plain words for one install failure category."""
    line = INSTALL_FAILURE_LINES.get(category or '') or INSTALL_FAILURE_LINES['install_unknown']
    if '{code}' in line:
        line = line.replace('{code}', str(code) if code not in (None, '') else 'unknown')
    return line


def _flatten_error(text: str) -> str:
    """One log line for a multi-line error message."""
    return ' | '.join(part.strip() for part in str(text or '').splitlines() if part.strip())


def _last_attempt_lines(tail: list) -> list:
    """Log lines that belong to the most recent install attempt only."""
    markers = ('update launcher started', 'helper install start', 'install failed v')
    start = 0
    for i in range(len(tail) - 1, -1, -1):
        low = tail[i].lower()
        if 'update launcher started' in low or 'helper install start' in low:
            start = i
            break
    else:
        # No launcher marker: fall back to the last failure line and what led to it.
        for i in range(len(tail) - 1, -1, -1):
            if any(m in tail[i].lower() for m in markers):
                start = max(0, i - 20)
                break
    return tail[start:]


def _installer_exit_code(lines: list):
    """Last non-zero installer exit code in the attempt, or None."""
    code = None
    for line in lines:
        m = re.search(r'installer exit code:\s*(-?\d+)', line, re.I)
        if m and m.group(1) != '0':
            code = m.group(1)
    if code is None:
        for line in lines:
            if 'install failed v' in line.lower():
                m = re.search(r'err=(-?\d+)', line, re.I)
                if m and m.group(1) not in ('0', '1223', '5'):
                    code = m.group(1)
    return code


def _with_line(diag: dict, code=None) -> dict:
    diag.setdefault('line', install_failure_line(diag.get('category', ''), code))
    return diag


def diagnose_install_failure(version: str = '') -> dict:
    """Read mbt_update.log and explain the last failed install in plain language.

    Every answer carries a short 'line' for the update strip.
    """
    return _with_line(_diagnose_install_failure(version))


def _diagnose_install_failure(version: str = '') -> dict:
    tail = _last_attempt_lines(_read_update_log_tail())
    blob = '\n'.join(tail).lower()
    err_line = read_last_install_error()
    ver = version or '?'

    m = re.search(r'category=([a-z_]+)', err_line or '')
    if m and m.group(1) in INSTALL_FAILURE_LINES:
        category = m.group(1)
        after = err_line.split('category=', 1)[1]
        detail = after.split(':', 1)[1].strip() if ':' in after else ''
        return {
            'category': category,
            'title': 'Update could not install',
            'message': (
                f'Update v{ver}: {install_failure_line(category)}'
                + (f'\n\nTechnical detail: {detail}' if detail else '')),
            'retry': True,
        }

    if 'err=1223' in blob or 'canceled' in blob or 'cancelled' in blob:
        return {
            'category': 'uac_denied',
            'title': 'Administrator permission needed',
            'message': (
                f'Update v{ver} was not installed because Windows permission '
                'was denied or cancelled.\n\n'
                'Click the gold Update button again and choose Yes when '
                'Windows asks "Do you want to allow this app to make changes".\n\n'
                'If you do not see that prompt, ask the shop owner to enter '
                'the administrator password.'),
            'retry': True,
        }

    if 'err=timeout' in blob:
        return {
            'category': 'helper_timeout',
            'title': 'Update helper timed out',
            'message': (
                f'Update v{ver}: the update helper did not report back within '
                'about 10 minutes.\n\nClick Try again.'),
            'retry': True,
        }

    if 'err=helper_result' in blob or 'err=helper_run' in blob:
        if 'checksum' in blob or 'signature' in blob:
            return {
                'category': 'damaged',
                'title': 'Update file failed verification',
                'message': (
                    f'Update v{ver}: the update helper refused a damaged download.\n\n'
                    'MBT POS will download it again.'),
                'retry': True,
            }
        return {
            'category': 'helper_failed',
            'title': 'Update helper could not install',
            'message': (
                f'Update v{ver}: the update helper did not install the update.\n\n'
                'Click Try again and choose Yes if Windows asks.'),
            'retry': True,
        }

    exit_code = _installer_exit_code(tail)
    if exit_code is not None and 'smartscreen' not in blob and 'protected your pc' not in blob \
            and 'access is denied' not in blob:
        return _with_line({
            'category': 'installer_exit',
            'title': 'Installer stopped',
            'message': (
                f'Update v{ver}: the installer stopped with error code {exit_code}.\n\n'
                'Click Try again. If it keeps failing, run the installer once by hand.'),
            'code': exit_code,
            'retry': True,
        }, exit_code)

    if 'silent install failed' in blob:
        return {
            'category': 'smartscreen',
            'title': 'Windows blocked the update',
            'message': (
                f'Update v{ver}: Windows blocked the silent install.\n\n'
                'Click Update again. If a Windows security window appears, click '
                'More info, then Run anyway.\n\n'
                'MBT POS will also try opening the installer for you automatically.'),
            'retry': True,
        }

    if 'access is denied' in blob or 'err=5' in blob:
        return {
            'category': 'access_denied',
            'title': 'Not enough permission',
            'message': (
                f'Update v{ver}: Windows denied access to Program Files.\n\n'
                'An administrator must approve the update. Click Update again '
                'and choose Yes on the Windows prompt, or ask the shop owner '
                'to run the update.'),
            'retry': True,
        }

    if 'cannot find' in blob or 'not found' in blob or 'does not exist' in blob:
        return {
            'category': 'missing_file',
            'title': 'Update file missing',
            'message': (
                f'Update v{ver}: the installer file was removed — often by '
                'antivirus.\n\n'
                'MBT POS will download it again. If this keeps happening, add '
                'MBT POS to your antivirus exceptions or install from USB.'),
            'retry': True,
        }

    if 'smartscreen' in blob or 'protected your pc' in blob:
        return {
            'category': 'smartscreen',
            'title': 'Windows SmartScreen blocked the update',
            'message': (
                f'Update v{ver}: Windows SmartScreen blocked the installer.\n\n'
                'Click Update again. When Windows shows "Windows protected your PC", '
                'click More info → Run anyway.'),
            'retry': True,
        }

    extra = f'\n\nTechnical detail: {err_line}' if err_line else ''
    return {
        'category': 'install_unknown',
        'title': 'Update could not install',
        'message': (
            f'Update v{ver} did not install successfully.{extra}\n\n'
            'Click the gold Update button to try again.\n'
            'If it keeps failing, download the installer from GitHub on this PC '
            'and run it once manually (same as the first install).'),
        'retry': True,
    }


def preflight_install(installer_path: str) -> dict:
    """
    Check installer before launch. Auto-fix where possible.
    Returns dict: ok, title, message, path (possibly re-staged).
    """
    if not installer_path or not os.path.isfile(installer_path):
        return {
            'ok': False,
            'category': 'missing_file',
            'title': 'Update file not ready',
            'message': (
                'The update installer is missing — antivirus may have removed it.\n\n'
                'Wait a minute for MBT POS to download it again, then click Update.'),
            'path': installer_path,
        }

    size = os.path.getsize(installer_path)
    if size < 1_000_000:
        try:
            os.remove(installer_path)
        except Exception:
            pass
        return {
            'ok': False,
            'category': 'damaged',
            'title': 'Update file corrupted',
            'message': (
                'The downloaded update file was incomplete.\n\n'
                'MBT POS will download it again automatically.'),
            'path': installer_path,
        }

    folder = os.path.dirname(installer_path) or tempfile.gettempdir()
    if _free_disk_bytes(folder) < 200 * 1024 * 1024:
        return {
            'ok': False,
            'category': 'low_disk',
            'title': 'Not enough disk space',
            'message': (
                'This PC does not have enough free disk space for the update '
                '(about 200 MB needed).\n\n'
                'Free some space, then click Update again.'),
            'path': installer_path,
        }

    # Auto-fix: stage out of TEMP and remove Mark-of-the-Web
    staged = _stage_installer(installer_path)
    if _file_has_motw(staged):
        _unblock_windows_file(staged)
        if _file_has_motw(staged):
            logger.warning('Mark-of-the-Web still present after unblock')

    if not _is_admin():
        return {
            'ok': True,
            'title': '',
            'message': '',
            'path': staged,
            'warn_admin': True,
        }

    return {'ok': True, 'title': '', 'message': '', 'path': staged, 'warn_admin': False}


def format_diagnosis(d: dict) -> str:
    """Plain-text message for QMessageBox."""
    return d.get('message', '')


def _stage_installer(installer_path: str) -> str:
    """Copy installer into allowlisted updates folder and strip MotW."""
    try:
        # Always use AppData brand updates dir so elevated helper allowlist matches
        updates_dir = os.path.join(_brand_data_root(), 'updates')
        os.makedirs(updates_dir, exist_ok=True)
        dest = os.path.join(updates_dir, os.path.basename(installer_path))
        if os.path.normcase(os.path.abspath(installer_path)) != os.path.normcase(os.path.abspath(dest)):
            shutil.copy2(installer_path, dest)
        else:
            dest = installer_path
        _unblock_windows_file(dest)
        return dest
    except Exception as e:
        logger.warning(f'_stage_installer: {e}')
        _unblock_windows_file(installer_path)
        return installer_path


def _unblock_windows_file(path: str):
    """Remove Mark-of-the-Web — Windows blocks silent runs on downloaded files."""
    if sys.platform != 'win32' or not path or not os.path.isfile(path):
        return
    try:
        import subprocess
        ps_path = path.replace("'", "''")
        subprocess.run(
            ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command',
             f"Unblock-File -LiteralPath '{ps_path}' -ErrorAction SilentlyContinue; "
             f"$z = '{ps_path}:Zone.Identifier'; "
             f"if (Test-Path -LiteralPath $z) {{ Remove-Item -LiteralPath $z -Force -ErrorAction SilentlyContinue }}"],
            capture_output=True, timeout=20, creationflags=0x08000000)
    except Exception as e:
        logger.warning(f'_unblock_windows_file: {e}')


def acquire_single_instance(mutex_name: str | None = None) -> bool:
    """Return False if another MBT POS instance is already running.

    ``mutex_name`` is for unit tests only; production always uses the
    Global\\MBT_POS_SingleInstance mutex and keeps the process handle alive.
    """
    global _MUTEX_HANDLE
    if sys.platform != 'win32':
        return True
    name = mutex_name or 'Global\\MBT_POS_SingleInstance'
    try:
        import ctypes
        handle = ctypes.windll.kernel32.CreateMutexW(None, False, name)
        err = ctypes.windll.kernel32.GetLastError()
        # Keep every handle alive. Dropping it releases the mutex.
        _MUTEX_HANDLES.append(handle)
        if mutex_name is None:
            _MUTEX_HANDLE = handle
        return err != 183  # ERROR_ALREADY_EXISTS
    except Exception as e:
        logger.warning(f'acquire_single_instance: {e}')
        return True


def _version_ge(a: str, b: str) -> bool:
    return _parse_version(a) >= _parse_version(b)


# ── Checksum / path / idle / install-state helpers ─────────────────────────────

def normalize_checksum(value: str | None) -> str:
    from backend.cloud.update_center import normalize_checksum as _norm
    return _norm(value)


def parse_checksum_from_text(text: str | None) -> str:
    from backend.cloud.update_center import parse_checksum_from_text as _parse
    return _parse(text)


def sha256_file(file_path: str) -> str:
    from backend.cloud.update_center import sha256_file as _sha
    return _sha(file_path)


def verify_installer_checksum(file_path: str, expected: str | None) -> tuple[bool, str]:
    """
    Returns (ok, detail). ok=False when checksum missing or mismatch.
    """
    want = normalize_checksum(expected)
    if not want:
        return False, 'missing_checksum'
    if not file_path or not os.path.isfile(file_path):
        return False, 'missing_file'
    try:
        actual = sha256_file(file_path)
    except Exception as e:
        return False, f'hash_error:{e}'
    if actual != want:
        return False, f'checksum_mismatch:{actual}'
    return True, actual


def _brand_data_root() -> str:
    base = (
        os.environ.get('LOCALAPPDATA')
        or os.environ.get('APPDATA')
        or os.path.expanduser('~')
    )
    return os.path.join(base, 'MugoByte', 'MBT POS')


def _update_job_dir() -> str:
    # The elevated helper runs as SYSTEM, whose LOCALAPPDATA is the system
    # profile, so on Windows the job is exchanged under ProgramData. The
    # helper treats the job as untrusted and checks the release signature.
    if sys.platform == 'win32':
        prog = os.environ.get('ProgramData') or r'C:\ProgramData'
        return os.path.join(prog, 'MugoByte', 'MBT POS', 'update_jobs')
    return _brand_data_root()


def update_job_path() -> str:
    return os.path.join(_update_job_dir(), 'update_job.json')


def update_job_result_path() -> str:
    return os.path.join(_update_job_dir(), 'update_job_result.json')


def install_state_path() -> str:
    return os.path.join(_brand_data_root(), 'update_install_state.json')


def allowed_installer_roots() -> list[str]:
    roots = [
        os.path.abspath(tempfile.gettempdir()),
        os.path.abspath(os.path.join(_brand_data_root(), 'updates')),
    ]
    prog = os.environ.get('ProgramData') or r'C:\ProgramData'
    roots.append(os.path.abspath(os.path.join(prog, 'MugoByte', 'MBT POS', 'updates')))
    return roots


def is_safe_installer_path(path: str) -> bool:
    """Reject anything that is not an MBT setup EXE under an allowlisted folder."""
    if not path:
        return False
    try:
        full = os.path.abspath(path)
    except Exception:
        return False
    name = os.path.basename(full)
    if not INSTALLER_NAME_RE.match(name):
        return False
    if any(ch in full for ch in ';&|<>`'):
        return False
    full_l = os.path.normcase(full)
    for root in allowed_installer_roots():
        root_l = os.path.normcase(os.path.abspath(root))
        if full_l.startswith(root_l + os.sep) or full_l == root_l:
            return True
    return False


def evaluate_idle_window(
    *,
    has_modal: bool = False,
    has_popup: bool = False,
    cart_items: int = 0,
    critical_operation: bool = False,
    backup_busy: bool = False,
) -> tuple[bool, str]:
    """
    Pure idle gate used by UI and tests.
    Returns (is_idle, reason_if_busy).
    """
    if critical_operation:
        return False, 'critical_operation'
    if has_modal:
        return False, 'modal_dialog'
    if has_popup:
        return False, 'popup'
    if cart_items > 0:
        return False, 'active_cart'
    if backup_busy:
        return False, 'backup_busy'
    return True, ''


def load_install_state() -> dict:
    path = install_state_path()
    try:
        if os.path.isfile(path):
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def save_install_state(state: dict) -> None:
    path = install_state_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(state, f, indent=2)
        os.replace(tmp, path)
    except Exception as e:
        logger.warning('save_install_state: %s', e)


def can_attempt_auto_install(version: str, now: float | None = None) -> tuple[bool, str]:
    """Loop / fail-storm guard for unattended installs."""
    now = time.time() if now is None else now
    ver = (version or '').lstrip('v').strip()
    if not ver:
        return False, 'missing_version'
    if ver in BLOCKED_VERSIONS:
        return False, 'blocked_version'
    st = load_install_state()
    if st.get('in_progress'):
        started = float(st.get('in_progress_started') or 0)
        # Stale lock older than 30 min — allow recovery
        if started and (now - started) < 30 * 60:
            return False, 'install_in_progress'
    if st.get('last_success_version') == ver:
        return False, 'already_installed'
    if st.get('last_attempt_version') == ver and st.get('last_result') == 'failed':
        fails = int(st.get('fail_count') or 0)
        last_t = float(st.get('last_attempt_time') or 0)
        elapsed = (now - last_t) if last_t else INSTALL_FAIL_COOLDOWN_SEC
        if fails >= MAX_AUTO_FAILS and 0 <= elapsed < INSTALL_FAIL_COOLDOWN_SEC:
            return False, 'fail_cooldown'
    return True, ''


def mark_install_started(version: str) -> None:
    st = load_install_state()
    st.update({
        'in_progress': True,
        'in_progress_started': time.time(),
        'last_attempt_version': (version or '').lstrip('v'),
        'last_attempt_time': time.time(),
    })
    save_install_state(st)


def mark_install_finished(version: str, success: bool, error: str = '') -> None:
    st = load_install_state()
    ver = (version or '').lstrip('v')
    prev_ver = st.get('last_attempt_version')
    fail_count = int(st.get('fail_count') or 0)
    if success:
        fail_count = 0
        st['last_success_version'] = ver
        st['last_result'] = 'ok'
    else:
        if prev_ver == ver:
            fail_count += 1
        else:
            fail_count = 1
        st['last_result'] = 'failed'
        st['last_error'] = (error or '')[:500]
    st.update({
        'in_progress': False,
        'in_progress_started': 0,
        'last_attempt_version': ver,
        'last_attempt_time': time.time(),
        'fail_count': fail_count,
    })
    save_install_state(st)


_UPDATER_MUTEX = None


def updates_suppressed_for_isolated_test() -> bool:
    """A disposable till must not take the shop updater lock or download an installer.

    This is only true when the process was started as an isolated test instance
    with its own data root. A normal shop till never sets those variables, so
    production updates keep running.
    """
    return (
        os.environ.get('MBT_TEST_INSTANCE') == '1'
        and bool((os.environ.get('MBT_DATA_ROOT') or '').strip())
    )


def acquire_updater_lock() -> bool:
    """Prevent concurrent updater download/install engines on this PC."""
    global _UPDATER_MUTEX
    if sys.platform != 'win32':
        return True
    try:
        import ctypes
        handle = ctypes.windll.kernel32.CreateMutexW(None, False, UPDATER_MUTEX_NAME)
        err = ctypes.windll.kernel32.GetLastError()
        if err == 183:  # already exists — we still get a handle; check ownership
            # ERROR_ALREADY_EXISTS means another process created it
            _UPDATER_MUTEX = handle
            return False
        _UPDATER_MUTEX = handle
        return True
    except Exception as e:
        logger.warning('acquire_updater_lock: %s', e)
        return True


def is_update_helper_registered() -> bool:
    if sys.platform != 'win32':
        return False
    try:
        import subprocess
        r = subprocess.run(
            ['schtasks', '/Query', '/TN', HELPER_TASK_NAME],
            capture_output=True, text=True, timeout=15,
            creationflags=0x08000000 if sys.platform == 'win32' else 0,
        )
        return r.returncode == 0
    except Exception:
        return False


def find_update_helper_script() -> str:
    """Locate MBT_UpdateHelper.ps1 next to the installed EXE or in deploy/."""
    candidates = []
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(sys.executable)
        candidates.append(os.path.join(exe_dir, 'deploy', 'MBT_UpdateHelper.ps1'))
        candidates.append(os.path.join(exe_dir, 'MBT_UpdateHelper.ps1'))
    try:
        from mbt_paths import get_project_root
        # Dev tree: repo/deploy; frozen data root will not have it
        root = os.path.dirname(os.path.abspath(__file__))
        candidates.append(os.path.join(root, '..', 'deploy', 'MBT_UpdateHelper.ps1'))
        candidates.append(os.path.join(get_project_root(), 'MBT_UpdateHelper.ps1'))
    except Exception:
        pass
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, '..', 'deploy', 'MBT_UpdateHelper.ps1'))
    for c in candidates:
        try:
            p = os.path.abspath(c)
            if os.path.isfile(p):
                return p
        except Exception:
            pass
    return ''


def build_helper_register_command(helper_script: str) -> list[str]:
    """PowerShell that registers the on-demand elevated helper task (no always-on service)."""
    ps = helper_script.replace("'", "''")
    name = HELPER_TASK_NAME
    cmd = (
        f"$tn='{name}'; "
        f"$action=New-ScheduledTaskAction -Execute 'powershell.exe' "
        f"-Argument '-NoProfile -ExecutionPolicy Bypass -File \"{ps}\"'; "
        f"$prin=New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount "
        f"-RunLevel Highest; "
        f"$set=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries "
        f"-DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew; "
        f"Register-ScheduledTask -TaskName $tn -Action $action -Principal $prin "
        f"-Settings $set -Force | Out-Null"
    )
    return [
        'powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', cmd,
    ]


def write_update_job(installer_path: str, sha256: str, version: str,
                     signature: str = '') -> str:
    """Write constrained job file for the elevated helper. Returns request_id.

    The helper re-checks everything here against the release signature, so
    a hand-written job file cannot get an unsigned installer run as SYSTEM.
    """
    if not is_safe_installer_path(installer_path):
        raise ValueError('installer path not allowlisted')
    want = normalize_checksum(sha256)
    if not want:
        raise ValueError('checksum required for elevated job')
    request_id = uuid.uuid4().hex
    job = {
        'request_id': request_id,
        'installer_path': os.path.abspath(installer_path),
        'sha256': want,
        'version': (version or '').lstrip('v'),
        'signature': ''.join((signature or '').split()),
        'created_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
        # Explicitly no command / args field — helper hardcodes /S only
    }
    path = update_job_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    result = update_job_result_path()
    try:
        if os.path.isfile(result):
            os.remove(result)
    except Exception:
        pass
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(job, f, indent=2)
    os.replace(tmp, path)
    return request_id


def read_update_job_result(timeout_sec: float = 0) -> dict:
    path = update_job_result_path()
    deadline = time.time() + max(0, timeout_sec)
    while True:
        try:
            if os.path.isfile(path):
                with open(path, encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        if time.time() >= deadline:
            return {}
        time.sleep(0.5)


def run_update_helper_task() -> tuple[bool, str]:
    """Trigger the pre-registered elevated helper (no UAC)."""
    import subprocess
    try:
        r = subprocess.run(
            ['schtasks', '/Run', '/TN', HELPER_TASK_NAME],
            capture_output=True, text=True, timeout=60,
            creationflags=0x08000000 if sys.platform == 'win32' else 0,
        )
        if r.returncode != 0:
            err = (r.stderr or r.stdout or 'schtasks_failed').strip()
            return False, err[:300]
        return True, ''
    except Exception as e:
        return False, str(e)


def fetch_sidecar_checksum(asset_url: str, headers: dict) -> str:
    """Download a small .sha256 sidecar next to the installer asset."""
    if not asset_url:
        return ''
    # Try sibling URLs derived from installer URL
    candidates = []
    for suffix in ('.sha256', '.sha256.txt'):
        candidates.append(asset_url + suffix)
    base = asset_url.rsplit('/', 1)[0] if '/' in asset_url else ''
    for name in CHECKSUM_ASSET_NAMES:
        if base:
            candidates.append(f'{base}/{name}')
    seen = set()
    for url in candidates:
        if url in seen:
            continue
        seen.add(url)
        try:
            text = _http_get_text(url, headers)
            got = parse_checksum_from_text(text)
            if got:
                return got
        except Exception:
            continue
    return ''


def _http_get_text(url: str, headers: dict) -> str:
    try:
        import requests
        resp = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            return ''
        return resp.text or ''
    except Exception:
        pass
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
        return resp.read().decode('utf-8', errors='replace')


def resolve_release_checksum(notes: str, assets: list, asset_url: str,
                             headers: dict, cloud_checksum: str = '') -> str:
    """Prefer cloud → release notes tag → named checksum asset → sidecar URL."""
    for candidate in (
        cloud_checksum,
        parse_checksum_from_text(notes),
    ):
        got = normalize_checksum(candidate)
        if got:
            return got
    for asset in assets or []:
        name = (asset.get('name') or '').lower()
        if name in {n.lower() for n in CHECKSUM_ASSET_NAMES} or name.endswith('.sha256'):
            url = asset.get('browser_download_url') or ''
            if not url:
                continue
            try:
                text = _http_get_text(url, headers)
                got = parse_checksum_from_text(text)
                if got:
                    return got
            except Exception:
                continue
    return fetch_sidecar_checksum(asset_url, headers)


def _parse_version_from_download_url(url: str) -> str:
    """Extract 3.0.52 from .../releases/download/v3.0.52/MBT_POS_Setup.exe."""
    if not url:
        return ''
    m = re.search(r'/releases/download/v([^/]+)/', url, re.I)
    if not m:
        return ''
    return m.group(1).lstrip('v').strip()


def _http_status(exc: BaseException) -> int | None:
    """Status from urllib or requests, when the failure was an HTTP response."""
    code = getattr(exc, 'code', None)
    if isinstance(code, int):
        return code
    response = getattr(exc, 'response', None)
    status = getattr(response, 'status_code', None)
    return status if isinstance(status, int) else None


def fetch_release_via_github_redirect(
        headers: dict | None = None, repo: str | None = None) -> dict:
    """
    Resolve latest release without api.github.com (often blocked on shop LANs).

    Follows releases/latest/download → .../download/vX.Y.Z/MBT_POS_Setup.exe
    and loads checksum from the published .sha256 sidecar on github.com.
    ``repo`` defaults to the public releases repository.
    """
    headers = dict(headers or {})
    headers.setdefault('User-Agent', 'MBT-POS/update-check')
    repo = repo or PUBLIC_RELEASE_REPO
    download_url = latest_installer_url(repo)
    asset_url = ''
    version = ''
    redirect_urls: list[str] = []

    try:
        import requests
        resp = requests.head(
            download_url,
            headers=headers,
            timeout=REQUEST_TIMEOUT,
            allow_redirects=True,
        )
        redirect_urls = [h.url for h in resp.history if h.url]
        if resp.url:
            redirect_urls.append(resp.url)
    except Exception as e:
        logger.debug('redirect HEAD via requests failed: %s', e)
        try:
            req = urllib.request.Request(
                download_url, method='HEAD', headers=headers)
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                if resp.url:
                    redirect_urls.append(resp.url)
        except Exception as e2:
            logger.debug('redirect HEAD via urllib failed: %s', e2)
            return {}

    for url in redirect_urls:
        version = _parse_version_from_download_url(url)
        if version:
            asset_url = url
            break

    if not version:
        return {}

    checksum = fetch_sidecar_checksum(asset_url, headers)
    return {
        'version': version,
        'notes': '',
        'asset_url': asset_url,
        'min_required_version': '0.0.0',
        'checksum_sha256': checksum,
        'repo': repo,
    }


# ── Main updater class ─────────────────────────────────────────────────────────

def should_trigger_reconnect_check(last_online, now_online, check_running=False) -> bool:
    """One update check when the network returns. An in-flight check is left alone."""
    if check_running:
        return False
    return bool(now_online) and not bool(last_online)


class UpdateChecker:
    """
    Background update checker. Instantiate once, call start().
    Set callbacks before calling start():
        on_update_available(version, release_notes, asset_url)
        on_download_ready(installer_path, version)
        on_force_required(version, reason)
        on_error(msg)          — optional, for diagnostics tab
        on_install_failed(version, reason)
        on_download_failed(version, title, reason)
        idle_getter() -> bool  — optional; True when safe to auto-install
    """

    def __init__(self, current_version: str, is_online_getter=None,
                 idle_getter: Optional[Callable[[], bool]] = None):
        self.current_version  = current_version.lstrip('v')
        self._is_online       = is_online_getter or (lambda: True)
        self._idle_getter     = idle_getter  # reserved; UI also polls
        self._stop            = threading.Event()
        self._thread          = None
        self._dl_thread       = None
        self._installer_path  = None
        self._pending_version = None
        self._pending_asset_url = ''
        self._pending_checksum = ''
        self._pending_signature = ''
        self._pending_notes = ''
        self._latest_requested_version = ''
        self._latest_requested_url = ''
        self._pending_signature_version = ''
        self._download_epoch = 0
        self._active_download_version = ''
        self._dl_start_lock = threading.Lock()
        self._expected_bytes = 0
        self._download_warned_version = ''
        self._has_updater_lock = False
        self._install_lock = threading.Lock()
        # Last install failure: category, line (plain words), detail, soft, redownload.
        self.last_install_failure = {}
        self._checking = False
        self._check_lock = threading.Lock()

        # Callbacks — set by caller (MainWindow)
        self.on_update_available = None   # (version, notes, url)
        self.on_download_ready   = None   # (installer_path, version)
        self.on_force_required   = None   # (version, reason)
        self.on_error            = None   # (msg) optional
        self.on_install_failed   = None   # (version, reason)
        self.on_download_failed  = None   # (version, title, reason)
        self.on_download_progress = None  # (version, percent or None, message)
        self.on_up_to_date = None        # (running_version) after a check with nothing newer
        self._progress_state = ''
        self._progress_pct = None
        self._progress_at = 0.0

    def _report_download_progress(self, written, *, complete=False, state='downloading', message=''):
        """Record real bytes. 100% is sent only after the file is complete."""
        from backend.update_progress import percent_for_bytes, write_update_progress
        version = self._pending_version or ''
        pct = percent_for_bytes(written, self._expected_bytes, complete=complete)
        if state in ('failed', 'idle', 'installing'):
            pct = None
        now = time.time()
        if (
            not complete
            and state == self._progress_state
            and pct == self._progress_pct
            and now - self._progress_at < 0.35
        ):
            return
        self._progress_state = state
        self._progress_pct = pct
        self._progress_at = now
        if not message:
            if state == 'downloading':
                message = 'You can keep selling.'
            elif state == 'verifying':
                message = 'Checking the download.'
            elif state == 'complete':
                message = 'Ready to install.'
            elif state == 'installing':
                message = 'The till will close and reopen.'
            elif state == 'failed':
                message = 'Update did not finish.'
            elif state == 'installing':
                message = 'Installing'
        try:
            write_update_progress(
                state=state, version=version, percent=pct,
                written=int(written or 0), expected=int(self._expected_bytes or 0),
                message=message,
            )
        except Exception:
            logger.debug('Could not record update progress', exc_info=True)
        if self.on_download_progress:
            try:
                self.on_download_progress(version, pct, message)
            except Exception:
                pass

    def start(self):
        if updates_suppressed_for_isolated_test():
            logger.info('Isolated test instance — updater engine not started')
            self._has_updater_lock = False
            return
        self._has_updater_lock = acquire_updater_lock()
        if not self._has_updater_lock:
            logger.warning('Another updater engine is active — skipping start')
            return
        self._check_previous_install()
        # Cached setup files for this build or older must not be restored as a
        # pending update when the till opens.
        try:
            self._purge_stale_installers()
        except Exception:
            pass
        logger.info(
            f"UpdateChecker started (v{self.current_version}); "
            f"first check in {FIRST_CHECK_DELAY}s")
        self._thread = threading.Thread(
            target=self._run, daemon=True, name='UpdateChecker')
        self._thread.start()

    def download_in_progress(self) -> bool:
        thread = getattr(self, '_dl_thread', None)
        return bool(thread and thread.is_alive())

    def is_busy(self) -> bool:
        return bool(self._checking) or self.download_in_progress()

    def check_now(self):
        """Manual / on-demand check (e.g. from Settings)."""
        if updates_suppressed_for_isolated_test():
            logger.info('Isolated test instance — manual update check skipped')
            return
        with self._check_lock:
            if self._checking or self.download_in_progress():
                logger.info('Update check already in progress — skipped duplicate check_now')
                return
            self._checking = True

        def _run_now():
            try:
                self._check()
            finally:
                self._checking = False

        threading.Thread(
            target=_run_now, daemon=True, name='UpdateCheckerNow'
        ).start()

    def stop(self):
        self._stop.set()

    def get_pending_checksum(self) -> str:
        return self._pending_checksum or ''

    def has_verified_checksum(self) -> bool:
        return bool(normalize_checksum(self._pending_checksum))

    def _ensure_release_signature(self) -> str:
        """Fetch <asset>.sig once if the release has one. '' when absent."""
        pending = str(self._pending_version or '')
        if (
            self._pending_signature
            and self._pending_signature_version
            and self._pending_signature_version != pending
        ):
            # A signature cached for an older release must never be reused.
            self._pending_signature = ''
            self._pending_signature_version = ''
        if not self._pending_signature and self._pending_asset_url:
            from backend.update_signing import fetch_sidecar_signature
            headers = {'User-Agent': f'MBT-POS/{self.current_version}'}
            try:
                self._pending_signature = fetch_sidecar_signature(
                    self._pending_asset_url,
                    lambda url: _http_get_text(url, headers))
                self._pending_signature_version = pending
            except Exception as e:
                logger.info('release signature fetch failed: %s', e)
        return self._pending_signature or ''

    def release_signature_status(self, checksum: str | None = None) -> tuple[bool, str]:
        """(ok, detail) for the pending release against the pinned key."""
        from backend.update_signing import verify_release
        want = normalize_checksum(checksum or self._pending_checksum)
        return verify_release(self._pending_version or '', want,
                              self._ensure_release_signature())

    def can_unattended_install(self) -> tuple[bool, str]:
        """Whether silent auto-install is allowed right now (no UAC path)."""
        if not self._installer_path or not os.path.isfile(self._installer_path):
            return False, 'no_installer'
        ver = self._pending_version or ''
        from backend.update_session import installer_matches_version
        if ver and not installer_matches_version(self._installer_path, ver):
            return False, 'superseded'
        latest = self._latest_requested_version or ''
        if latest and is_newer_release(latest, ver or '0.0.0'):
            return False, 'superseded'
        ok, reason = can_attempt_auto_install(ver)
        if not ok:
            return False, reason
        if not normalize_checksum(self._pending_checksum):
            return False, 'missing_checksum'
        ok_hash, detail = verify_installer_checksum(
            self._installer_path, self._pending_checksum)
        if not ok_hash:
            return False, detail
        from backend.windows_install import install_requires_elevation
        if install_requires_elevation() and not is_update_helper_registered():
            return False, 'helper_not_registered'
        ok_sig, sig_detail = self.release_signature_status()
        if not ok_sig:
            return False, f'release_not_signed:{sig_detail}'
        return True, ''

    # ── Core loop ──────────────────────────────────────────────────────────────

    def _check_previous_install(self):
        """
        Show a one-time recovery hint only when the *last* install attempt
        failed AND that version is still newer than what is running now.

        Manual USB/setup installs do not write Install OK into the temp log,
        so a stale FAILED entry used to pop forever after upgrading by hand.
        """
        if read_last_install_result() != 'FAILED':
            return
        try:
            ver = self._pending_version or ''
            if not ver or ver == '?':
                for line in reversed(_read_update_log_tail()):
                    if 'Install FAILED v' in line:
                        try:
                            ver = line.split('Install FAILED v')[1].split()[0].strip()
                        except Exception:
                            pass
                        break
            # Already on this version (or newer) via manual install — clear nag.
            if ver and ver != '?' and not _version_gt(ver, self.current_version):
                _log_update(
                    f'Ignored stale Install FAILED v{ver} '
                    f'(running v{self.current_version} — treating as OK)')
                _log_update(f'Install OK v{self.current_version} (manual / supersede)')
                mark_install_finished(ver, True)
                self._purge_stale_installers()
                return
            if not self.on_install_failed:
                return
            diag = diagnose_install_failure(ver)
            mark_install_finished(ver or '?', False, diag.get('category', 'failed'))
            self.last_install_failure = {
                'category': diag.get('category', 'install_unknown'),
                'line': diag.get('line') or install_failure_line(diag.get('category', '')),
                'detail': diag.get('message', ''),
                'soft': False,
                'redownload': diag.get('category') in REDOWNLOAD_INSTALL_CATEGORIES,
            }
            self.on_install_failed(ver or '?', diag['title'] + '\n\n' + diag['message'])
        except Exception:
            pass

    def _forget_stale_update(self, remote_version: str = ''):
        """A check found nothing newer than the running build.

        Drop downloaded installers that are not newer, reset a saved download
        status that only describes this build or an older one, and tell the
        till so it can hide the update strip.
        """
        try:
            self._purge_stale_installers()
        except Exception:
            pass
        pending = self._pending_version or ''
        if pending and not is_newer_release(pending, self.current_version):
            self._installer_path = None
            self._pending_version = None
        try:
            from backend.update_progress import (
                read_update_progress, write_update_progress,
            )
            progress = read_update_progress()
            state = str(progress.get('state') or 'idle')
            pver = str(progress.get('version') or '')
            if state != 'idle' and (
                not pver or not is_newer_release(pver, self.current_version)
            ):
                write_update_progress(state='idle')
        except Exception:
            logger.debug('Could not reset saved update status', exc_info=True)
        if self.on_up_to_date:
            try:
                self.on_up_to_date(self.current_version)
            except Exception:
                logger.debug('on_up_to_date callback failed', exc_info=True)

    def _purge_stale_installers(self):
        """Delete cached setup EXEs that are not newer than the running app."""
        import glob
        import re
        roots = [tempfile.gettempdir()]
        try:
            from mbt_paths import get_project_root
            roots.append(os.path.join(get_project_root(), 'updates'))
        except Exception:
            pass
        for root in roots:
            try:
                for path in glob.glob(os.path.join(root, 'MBT_POS_Setup_v*.exe')):
                    m = re.search(r'_v([\d.]+)\.exe$', path, re.I)
                    if not m:
                        continue
                    ver = m.group(1)
                    try:
                        size = os.path.getsize(path)
                    except OSError:
                        size = 0
                    action = cached_installer_action(
                        size, ver, self.current_version, BLOCKED_VERSIONS)
                    if action != 'keep':
                        try:
                            os.remove(path)
                            logger.info(f'Removed cached installer v{ver}: {action}')
                        except Exception:
                            pass
            except Exception:
                pass

    def _cached_installer_version(self) -> str:
        from backend.update_session import installer_version_from_path
        named = installer_version_from_path(self._installer_path or '')
        return named or (self._pending_version or '')

    def _held_release_version(self) -> str:
        """Newest release we already hold or are fetching, if still newer than running."""
        held = ''
        candidates = [
            str(self._pending_version or ''),
            str(self._latest_requested_version or ''),
            str(self._active_download_version or ''),
        ]
        if self._installer_path and os.path.isfile(self._installer_path):
            candidates.append(self._cached_installer_version())
        for ver in candidates:
            text = str(ver or '').lstrip('vV')
            if not text or not is_newer_release(text, self.current_version):
                continue
            if not held or is_newer_release(text, held):
                held = text
        return held

    def _reset_per_release_state(self):
        """Drop signature, checksum, size, notes, URL and warning state for the previous target."""
        self._pending_signature = ''
        self._pending_signature_version = ''
        self._pending_checksum = ''
        self._pending_notes = ''
        self._pending_asset_url = ''
        self._expected_bytes = 0
        self._download_warned_version = ''

    def _adopt_remote_release(self, info: dict) -> bool:
        """Point the updater at this feed release unless a newer one is already held.

        Returns False when the feed went backwards and the newer installer was kept.
        """
        remote_version = str(info.get('version') or '').lstrip('vV')
        held = self._held_release_version()
        if held and is_newer_release(held, remote_version):
            logger.info(
                'Ignoring feed v%s; already holding newer v%s',
                remote_version, held)
            return False
        if str(self._pending_version or '').lstrip('vV') != remote_version:
            self._reset_per_release_state()
            self._forget_superseded_progress(remote_version)
        notes = info.get('notes', '')
        asset_url = info.get('asset_url', '')
        self._pending_version = remote_version
        self._pending_checksum = info.get('checksum_sha256') or ''
        self._pending_notes = notes
        self._pending_asset_url = asset_url
        self._latest_requested_version = remote_version
        self._latest_requested_url = asset_url
        size = int(info.get('asset_size') or 0)
        if size > MIN_INSTALLER_BYTES:
            self._expected_bytes = size
        return True

    def _retry_is_current(self, version: str) -> bool:
        """False when a delayed retry belongs to a release we have already superseded."""
        version = str(version or '').lstrip('vV')
        latest = str(self._latest_requested_version or '')
        held = self._held_release_version()
        if latest and is_newer_release(latest, version):
            return False
        if held and is_newer_release(held, version):
            return False
        return True

    def _download_is_superseded(self, version: str, epoch: int) -> bool:
        if epoch != self._download_epoch:
            return True
        return self._newer_release_waiting(version)

    def _raise_if_download_superseded(self, version: str, epoch: int):
        if self._download_is_superseded(version, epoch):
            raise _DownloadSuperseded()

    def _drop_cached_installer_keep_release(self):
        """Delete the cached setup file and keep the release we are about to fetch."""
        path = self._installer_path
        if path and os.path.exists(path):
            try:
                os.remove(path)
                logger.info('Removed superseded cached installer %s', path)
            except Exception as exc:
                logger.warning('Could not remove cached installer: %s', exc)
        self._installer_path = None

    def _purge_superseded_installers(self, newest: str):
        """Delete cached setup files older than the newest published release."""
        import glob
        roots = [tempfile.gettempdir()]
        try:
            from mbt_paths import get_project_root
            roots.append(os.path.join(get_project_root(), 'updates'))
        except Exception:
            pass
        try:
            roots.append(os.path.join(_brand_data_root(), 'updates'))
        except Exception:
            pass
        newest_text = str(newest or '').lstrip('vV')
        if not newest_text:
            return
        for root in roots:
            try:
                for path in glob.glob(os.path.join(root, 'MBT_POS_Setup_v*.exe')):
                    from backend.update_session import installer_version_from_path
                    ver = installer_version_from_path(path)
                    if not ver or not is_newer_release(newest_text, ver):
                        continue
                    try:
                        os.remove(path)
                        logger.info(
                            'Removed cached installer v%s; newest release is v%s',
                            ver, newest_text)
                    except Exception:
                        pass
            except Exception:
                pass
        cached_ver = self._cached_installer_version()
        if cached_ver and is_newer_release(newest_text, cached_ver):
            self._drop_cached_installer_keep_release()

    def _forget_superseded_progress(self, newest: str):
        """Rewrite a saved download status that still names an older release."""
        try:
            from backend.update_progress import (
                read_update_progress, write_update_progress,
            )
            from backend.update_session import download_status_for_release
            progress = read_update_progress()
            aligned = download_status_for_release(
                progress, newest, self.current_version)
            if (progress.get('state') or 'idle') != 'idle' and (
                    aligned.get('state') or 'idle') == 'idle':
                write_update_progress(
                    state='available', version=newest,
                    message='A newer update is available. Download is starting.')
        except Exception:
            logger.debug('Could not reset superseded update status', exc_info=True)

    def _run(self):
        self._stop.wait(FIRST_CHECK_DELAY)
        try:
            last_online = bool(self._is_online())
        except Exception:
            last_online = False
        while not self._stop.is_set():
            # One failed online/status call must not end the engine. The shop
            # otherwise keeps the update lock and never notices a new release.
            try:
                if self._checking:
                    self._stop.wait(1)
                    continue
                self._checking = True
                try:
                    ok = self._check()
                finally:
                    self._checking = False
                deadline = time.time() + (RECHECK_INTERVAL if ok else RETRY_INTERVAL)
                while time.time() < deadline and not self._stop.is_set():
                    self._stop.wait(30)
                    try:
                        now_online = bool(self._is_online())
                    except Exception:
                        now_online = last_online
                    if should_trigger_reconnect_check(last_online, now_online, self._checking):
                        last_online = True
                        logger.info('Internet reconnected — rechecking for updates')
                        break
                    last_online = now_online
            except Exception as exc:
                self._checking = False
                logger.warning('Update check loop recovered: %s', exc)
                self._stop.wait(RETRY_INTERVAL)

    def _check(self) -> bool:
        """Return True when GitHub was reached (even if already up to date)."""
        try:
            from backend.cloud.net_gate import network_up
            if not network_up(1.0):
                logger.info(
                    f"Update check skipped — offline (current=v{self.current_version})")
                return False
            try:
                reported = bool(self._is_online())
            except Exception:
                reported = False
            if not reported:
                logger.info(
                    f"Update check skipped — offline (current=v{self.current_version})")
                return False
            logger.info(f"Update check starting (current=v{self.current_version})")
            info = self._fetch_release_info()
            if not info:
                logger.warning("Update check failed — could not reach GitHub releases API")
                return False
            remote_version = info['version']
            min_version    = info.get('min_required_version', '0.0.0')
            notes          = info.get('notes', '')
            asset_url      = info.get('asset_url', '')

            logger.info(
                f"Update check: current={self.current_version} "
                f"remote={remote_version} min={min_version}")

            # The strip may only offer a release that is strictly newer than the
            # running build. A minimum-version rule on its own (for example a
            # stale min_version on the portal feed) used to announce
            # "Update vX found" for the version already installed.
            if not is_newer_release(remote_version, self.current_version):
                logger.info("No newer release — app is up to date")
                self._forget_stale_update(remote_version)
                return True

            if remote_version in BLOCKED_VERSIONS:
                logger.warning(
                    f"Skipping blocked release v{remote_version}")
                self._forget_stale_update(remote_version)
                return True

            if not self._adopt_remote_release(info):
                return True

            # Force update if current version is below minimum
            if _version_lt(self.current_version, min_version):
                logger.warning(
                    f"Version {self.current_version} below minimum {min_version} — force update")
                if self.on_force_required:
                    self.on_force_required(remote_version,
                        f"Version {self.current_version} is no longer supported. "
                        f"Please update to v{remote_version} to continue.")
                try:
                    self._purge_superseded_installers(remote_version)
                except Exception:
                    logger.debug('Could not drop superseded installers', exc_info=True)
                # Still download the update
                if asset_url:
                    self._start_download(asset_url, remote_version)
                return True

            # Normal update available
            logger.info(f"Update available: v{remote_version}")
            try:
                self._purge_superseded_installers(remote_version)
            except Exception:
                logger.debug('Could not drop superseded installers', exc_info=True)
            if self.on_update_available:
                self.on_update_available(remote_version, notes, asset_url)
            if asset_url:
                self._start_download(asset_url, remote_version)
            else:
                logger.warning(
                    f"Release v{remote_version} has no {ASSET_NAME} asset")
            return True

        except Exception as e:
            logger.warning(f"UpdateChecker._check: {e}")
            if self.on_error:
                try:
                    self.on_error(str(e))
                except Exception:
                    pass
            return False

    def _fetch_release_info(self) -> dict:
        """
        Fetch the latest release from the public feed, then the legacy feed.

        Returns dict with keys: version, notes, asset_url, min_required_version,
        checksum_sha256, repo. Portal Update Center is the last fallback.
        """
        _ensure_ssl_certs()
        headers = {
            'Accept':     'application/vnd.github+json',
            'User-Agent': f'MBT-POS/{self.current_version}',
        }
        last_err = None
        cloud = None
        cloud_checksum = ''
        try:
            from backend.cloud.update_center import get_update_center
            cloud = get_update_center().check_for_update(self.current_version)
            if cloud:
                cloud_checksum = cloud.get('checksum_sha256') or ''
        except Exception:
            cloud = None

        found = []
        for repo in RELEASE_REPOS:
            info, err = self._fetch_repo_release(repo, headers, cloud, cloud_checksum)
            if err is not None:
                last_err = err
            if info and info.get('version'):
                found.append(info)
        best = pick_best_release(found)
        if best.get('version'):
            logger.info(
                'Update feed %s v%s', best.get('repo') or PUBLIC_RELEASE_REPO,
                best.get('version'))
            return best

        # api.github.com blocked/rate-limited — resolve via github.com redirect
        redirected = []
        for repo in RELEASE_REPOS:
            redirect_info = fetch_release_via_github_redirect(headers, repo=repo)
            shaped = self._shape_redirect_release(
                redirect_info, cloud, cloud_checksum, headers)
            if shaped.get('version') and shaped.get('asset_url'):
                redirected.append(shaped)
        best = pick_best_release(redirected)
        if best.get('version') and best.get('asset_url'):
            logger.info(
                'Using GitHub redirect fallback %s v%s (API unavailable)',
                best.get('repo') or '', best.get('version'))
            return best

        # GitHub unreachable — use Portal Update Center if it has a newer build
        if cloud and cloud.get('download_url'):
            logger.info(
                'Using Portal Update Center fallback for v%s (GitHub unavailable)',
                cloud.get('version'),
            )
            return {
                'version':              str(cloud.get('version') or '').lstrip('v'),
                'notes':                (cloud.get('release_notes') or '')[:2000],
                'asset_url':            cloud.get('download_url') or '',
                'min_required_version': str(cloud.get('min_version') or '0.0.0'),
                'checksum_sha256':      normalize_checksum(
                    cloud.get('checksum_sha256') or '') or '',
                'repo':                 'portal',
            }

        if last_err:
            logger.warning(f"Update check gave up: {last_err}")
        return {}

    def _cloud_checksum_for(self, cloud: dict | None, cloud_checksum: str,
                            version: str) -> str:
        """Use the portal checksum only when it belongs to this version."""
        if not cloud_checksum:
            return ''
        cloud_ver = str((cloud or {}).get('version') or '').lstrip('vV')
        if cloud_ver and cloud_ver != str(version or '').lstrip('vV'):
            return ''
        return cloud_checksum

    def _fetch_repo_release(self, repo: str, headers: dict,
                            cloud: dict | None, cloud_checksum: str) -> tuple:
        """Return (info or None, last error or None). 404/401/403 is not retried."""
        url = release_api_url(repo)
        last_err = None
        for attempt in range(1, FETCH_RETRIES + 1):
            try:
                data = self._http_get_json(url, headers)
                if not data:
                    continue
                return self._info_from_api_payload(
                    data, headers, cloud, cloud_checksum, repo), None
            except Exception as e:
                status = _http_status(e)
                if status in _MISSING_RELEASE_STATUS:
                    logger.info(
                        'Release API %s returned HTTP %s — trying the next feed',
                        repo, status)
                    return None, e
                last_err = e
                logger.warning(
                    f"Update API {repo} attempt {attempt}/{FETCH_RETRIES} failed: {e}")
                if attempt < FETCH_RETRIES:
                    time.sleep(min(attempt * 2, 6))
        return None, last_err

    def _info_from_api_payload(self, data: dict, headers: dict,
                               cloud: dict | None, cloud_checksum: str,
                               repo: str) -> dict:
        tag = data.get('tag_name', '0.0.0')
        version = str(tag).lstrip('v')
        notes = (data.get('body') or '')[:2000]
        assets = data.get('assets', []) or []

        asset_url = ''
        asset_size = 0
        for asset in assets:
            if asset.get('name', '').lower() == ASSET_NAME.lower():
                asset_url = asset.get('browser_download_url', '')
                asset_size = int(asset.get('size') or 0)
                break

        if not asset_url and cloud and cloud.get('download_url'):
            asset_url = cloud.get('download_url') or ''
            notes = notes or (cloud.get('release_notes') or '')

        min_version = '0.0.0'
        if '[min_version:' in notes:
            try:
                start = notes.index('[min_version:') + len('[min_version:')
                end = notes.index(']', start)
                min_version = notes[start:end].strip()
            except Exception:
                pass
        if cloud and cloud.get('min_version'):
            min_version = str(cloud.get('min_version') or min_version)

        checksum = resolve_release_checksum(
            notes, assets, asset_url, headers,
            self._cloud_checksum_for(cloud, cloud_checksum, version))

        if not asset_url:
            logger.warning(
                f"GitHub release v{version} on {repo} missing asset {ASSET_NAME}")
        if not checksum:
            logger.warning(
                f"GitHub release v{version} on {repo} missing SHA-256 checksum "
                f"(unattended install will be blocked)")

        return {
            'version':              version,
            'notes':                notes,
            'asset_url':            asset_url,
            'min_required_version': min_version,
            'checksum_sha256':      checksum,
            'repo':                 repo,
            'asset_size':           asset_size,
        }

    def _shape_redirect_release(self, redirect_info: dict, cloud: dict | None,
                                cloud_checksum: str, headers: dict) -> dict:
        if not redirect_info.get('version') or not redirect_info.get('asset_url'):
            return {}
        version = redirect_info['version']
        asset_url = redirect_info['asset_url']
        notes = (cloud or {}).get('release_notes') or redirect_info.get('notes') or ''
        checksum = redirect_info.get('checksum_sha256') or ''
        matched = self._cloud_checksum_for(cloud, cloud_checksum, version)
        if not checksum:
            checksum = matched
        if not checksum:
            checksum = fetch_sidecar_checksum(asset_url, headers)
        if cloud and cloud.get('download_url') and not asset_url:
            asset_url = cloud.get('download_url') or asset_url
        return {
            'version':              version,
            'notes':                notes[:2000],
            'asset_url':            asset_url,
            'min_required_version': str((cloud or {}).get('min_version') or '0.0.0'),
            'checksum_sha256':      normalize_checksum(checksum) or '',
            'repo':                 redirect_info.get('repo') or '',
        }

    def _http_get_json(self, url: str, headers: dict) -> dict:
        """HTTPS GET returning parsed JSON — requests first, urllib fallback."""
        try:
            import requests
            resp = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            return resp.json()
        except Exception as req_err:
            logger.debug(f"requests GET failed, trying urllib: {req_err}")
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            return json.loads(resp.read())

    def _schedule_download_retry(self, url: str, version: str):
        """Retry a failed or partial download — for slow shop networks."""
        def _retry():
            if self._stop.wait(DOWNLOAD_RETRY_INTERVAL):
                return
            if not self._retry_is_current(version):
                logger.info(
                    'Ignoring superseded download retry for v%s; newest is v%s',
                    version, self._latest_requested_version or self._held_release_version() or '?')
                return
            if self._installer_path and os.path.isfile(self._installer_path):
                cached_ver = self._cached_installer_version()
                if (
                    cached_ver == str(version or '').lstrip('vV')
                    and os.path.getsize(self._installer_path) >= MIN_INSTALLER_BYTES
                ):
                    return
            if not self._is_online():
                logger.info(f'Update v{version} download retry delayed — offline')
                self._schedule_download_retry(url, version)
                return
            logger.info(f'Retrying update download v{version} (slow network retry)')
            self._start_download(url, version)
        threading.Thread(
            target=_retry, daemon=True, name='UpdateDownloadRetry').start()

    def _notify_download_issue(self, version: str, title: str, message: str):
        """Tell the user once per version — avoid spamming slow networks."""
        if self._download_warned_version == version:
            return
        self._download_warned_version = version
        self._report_download_progress(
            0, state='failed', message=title or 'Download failed',
        )
        if self.on_download_failed:
            try:
                self.on_download_failed(version, title, message)
            except Exception:
                pass
        elif self.on_error:
            try:
                self.on_error(message)
            except Exception:
                pass

    def _write_download_stream(self, resp, dest: str, append: bool = False, already: int = 0) -> int:
        """Stream response body to dest. Returns bytes written."""
        mode = 'ab' if append else 'wb'
        written = 0
        version = self._active_download_version or self._pending_version or ''
        epoch = self._download_epoch
        with open(dest, mode) as f:
            while True:
                self._raise_if_download_superseded(version, epoch)
                chunk = resp.read(65536)
                if not chunk:
                    break
                f.write(chunk)
                written += len(chunk)
                self._report_download_progress(already + written)
        return written

    def _http_download_file(self, url: str, dest: str, headers: dict) -> int:
        """
        Download with resume support for slow networks.
        Returns total file size after download attempt.
        Stores Content-Length into self._expected_bytes when available.
        """
        existing = os.path.getsize(dest) if os.path.isfile(dest) else 0
        expect = self._expected_bytes or EXPECTED_INSTALLER_BYTES
        can_resume = (
            existing >= MIN_INSTALLER_BYTES
            and (expect <= 0 or existing < expect)
        )
        req_headers = dict(headers)
        if can_resume:
            req_headers['Range'] = f'bytes={existing}-'
            logger.info(
                f'Resuming update download at {existing/1024/1024:.1f} MB')

        try:
            import requests
            timeout = (REQUEST_TIMEOUT, DOWNLOAD_TIMEOUT)
            with requests.get(url, headers=req_headers, stream=True,
                              timeout=timeout) as resp:
                if resp.status_code == 416:
                    if os.path.isfile(dest) and os.path.getsize(dest) >= MIN_INSTALLER_BYTES:
                        return os.path.getsize(dest)
                    os.remove(dest)
                    return self._http_download_file(url, dest, headers)
                if resp.status_code not in (200, 206):
                    resp.raise_for_status()
                cl = resp.headers.get('Content-Length')
                if cl and resp.status_code == 200:
                    try:
                        self._expected_bytes = int(cl)
                    except Exception:
                        pass
                elif cl and resp.status_code == 206 and can_resume:
                    try:
                        # Total size ≈ existing + remaining
                        self._expected_bytes = existing + int(cl)
                    except Exception:
                        pass
                cr = resp.headers.get('Content-Range') or ''
                if '/' in cr:
                    try:
                        total = int(cr.rsplit('/', 1)[-1])
                        if total > MIN_INSTALLER_BYTES:
                            self._expected_bytes = total
                    except Exception:
                        pass
                append = resp.status_code == 206 and can_resume
                if not append and os.path.isfile(dest):
                    existing = 0
                written = 0
                mode = 'ab' if append else 'wb'
                base = existing if append else 0
                with open(dest, mode) as f:
                    version = self._active_download_version or self._pending_version or ''
                    epoch = self._download_epoch
                    for chunk in resp.iter_content(chunk_size=DOWNLOAD_CHUNK):
                        self._raise_if_download_superseded(version, epoch)
                        if chunk:
                            f.write(chunk)
                            written += len(chunk)
                            self._report_download_progress(base + written)
                return (existing + written) if append else written
        except _DownloadSuperseded:
            raise
        except Exception as req_err:
            logger.debug(f'requests download failed, trying urllib: {req_err}')

        req = urllib.request.Request(url, headers=req_headers)
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as resp:
            code = getattr(resp, 'status', 200) or 200
            cl = resp.headers.get('Content-Length') if hasattr(resp, 'headers') else None
            if cl and code == 200:
                try:
                    self._expected_bytes = int(cl)
                except Exception:
                    pass
            append = code == 206 and can_resume
            if not append and os.path.isfile(dest):
                existing = 0
            written = self._write_download_stream(
                resp, dest, append=append, already=existing if append else 0,
            )
            return (existing + written) if append else written

    def _download_complete_enough(self, size: int) -> bool:
        expect = self._expected_bytes or EXPECTED_INSTALLER_BYTES
        if expect and expect > MIN_INSTALLER_BYTES:
            return size >= int(expect * 0.98)
        return size >= int(EXPECTED_INSTALLER_BYTES * 0.85)

    def _start_download(self, url: str, version: str):
        """Start background download of the installer."""
        version = str(version or '').lstrip('vV')
        with self._dl_start_lock:
            held = self._held_release_version()
            if held and version and is_newer_release(held, version):
                logger.info(
                    'Refusing to download older v%s; already holding newer v%s',
                    version, held)
                return
            previous = str(self._pending_version or '').lstrip('vV')
            if previous and previous != version:
                # Signature and size belong to one release. Checksum is replaced
                # by _adopt_remote_release before a check-driven download starts.
                self._pending_signature = ''
                self._pending_signature_version = ''
                self._expected_bytes = 0
                self._download_warned_version = ''
            self._latest_requested_version = version or self._latest_requested_version
            self._latest_requested_url = url or self._latest_requested_url
            current_thread = threading.current_thread()
            if (
                self._dl_thread
                and self._dl_thread.is_alive()
                and self._dl_thread is not current_thread
            ):
                current_dl = str(self._active_download_version or self._pending_version or '')
                if current_dl and version and is_newer_release(version, current_dl):
                    logger.info(
                        'Newer release v%s requested while v%s is still downloading',
                        version, current_dl)
                    self._pending_version = version
                    self._pending_asset_url = url
                    self._download_epoch += 1
                return   # already downloading; the in-flight thread will switch
            self._pending_version = version
            self._pending_asset_url = url
            if self._installer_path and os.path.exists(self._installer_path):
                cached_ver = self._cached_installer_version()
                if _version_ge(self.current_version, version):
                    logger.info('Cached installer is for current or older version — clearing')
                    self.clear_cache()
                elif cached_ver and cached_ver != version:
                    logger.info(
                        'Cached installer v%s is not the requested v%s — discarding',
                        cached_ver, version)
                    self._drop_cached_installer_keep_release()
                    self._purge_superseded_installers(version)
                else:
                    # Re-verify checksum if we have one
                    if self._pending_checksum:
                        ok, _ = verify_installer_checksum(
                            self._installer_path, self._pending_checksum)
                        if not ok:
                            logger.warning('Cached installer failed checksum — re-download')
                            self._drop_cached_installer_keep_release()
                        else:
                            self._report_download_progress(
                                os.path.getsize(self._installer_path),
                                complete=True, state='complete',
                                message='Download complete')
                            if self.on_download_ready:
                                self.on_download_ready(self._installer_path, version)
                            return
                    elif self.on_download_ready:
                        # Same-version cache with no checksum yet: still refuse a
                        # file whose name belongs to a different release.
                        from backend.update_session import installer_matches_version
                        if installer_matches_version(self._installer_path, version):
                            self.on_download_ready(self._installer_path, version)
                            return
                        self._drop_cached_installer_keep_release()

            self._pending_version = version
            self._pending_asset_url = url
            self._download_epoch += 1
            epoch = self._download_epoch
            self._active_download_version = version
            self._dl_thread = threading.Thread(
                target=self._download, args=(url, version),
                daemon=True, name='UpdateDownload')
            self._dl_thread.start()

    def _newer_release_waiting(self, version: str) -> bool:
        latest = str(self._latest_requested_version or '')
        return bool(latest and is_newer_release(latest, version))

    def _handoff_newer_download_if_idle(self, finished_version: str):
        """If a newer release arrived as this download thread was exiting, start it."""
        latest = str(self._latest_requested_version or '')
        url = str(self._latest_requested_url or '')
        if not latest or not url or self._stop.is_set():
            return
        if not is_newer_release(latest, finished_version):
            return
        current = threading.current_thread()
        thread = self._dl_thread
        if thread and thread.is_alive() and thread is not current:
            return
        if str(self._active_download_version or '') == latest and thread and thread.is_alive() and thread is not current:
            return
        logger.info(
            'Download thread for v%s exited; starting newer v%s',
            finished_version, latest)
        self._start_download(url, latest)

    def _start_newest_after_stale_download(self):
        """A newer release appeared while an older installer was finishing."""
        version = str(self._latest_requested_version or '')
        url = str(self._latest_requested_url or '')
        logger.info(
            'Not offering v%s; newest published release is v%s',
            self._pending_version or '?', version or '?')
        self._installer_path = None
        if url and version and not self._stop.is_set():
            self._start_download(url, version)

    def _finish_superseded_download(self, version: str):
        """Stop an older download without touching a newer installer."""
        logger.info(
            'Stopped download of v%s; newest published release is v%s',
            version, self._latest_requested_version or '?')
        dest = os.path.join(tempfile.gettempdir(), f'MBT_POS_Setup_v{version}.exe')
        latest = str(self._latest_requested_version or '')
        if latest and version and latest != version and os.path.isfile(dest):
            try:
                os.remove(dest)
            except Exception:
                pass
        if self._installer_path and os.path.basename(self._installer_path) == os.path.basename(dest):
            self._installer_path = None
        self._start_newest_after_stale_download()

    def _download(self, url: str, version: str, epoch: int | None = None):
        """
        Download installer to TEMP folder silently (resumable + retries).
        Shows no UI. Signals on_download_ready when complete and verified.
        """
        dest = os.path.join(
            tempfile.gettempdir(),
            f'MBT_POS_Setup_v{version}.exe'
        )
        if epoch is None:
            epoch = self._download_epoch
        download_checksum = self._pending_checksum

        try:
            self._download_body(url, version, dest, epoch, download_checksum)
        except _DownloadSuperseded:
            self._finish_superseded_download(version)
        finally:
            # A newer release can be requested after the last supersede check
            # and before this thread exits. Start that download now instead of
            # waiting for the next periodic check.
            self._handoff_newer_download_if_idle(version)

    def _download_body(self, url: str, version: str, dest: str, epoch: int, download_checksum: str):
        self._raise_if_download_superseded(version, epoch)

        # Already downloaded in a previous run
        if os.path.isfile(dest):
            size = os.path.getsize(dest)
            if not _version_gt(version, self.current_version):
                try:
                    os.remove(dest)
                    logger.info(f'Removed stale cached installer v{version}')
                except Exception:
                    pass
                return
            if self._download_complete_enough(size):
                self._raise_if_download_superseded(version, epoch)
                if download_checksum:
                    ok, detail = verify_installer_checksum(dest, download_checksum)
                    if not ok:
                        logger.warning(
                            f'Cached installer checksum failed ({detail}) — re-download')
                        try:
                            os.remove(dest)
                        except Exception:
                            pass
                    else:
                        logger.info(f"Installer already cached+verified: {dest}")
                        _unblock_windows_file(dest)
                        self._installer_path = dest
                        self._report_download_progress(
                            size, complete=True, state='complete',
                            message='Download complete')
                        if self._newer_release_waiting(version):
                            self._start_newest_after_stale_download()
                            return
                        if self.on_download_ready:
                            self.on_download_ready(dest, version)
                        return
                else:
                    logger.info(f"Installer already cached: {dest}")
                    _unblock_windows_file(dest)
                    self._installer_path = dest
                    self._report_download_progress(
                        size, complete=True, state='complete',
                        message='Download complete')
                    if self._newer_release_waiting(version):
                        self._start_newest_after_stale_download()
                        return
                    if self.on_download_ready:
                        self.on_download_ready(dest, version)
                    return
            if size >= MIN_INSTALLER_BYTES:
                logger.info(
                    f"Partial update download found ({size/1024/1024:.1f} MB) — resuming")

        logger.info(f"Downloading update v{version} from {url}")
        last_err = None
        for attempt in range(1, MAX_DOWNLOAD_ATTEMPTS + 1):
            if self._stop.is_set():
                return
            self._raise_if_download_superseded(version, epoch)
            try:
                _ensure_ssl_certs()
                headers = {'User-Agent': f'MBT-POS/{self.current_version}'}
                # Refresh checksum from sidecar if still missing
                if not download_checksum:
                    download_checksum = fetch_sidecar_checksum(url, headers)
                    if not self._download_is_superseded(version, epoch):
                        self._pending_checksum = download_checksum

                self._http_download_file(url, dest, headers)
                self._raise_if_download_superseded(version, epoch)

                size = os.path.getsize(dest) if os.path.isfile(dest) else 0
                if not self._download_complete_enough(size):
                    logger.warning(
                        f"Update download incomplete attempt {attempt} "
                        f"({size/1024/1024:.1f} MB) — will retry")
                    last_err = TimeoutError('download incomplete')
                    time.sleep(min(attempt * 3, 15))
                    continue

                self._report_download_progress(size, state='verifying', message='Verifying download')
                if download_checksum:
                    ok, detail = verify_installer_checksum(dest, download_checksum)
                    if not ok:
                        logger.error(f'Checksum verification failed: {detail}')
                        try:
                            os.remove(dest)
                        except Exception:
                            pass
                        self._notify_download_issue(
                            version,
                            'Update file failed verification',
                            'The downloaded update did not match the expected '
                            'security checksum and was discarded.\n\n'
                            'MBT POS will retry the download automatically.')
                        _log_update(f'Download BAD checksum v{version}: {detail}')
                        if self._retry_is_current(version):
                            self._schedule_download_retry(url, version)
                        return

                logger.info(f"Update downloaded: {dest} ({size/1024/1024:.1f} MB)")
                self._download_warned_version = ''
                _unblock_windows_file(dest)
                self._installer_path = dest
                self._report_download_progress(
                    size, complete=True, state='complete', message='Download complete',
                )
                if self._newer_release_waiting(version):
                    self._start_newest_after_stale_download()
                    return
                if self.on_download_ready:
                    self.on_download_ready(dest, version)
                return

            except _DownloadSuperseded:
                raise
            except Exception as e:
                last_err = e
                logger.warning(
                    f"Update download attempt {attempt}/{MAX_DOWNLOAD_ATTEMPTS} failed: {e}")
                partial = os.path.getsize(dest) if os.path.isfile(dest) else 0
                if partial < MIN_INSTALLER_BYTES and os.path.isfile(dest):
                    try:
                        os.remove(dest)
                    except Exception:
                        pass
                time.sleep(min(attempt * 3, 15))

        diag = diagnose_download_error(
            last_err or RuntimeError('download failed'), self._is_online())
        _log_update(
            f"Download FAILED v{version}: {diag['category']} — {last_err}")
        if not self._retry_is_current(version):
            self._finish_superseded_download(version)
            return
        self._notify_download_issue(version, diag['title'], diag['message'])
        self._schedule_download_retry(url, version)

    # ── Install ────────────────────────────────────────────────────────────────

    def install_and_restart(self, installer_path: str, unattended: bool = False):
        """
        Run the installer silently (/S = NSIS silent mode).

        unattended=True (idle auto-update):
          - Requires SHA-256 checksum
          - Requires pre-registered MBT_POS_UpdateHelper task (no UAC)
          - Rejects missing checksum / missing helper

        unattended=False (manual Update button):
          - Prefers helper when available
          - Falls back to one-time UAC RunAs on legacy PCs
          - Requires the same published SHA-256 as unattended installs

        Restart happens only after successful install.
        Returns (True, '') on success, (False, error_message) on failure.
        """
        import subprocess

        if not self._install_lock.acquire(blocking=False):
            # Another install owns the progress strip; leave it alone.
            return self._install_failed(
                'busy',
                'An update install is already in progress.\n\n'
                'Wait for it to finish before trying again.')

        self.last_install_failure = {}
        self._report_download_progress(0, state='installing', message='Installing')
        try:
            try:
                ok, err = self._install_and_restart_locked(installer_path, unattended)
            except Exception as e:
                ok, err = self._install_failed('launch_failed', f'Install error: {e}')
            if not ok:
                info = self.last_install_failure or {}
                if not info:
                    self._install_failed('install_unknown', err)
                    info = self.last_install_failure
                if info.get('soft'):
                    # Still ready to install by hand: keep the Install now strip.
                    self._report_download_progress(
                        0, complete=True, state='complete', message='Ready to install.')
                else:
                    self._report_download_progress(0, state='failed', message=info['line'])
                if info.get('redownload'):
                    self._redownload_after_bad_installer(installer_path)
            return ok, err
        finally:
            try:
                self._install_lock.release()
            except Exception:
                pass

    def _install_failed(self, category: str, message: str, code=None):
        """Record one install failure in plain words and in mbt_update.log.

        Returns (False, message) so callers can `return self._install_failed(...)`.
        """
        line = install_failure_line(category, code)
        soft = category in SOFT_INSTALL_CATEGORIES
        info = {
            'category': category,
            'line': line,
            'detail': str(message or ''),
            'soft': soft,
            'redownload': category in REDOWNLOAD_INSTALL_CATEGORIES,
        }
        if category != 'busy':
            self.last_install_failure = info
        ver = self._pending_version or '?'
        word = 'BLOCKED' if soft else 'FAILED'
        _log_update(
            f'Install {word} v{ver} category={category}: {_flatten_error(message)}')
        logger.warning('Install %s v%s (%s): %s', word.lower(), ver, category,
                       _flatten_error(message))
        return False, message

    def _redownload_after_bad_installer(self, installer_path: str = ''):
        """Delete an installer we cannot trust and fetch a fresh copy."""
        version = self._latest_requested_version or self._pending_version or ''
        url = self._latest_requested_url or self._pending_asset_url or ''
        paths = {p for p in (installer_path, self._installer_path) if p}
        if version:
            paths.add(os.path.join(tempfile.gettempdir(), f'MBT_POS_Setup_v{version}.exe'))
            try:
                paths.add(os.path.join(_brand_data_root(), 'updates',
                                       f'MBT_POS_Setup_v{version}.exe'))
            except Exception:
                pass
        for path in paths:
            try:
                if os.path.isfile(path):
                    os.remove(path)
                    logger.info('Removed untrusted installer %s', path)
            except Exception as e:
                logger.warning('Could not remove installer %s: %s', path, e)
        self._installer_path = None
        if url and version and not self._stop.is_set():
            _log_update(f'Fresh download requested v{version} after a bad installer')
            try:
                self._start_download(url, version)
            except Exception:
                logger.debug('Fresh download did not start', exc_info=True)

    def _install_and_restart_locked(self, installer_path: str, unattended: bool):
        import subprocess

        version = self._pending_version or ''
        from backend.update_session import installer_matches_version, installer_version_from_path
        file_ver = installer_version_from_path(installer_path)
        latest = self._latest_requested_version or version
        if file_ver and latest and is_newer_release(latest, file_ver):
            return self._install_failed('superseded', (
                f'Version {file_ver} is no longer the newest release.\n\n'
                f'MBT POS will download v{latest} instead.'))
        if version and not installer_matches_version(installer_path, version):
            return self._install_failed('superseded', (
                'The downloaded installer is not the release that is ready to install.\n\n'
                'MBT POS will download the newest release again.'))
        ok_attempt, reason = can_attempt_auto_install(version) if unattended else (True, '')
        if unattended and not ok_attempt:
            return self._install_failed('deferred', (
                f'Automatic update deferred ({reason}).\n\n'
                'Use the Update button if you need to install manually.'))

        pre = preflight_install(installer_path)
        if not pre.get('ok'):
            return self._install_failed(
                pre.get('category') or 'missing_file',
                pre.get('title', '') + '\n\n' + pre.get('message', ''))

        installer_path = pre.get('path') or installer_path
        self._installer_path = installer_path

        if not is_safe_installer_path(installer_path):
            # Stage into allowlisted updates folder
            installer_path = _stage_installer(installer_path)
            self._installer_path = installer_path
        if not is_safe_installer_path(installer_path):
            return self._install_failed('blocked_folder', (
                'Update installer is not in an allowed folder.\n\n'
                'Download was blocked for safety.'))

        if not installer_path or not os.path.exists(installer_path):
            return self._install_failed('missing_file', (
                'Update file missing.\n\n'
                f'The installer was not found at {installer_path or "(no path)"}. '
                'MBT POS will download it again.'))

        checksum = normalize_checksum(self._pending_checksum)
        if checksum:
            ok_hash, detail = verify_installer_checksum(installer_path, checksum)
            if not ok_hash:
                return self._install_failed('damaged', (
                    'Update file failed security verification.\n\n'
                    f'Detail: {detail}\n\n'
                    'The installer will not run. MBT POS will re-download it.'))
        else:
            return self._install_failed('checksum_missing', (
                'Update install blocked: release checksum is missing.\n\n'
                'Publish SHA-256 with the GitHub release (notes tag or '
                '.sha256 sidecar), then check for updates again.'))

        ok_sig, sig_detail = self.release_signature_status(checksum)
        if not ok_sig and sig_detail == 'bad_signature':
            # A signature is there but does not match: treat as tampered.
            return self._install_failed('damaged', (
                'Update file failed signature verification.\n\n'
                'The installer will not run. MBT POS will re-download it.'))

        from backend.windows_install import (
            install_requires_elevation,
            per_user_install_dir,
            preferred_relaunch_exe,
            silent_install_command,
        )
        needs_elevation = install_requires_elevation()
        use_helper = needs_elevation and is_update_helper_registered()
        per_user_silent = not needs_elevation
        if unattended and needs_elevation and not use_helper:
            return self._install_failed('helper_missing', (
                'Automatic install blocked: this PC still needs the one-time '
                'Program Files migration helper.\n\n'
                'Click Update once. After this release is installed per-user, '
                'later updates run without a Windows permission prompt.'))
        if not ok_sig:
            if unattended or per_user_silent:
                return self._install_failed('not_signed', (
                    'Automatic install blocked: this release is not signed '
                    f'with the MBT POS release key ({sig_detail}).\n\n'
                    'The installer will not run until the release signature matches.'))
            # Manual Update on a leftover Program Files install: the elevated
            # helper only runs signed releases, so fall back to UAC.
            use_helper = False

        logger.info(
            f"Installing update: {installer_path} "
            f"unattended={unattended} helper={use_helper}")
        try:
            if getattr(sys, 'frozen', False):
                restart_exe = sys.executable
            else:
                restart_exe = ''

            launcher_script = os.path.join(
                tempfile.gettempdir(), 'mbt_update_launcher.bat')
            pid = os.getpid()
            inst_dir = os.path.dirname(restart_exe) if restart_exe else ''
            install_ver = version or 'unknown'
            update_log = UPDATE_LOG

            if per_user_silent:
                target_dir = per_user_install_dir()
                cmd = silent_install_command(installer_path, target_dir)
                quoted = ' '.join(f'"{part}"' if i == 0 else part for i, part in enumerate(cmd))
                relaunch = preferred_relaunch_exe(restart_exe)
                relaunch_dir = os.path.dirname(relaunch) if relaunch else inst_dir
                lines = [
                    '@echo off',
                    f':: MBT POS per-user silent update — PID {pid}',
                    f'echo [%date% %time%] Per-user install start v{install_ver} >> "{update_log}"',
                    ':waitloop',
                    f'tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul',
                    'if not errorlevel 1 ( timeout /t 1 /nobreak >nul & goto waitloop )',
                    'taskkill /F /IM MBT_POS.exe >nul 2>&1',
                    'timeout /t 2 /nobreak >nul',
                    ':waitall',
                    'tasklist /FI "IMAGENAME eq MBT_POS.exe" 2>nul | find "MBT_POS.exe" >nul',
                    'if not errorlevel 1 ( timeout /t 1 /nobreak >nul & goto waitall )',
                    f'{quoted} >> "{update_log}" 2>&1',
                    'set INSTALL_ERR=%ERRORLEVEL%',
                    'if %INSTALL_ERR% neq 0 (',
                    f'  echo [%date% %time%] Install FAILED v{install_ver} err=%INSTALL_ERR% >> "{update_log}"',
                    '  goto end',
                    ')',
                    f'echo [%date% %time%] Install OK v{install_ver} >> "{update_log}"',
                    f'del /f /q "{installer_path}" 2>nul',
                    'timeout /t 3 /nobreak >nul',
                    'for /d %%D in ("%TEMP%\\_MEI*") do rd /s /q "%%D" 2>nul',
                ]
                if relaunch:
                    lines.append(f'start "" /D "{relaunch_dir}" "{relaunch}"')
                lines += [':end', 'del "%~f0"']
            elif use_helper:
                # Job file + schtasks — no UAC
                try:
                    if not checksum:
                        # Manual + helper still needs checksum for privileged path
                        return self._install_failed('checksum_missing', (
                            'Elevated helper requires a SHA-256 checksum.\n\n'
                            'Re-download the update after the release publishes '
                            'checksum metadata, or install manually from USB.'))
                    write_update_job(installer_path, checksum, install_ver,
                                     signature=self._pending_signature)
                except Exception as e:
                    return self._install_failed(
                        'launch_failed', f'Could not prepare update job: {e}')

                result_file = update_job_result_path()
                lines = [
                    '@echo off',
                    f':: MBT POS unattended update — PID {pid}',
                    f'echo [%date% %time%] Helper install start v{install_ver} >> "{update_log}"',
                    ':waitloop',
                    f'tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul',
                    'if not errorlevel 1 ( timeout /t 1 /nobreak >nul & goto waitloop )',
                    'taskkill /F /IM MBT_POS.exe >nul 2>&1',
                    'timeout /t 2 /nobreak >nul',
                    ':waitall',
                    'tasklist /FI "IMAGENAME eq MBT_POS.exe" 2>nul | find "MBT_POS.exe" >nul',
                    'if not errorlevel 1 ( timeout /t 1 /nobreak >nul & goto waitall )',
                    f'schtasks /Run /TN "{HELPER_TASK_NAME}" >> "{update_log}" 2>&1',
                    'set RUN_ERR=%ERRORLEVEL%',
                    'if %RUN_ERR% neq 0 (',
                    f'  echo [%date% %time%] Install FAILED v{install_ver} err=%RUN_ERR% helper_run >> "{update_log}"',
                    '  goto end',
                    ')',
                    ':: Wait for helper result (up to ~10 minutes)',
                    'set /a waits=0',
                    ':waitresult',
                    f'if exist "{result_file}" goto gotresult',
                    'timeout /t 2 /nobreak >nul',
                    'set /a waits+=1',
                    'if %waits% lss 300 goto waitresult',
                    f'echo [%date% %time%] Install FAILED v{install_ver} err=timeout >> "{update_log}"',
                    'goto end',
                    ':gotresult',
                    f'findstr /C:"\\"ok\\": true" /C:"\\"ok\\":true" "{result_file}" >nul',
                    'if errorlevel 1 (',
                    f'  echo [%date% %time%] Helper result: >> "{update_log}"',
                    f'  type "{result_file}" >> "{update_log}" 2>nul',
                    f'  echo. >> "{update_log}"',
                    f'  echo [%date% %time%] Install FAILED v{install_ver} err=helper_result >> "{update_log}"',
                    '  goto end',
                    ')',
                    f'echo [%date% %time%] Install OK v{install_ver} >> "{update_log}"',
                    f'del /f /q "{installer_path}" 2>nul',
                    'timeout /t 3 /nobreak >nul',
                    'for /d %%D in ("%TEMP%\\_MEI*") do rd /s /q "%%D" 2>nul',
                ]
                relaunch = preferred_relaunch_exe(restart_exe)
                relaunch_dir = os.path.dirname(relaunch) if relaunch else inst_dir
                if relaunch:
                    lines.append(f'start "" /D "{relaunch_dir}" "{relaunch}"')
                lines += [':end', 'del "%~f0"']
            else:
                # Legacy fallback: one-time UAC via RunAs + optionally stage helper
                install_ps1 = os.path.join(tempfile.gettempdir(), 'mbt_run_install.ps1')
                inst_ps = installer_path.replace("'", "''")
                helper_ps = find_update_helper_script().replace("'", "''")
                with open(install_ps1, 'w', encoding='utf-8') as pf:
                    pf.write(
                        '$ErrorActionPreference = "Continue"\n'
                        f'$inst = "{inst_ps}"\n'
                        'if (-not (Test-Path -LiteralPath $inst)) {\n'
                        '  Write-Host "ERROR: installer not found: $inst"\n'
                        '  exit 2\n'
                        '}\n'
                        'Unblock-File -LiteralPath $inst -ErrorAction SilentlyContinue\n'
                        '$zone = "${inst}:Zone.Identifier"\n'
                        'if (Test-Path -LiteralPath $zone) { Remove-Item -LiteralPath $zone -Force -ErrorAction SilentlyContinue }\n'
                        'function Invoke-MbtInstaller([string]$argList) {\n'
                        '  Write-Host "Running installer: $inst $argList"\n'
                        '  try {\n'
                        '    if ($argList) {\n'
                        '      $p = Start-Process -FilePath $inst -ArgumentList $argList `\n'
                        '        -Wait -PassThru -Verb RunAs\n'
                        '    } else {\n'
                        '      $p = Start-Process -FilePath $inst `\n'
                        '        -Wait -PassThru -Verb RunAs\n'
                        '    }\n'
                        '  } catch {\n'
                        '    Write-Host "Start-Process error: $_"\n'
                        '    return 1\n'
                        '  }\n'
                        '  if (-not $p) { Write-Host "UAC denied or process did not start"; return 1223 }\n'
                        '  Write-Host "Installer exit code: $($p.ExitCode)"\n'
                        '  return [int]$p.ExitCode\n'
                        '}\n'
                        '$code = Invoke-MbtInstaller "/S"\n'
                        'if ($code -ne 0) {\n'
                        '  Write-Host "Silent install failed (exit $code), showing installer UI"\n'
                        '  $code = Invoke-MbtInstaller $null\n'
                        '}\n'
                        # Stage helper for future unattended updates (same elevated context)
                        f'$helper = "{helper_ps}"\n'
                        'if ($code -eq 0 -and $helper -and (Test-Path -LiteralPath $helper)) {\n'
                        '  try {\n'
                        f"    $tn = '{HELPER_TASK_NAME}'\n"
                        '    $action = New-ScheduledTaskAction -Execute "powershell.exe" '
                        '-Argument "-NoProfile -ExecutionPolicy Bypass -File `"$helper`""\n'
                        '    $prin = New-ScheduledTaskPrincipal -UserId "SYSTEM" '
                        '-LogonType ServiceAccount -RunLevel Highest\n'
                        '    $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries '
                        '-DontStopIfGoingOnBatteries -StartWhenAvailable '
                        '-MultipleInstances IgnoreNew\n'
                        '    Register-ScheduledTask -TaskName $tn -Action $action '
                        '-Principal $prin -Settings $set -Force | Out-Null\n'
                        '    Write-Host "Registered update helper task"\n'
                        '  } catch { Write-Host "Helper register skipped: $_" }\n'
                        '}\n'
                        'exit $code\n'
                    )
                lines = [
                    '@echo off',
                    f':: MBT POS update launcher (legacy UAC) — PID {pid}',
                    f'echo [%date% %time%] Update launcher started v{install_ver} >> "{update_log}"',
                    ':waitloop',
                    f'tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul',
                    'if not errorlevel 1 ( timeout /t 1 /nobreak >nul & goto waitloop )',
                    'taskkill /F /IM MBT_POS.exe >nul 2>&1',
                    'timeout /t 2 /nobreak >nul',
                    ':waitall',
                    'tasklist /FI "IMAGENAME eq MBT_POS.exe" 2>nul | find "MBT_POS.exe" >nul',
                    'if not errorlevel 1 ( timeout /t 1 /nobreak >nul & goto waitall )',
                    f'powershell -NoProfile -ExecutionPolicy Bypass -File "{install_ps1}" '
                    f'>> "{update_log}" 2>&1',
                    'set INSTALL_ERR=%ERRORLEVEL%',
                    'if %INSTALL_ERR% neq 0 (',
                    f'  echo [%date% %time%] Install FAILED v{install_ver} err=%INSTALL_ERR% >> "{update_log}"',
                    '  goto end',
                    ')',
                    f'echo [%date% %time%] Install OK v{install_ver} >> "{update_log}"',
                    f'del /f /q "{installer_path}" 2>nul',
                    'timeout /t 5 /nobreak >nul',
                    'for /d %%D in ("%TEMP%\\_MEI*") do rd /s /q "%%D" 2>nul',
                ]
                relaunch = preferred_relaunch_exe(restart_exe)
                relaunch_dir = os.path.dirname(relaunch) if relaunch else inst_dir
                if relaunch:
                    lines.append(f'start "" /D "{relaunch_dir}" "{relaunch}"')
                lines += [':end', 'del "%~f0"']

            with open(launcher_script, 'w') as f:
                f.write('\n'.join(lines))

            mark_install_started(install_ver)
            flags = 0x08000000 if sys.platform == 'win32' else 0
            subprocess.Popen(
                ['cmd', '/c', launcher_script],
                creationflags=flags,
                close_fds=True
            )
            logger.info("Update launcher started — exiting for install")
            return True, ''

        except Exception as e:
            logger.error(f"install_and_restart: {e}")
            mark_install_finished(version, False, str(e))
            return self._install_failed('launch_failed', (
                'The installer could not be started.\n\n'
                f'Detail: {e}'))

    # ── Public helpers ─────────────────────────────────────────────────────────

    def get_cached_installer(self) -> str:
        """Return path to downloaded installer, or empty string."""
        return self._installer_path or ''

    def get_pending_version(self) -> str:
        """Return version of pending update, or empty string."""
        return self._pending_version or ''

    def clear_cache(self):
        """Delete cached installer file."""
        if self._installer_path and os.path.exists(self._installer_path):
            try:
                os.remove(self._installer_path)
                logger.info("Update cache cleared")
            except Exception as e:
                logger.warning(f"clear_cache: {e}")
        self._installer_path  = None
        self._pending_version = None
        self._pending_checksum = ''
        self._pending_signature = ''
        self._pending_signature_version = ''
        self._pending_notes = ''
        self._pending_asset_url = ''
        self._expected_bytes = 0
