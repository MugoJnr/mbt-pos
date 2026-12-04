-- MBT-016: harden ingest_sync_batch.
--  * the device must be an active, approved device of the org (checked here
--    too, not only in the Flask route)
--  * payload_hash is computed by the server from the payload; the client
--    value is ignored
--  * source_version must be 1..2^31-1 and may not jump more than 1,000,000
--    past the stored version (a huge version used to freeze a row against
--    every later legitimate update)
--  * source_updated_at may not be more than one day in the future
--  * every accepted batch is kept as received in an insert-only ledger
begin;

create table if not exists public.sync_batch_ledger (
  id bigint generated always as identity primary key,
  batch_id uuid not null references public.sync_batches(id) on delete cascade,
  org_id uuid not null,
  device_id uuid,
  idempotency_key text not null,
  entities jsonb not null,
  received_at timestamptz not null default now()
);
create index if not exists idx_sync_batch_ledger_org_received
  on public.sync_batch_ledger(org_id, received_at desc);
alter table public.sync_batch_ledger enable row level security;
revoke all on public.sync_batch_ledger from anon, authenticated;

create or replace function public.ingest_sync_batch(
  p_org_id uuid,
  p_device_id uuid,
  p_idempotency_key text,
  p_entities jsonb
)
returns jsonb
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_batch_id uuid;
  v_count integer := 0;
  v_skipped integer := 0;
  v_row record;
  v_touched integer;
  v_hash text;
  v_payload jsonb;
  c_max_version constant bigint := 2147483647;
  c_max_jump constant bigint := 1000000;
begin
  if p_org_id is null or p_device_id is null then
    raise exception 'org_id and device_id are required';
  end if;
  if p_idempotency_key is null or length(p_idempotency_key) < 8 then
    raise exception 'invalid idempotency key';
  end if;
  if jsonb_typeof(p_entities) <> 'array' or jsonb_array_length(p_entities) > 500 then
    raise exception 'entities must be an array of at most 500 items';
  end if;
  if not exists (
    select 1 from public.devices d
    where d.id = p_device_id and d.org_id = p_org_id
      and coalesce(d.is_active, false)
      and coalesce(d.approval_status, '') = 'approved'
  ) then
    raise exception 'device is not an approved device of this organization';
  end if;

  insert into public.sync_batches(
    org_id, device_id, idempotency_key, entity_count, status
  ) values (
    p_org_id, p_device_id, p_idempotency_key, jsonb_array_length(p_entities), 'processing'
  )
  on conflict (org_id, idempotency_key) do nothing
  returning id into v_batch_id;

  if v_batch_id is null then
    return jsonb_build_object('ok', true, 'duplicate', true, 'processed', 0);
  end if;

  insert into public.sync_batch_ledger(batch_id, org_id, device_id, idempotency_key, entities)
  values (v_batch_id, p_org_id, p_device_id, p_idempotency_key, p_entities);

  for v_row in
    select
      nullif(e.branch_id, '')::uuid as branch_id,
      e.entity_type,
      e.source_id,
      e.source_version,
      e.source_updated_at,
      e.payload,
      coalesce(e.deleted, false) as deleted
    from jsonb_to_recordset(p_entities) as e(
      branch_id text,
      entity_type text,
      source_id text,
      source_version bigint,
      source_updated_at timestamptz,
      payload jsonb,
      deleted boolean
    )
  loop
    if v_row.entity_type is null or v_row.source_id is null then
      raise exception 'entity_type and source_id are required';
    end if;
    if v_row.source_updated_at is null then
      raise exception 'source_updated_at is required';
    end if;
    if v_row.source_updated_at > now() + interval '1 day' then
      raise exception 'source_updated_at is in the future';
    end if;
    if v_row.source_version is null or v_row.source_version < 1
       or v_row.source_version > c_max_version then
      raise exception 'source_version out of range';
    end if;
    v_payload := coalesce(v_row.payload, '{}'::jsonb);
    v_hash := encode(sha256(convert_to(v_payload::text, 'UTF8')), 'hex');

    insert into public.sync_entities(
      org_id, branch_id, device_id, entity_type, source_id, source_version,
      source_updated_at, payload, payload_hash, deleted, synced_at
    ) values (
      p_org_id,
      v_row.branch_id,
      p_device_id,
      v_row.entity_type,
      v_row.source_id,
      v_row.source_version,
      v_row.source_updated_at,
      v_payload,
      v_hash,
      v_row.deleted,
      now()
    )
    on conflict (org_id, device_id, entity_type, source_id)
      where device_id is not null
    do update set
      branch_id = excluded.branch_id,
      source_version = excluded.source_version,
      source_updated_at = excluded.source_updated_at,
      payload = excluded.payload,
      payload_hash = excluded.payload_hash,
      deleted = excluded.deleted,
      synced_at = now()
    where excluded.source_version <= public.sync_entities.source_version + c_max_jump
      and (
        excluded.source_version > public.sync_entities.source_version
        or (
          excluded.source_version = public.sync_entities.source_version
          and excluded.source_updated_at >= public.sync_entities.source_updated_at
          and excluded.payload_hash <> public.sync_entities.payload_hash
        )
      );

    get diagnostics v_touched = row_count;
    if v_touched > 0 then
      v_count := v_count + 1;
      perform public.project_cloud_analytics_row(
        p_org_id,
        p_device_id,
        v_row.branch_id,
        v_row.entity_type,
        v_row.source_id,
        v_payload,
        v_row.deleted,
        v_row.source_updated_at
      );
    else
      v_skipped := v_skipped + 1;
    end if;
  end loop;

  update public.sync_batches
    set status = 'complete', completed_at = now()
    where id = v_batch_id;
  update public.devices
    set last_sync_at = now(), sync_status = 'healthy', updated_at = now()
    where id = p_device_id and org_id = p_org_id;
  return jsonb_build_object(
    'ok', true, 'duplicate', false, 'processed', v_count,
    'skipped', v_skipped, 'batch_id', v_batch_id
  );
exception when others then
  if v_batch_id is not null then
    update public.sync_batches
      set status = 'failed', error = left(sqlerrm, 500), completed_at = now()
      where id = v_batch_id;
  end if;
  raise;
end;
$$;

revoke all on function public.ingest_sync_batch(uuid, uuid, text, jsonb) from public;
revoke all on function public.ingest_sync_batch(uuid, uuid, text, jsonb) from authenticated;
grant execute on function public.ingest_sync_batch(uuid, uuid, text, jsonb) to service_role;

commit;
