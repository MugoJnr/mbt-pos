"""What the till and dashboard say during an update.

The check and the download run on a background thread. This module only
decides which installer files to keep and which short line to show.
"""
from __future__ import annotations

import os
import re

MIN_INSTALLER_BYTES = 1_000_000
# A real NSIS setup is about 62 MB and will grow. The old 60_000_000 byte
# cutoff treated that file as a broken one-file build and deleted it.
MAX_INSTALLER_BYTES = 250_000_000
FIRST_CHECK_DELAY = 60
RECHECK_INTERVAL = 3 * 60
RETRY_INTERVAL = 3 * 60
DOWNLOAD_RETRY_INTERVAL = 2 * 60


def _parse_version(value: str) -> tuple:
    text = str(value or '').lstrip('v').strip()
    try:
        parts = [int(piece) for piece in text.split('.')[:3]]
    except ValueError:
        return (0, 0, 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def cached_installer_action(size: int, version: str, current: str, blocked) -> str:
    """keep, or a reason the file should be removed.

    A newer installer inside the size window is always kept, including one
    larger than 60 MB.
    """
    if version in (blocked or ()):
        return 'drop_blocked'
    if _parse_version(version) <= _parse_version(current):
        return 'drop_old'
    try:
        nbytes = int(size or 0)
    except (TypeError, ValueError):
        nbytes = 0
    if nbytes < MIN_INSTALLER_BYTES:
        return 'drop_small'
    if nbytes > MAX_INSTALLER_BYTES:
        return 'drop_huge'
    return 'keep'


_INSTALLER_VERSION_RE = re.compile(r'_v([\d.]+)\.exe$', re.IGNORECASE)


def installer_version_from_path(path: str) -> str:
    """Return 3.1.121 from MBT_POS_Setup_v3.1.121.exe, or '' when unnamed."""
    name = os.path.basename(str(path or ''))
    match = _INSTALLER_VERSION_RE.search(name)
    return match.group(1) if match else ''


def installer_matches_version(path: str, version: str) -> bool:
    """True when the setup file is unnamed or named for this exact release."""
    want = str(version or '').lstrip('vV').strip()
    got = installer_version_from_path(path)
    if not want:
        return False
    if not got:
        return True
    return _parse_version(got) == _parse_version(want)


def download_status_for_release(progress: dict | None, available: str, installed: str) -> dict:
    """Keep till download status only when it belongs to the newest published release.

    A completed 3.1.121 download must not stay on screen after 3.1.122 is
    published. Progress for the running build or older is leftover as well.
    """
    idle = {
        'kind': 'till', 'state': 'idle', 'percent': None,
        'version': '', 'message': '',
    }
    data = dict(progress or {})
    state = str(data.get('state') or 'idle')
    version = str(data.get('version') or '')
    if state == 'idle' or not version:
        return {
            'kind': 'till',
            'state': state if state else 'idle',
            'percent': data.get('percent'),
            'version': version,
            'message': str(data.get('message') or ''),
            'written': data.get('written') or 0,
            'expected': data.get('expected') or 0,
        }
    if not is_newer_release(version, installed):
        return idle
    if available and is_newer_release(available, version):
        return idle
    return data


def is_newer_release(candidate: str, running: str) -> bool:
    """True only when candidate is a readable version strictly above running.

    A blank or unreadable candidate is never treated as an update, so a bad
    feed value cannot put the "update found" strip on screen.
    """
    text = str(candidate or '').strip()
    if text[:1] in ('v', 'V'):
        text = text[1:]
    if not text or any(not piece.isdigit() for piece in text.split('.')):
        return False
    return _parse_version(text) > _parse_version(running)


def session_view(state: str, version: str = '', percent=None, detail: str = '') -> dict:
    """Short copy for one update step. No network and no waiting."""
    ver = f"v{version}" if version else "the update"
    pct = None
    if isinstance(percent, (int, float)) and not isinstance(percent, bool):
        pct = max(0, min(100, int(percent)))
    kind = state or 'idle'
    title = ''
    line = ''
    primary = ''
    secondary = ''
    bar = 'hidden'
    if kind == 'available':
        title = f"Update {ver} found"
        line = "Download is starting. You can keep selling."
        bar = 'busy'
    elif kind == 'downloading':
        title = f"Downloading {ver}"
        line = "You can keep selling."
        bar = 'percent' if pct is not None else 'busy'
    elif kind == 'verifying':
        title = "Checking the download"
        line = "Almost ready."
        bar = 'busy'
    elif kind == 'complete':
        title = f"{ver} is ready"
        line = "The till will close and reopen. Your sales stay."
        primary = "Install now"
        secondary = "Later"
        bar = 'percent'
        pct = 100
    elif kind == 'waiting_idle':
        title = f"{ver} is ready"
        line = (detail or "Waiting for the open sale to finish.").replace('\n', ' ').strip()[:120]
        bar = 'busy'
    elif kind == 'restarting':
        title = f"Restarting {ver}"
        line = "The till will reopen on this desktop."
        bar = 'busy'
    elif kind == 'installing':
        title = f"Installing {ver}"
        line = "The till will close and reopen."
        bar = 'busy'
    elif kind == 'failed':
        title = "Update did not finish"
        line = (detail or "Try again.").replace('\n', ' ').strip()[:120]
        primary = "Try again"
        secondary = "Later"
    else:
        kind = 'idle'
    return {
        'state': kind,
        'title': title,
        'detail': line,
        'percent': pct,
        'bar': bar,
        'primary': primary,
        'secondary': secondary,
        'visible': kind != 'idle',
    }
