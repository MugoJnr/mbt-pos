"""MBT-009 regression: silent elevated updates need a release signature.

Original attack: the SHA-256 came from the same place as the installer, and
the SYSTEM update helper ran whatever MBT_POS_Setup*.exe a user-writable job
file pointed at, as long as the hash in that same job matched. Anyone who
could write the job (or the release metadata) got code run as SYSTEM.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = b'z' * 2_000_000
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


@pytest.fixture(scope='module')
def release_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=3072)


def _pem(key):
    return key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo).decode()


def _sign(key, version, digest):
    msg = f'MBT-POS-UPDATE-V1\n{version}\n{digest}\n'.encode()
    return base64.b64encode(key.sign(msg, padding.PKCS1v15(), hashes.SHA256())).decode()


def _checker(tmp_path, signature=''):
    from backend.updater import UpdateChecker
    uc = UpdateChecker('3.0.0')
    path = tmp_path / 'MBT_POS_Setup_v3.1.0.exe'
    path.write_bytes(PAYLOAD)
    uc._installer_path = str(path)
    uc._pending_version = '3.1.0'
    uc._pending_checksum = DIGEST
    uc._pending_signature = signature
    return uc, str(path)


def _install(uc, path, tmp_path, unattended):
    jobs = []

    def _job(*a, **kw):
        jobs.append((a, kw))
        return 'rid'

    with patch('backend.updater.is_update_helper_registered', return_value=True), \
            patch('backend.updater.can_attempt_auto_install', return_value=(True, '')), \
            patch('backend.updater.is_safe_installer_path', return_value=True), \
            patch('backend.updater.preflight_install', return_value={'ok': True, 'path': path}), \
            patch('backend.updater.write_update_job', side_effect=_job), \
            patch('backend.updater.tempfile.gettempdir', return_value=str(tmp_path)), \
            patch('subprocess.Popen'), patch('subprocess.run'), \
            patch('os._exit'), patch('sys.exit'):
        try:
            ok, err = uc.install_and_restart(path, unattended=unattended)
        except Exception as exc:  # anything past the gate is fine here
            ok, err = True, f'reached launcher: {exc}'
    return ok, err, jobs


def test_unattended_refuses_unsigned_release_even_with_matching_hash(tmp_path):
    uc, path = _checker(tmp_path)
    ok, err, jobs = _install(uc, path, tmp_path, unattended=True)
    assert not ok
    assert 'signed' in err.lower()
    assert jobs == []
    with patch('backend.updater.is_update_helper_registered', return_value=True), \
            patch('backend.updater.can_attempt_auto_install', return_value=(True, '')):
        can, reason = uc.can_unattended_install()
    assert not can and reason.startswith('release_not_signed')


def test_signature_from_another_key_is_refused(tmp_path, release_key):
    other = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    uc, path = _checker(tmp_path, signature=_sign(other, '3.1.0', DIGEST))
    with patch('backend.update_signing.PINNED_PUBLIC_KEYS_PEM', (_pem(release_key),)):
        ok, err, jobs = _install(uc, path, tmp_path, unattended=False)
    assert not ok and 'signature' in err.lower()
    assert jobs == []


def test_signature_does_not_cover_a_different_version(tmp_path, release_key):
    from backend.update_signing import verify_release
    sig = _sign(release_key, '3.1.0', DIGEST)
    with patch('backend.update_signing.PINNED_PUBLIC_KEYS_PEM', (_pem(release_key),)):
        assert verify_release('3.1.0', DIGEST, sig) == (True, 'ok')
        assert verify_release('9.9.9', DIGEST, sig)[0] is False
        assert verify_release('3.1.0', 'b' * 64, sig)[0] is False
    # no pinned key: nothing verifies
    with patch('backend.update_signing.PINNED_PUBLIC_KEYS_PEM', ()):
        assert verify_release('3.1.0', DIGEST, sig) == (False, 'no_pinned_key')


def test_signed_release_reaches_the_helper_with_its_signature(tmp_path, release_key):
    sig = _sign(release_key, '3.1.0', DIGEST)
    uc, path = _checker(tmp_path, signature=sig)
    with patch('backend.update_signing.PINNED_PUBLIC_KEYS_PEM', (_pem(release_key),)):
        ok, err, jobs = _install(uc, path, tmp_path, unattended=True)
    assert len(jobs) == 1, err
    assert jobs[0][1].get('signature') == sig


def test_manual_update_of_unsigned_release_falls_back_to_uac(tmp_path):
    uc, path = _checker(tmp_path)
    ok, err, jobs = _install(uc, path, tmp_path, unattended=False)
    assert jobs == []  # helper not used
    assert 'signature' not in (err or '').lower()
    assert (tmp_path / 'mbt_run_install.ps1').exists()


def test_non_frozen_windows_python_keeps_helper_and_uac_paths(tmp_path, release_key):
    """Windows CI runs pytest under python.exe, not a frozen shop install."""
    from backend.windows_install import install_requires_elevation

    with patch('backend.windows_install.sys.platform', 'win32'), \
            patch('backend.windows_install.os.name', 'nt'), \
            patch.dict(os.environ, {
                'LOCALAPPDATA': r'C:\Users\shop\AppData\Local',
                'ProgramFiles': r'C:\Program Files',
            }):
        assert install_requires_elevation() is True
        sig = _sign(release_key, '3.1.0', DIGEST)
        uc, path = _checker(tmp_path, signature=sig)
        with patch('backend.update_signing.PINNED_PUBLIC_KEYS_PEM', (_pem(release_key),)):
            ok, err, jobs = _install(uc, path, tmp_path, unattended=True)
        assert len(jobs) == 1, err
        uc, path = _checker(tmp_path)
        ok, err, jobs = _install(uc, path, tmp_path, unattended=False)
        assert jobs == []
        assert 'signature' not in (err or '').lower()
        assert (tmp_path / 'mbt_run_install.ps1').exists()


def test_manual_unsigned_update_on_per_user_install_is_blocked(tmp_path):
    """Per-user silent installs never run an unsigned installer."""
    uc, path = _checker(tmp_path)
    with patch('backend.windows_install.install_requires_elevation', return_value=False):
        ok, err, jobs = _install(uc, path, tmp_path, unattended=False)
    assert not ok
    assert jobs == []
    assert 'signed' in (err or '').lower()
    assert not (tmp_path / 'mbt_run_install.ps1').exists()


def test_job_file_carries_signature(tmp_path):
    from backend import updater
    inst = tmp_path / 'updates' / 'MBT_POS_Setup_v3.1.0.exe'
    inst.parent.mkdir()
    inst.write_bytes(b'x')
    with patch('backend.updater.allowed_installer_roots', return_value=[str(tmp_path)]), \
            patch('backend.updater._brand_data_root', return_value=str(tmp_path)):
        updater.write_update_job(str(inst), 'a' * 64, '3.1.0', signature='QUJD\n')
        job = json.loads(Path(updater.update_job_path()).read_text())
    assert job['signature'] == 'QUJD'
    assert 'command' not in job and 'args' not in job


def test_windows_job_folder_is_programdata_not_user_profile():
    from backend import updater
    with patch.object(updater.sys, 'platform', 'win32'), \
            patch.dict(os.environ, {'ProgramData': r'C:\ProgramData',
                                    'LOCALAPPDATA': r'C:\Users\x\AppData\Local'}):
        p = updater.update_job_path()
    assert p.startswith(r'C:\ProgramData')
    assert 'update_jobs' in p


def test_helper_script_checks_signature_on_a_protected_copy():
    """Static check of the SYSTEM helper (PowerShell is not run on Linux CI)."""
    ps = (ROOT / 'deploy' / 'MBT_UpdateHelper.ps1').read_text(encoding='utf-8')
    run_at = ps.index("Start-Process -FilePath $installer")
    for needle in ("Protect-StageDir", "Test-ReleaseSignature $version $actual $signature",
                   "Test-NewerVersion $version $installed", "$installer = $staged"):
        assert needle in ps and ps.index(needle) < run_at, needle
    assert "VerifyData($msg, 'SHA256', $sig)" in ps
    assert "/inheritance:r" in ps
    assert "LOCALAPPDATA" not in re.sub(r'#.*', '', ps)
    assert "'MBT-POS-UPDATE-V1'" in ps


def test_signing_tool_round_trip(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'sign_update_release', ROOT / 'scripts' / 'sign_update_release.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setenv('MBT_UPDATE_KEY_PASSPHRASE', 'test-passphrase-123')
    mod.keygen(str(tmp_path / 'k'))
    inst = tmp_path / 'MBT_POS_Setup_v3.1.0.exe'
    inst.write_bytes(PAYLOAD)
    sig_path = mod.sign(str(inst), '3.1.0', str(tmp_path / 'k' / 'update_signing_private.pem'))
    pem = (tmp_path / 'k' / 'update_pubkey.pem').read_text()
    xml = (tmp_path / 'k' / 'update_pubkey.xml').read_text()
    assert xml.startswith('<RSAKeyValue><Modulus>')
    from backend.update_signing import verify_release
    with patch('backend.update_signing.PINNED_PUBLIC_KEYS_PEM', (pem,)):
        assert verify_release('3.1.0', DIGEST, Path(sig_path).read_text())[0]
