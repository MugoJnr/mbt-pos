"""MBT-027 regression: restore no longer swaps the whole shop database after
only PRAGMA integrity_check.

Original attack: any valid SQLite file was installed as the shop database.
Restoring an older copy silently brought back removed users, old password
hashes and prices, and erased later sales, voids and audit rows; another
shop's database (or a non-shop file) was accepted just the same.
"""
from __future__ import annotations

import os
import sqlite3

import pytest

SHOP = """
CREATE TABLE system_settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT, role TEXT);
CREATE TABLE products (id INTEGER PRIMARY KEY, name TEXT, price REAL);
CREATE TABLE sales (id INTEGER PRIMARY KEY, receipt_number TEXT, total REAL, created_at TEXT);
CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, username TEXT,
  action TEXT NOT NULL, module TEXT, details TEXT, ip_address TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
"""


def _shop(path, shop_id, sales, filler=40):
    conn = sqlite3.connect(path)
    conn.executescript(SHOP)
    conn.execute("INSERT INTO system_settings VALUES ('shop_instance_id', ?)", (shop_id,))
    conn.execute("INSERT INTO users VALUES (1, 'owner', 'hash', 'superadmin')")
    for i, ts in enumerate(sales, 1):
        conn.execute("INSERT INTO sales VALUES (?, ?, 100, ?)", (i, f'R{i}', ts))
    for i in range(filler):  # keep the file above the 512-byte minimum
        conn.execute("INSERT INTO audit_log (username, action, details) VALUES ('owner','LOGIN',?)",
                     ('x' * 50,))
    conn.commit()
    conn.close()


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv('MBT_AUDIT_CHAIN_KEY', 'k' * 48)


def _sales(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute('SELECT COUNT(*) FROM sales').fetchone()[0]
    finally:
        conn.close()


def test_older_snapshot_needs_confirmation(tmp_path):
    # RestoreConfirmationRequired is a RestoreError; catching the base class
    # keeps this an honest behaviour check on builds without the new class.
    from backend.cloud_backup.restore_manager import RestoreError, install_verified_snapshot
    live, snap = tmp_path / 'mbt_pos.db', tmp_path / 'old.db'
    _shop(live, 'shop-A', ['2026-12-01 10:00:00', '2026-12-03 10:00:00', '2026-12-04 09:00:00'])
    _shop(snap, 'shop-A', ['2026-12-01 10:00:00'])
    with pytest.raises(RestoreError) as ei:
        install_verified_snapshot(str(live), str(snap))
    assert getattr(ei.value, 'reason', None) == 'rollback'
    assert '2 sale' in str(ei.value)
    assert _sales(live) == 3  # nothing replaced


def test_other_shop_snapshot_needs_confirmation(tmp_path):
    # RestoreConfirmationRequired is a RestoreError; catching the base class
    # keeps this an honest behaviour check on builds without the new class.
    from backend.cloud_backup.restore_manager import RestoreError, install_verified_snapshot
    live, snap = tmp_path / 'mbt_pos.db', tmp_path / 'other.db'
    _shop(live, 'shop-A', ['2026-12-01 10:00:00'])
    _shop(snap, 'shop-B', ['2026-12-05 10:00:00'])
    with pytest.raises(RestoreError) as ei:
        install_verified_snapshot(str(live), str(snap))
    assert getattr(ei.value, 'reason', None) == 'foreign_shop'


def test_non_shop_sqlite_file_is_refused(tmp_path):
    from backend.cloud_backup.restore_manager import RestoreError, install_verified_snapshot
    live, snap = tmp_path / 'mbt_pos.db', tmp_path / 'junk.db'
    _shop(live, 'shop-A', ['2026-12-01 10:00:00'])
    conn = sqlite3.connect(snap)
    conn.execute('CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT, role TEXT)')
    conn.execute('CREATE TABLE pad (x TEXT)')
    conn.executemany('INSERT INTO pad VALUES (?)', [('y' * 100,)] * 20)
    conn.execute("INSERT INTO users VALUES (1,'evil','known-hash','superadmin')")
    conn.commit()
    conn.close()
    with pytest.raises(RestoreError, match='not an MBT POS shop database'):
        install_verified_snapshot(str(live), str(snap))
    assert _sales(live) == 1


def test_confirmed_rollback_is_recorded_in_the_restored_audit_log(tmp_path):
    from backend.cloud_backup.restore_manager import install_verified_snapshot
    from desktop.utils import audit_chain
    live, snap = tmp_path / 'mbt_pos.db', tmp_path / 'old.db'
    _shop(live, 'shop-A', ['2026-12-01 10:00:00', '2026-12-04 09:00:00'])
    _shop(snap, 'shop-A', ['2026-12-01 10:00:00'])
    pre = install_verified_snapshot(str(live), str(snap), allow_rollback=True)
    assert os.path.isfile(pre) and _sales(pre) == 2
    assert _sales(live) == 1
    conn = sqlite3.connect(live)
    try:
        row = conn.execute(
            "SELECT details FROM audit_log WHERE action='DATABASE_RESTORED'").fetchone()
        assert row and 'sales rolled back 1' in row[0]
        assert audit_chain.verify_chain(conn)['ok']
    finally:
        conn.close()


def test_fresh_install_restores_without_questions(tmp_path):
    from backend.cloud_backup.restore_manager import install_verified_snapshot
    live, snap = tmp_path / 'mbt_pos.db', tmp_path / 'backup.db'
    _shop(live, 'new-install', [])  # setup wizard: own id, no sales yet
    _shop(snap, 'shop-A', ['2026-12-01 10:00:00', '2026-12-02 10:00:00'])
    install_verified_snapshot(str(live), str(snap))
    assert _sales(live) == 2


def test_newer_snapshot_of_same_shop_needs_no_questions(tmp_path):
    from backend.cloud_backup.restore_manager import install_verified_snapshot
    live, snap = tmp_path / 'mbt_pos.db', tmp_path / 'newer.db'
    _shop(live, 'shop-A', ['2026-12-01 10:00:00'])
    _shop(snap, 'shop-A', ['2026-12-01 10:00:00', '2026-12-02 10:00:00'])
    install_verified_snapshot(str(live), str(snap))
    assert _sales(live) == 2
