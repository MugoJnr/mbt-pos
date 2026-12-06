"""Runtime-only security configuration for MBT POS and Portal.

Secrets are loaded from environment variables in production. Desktop/local
installs get a stable per-install secret in the writable data directory. No
secret defined here is suitable for bundling into an installer or container.
"""
from __future__ import annotations

import os
import secrets
import stat
import time
from pathlib import Path


def _is_production() -> bool:
    return os.environ.get("MBT_ENV", "").strip().lower() in {
        "prod",
        "production",
    }


def _secret_file(name: str) -> Path:
    from mbt_paths import ensure_data_dirs, get_project_root

    root = Path(ensure_data_dirs(get_project_root()))
    return root / "config" / name


# Secret files on Windows are sealed with DPAPI (current user scope), so a
# copied data folder, a backup or another Windows account cannot read them.
# Format: "dpapi:v1:<base64 blob>". Plain files from older builds are still
# read and are re-written sealed on first use (MBT-011).
_DPAPI_PREFIX = "dpapi:v1:"


def _dpapi_available() -> bool:
    return os.name == "nt"


def _dpapi_call(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    incoming = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    outgoing = _Blob()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    # 0x1 = CRYPTPROTECT_UI_FORBIDDEN: never show a prompt.
    if not fn(ctypes.byref(incoming), None, None, None, None, 0x1, ctypes.byref(outgoing)):
        raise OSError("DPAPI call failed")
    try:
        return ctypes.string_at(outgoing.pbData, outgoing.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(outgoing.pbData)


def _dpapi_protect(data: bytes) -> bytes:
    return _dpapi_call(data, True)


def _dpapi_unprotect(data: bytes) -> bytes:
    return _dpapi_call(data, False)


def _seal(value: str) -> str:
    """Return the on-disk text for a secret: sealed when DPAPI exists."""
    if not _dpapi_available():
        return value
    import base64

    return _DPAPI_PREFIX + base64.b64encode(_dpapi_protect(value.encode("utf-8"))).decode("ascii")


def _unseal(text: str) -> str:
    """Return the secret from file text. Raises ValueError when it cannot be read."""
    if not text.startswith(_DPAPI_PREFIX):
        return text
    if not _dpapi_available():
        raise ValueError("sealed secret needs Windows DPAPI")
    import base64

    try:
        return _dpapi_unprotect(base64.b64decode(text[len(_DPAPI_PREFIX):])).decode("utf-8")
    except Exception as exc:
        raise ValueError("sealed secret could not be read") from exc


def _write_secret_file(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(_seal(value), encoding="utf-8")
    try:
        os.chmod(tmp, stat.S_IREAD | stat.S_IWRITE)
    except OSError:
        pass
    os.replace(tmp, path)


def _read_or_create_secret(
    env_name: str,
    filename: str,
    *,
    min_length: int = 32,
    replace_unreadable: bool = True,
) -> str:
    configured = os.environ.get(env_name, "").strip()
    if configured:
        if len(configured) < min_length:
            raise RuntimeError(f"{env_name} must be at least {min_length} characters")
        return configured

    if _is_production():
        raise RuntimeError(f"{env_name} is required when MBT_ENV=production")

    path = _secret_file(filename)
    try:
        text = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        text = ""
    if text:
        try:
            value = _unseal(text).strip()
        except ValueError:
            if not replace_unreadable:
                raise RuntimeError(f"{filename} could not be read on this account")
            # Keep the unreadable file so it can be restored; start a new
            # secret (local sign-ins end, cloud asks to sign in again).
            backup = path.with_name(f"{path.name}.unreadable-{int(time.time())}")
            try:
                os.replace(path, backup)
            except OSError:
                pass
            value = ""
        if len(value) >= min_length:
            if not text.startswith(_DPAPI_PREFIX) and _dpapi_available():
                try:
                    _write_secret_file(path, value)
                except Exception:
                    pass  # keep working with the plain file; sealing is retried next start
            return value

    value = secrets.token_urlsafe(48)
    try:
        _write_secret_file(path, value)
    except OSError:
        # DPAPI failed: never lose the secret, store it plain as before.
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
    return value


def get_jwt_secret() -> str:
    """Stable local JWT secret; mandatory environment secret in production."""
    return _read_or_create_secret("MBT_JWT_SECRET", ".jwt_secret")


def get_audit_chain_secret() -> str:
    """Local key for the audit log hash chain (MBT-017)."""
    return _read_or_create_secret("MBT_AUDIT_CHAIN_KEY", ".audit_chain_key")


def get_activation_hmac_secret() -> str:
    """Server-side activation HMAC secret. Never expose to a desktop client."""
    return _read_or_create_secret(
        "MBT_ACTIVATION_HMAC_SECRET",
        ".activation_hmac_secret",
        replace_unreadable=False,
    )
