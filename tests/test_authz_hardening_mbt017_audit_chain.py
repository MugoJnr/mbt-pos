"""MBT-017 regression: audit history tampering is detected; privileged
changes do not go through unaudited.

Original attack: with file access to mbt_pos.db, DROP TRIGGER then DELETE or
UPDATE audit_log rows; nothing noticed. A failing audit insert was logged
and ignored, so the change itself still went through.
"""
from __future__ import annotations

import os
import sqlite3

import pytest


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv('MBT_AUDIT_CHAIN_KEY', 'k' * 48)
    path = tmp_path / 'mbt_pos.db'
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY, role TEXT);
        CREATE TABLE audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, username TEXT,
            action TEXT NOT NULL, module TEXT, details TEXT, ip_address TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE sales (id INTEGER PRIMARY KEY, total REAL);
        INSERT INTO users VALUES (1, 'admin');
    """)
    from desktop.utils.api_client import _protect_audit_log
    _protect_audit_log(conn)
    conn.commit()
    yield conn
    conn.close()


def _write(conn, action, details=''):
    from desktop.utils.api_client import _audit
    _audit(1, 'admin', action, 'test', details, conn=conn)
    conn.commit()


def _restart(conn):
    from desktop.utils import audit_chain
    return audit_chain.startup_check(conn)


def test_dropped_trigger_and_deleted_row_is_detected(db):
    for i in range(5):
        _write(db, 'VOID_SALE', f'sale {i}')
    assert _restart(db)['ok']
    db.execute('DROP TRIGGER audit_log_no_delete')
    db.execute("DELETE FROM audit_log WHERE details='sale 2'")
    db.commit()
    res = _restart(db)
    assert not res['ok']
    assert any('deleted' in p for p in res['problems'])
    flagged = db.execute(
        "SELECT COUNT(*) FROM audit_log WHERE action='AUDIT_CHAIN_BROKEN'").fetchone()[0]
    assert flagged == 1
    _restart(db)  # same problem is recorded once
    assert db.execute(
        "SELECT COUNT(*) FROM audit_log WHERE action='AUDIT_CHAIN_BROKEN'").fetchone()[0] == 1


def test_edited_row_is_detected(db):
    _write(db, 'APPLY_DISCOUNT', 'discount 10')
    _write(db, 'VOID_SALE', 'sale 9')
    _restart(db)
    db.execute('DROP TRIGGER audit_log_no_update')
    db.execute("UPDATE audit_log SET username='cashier2' WHERE details='sale 9'")
    db.commit()
    res = _restart(db)
    assert any('changed' in p for p in res['problems'])


def test_cut_tail_with_chain_rows_is_detected(db):
    for i in range(4):
        _write(db, 'VOID_SALE', f's{i}')
    _restart(db)  # anchor now at the last row
    for t in ('audit_log_no_delete', 'audit_chain_no_delete'):
        db.execute(f'DROP TRIGGER {t}')
    last = db.execute('SELECT MAX(id) FROM audit_log').fetchone()[0]
    db.execute('DELETE FROM audit_log WHERE id >= ?', (last - 1,))
    db.execute('DELETE FROM audit_chain WHERE audit_id >= ?', (last - 1,))
    db.commit()
    res = _restart(db)
    assert not res['ok']
    assert any('missing' in p for p in res['problems'])


def test_privileged_change_fails_closed_when_audit_cannot_be_written(db):
    from desktop.utils.api_client import AuditWriteError, _audit
    db.execute('DROP TRIGGER audit_log_no_update')
    db.execute('ALTER TABLE audit_log RENAME TO audit_log_gone')
    db.execute('INSERT INTO sales VALUES (1, 100)')
    with pytest.raises(AuditWriteError):
        _audit(1, 'admin', 'VOID_SALE', 'sales', 'sale 1', conn=db)
    db.rollback()
    assert db.execute('SELECT COUNT(*) FROM sales').fetchone()[0] == 0


def test_normal_audit_and_restart_stay_clean(db):
    from desktop.utils.api_client import _audit
    assert _audit(1, 'admin', 'LOGIN', 'auth', 'ok', conn=db) is True
    db.execute("INSERT INTO audit_log (username, action) VALUES ('legacy', 'EXPORT')")  # raw writer
    db.commit()
    res = _restart(db)
    assert res['ok'], res
    assert _restart(db)['ok']
    # a non-privileged failure with its own connection does not raise
    assert _audit(1, 'admin', 'VIEW_REPORT', conn=None) in (True, False)


def test_existing_history_is_sealed_on_upgrade(tmp_path, monkeypatch):
    monkeypatch.setenv('MBT_AUDIT_CHAIN_KEY', 'k' * 48)
    conn = sqlite3.connect(tmp_path / 'old.db')
    conn.executescript("""
        CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            username TEXT, action TEXT NOT NULL, module TEXT, details TEXT,
            ip_address TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        INSERT INTO audit_log (username, action) VALUES ('a','X'),('b','Y');
    """)
    from desktop.utils.api_client import _protect_audit_log
    _protect_audit_log(conn)
    assert conn.execute('SELECT COUNT(*) FROM audit_chain').fetchone()[0] == 2
    assert os.path.isfile(str(tmp_path / 'old.db') + '.audit_anchor')
    from desktop.utils import audit_chain
    assert audit_chain.verify_chain(conn)['ok']
