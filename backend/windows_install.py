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


def local_appdata() -> str:
    return (
        os.environ.get('LOCALAPPDATA')
        or os.environ.get('APPDATA')
        or os.path.expanduser('~')
    )


def per_user_install_dir(local_appdata_root: str | None = None) -> str:
    root = local_appdata_root or local_appdata()
    return os.path.join(root, PER_USER_PROGRAMS)


def per_user_exe(local_appdata_root: str | None = None) -> str:
    return os.path.join(per_user_install_dir(local_appdata_root), 'MBT_POS.exe')


def machine_install_dir() -> str:
    program_files = os.environ.get('ProgramFiles') or r'C:\Program Files'
    return os.path.join(program_files, MACHINE_PROGRAMS)


def machine_exe() -> str:
    return os.path.join(machine_install_dir(), 'MBT_POS.exe')


def data_root() -> str:
    return os.path.join(local_appdata(), 'MugoByte', 'MBT POS')


def is_machine_install_path(path: str) -> bool:
    if not path:
        return False
    try:
        full = os.path.normcase(os.path.abspath(path))
    except Exception:
        return False
    machine = os.path.normcase(os.path.abspath(machine_install_dir()))
    pf86 = os.environ.get('ProgramFiles(x86)') or r'C:\Program Files (x86)'
    machine86 = os.path.normcase(os.path.abspath(os.path.join(pf86, MACHINE_PROGRAMS)))
    return full == machine or full.startswith(machine + os.sep) or full == machine86 or full.startswith(machine86 + os.sep)


def is_per_user_install_path(path: str) -> bool:
    if not path:
        return False
    try:
        full = os.path.normcase(os.path.abspath(path))
        target = os.path.normcase(os.path.abspath(per_user_install_dir()))
    except Exception:
        return False
    return full == target or full.startswith(target + os.sep)


def install_dir_writable(path: str | None = None) -> bool:
    folder = path
    if not folder:
        if getattr(sys, 'frozen', False):
            folder = os.path.dirname(sys.executable)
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
    """True when the running install still lives in a folder a cashier cannot write."""
    if sys.platform != 'win32':
        # Linux CI keeps the existing helper/UAC install path used by updater tests.
        return True
    path = exe_path
    if not path and getattr(sys, 'frozen', False):
        path = sys.executable
    if path and is_per_user_install_path(path):
        return not install_dir_writable(os.path.dirname(path))
    if path and is_machine_install_path(path):
        return True
    if path:
        return not install_dir_writable(os.path.dirname(path))
    return False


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
        current = os.path.normcase(os.path.abspath(current_exe))
        target = os.path.normcase(os.path.abspath(per_user))
    except Exception:
        return False
    if current == target:
        return False
    return is_machine_install_path(current_exe)


def migration_marker_path() -> str:
    return os.path.join(data_root(), 'per_user_install.txt')
