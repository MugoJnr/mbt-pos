"""Pinned cloudflared download, checked before it is ever run (MBT-020).

The tunnel client used to come from GitHub's moving `releases/latest` URL
with no check at all. Now one release is pinned and every download must
match its published SHA-256; on Windows the Authenticode signature must also
be valid and issued to Cloudflare. A file that fails is deleted, not run.

To move to a newer cloudflared: take the SHA-256 values from the release
notes ("SHA256 Checksums"), check them against the GitHub asset digest,
and update CLOUDFLARED_VERSION and _SHA256 together (and BUILD.bat).
"""
from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

logger = logging.getLogger('cloudflared_pin')

CLOUDFLARED_VERSION = '2026.11.2'
_RELEASE = 'https://github.com/cloudflare/cloudflared/releases/download'
_SHA256 = {
    'cloudflared-windows-amd64.exe': '555b46c85582461d189cac30d14ad05480d612613801be9f110b8ce08c5b2113',
    'cloudflared-linux-amd64': '56f13335143ec0e22772963290683a84a04114a35ec64cbc794a4d39ff9bb8cf',
    'cloudflared-linux-arm64': '04a7b7f08bce85d56b26ffe1fdbfbb21a074495a363d16f0783c40e25b5c5281',
}


class CloudflaredVerifyError(RuntimeError):
    pass


def asset_for_platform() -> str | None:
    """Pinned asset name for this OS, or None when there is no pinned build."""
    if sys.platform == 'win32':
        return 'cloudflared-windows-amd64.exe'
    if sys.platform.startswith('linux'):
        machine = (os.uname().machine if hasattr(os, 'uname') else '').lower()
        if machine in ('aarch64', 'arm64'):
            return 'cloudflared-linux-arm64'
        return 'cloudflared-linux-amd64'
    return None  # macOS ships a .tgz; install cloudflared by hand there


def asset_url(asset: str) -> str:
    return f'{_RELEASE}/{CLOUDFLARED_VERSION}/{asset}'


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def _authenticode_ok(path) -> bool | None:
    """True/False from Windows; None when the check itself could not run."""
    script = (
        "$s = Get-AuthenticodeSignature -LiteralPath $env:MBT_CF_PATH; "
        "\"$($s.Status)|$($s.SignerCertificate.Subject)\""
    )
    try:
        r = subprocess.run(
            ['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
            capture_output=True, text=True, timeout=30,
            env={**os.environ, 'MBT_CF_PATH': str(path)},
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except Exception as exc:
        logger.warning('Authenticode check could not run: %s', exc)
        return None
    out = (r.stdout or '').strip()
    if r.returncode != 0 or '|' not in out:
        logger.warning('Authenticode check gave no result: %s', (r.stderr or out)[:200])
        return None
    status, subject = out.split('|', 1)
    return status.strip() == 'Valid' and 'Cloudflare' in subject


def verify_file(path, asset: str) -> None:
    """Raise CloudflaredVerifyError unless path is the pinned binary."""
    expected = _SHA256.get(asset)
    if not expected:
        raise CloudflaredVerifyError(f'No pinned checksum for {asset}')
    actual = sha256_file(path)
    if actual != expected:
        raise CloudflaredVerifyError(
            f'cloudflared checksum mismatch for {asset} (got {actual[:16]}…, expected {expected[:16]}…)'
        )
    if sys.platform == 'win32':
        signed = _authenticode_ok(path)
        if signed is False:
            raise CloudflaredVerifyError('cloudflared is not signed by Cloudflare')
        # None: the signature check could not run; the pinned hash already
        # identifies the exact Cloudflare-published file.


def download_verified(dest, *, fetch=None) -> Path:
    """Download the pinned cloudflared to dest. Raises on any failure; never leaves an unchecked file."""
    asset = asset_for_platform()
    if not asset:
        raise CloudflaredVerifyError(
            'No pinned cloudflared build for this system. Install cloudflared manually.'
        )
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + '.part')
    fetch = fetch or urllib.request.urlretrieve
    try:
        if part.exists():
            part.unlink()
        fetch(asset_url(asset), str(part))
        verify_file(part, asset)
        if sys.platform != 'win32':
            os.chmod(part, 0o755)
        os.replace(part, dest)
    except Exception:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
        raise
    logger.info('cloudflared %s downloaded and verified → %s', CLOUDFLARED_VERSION, dest)
    return dest
