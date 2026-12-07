"""Release signature check for MBT POS installers (MBT-009).

The SHA-256 of an installer comes from the same place as the installer, so
it only catches a broken download. A release is trusted for a silent,
elevated install only when it carries a detached RSA signature
(PKCS#1 v1.5, SHA-256) made with the offline release key, over:

    MBT-POS-UPDATE-V1\n<version>\n<sha256>\n

The file name is not signed because the till renames downloads.

The public key is pinned in the install directory (deploy/update_pubkey.pem,
written by the installer into Program Files, which standard users cannot
change) or in PINNED_PUBLIC_KEYS_PEM below. With no pinned key, nothing
verifies, so silent installs are refused and the manual Update button
(Windows UAC prompt) is the only way in.

The same message and key are checked again by deploy/MBT_UpdateHelper.ps1,
which runs as SYSTEM and does not trust the Python side.
"""
from __future__ import annotations

import base64
import logging
import os
import re
import sys

logger = logging.getLogger(__name__)

MESSAGE_PREFIX = 'MBT-POS-UPDATE-V1'
SIGNATURE_SUFFIXES = ('.sig',)
PUBKEY_FILE_NAME = 'update_pubkey.pem'
HELPER_PUBKEY_XML_NAME = 'update_pubkey.xml'

# Release public keys (PEM). Same key as deploy/update_pubkey.pem and
# deploy/update_pubkey.xml (the SYSTEM helper's copy). The private half signs
# releases with scripts/sign_update_release.py and never ships.
PINNED_PUBLIC_KEYS_PEM: tuple[str, ...] = (
    """-----BEGIN PUBLIC KEY-----
MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAq4Ia4fTzsr7X7WRpfD5i
jeyD3A5ejm0bHsNURAYvMoTZM0qjG3xhaBg3CSZtJp7AqUo07yWZ/tdLy9lgnpxf
ciL+xgYaPKH9pvXRzcgQ/w+xou0Q3u+WdaHVAw37lMnBtXQ4wXbTEI0Lvk9NeaI9
fxEVn+hwsM7iIJyUBPvn7HQ0/nDlseiwydv1I6mH+zhEk8q5gwmQlnXcuT+/ks+f
nBnyNRVneCl/3tlV4/2sJABUBp00arJsfqd9lvb8L+UdBfOfNSiOTxf0TowsUVrY
KZ3LUckszqzN02Dwal4gY7KusowbD/lc90Js0+D/XtUQmWMvxi0ZHr1GaIWuyTxa
PI1LuKhLUVvghv51Lpm/gfL2ijyX6yzUUkU4hpPp6U6MKgS4k/DXfCyANE22vsMY
BdAurQ0B9KGVoKh/5xa+9yXIZ/4CkRF8L+d80SExggSGhTfLBF85jTlfrl59HGiK
NxMA1ceQRI5p7V7MJi3bj/bU/BZY6EtdxGthMylU+85pAgMBAAE=
-----END PUBLIC KEY-----
""",
)

_SHA_RE = re.compile(r'^[0-9a-f]{64}$')
_VER_RE = re.compile(r'^[0-9][0-9.]{0,31}$')


class UpdateSignatureError(Exception):
    pass


def signed_message(version: str, sha256: str) -> bytes:
    ver = (version or '').strip().lstrip('v')
    digest = (sha256 or '').strip().lower()
    if not _VER_RE.match(ver):
        raise UpdateSignatureError('bad version')
    if not _SHA_RE.match(digest):
        raise UpdateSignatureError('bad sha256')
    return f'{MESSAGE_PREFIX}\n{ver}\n{digest}\n'.encode('ascii')


def _install_dir_candidates() -> list[str]:
    out = []
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(sys.executable)
        out.append(os.path.join(exe_dir, 'deploy', PUBKEY_FILE_NAME))
    return out


def pinned_public_keys() -> list:
    """Loaded public keys. Only constants and the install dir are read."""
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    from cryptography.hazmat.primitives.asymmetric import rsa

    pems = list(PINNED_PUBLIC_KEYS_PEM)
    for path in _install_dir_candidates():
        try:
            if os.path.isfile(path):
                with open(path, 'r', encoding='ascii') as f:
                    pems.append(f.read())
        except Exception as exc:
            logger.warning('update key file unreadable: %s', exc)
    keys = []
    for pem in pems:
        try:
            key = load_pem_public_key(pem.encode('ascii'))
        except Exception as exc:
            logger.warning('pinned update key ignored: %s', exc)
            continue
        if isinstance(key, rsa.RSAPublicKey) and key.key_size >= 3072:
            keys.append(key)
        else:
            logger.warning('pinned update key ignored: not RSA-3072+')
    return keys


def has_pinned_key() -> bool:
    return bool(pinned_public_keys())


def parse_signature(text: str | bytes | None) -> bytes:
    if not text:
        return b''
    if isinstance(text, bytes):
        text = text.decode('ascii', errors='ignore')
    raw = ''.join(text.split())
    if not raw or len(raw) > 2048:
        return b''
    try:
        return base64.b64decode(raw, validate=True)
    except Exception:
        return b''


def verify_release(version: str, sha256: str,
                   signature: str | bytes | None) -> tuple[bool, str]:
    """(ok, detail). Never raises."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    sig = parse_signature(signature)
    if not sig:
        return False, 'missing_signature'
    try:
        msg = signed_message(version, sha256)
    except UpdateSignatureError as exc:
        return False, f'bad_release_fields:{exc}'
    keys = pinned_public_keys()
    if not keys:
        return False, 'no_pinned_key'
    for key in keys:
        try:
            key.verify(sig, msg, padding.PKCS1v15(), hashes.SHA256())
            return True, 'ok'
        except InvalidSignature:
            continue
        except Exception as exc:
            logger.warning('update signature check error: %s', exc)
    return False, 'bad_signature'


def fetch_sidecar_signature(asset_url: str, get_text) -> str:
    """Download <installer>.sig next to the release asset. '' when absent."""
    if not asset_url:
        return ''
    for suffix in SIGNATURE_SUFFIXES:
        try:
            text = get_text(asset_url + suffix) or ''
        except Exception:
            continue
        if parse_signature(text):
            return ''.join(text.split())
    return ''
