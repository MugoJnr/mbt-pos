"""MBT-016 regression: cloud sync ingest stops trusting client fields.

Original attack: an org member posted entities under any device id; the
server stored the client's payload_hash and took the client's
source_version as truth, so a batch with source_version 2^62 froze a row
against every later legitimate update.

The Python checks always run. The SQL checks run the real migration in a
throwaway local PostgreSQL when one is available (MBT_TEST_PG_BIN or
initdb on PATH); otherwise they are skipped.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / 'supabase' / 'migrations' / '20261204110000_sync_ingest_hardening.sql'


def _entity(version=5, ts=None, payload=None, h='client-chosen-hash'):
    return {
        'branch_id': '', 'entity_type': 'sale', 'source_id': 'sale-1',
        'source_version': version,
        'source_updated_at': ts or '2026-12-01T10:00:00',
        'payload': payload if payload is not None else {'total': 100},
        'payload_hash': h, 'deleted': False,
    }


# ── Python layer (always runs) ───────────────────────────────────────────────

def _ingest(entities):
    from backend.cloud import platform_service as ps
    sent = {}
    with patch.object(ps, 'service_select', return_value=[{'id': 'dev-uuid'}]), \
            patch.object(ps, 'service_rpc', side_effect=lambda n, a: sent.update(a) or {'ok': True}):
        ps.ingest_sync_batch('org', 'MBT-PC-1', 'idem-key-123', entities)
    return sent


def test_huge_source_version_is_refused():
    with pytest.raises(ValueError, match='source_version'):
        _ingest([_entity(version=2 ** 62)])
    for bad in (0, -1, '7', 1.5, True):
        with pytest.raises(ValueError):
            _ingest([_entity(version=bad)])


def test_client_payload_hash_is_replaced_by_server_hash():
    from backend.cloud.platform_service import sync_payload_hash
    sent = _ingest([_entity()])
    got = sent['p_entities'][0]['payload_hash']
    assert got != 'client-chosen-hash'
    assert got == sync_payload_hash({'total': 100})


def test_future_timestamp_is_refused():
    future = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    with pytest.raises(ValueError, match='future'):
        _ingest([_entity(ts=future)])


def test_normal_desktop_batch_still_goes_through():
    from backend.cloud_backup.sync_manager import _payload_hash
    payload = {'total': 250, 'items': 2}
    sent = _ingest([_entity(version=48213, ts='2026-12-04 09:15:00'.replace(' ', 'T'),
                            payload=payload, h=_payload_hash(payload))])
    assert sent['p_entities'][0]['source_version'] == 48213
    assert sent['p_device_id'] == 'dev-uuid'


def test_unapproved_device_is_refused():
    from backend.cloud import platform_service as ps
    with patch.object(ps, 'service_select', return_value=[]), \
            patch.object(ps, 'service_rpc') as rpc:
        with pytest.raises(PermissionError):
            ps.ingest_sync_batch('org', 'someone-elses-device', 'idem-key-123', [_entity()])
    rpc.assert_not_called()


# ── SQL layer (real PostgreSQL) ──────────────────────────────────────────────

def _pg_bin():
    env = os.environ.get('MBT_TEST_PG_BIN')
    cands = [env] if env else []
    if shutil.which('initdb'):
        cands.append(os.path.dirname(shutil.which('initdb')))
    cands += sorted(glob.glob('/usr/lib/postgresql/*/bin'), reverse=True)
    for c in cands:
        if c and os.path.isfile(os.path.join(c, 'initdb')) and os.path.isfile(os.path.join(c, 'postgres')):
            return c
    return None


SCHEMA = """
create table devices (id uuid primary key, org_id uuid not null, is_active boolean,
  approval_status text, last_sync_at timestamptz, sync_status text, updated_at timestamptz);
create table sync_batches (id uuid primary key default gen_random_uuid(), org_id uuid not null,
  device_id uuid, idempotency_key text not null, entity_count int not null default 0,
  status text not null default 'processing', error text, started_at timestamptz not null default now(),
  completed_at timestamptz, unique (org_id, idempotency_key));
create table sync_entities (id uuid primary key default gen_random_uuid(), org_id uuid not null,
  branch_id uuid, device_id uuid, entity_type text not null, source_id text not null,
  source_version bigint not null default 1, source_updated_at timestamptz not null,
  payload jsonb not null, payload_hash text not null, deleted boolean not null default false,
  synced_at timestamptz not null default now());
create unique index uq on sync_entities(org_id, device_id, entity_type, source_id) where device_id is not null;
create function project_cloud_analytics_row(uuid, uuid, uuid, text, text, jsonb, boolean, timestamptz)
  returns void language sql as $$ select $$;
