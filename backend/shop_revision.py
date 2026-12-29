"""A cheap shop-wide change counter (3.1.124).

The web dashboard and the Main Till poll this number. When it moves, they
refresh lists and badges immediately instead of waiting for the next 20–60s
poll. Triggers bump the counter inside the same SQLite transaction as the
write, so a rolled-back change never looks saved.
"""
from __future__ import annotations

import sqlite3

_SKIP_TABLES = {
    "shop_revision",
    "sqlite_stat1",
    "sqlite_stat2",
    "sqlite_stat3",
    "sqlite_stat4",
    "audit_log",
    "sync_queue",
    "login_failures",
    "pin_attempts",
    "web_sessions",
    "notifications",
    "cloud_change_log",
    "business_issue_events",
}
_INSTALLED = set()


def _db_key(db) -> str:
    try:
        row = db.execute("PRAGMA database_list").fetchone()
        if row is None:
            return ""
        return str(row[2] if not isinstance(row, sqlite3.Row) else row["file"] or "")
    except sqlite3.Error:
        return ""


def _table_names(db) -> list[str]:
    rows = db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    names = []
    for row in rows:
        name = row[0] if not isinstance(row, sqlite3.Row) else row["name"]
        if name and name not in _SKIP_TABLES:
            names.append(str(name))
    return names


def _trigger_name(table: str, event: str) -> str:
    safe = "".join(ch if ch.isalnum() else "_" for ch in table)
    return f"mbt_shop_rev_{safe}_{event}"


def ensure_shop_revision(db) -> None:
    """Create the counter and attach bump triggers to every shop table."""
    started_in_txn = bool(getattr(db, "in_transaction", False))
    names = _table_names(db)
    key = f"{_db_key(db)}:{len(names)}"
    if key in _INSTALLED:
        try:
            row = db.execute("SELECT revision FROM shop_revision WHERE id=1").fetchone()
            if row is not None:
                return
        except sqlite3.Error:
            pass
    db.execute(
        """CREATE TABLE IF NOT EXISTS shop_revision (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            revision INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT
        )"""
    )
    db.execute(
        "INSERT OR IGNORE INTO shop_revision (id, revision, updated_at) "
        "VALUES (1, 0, datetime('now'))"
    )
    existing = {
        (row[0] if not isinstance(row, sqlite3.Row) else row["name"])
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'mbt_shop_rev_%'"
        ).fetchall()
    }
    for table in names:
        for event, sql_event in (("ai", "INSERT"), ("au", "UPDATE"), ("ad", "DELETE")):
            name = _trigger_name(table, event)
            if name in existing:
                continue
            db.execute(
                f"""CREATE TRIGGER IF NOT EXISTS {name}
                    AFTER {sql_event} ON {table}
                    BEGIN
                      UPDATE shop_revision
                         SET revision = revision + 1,
                             updated_at = datetime('now')
                       WHERE id = 1;
                    END"""
            )
    if not started_in_txn:
        try:
            db.commit()
        except sqlite3.Error:
            pass
    _INSTALLED.add(key)


def read_shop_revision(db) -> int:
    """Read the counter. Does not create tables or write."""
    try:
        row = db.execute("SELECT revision FROM shop_revision WHERE id=1").fetchone()
    except sqlite3.Error:
        return 0
    if not row:
        return 0
    try:
        return int(row[0] if not isinstance(row, sqlite3.Row) else row["revision"] or 0)
    except (TypeError, ValueError):
        return 0


def read_shop_revision_readonly(db_path: str) -> int:
    """Lock-light poll: read-only URI, short busy timeout, no setup writes."""
    path = str(db_path or "").replace("\\", "/")
    if not path:
        return 0
    conn = None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.2)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=200")
        conn.execute("PRAGMA query_only=ON")
        return read_shop_revision(conn)
    except sqlite3.Error:
        return 0
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
