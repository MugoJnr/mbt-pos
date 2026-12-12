"""Daraja secrets stay on this computer, encrypted. They never reach the shop database.

Windows: DPAPI (CryptProtectData / CryptUnprotectData), as before.
Linux and macOS (Fly, dev and QA boxes): AES-256-GCM from the `cryptography` package with a
per-data-dir machine key in <data_dir>/.mpesa_master.key (0600), or the
MBT_DARAJA_MASTER_KEY environment variable (urlsafe base64 of 32 bytes) on servers.

The API never returns secrets. Callers only learn whether a profile has them.
"""
from __future__ import annotations

import base64
import json
import os
import secrets as _secrets
import sys

from mbt_paths import get_data_dir

MAGIC = b"MBTS1"
SCHEME_DPAPI = b"D"
SCHEME_AESGCM = b"A"
_AAD = b"mbt-daraja-secrets-v1"
SECRET_FIELDS = ("consumer_key", "consumer_secret", "passkey")
KEY_FILE_NAME = ".mpesa_master.key"


class SecretsUnreadable(OSError):
    """The secrets file exists but cannot be decrypted on this computer."""


def secret_file(path: str | None = None) -> str:
    return path or os.path.join(get_data_dir(), "daraja_credentials.bin")


def _use_dpapi() -> bool:
    if os.environ.get("MBT_DARAJA_FORCE_AESGCM"):
        return False
    if not sys.platform.startswith("win"):
        return False
    try:
        import ctypes
        return hasattr(ctypes, "windll")
    except Exception:  # pragma: no cover
        return False


