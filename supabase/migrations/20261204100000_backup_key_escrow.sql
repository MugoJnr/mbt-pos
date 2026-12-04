-- MBT-010: random per-business backup key, readable only by the business
-- owner. Replaces the key that was derived from business_id/user_id (both
-- visible in the dashboard and API). Insert-only: no update or delete
-- policy, so a key cannot be swapped out under existing backups.
begin;

create table if not exists public.backup_key_escrow (
  business_id uuid primary key references public.businesses(id) on delete cascade,
  key_id text not null check (key_id ~ '^[0-9a-f]{16}$'),
  backup_key text not null check (length(backup_key) between 40 and 64),
  created_at timestamptz not null default now()
);

alter table public.backup_key_escrow enable row level security;

drop policy if exists backup_key_escrow_owner_select on public.backup_key_escrow;
create policy backup_key_escrow_owner_select on public.backup_key_escrow
  for select using (
    exists (
      select 1 from public.businesses b
      where b.id = backup_key_escrow.business_id and b.owner_user_id = auth.uid()
    )
  );

drop policy if exists backup_key_escrow_owner_insert on public.backup_key_escrow;
create policy backup_key_escrow_owner_insert on public.backup_key_escrow
  for insert with check (
    exists (
      select 1 from public.businesses b
      where b.id = backup_key_escrow.business_id and b.owner_user_id = auth.uid()
    )
  );

revoke update, delete on public.backup_key_escrow from anon, authenticated;

commit;