"""

ORG = '00000000-0000-0000-0000-0000000000a1'
OTHER_ORG = '00000000-0000-0000-0000-0000000000b2'
DEV = '00000000-0000-0000-0000-00000000d001'
FOREIGN_DEV = '00000000-0000-0000-0000-00000000d002'


def _baseline_function_sql() -> str:
    text = (ROOT / 'supabase' / 'schema_v4_analytics.sql').read_text(encoding='utf-8')
    start = text.index('create or replace function public.ingest_sync_batch(')
    end = text.index('revoke all on function public.ingest_sync_batch', start)
    return text[start:end]


@pytest.fixture(scope='module')
def pg():
    bindir = _pg_bin()
    if not bindir:
        pytest.skip('no local PostgreSQL server binaries')
    tmp = tempfile.mkdtemp(prefix='mbt016_pg_')
    data, sock = os.path.join(tmp, 'data'), tmp
    subprocess.run([os.path.join(bindir, 'initdb'), '-D', data, '-U', 'postgres', '-A', 'trust'],
                   check=True, capture_output=True)
    port = str(56000 + os.getpid() % 1000)
    subprocess.run([os.path.join(bindir, 'pg_ctl'), '-D', data, '-w', '-l', os.path.join(tmp, 'log'),
                    '-o', f"-p {port} -k {sock} -c listen_addresses=''", 'start'],
                   check=True, capture_output=True)
    psql = shutil.which('psql') or os.path.join(bindir, 'psql')

    def run(sql, db='postgres', ok=True):
        r = subprocess.run([psql, '-h', sock, '-p', port, '-U', 'postgres', '-d', db, '-At',
                            '-v', 'ON_ERROR_STOP=1', '-c', sql], capture_output=True, text=True)
        if ok and r.returncode != 0:
            raise AssertionError(r.stderr)
        return r

    run('create role service_role; create role authenticated; create role anon;')
    try:
        yield run
    finally:
        subprocess.run([os.path.join(bindir, 'pg_ctl'), '-D', data, '-m', 'immediate', 'stop'],
                       capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)


def _fresh_db(pg, function_sql):
    name = 'db_' + uuid.uuid4().hex[:8]
    pg(f'create database {name}')
    pg(SCHEMA, db=name)
    pg(function_sql, db=name)
    pg(f"insert into devices values ('{DEV}','{ORG}',true,'approved',null,null,null),"
       f"('{FOREIGN_DEV}','{OTHER_ORG}',true,'approved',null,null,null)", db=name)
    return name


def _call(pg, db, device, entities, key=None):
    ents = json.dumps(entities).replace("'", "''")
    key = key or uuid.uuid4().hex
    return pg(f"select ingest_sync_batch('{ORG}','{device}','{key}','{ents}'::jsonb)", db=db, ok=False)


def _new_sql():
    return MIGRATION.read_text(encoding='utf-8').replace('begin;', '').replace('commit;', '')


def test_sql_foreign_device_is_refused(pg):
    base = _fresh_db(pg, _baseline_function_sql())
    assert _call(pg, base, FOREIGN_DEV, [_entity()]).returncode == 0  # baseline accepted it
    new = _fresh_db(pg, _new_sql())
    r = _call(pg, new, FOREIGN_DEV, [_entity()])
    assert r.returncode != 0 and 'approved device' in r.stderr


def test_sql_version_poisoning_is_refused(pg):
    base = _fresh_db(pg, _baseline_function_sql())
    assert _call(pg, base, DEV, [_entity(version=2 ** 62)]).returncode == 0
    _call(pg, base, DEV, [_entity(version=6, payload={'total': 1})])
    frozen = pg("select payload->>'total' from sync_entities", db=base).stdout.strip()
    assert frozen == '100'  # baseline: the legitimate update was ignored

    new = _fresh_db(pg, _new_sql())
    r = _call(pg, new, DEV, [_entity(version=2 ** 62)])
    assert r.returncode != 0 and 'source_version' in r.stderr
    assert _call(pg, new, DEV, [_entity(version=5)]).returncode == 0
    _call(pg, new, DEV, [_entity(version=5 + 2_000_000, payload={'total': 9})])  # jump past cap
    assert pg("select source_version from sync_entities", db=new).stdout.strip() == '5'
    assert _call(pg, new, DEV, [_entity(version=6, payload={'total': 1})]).returncode == 0
    assert pg("select payload->>'total' from sync_entities", db=new).stdout.strip() == '1'


def test_sql_hash_is_server_side_and_batch_is_ledgered(pg):
    new = _fresh_db(pg, _new_sql())
    assert _call(pg, new, DEV, [_entity(h='forged')]).returncode == 0
    row = pg("select payload_hash = encode(sha256(convert_to(payload::text,'UTF8')),'hex') "
             "from sync_entities", db=new).stdout.strip()
    assert row == 't'
    assert pg("select count(*) from sync_batch_ledger", db=new).stdout.strip() == '1'
    future = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    assert _call(pg, new, DEV, [_entity(version=7, ts=future)]).returncode != 0
