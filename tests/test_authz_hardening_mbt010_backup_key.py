"""MBT-010 regression: cloud backups no longer open with a key made from ids.

Original attack: the default backup key was PBKDF2('mbt-cloud|business_id|
user_id'). Anyone who could read a backup object and knew the two UUIDs
(both shown in the dashboard/API) could decrypt the whole shop database,
and could also build a backup that restore accepted and installed.
"""
from __future__ import annotations

import io
import os
import zipfile
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet

BIZ = '11111111-1111-1111-1111-111111111111'
UID = '22222222-2222-2222-2222-222222222222'


class FakeCloud:
    def __init__(self, fail=False):
        self.rows = {}
        self.fail = fail
        self.blob = b''

    def rest_select(self, table, query='', single=False):
        if self.fail:
            raise RuntimeError('relation does not exist')
        assert table == 'backup_key_escrow'
        row = self.rows.get(BIZ)
        return [row] if row and BIZ in query else []

    def rest_insert(self, table, row, **kw):
        if self.fail:
            raise RuntimeError('relation does not exist')
        if row['business_id'] in self.rows:
            raise RuntimeError('duplicate key')
        self.rows[row['business_id']] = dict(row)
        return [row]

    def download_file(self, path, dest):
        with open(dest, 'wb') as f:
            f.write(self.blob)
        return len(self.blob)

    def log_restore(self, entry):
        pass


@pytest.fixture(autouse=True)
def _cipher():
    f = Fernet(Fernet.generate_key())
    with patch('backend.cloud_backup.paths._identity_cipher', return_value=f):
        yield


def _zip_with_db(payload=b'SQLite format 3\x00shop'):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('mbt_pos.db', payload)
    return buf.getvalue()


def _ident():
    return {'business_id': BIZ, 'user_id': UID, 'encryption_salt': ''}


def _make_backup(tmp_path, cloud, ident, password=''):
    from backend.cloud_backup.encryption import ensure_identity_key_material
    from backend.cloud_backup.sync_manager import SyncManager as CloudSyncManager
    zp = tmp_path / 'snap.zip'
    zp.write_bytes(_zip_with_db())
    key, ident = ensure_identity_key_material(ident, password=password)
    mgr = CloudSyncManager.__new__(CloudSyncManager)
    with patch('backend.cloud_backup.sync_manager.SupabaseClient', return_value=cloud), \
            patch('backend.cloud_backup.sync_manager.save_identity'):
        mgr._encrypt_backup(str(zp), str(tmp_path / 'b.mbtenc'), key, ident, password)
    return (tmp_path / 'b.mbtenc').read_bytes(), ident


def _restore(tmp_path, cloud, ident, **kw):
    from backend.cloud_backup import restore_manager as rm
    installed = []
    store = {'ident': dict(ident)}
    with patch.object(rm, 'SupabaseClient', return_value=cloud), \
            patch.object(rm, 'load_identity', side_effect=lambda: dict(store['ident'])), \
            patch.object(rm, 'save_identity', side_effect=lambda i: store.update(ident=dict(i))), \
            patch.object(rm, 'get_db_path', return_value=str(tmp_path / 'live.db')), \
            patch.object(rm, 'get_or_create_device_id', return_value='dev'), \
            patch.object(rm, 'install_verified_snapshot',
                         side_effect=lambda live, snap, **k: installed.append(open(snap, 'rb').read())):
        rm.RestoreManager().restore_from_meta(
            {'storage_path': f'{BIZ}/dev/latest.mbtenc', 'schema_version': 0}, **kw)
    return installed


def _forged_legacy_backup():
    """What an attacker can build knowing only business_id and user_id."""
    from backend.cloud_backup.encryption import (
        _business_passphrase, _deterministic_salt, derive_key, encrypt_bytes)
    key = derive_key(_business_passphrase(BIZ, UID), _deterministic_salt(BIZ, UID))
    return encrypt_bytes(_zip_with_db(b'SQLite format 3\x00EVIL'), key)


def test_default_backup_does_not_open_with_id_derived_keys(tmp_path):
    from backend.cloud_backup.encryption import EncryptionError, decrypt_bytes, derive_candidate_keys
    blob, _ = _make_backup(tmp_path, FakeCloud(), _ident())
    for key in derive_candidate_keys(_ident()):
        with pytest.raises(Exception):
            decrypt_bytes(blob, key)


def test_forged_old_format_backup_needs_owner_confirmation(tmp_path):
    from backend.cloud_backup.restore_manager import RestoreConfirmationRequired
    cloud = FakeCloud()
    _, ident = _make_backup(tmp_path, cloud, _ident())  # business now has a key
    cloud.blob = _forged_legacy_backup()
    with pytest.raises(RestoreConfirmationRequired) as ei:
        _restore(tmp_path, cloud, ident)
    assert ei.value.reason == 'legacy_format'
    # the owner can still choose to restore an old backup on purpose
    assert _restore(tmp_path, cloud, ident, allow_legacy=True)


def test_backup_from_another_business_is_refused(tmp_path):
    from backend.cloud_backup.restore_manager import RestoreError
    cloud = FakeCloud()
    blob, ident = _make_backup(tmp_path, cloud, _ident())
    cloud.blob = blob
    other = dict(ident, business_id='33333333-3333-3333-3333-333333333333')
    with pytest.raises(RestoreError, match='different business'):
        _restore(tmp_path, cloud, other)


def test_tampered_v2_backup_is_refused(tmp_path):
    from backend.cloud_backup.restore_manager import RestoreError
    cloud = FakeCloud()
    blob, ident = _make_backup(tmp_path, cloud, _ident())
    cloud.blob = blob[:-5] + bytes(b ^ 1 for b in blob[-5:])
    with pytest.raises(RestoreError, match='security check'):
        _restore(tmp_path, cloud, ident)


def test_new_pc_restores_with_the_escrowed_key(tmp_path):
    cloud = FakeCloud()
    blob, _ = _make_backup(tmp_path, cloud, _ident())
    cloud.blob = blob
    installed = _restore(tmp_path, cloud, _ident())  # fresh identity, no local key
    assert installed == [b'SQLite format 3\x00shop']


def test_escrow_unavailable_keeps_a_restorable_old_format_backup(tmp_path):
    from backend.cloud_backup.encryption import MAGIC
    cloud = FakeCloud(fail=True)
    blob, ident = _make_backup(tmp_path, cloud, _ident())
    assert blob.startswith(MAGIC)
    cloud.blob = blob
    assert _restore(tmp_path, cloud, ident) == [b'SQLite format 3\x00shop']


def test_password_backup_still_restores(tmp_path):
    cloud = FakeCloud()
    blob, ident = _make_backup(tmp_path, cloud, _ident(), password='correct horse')
    cloud.blob = blob
    _make_backup(tmp_path, cloud, ident)  # business gets a random key too
    assert _restore(tmp_path, cloud, ident, password='correct horse') == [b'SQLite format 3\x00shop']