# ---------------------------------------------------------------- DPAPI (Windows)
def _dpapi(data: bytes, protect_it: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buffer = ctypes.create_string_buffer(data)
    incoming = DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    outgoing = DATA_BLOB()
    fn = ctypes.windll.crypt32.CryptProtectData if protect_it else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(incoming), None, None, None, None, 0, ctypes.byref(outgoing)):
        raise OSError("Windows could not " + ("protect" if protect_it else "read") + " the Daraja secrets.")
    try:
        return ctypes.string_at(outgoing.pbData, outgoing.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(outgoing.pbData)


def protect(data: bytes) -> bytes:
    return _dpapi(data, True)


def unprotect(data: bytes) -> bytes:
    return _dpapi(data, False)


# ---------------------------------------------------------------- AES-GCM (Linux / macOS)
def key_file(path: str | None = None) -> str:
    return os.path.join(os.path.dirname(secret_file(path)) or ".", KEY_FILE_NAME)


def _master_key(path: str | None, create: bool) -> bytes:
    env = os.environ.get("MBT_DARAJA_MASTER_KEY", "").strip()
    if env:
        try:
            raw = base64.urlsafe_b64decode(env + "=" * (-len(env) % 4))
        except Exception as exc:
            raise SecretsUnreadable("MBT_DARAJA_MASTER_KEY is not valid base64.") from exc
        if len(raw) != 32:
            raise SecretsUnreadable("MBT_DARAJA_MASTER_KEY must be 32 bytes.")
        return raw
    target = key_file(path)
    if os.path.isfile(target):
        with open(target, "rb") as handle:
            text = handle.read().strip()
        try:
            raw = base64.urlsafe_b64decode(text + b"=" * (-len(text) % 4))
        except Exception as exc:
            raise SecretsUnreadable("The M-Pesa key file on this computer is damaged.") from exc
        if len(raw) != 32:
            raise SecretsUnreadable("The M-Pesa key file on this computer is damaged.")
        return raw
    if not create:
        raise SecretsUnreadable("The M-Pesa key file is missing on this computer.")
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    raw = _secrets.token_bytes(32)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(base64.urlsafe_b64encode(raw))
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return raw


def _aes_encrypt(data: bytes, path: str | None) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = _secrets.token_bytes(12)
    return nonce + AESGCM(_master_key(path, create=True)).encrypt(nonce, data, _AAD)


def _aes_decrypt(blob: bytes, path: str | None) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if len(blob) < 13:
        raise SecretsUnreadable("The Daraja secrets file is damaged.")
    try:
        return AESGCM(_master_key(path, create=False)).decrypt(blob[:12], blob[12:], _AAD)
    except InvalidTag as exc:
        raise SecretsUnreadable("The Daraja secrets cannot be read on this computer. Re-enter the keys.") from exc


# ---------------------------------------------------------------- file
def _read(path: str) -> dict:
    if not os.path.isfile(path):
        return {}
    with open(path, "rb") as handle:
        raw = handle.read()
    if not raw:
        return {}
    try:
        if raw.startswith(MAGIC):
            scheme, blob = raw[len(MAGIC):len(MAGIC) + 1], raw[len(MAGIC) + 1:]
            if scheme == SCHEME_AESGCM:
                plain = _aes_decrypt(blob, path)
            elif scheme == SCHEME_DPAPI:
                if not _use_dpapi():
                    raise SecretsUnreadable("These keys were saved on Windows. Re-enter them on this computer.")
                plain = unprotect(blob)
            else:
                raise SecretsUnreadable("The Daraja secrets file is damaged.")
        else:  # legacy 3.1.113 and earlier: a bare DPAPI blob
            if not _use_dpapi():
                raise SecretsUnreadable("These keys were saved on Windows. Re-enter them on this computer.")
            plain = unprotect(raw)
        loaded = json.loads(plain.decode("utf-8"))
    except SecretsUnreadable:
        raise
    except (OSError, ValueError) as exc:
        raise SecretsUnreadable("The Daraja secrets cannot be read on this computer. Re-enter the keys.") from exc
    return loaded if isinstance(loaded, dict) else {}


def _write(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    plain = json.dumps(payload).encode("utf-8")
    if _use_dpapi():
        blob = MAGIC + SCHEME_DPAPI + protect(plain)
    else:
        blob = MAGIC + SCHEME_AESGCM + _aes_encrypt(plain, path)
    temporary = path + ".tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(blob)
    os.replace(temporary, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _read_for_update(target: str) -> dict:
    try:
        return _read(target)
    except SecretsUnreadable:
        # The old file cannot be opened here (other user, other OS). Start a fresh one
        # rather than failing the owner who is re-entering keys.
        return {}


def store_profile_secrets(profile_id: str, consumer_key: str | None = None, consumer_secret: str | None = None,
                          passkey: str | None = None, path: str | None = None) -> dict:
    """Save or partly update one profile's secrets. Empty values keep what is already stored."""
    target = secret_file(path)
    payload = _read_for_update(target)
    row = dict(payload.get(profile_id) or {})
    for name, value in (("consumer_key", consumer_key), ("consumer_secret", consumer_secret), ("passkey", passkey)):
        if value is not None and str(value).strip():
            row[name] = str(value).strip()
    payload[profile_id] = row
    _write(target, payload)
    return {name: bool(row.get(name)) for name in SECRET_FIELDS}


update_profile_secrets = store_profile_secrets


def delete_profile_secrets(profile_id: str, path: str | None = None) -> bool:
    target = secret_file(path)
    payload = _read_for_update(target)
    if profile_id not in payload:
        return False
    payload.pop(profile_id, None)
    _write(target, payload)
    return True


def load_profile_secrets(profile_id: str, path: str | None = None) -> dict | None:
    """The full secrets for a server-side Daraja call, or None when incomplete or unreadable."""
    try:
        payload = _read(secret_file(path))
    except SecretsUnreadable:
        return None
    row = payload.get(profile_id)
    if not isinstance(row, dict):
        return None
    if not all(row.get(name) for name in SECRET_FIELDS):
        return None
    return row


def secrets_state(profile_id: str, path: str | None = None) -> str:
    """'ok', 'partial', 'missing' or 'unreadable'. Never the secrets themselves."""
    try:
        payload = _read(secret_file(path))
    except SecretsUnreadable:
        return "unreadable"
    row = payload.get(profile_id)
    if not isinstance(row, dict) or not any(row.get(n) for n in SECRET_FIELDS):
        return "missing"
    return "ok" if all(row.get(n) for n in SECRET_FIELDS) else "partial"


def has_credentials(profile_id: str, path: str | None = None) -> bool:
    return secrets_state(profile_id, path) == "ok"
