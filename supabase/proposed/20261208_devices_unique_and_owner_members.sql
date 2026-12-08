-- PROPOSED, NOT APPLIED. Review the read-only diagnostics first.
--
-- The till and Portal code on fix/readiness no longer need this to work:
-- registration updates the existing row or inserts a plain row. This adds
-- the database guard that the code used to assume, and puts organisation
-- owners into org_members so member lists and member-only checks see them.
--
-- Step 1 must return no rows (diagnostics query 4). If it does, merge those
-- duplicates by hand first; this file refuses to run while any exist.
begin;

do $$
begin
  if exists (
    select 1 from public.devices group by business_id, device_id having count(*) > 1
  ) then
    raise exception 'devices has duplicate (business_id, device_id) rows; merge them first';
  end if;
end $$;

create unique index if not exists uq_devices_business_device
  on public.devices(business_id, device_id);

insert into public.org_members (org_id, user_id, role, is_active, joined_at)
select o.id, o.owner_user_id, 'owner', true, now()
from public.organizations o
where o.owner_user_id is not null
  and not exists (
    select 1 from public.org_members m
    where m.org_id = o.id and m.user_id = o.owner_user_id
  );

commit;

-- Rollback:
--   drop index if exists public.uq_devices_business_device;
--   delete from public.org_members m using public.organizations o
--    where m.org_id = o.id and m.user_id = o.owner_user_id and m.role = 'owner'
--      and m.joined_at >= timestamptz '<time this file was applied>';
