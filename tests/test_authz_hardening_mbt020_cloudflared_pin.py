"""MBT-020 regression: a downloaded cloudflared is checked before it can run.

Original attack: whoever controlled the download (DNS/TLS interception, a
compromised release or a moving `latest` URL) supplied any binary, and the
till saved and ran it with no checksum or signature check.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

EVIL = b"MZ-this-is-not-cloudflared"
GOOD = b"MZ-pretend-cloudflared-binary"


def _writer(payload):
    def _fetch(url, dest):
        Path(dest).write_bytes(payload)
        return dest, None
    return _fetch


def test_setup_download_rejects_a_tampered_binary(tmp_path):
    import backend.cloudflare_setup as cs
    dest = tmp_path / "cloudflared"
    log = MagicMock()
    with patch.object(cs, "find_cloudflared_exe", return_value=None), \
            patch.object(cs, "bootstrap_cloudflared", return_value=None), \
            patch.object(cs, "_cloudflared_bin", return_value=dest), \
            patch.object(cs, "save_web_config", MagicMock()), \
            patch("urllib.request.urlretrieve", side_effect=_writer(EVIL)):
        with pytest.raises(RuntimeError):
            cs.download_cloudflared(log)
    assert not dest.exists()
    assert not any(p.name.endswith(".part") for p in tmp_path.iterdir())


def test_launcher_download_rejects_a_tampered_binary(tmp_path):
    import web_launcher as wl
    with patch.object(wl, "BASE_DIR", tmp_path), \
            patch("urllib.request.urlretrieve", side_effect=_writer(EVIL)):
        assert wl.download_cloudflared() is None
    assert list(tmp_path.iterdir()) == []


def test_pinned_binary_is_accepted(tmp_path):
    from backend import cloudflared_pin as pin
    asset = pin.asset_for_platform()
    if asset is None:
        pytest.skip("no pinned build for this OS")
    good_hash = hashlib.sha256(GOOD).hexdigest()
    seen = {}

    def _fetch(url, dest):
        seen["url"] = url
        Path(dest).write_bytes(GOOD)

    with patch.dict(pin._SHA256, {asset: good_hash}):
        out = pin.download_verified(tmp_path / "cloudflared", fetch=_fetch)
    assert out.read_bytes() == GOOD
    assert "/latest/" not in seen["url"]
    assert pin.CLOUDFLARED_VERSION in seen["url"]


def test_windows_requires_a_cloudflare_signature(tmp_path):
    from backend import cloudflared_pin as pin
    f = tmp_path / "cloudflared.exe"
    f.write_bytes(GOOD)
    asset = "cloudflared-windows-amd64.exe"
    with patch.dict(pin._SHA256, {asset: hashlib.sha256(GOOD).hexdigest()}), \
            patch.object(pin.sys, "platform", "win32"):
        with patch.object(pin, "_authenticode_ok", return_value=False):
            with pytest.raises(pin.CloudflaredVerifyError):
                pin.verify_file(f, asset)
        with patch.object(pin, "_authenticode_ok", return_value=True):
            pin.verify_file(f, asset)
        # Signature check unavailable: the pinned hash alone decides.
        with patch.object(pin, "_authenticode_ok", return_value=None):
            pin.verify_file(f, asset)


def test_every_pinned_asset_has_a_full_sha256():
    from backend import cloudflared_pin as pin
    assert pin._SHA256
    for name, digest in pin._SHA256.items():
        assert len(digest) == 64 and int(digest, 16) >= 0, name
