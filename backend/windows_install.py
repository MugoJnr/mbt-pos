"""Per-user Windows install paths and silent update command construction.

Shop data stays in %LOCALAPPDATA%\\MugoByte\\MBT POS. The program files move
to %LOCALAPPDATA%\\Programs\\MugoByte\\MBT POS so later updates do not need UAC.
Existing Program Files installs keep working until the per-user copy is in place.
"""
from __future__ import annotations

import os
import sys

APP_FOLDER = os.path.join('MugoByte', 'MBT POS')
PER_USER_PROGRAMS = os.path.join('Programs', 'MugoByte', 'MBT POS')
MACHINE_PROGRAMS = os.path.join('MugoByte', 'MBT POS')

_PER_USER_PARTS = ('Programs', 'MugoByte', 'MBT POS')
_MACHINE_PARTS = ('MugoByte', 'MBT POS')
_DATA_PARTS = ('MugoByte', 'MBT POS')


def _looks_like_windows_path(path: str) -> bool:
    text = str(path or '')
    if len(text) >= 2 and text[0].isalpha() and text[1] == ':':
        return True
    return text.startswith('\\\\') or text.startswith('//')


def _using_windows_paths(*candidates: str) -> bool:
    if sys.platform == 'win32' or os.name == 'nt':
        return True
    return any(_looks_like_windows_path(item) for item in candidates)


def _pathmod(*candidates: str):
    if _using_windows_paths(*candidates):
        import ntpath
        return ntpath
    return os.path


def _join(root: str, *parts: str) -> str:
    return _pathmod(root, *parts).join(root, *parts)


def _norm_path(path: str) -> str:
    if not path:
        return ''
    api = _pathmod(path)
    try:
        raw = str(path).replace('/', '\\') if _using_windows_paths(path) else str(path)
        full = api.normcase(api.abspath(raw))
    except Exception:
        return ''
    sep = '\\' if _using_windows_paths(path) else os.sep
    if full not in (sep, '/', '\\'):
        full = full.rstrip(sep)
    return full


def _is_within(path: str, root: str) -> bool:
    full = _norm_path(path)
    target = _norm_path(root)
    if not full or not target:
        return False
    sep = '\\' if _using_windows_paths(path, root) else os.sep
    return full == target or full.startswith(target + sep)


def local_appdata() -> str:
    return (
        os.environ.get('LOCALAPPDATA')
        or os.environ.get('APPDATA')
        or os.path.expanduser('~')
    )


def per_user_install_dir(local_appdata_root: str | None = None) -> str:
    root = local_appdata_root or local_appdata()
    return _join(root, *_PER_USER_PARTS)


def per_user_exe(local_appdata_root: str | None = None) -> str:
    return _join(per_user_install_dir(local_appdata_root), 'MBT_POS.exe')


def machine_install_dir() -> str:
    program_files = os.environ.get('ProgramFiles') or r'C:\Program Files'
    return _join(program_files, *_MACHINE_PARTS)


def machine_exe() -> str:
    return _join(machine_install_dir(), 'MBT_POS.exe')


def data_root() -> str:
    return _join(local_appdata(), *_DATA_PARTS)


def is_machine_install_path(path: str) -> bool:
    if not path:
        return False
    machine = machine_install_dir()
    pf86 = os.environ.get('ProgramFiles(x86)') or r'C:\Program Files (x86)'
    machine86 = _join(pf86, *_MACHINE_PARTS)
    return _is_within(path, machine) or _is_within(path, machine86)


def is_per_user_install_path(path: str) -> bool:
    if not path:
        return False
    return _is_within(path, per_user_install_dir())


def install_dir_writable(path: str | None = None) -> bool:
    folder = path
    if not folder:
        if getattr(sys, 'frozen', False):
            folder = _pathmod(sys.executable).dirname(sys.executable)
        else:
            return True
    try:
        os.makedirs(folder, exist_ok=True)
        probe = os.path.join(folder, '.mbt_write_probe')
        with open(probe, 'w', encoding='utf-8') as handle:
            handle.write('ok')
        os.remove(probe)
        return True
    except OSError:
        return False


def install_requires_elevation(exe_path: str | None = None) -> bool:
    """True when the running install still needs the helper or a UAC prompt.

    A frozen ``MBT_POS.exe`` under ``%LOCALAPPDATA%\\Programs\\MugoByte\\MBT POS``
    is a per-user install and can update silently as the cashier. Program Files
    and any other system-wide location still require elevation.

    Dev and CI run under a non-frozen ``python.exe`` with no shop install path.
    Those processes keep the legacy helper/UAC path on Windows and Linux so
    updater tests are not treated as per-user installs.
    """
    path = (exe_path or '').strip() or None
    if not path:
        if getattr(sys, 'frozen', False):
            path = sys.executable
        else:
            return True
    if is_per_user_install_path(path):
        folder = _pathmod(path).dirname(path) or path
        return not install_dir_writable(folder)
    return True


def silent_install_args(install_dir: str | None = None) -> list[str]:
    """NSIS silent flags. /D must be last and unquoted."""
    args = ['/S']
    target = (install_dir or '').strip()
    if target:
        args.append('/D=' + target)
    return args


def silent_install_command(installer_path: str, install_dir: str | None = None) -> list[str]:
    return [installer_path, *silent_install_args(install_dir)]


def preferred_relaunch_exe(current_exe: str = '') -> str:
    """After a migration, start the per-user copy when it exists."""
    per_user = per_user_exe()
    if os.path.isfile(per_user):
        return per_user
    if current_exe and os.path.isfile(current_exe):
        return current_exe
    machine = machine_exe()
    if os.path.isfile(machine):
        return machine
    return current_exe or per_user


def should_relaunch_per_user(current_exe: str) -> bool:
    if sys.platform != 'win32' or not current_exe:
        return False
    if os.environ.get('MBT_TEST_INSTANCE') == '1':
        return False
    per_user = per_user_exe()
    if not os.path.isfile(per_user):
        return False
    try:
        current = _norm_path(current_exe)
        target = _norm_path(per_user)
    except Exception:
        return False
    if current == target:
        return False
    return is_machine_install_path(current_exe)


def migration_marker_path() -> str:
    return _join(data_root(), 'per_user_install.txt')
