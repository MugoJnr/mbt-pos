-- MBT-001: licences are issued by MugoByte, not by the customer.
-- Before: licenses_admin / license_act_admin were FOR ALL USING is_org_admin(),
-- and any sign-up can own an org, so an org owner could insert a lifetime
-- licence, extend expires_at, raise max_devices, un-revoke, or add seats
-- with nothing but their own JWT.
-- After: tenants (anon/authenticated) can only SELECT their org's licences and
-- activations. Every write goes through the Portal (service_role), which
-- checks platform_admin for create/renew/unsuspend and signs device leases.
-- license_history already has RLS on and no tenant policy (service_role only).
begin;

drop policy if exists licenses_admin on public.licenses;
drop policy if exists license_act_admin on public.license_activations;

-- Keep (or recreate) the member read policies.
drop policy if exists licenses_member on public.licenses;
create policy licenses_member on public.licenses
  for select using (public.is_org_member(org_id));
drop policy if exists license_act_member on public.license_activations;
create policy license_act_member on public.license_activations
  for select using (public.is_org_member(org_id));

-- Belt and braces: no table-level write privilege for tenant roles either.
revoke insert, update, delete, truncate on public.licenses from anon, authenticated;
revoke insert, update, delete, truncate on public.license_activations from anon, authenticated;
revoke insert, update, delete, truncate on public.license_history from anon, authenticated;

commit;
