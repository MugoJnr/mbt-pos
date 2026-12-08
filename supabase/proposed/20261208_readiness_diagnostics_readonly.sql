-- Read-only Portal sync diagnosis for production. Aggregates and timestamps
-- only. No customer data. Safe to run in the SQL editor; it changes nothing.

-- 1. Devices per org: link, approval and last activity.
select d.org_id is not null as linked_to_org,
       d.approval_status, d.is_active,
       count(*) as devices,
       max(d.last_seen_at) as last_seen,
       max(d.last_sync_at) as last_sync
from public.devices d
group by 1, 2, 3
order by 1, 2, 3;

-- 2. Latest sync batch and entity per org and device.
select b.org_id, b.device_id, count(*) as batches,
       max(b.started_at) as last_batch, max(b.completed_at) as last_completed,
       sum(case when b.status <> 'completed' then 1 else 0 end) as not_completed
from public.sync_batches b
group by 1, 2
order by last_batch desc nulls last;

select e.org_id, e.device_id, count(*) as entities, max(e.synced_at) as last_synced
from public.sync_entities e
group by 1, 2
order by last_synced desc nulls last;

-- 3. Devices that never synced since 26 Nov even though they were seen.
select d.org_id, d.id, d.device_id, d.approval_status, d.last_seen_at,
       (select max(e.synced_at) from public.sync_entities e where e.device_id = d.id) as last_synced
from public.devices d
where d.last_seen_at > timestamptz '2026-11-26'
order by d.last_seen_at desc;

-- 4. Rows that block a unique key on (business_id, device_id).
select business_id, device_id, count(*) as copies
from public.devices
group by 1, 2
having count(*) > 1;

-- 5. Organisation owners missing from org_members.
select count(*) as owners_missing
from public.organizations o
where o.owner_user_id is not null
  and not exists (
    select 1 from public.org_members m
    where m.org_id = o.id and m.user_id = o.owner_user_id
  );
