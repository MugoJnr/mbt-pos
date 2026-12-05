# MBT POS security fixes: final status, 4 Dec 2026 (Africa/Nairobi, UTC+3)

- Repo: `/workspace/mbt-pos-audit/src/mbt-pos`
- Branch: `security/authz-hardening` (local only, not pushed, no PR)
- HEAD: see `git log -1` on the branch; latest is the commit `test: align licence enforcement tests with pinned lease public key`, on top of `e81c453` (section-23 final report) and `5b9d449` (production lease public key pinned, kid `mbt-lease-1`; update pubkey shipped in `deploy/update_pubkey.pem`). The key stays pinned. The three tests that assumed no pinned key were updated: the no-key case now clears the pin inside the test, a new class proves the real pin turns lease enforcement on, and the expiry tests accept the reconnect message the shared helper gives when a key is pinned.
- Full suite at that HEAD: 1212 passed, 73 failed, 3 errors, 9 skipped (no `MBT_TEST_PG_BIN`, hence 3 extra skips). 0 new failures against `3c5e599`/`fc85bac`; the 73 + 3 are the same pre-existing ones. Log: `SECURITY/raw/fix6/full_after_pin_tests.txt`.
- Full suite at `3c5e599`: 1211 passed, 73 failed, 3 errors, 6 skipped. 0 new failures against `fc85bac`. The 73 + 3 already failed before this work started (Windows-only paths, PyQt widgets, old assertions). Log: `SECURITY/raw/fix5/final5_full.txt`.
- Scope: static review plus local dynamic tests on a QA copy and the shipped v3.1.94 on the QA box. No live shop, licence, Supabase/Portal or customer data was changed. The cloud criticals (MBT-001/002) were never exercised against a real Portal.

## Findings

| ID | Severity | Status | Commit(s) |
|---|---|---|---|
| MBT-001 | Critical | Partially fixed: code done, needs migration + signing key live | 94283b7, 5e53125 |
| MBT-002 | Critical | Partially fixed (stop-gap) | 9aa2608 |
| MBT-003 | High | Fixed | 17f8606 |
| MBT-004 | High | Fixed | 901094e |
| MBT-005 | High | Partially fixed: inactive until a production lease key is pinned | e0fa87a |
| MBT-006 | High | Partially fixed: inactive until a production lease key is pinned | e0fa87a, 94283b7 |
| MBT-007 | High | Fixed | ad338c5, 88c2115 |
| MBT-008 | High | Fixed | bc884ab, fc85bac |
| MBT-009 | High | Partially fixed: needs a release signing key | 41d5f31 |
| MBT-010 | Medium | Partially fixed: needs escrow migration | 83cb525 |
| MBT-011 | Medium | Partially fixed: `MBT_ENV=production` not shipped in the client | 90abe48 |
| MBT-012 | Medium | Fixed | fa2355a |
| MBT-013 | Medium | Fixed | 500dfe1 |
| MBT-014 | Medium | Partially fixed: XSS fixed, JWT still in localStorage | c57dcec |
| MBT-015 | Medium | Partially fixed | 44e6fcf |
| MBT-016 | Medium | Partially fixed: needs sync migration | 9f9f5ec |
| MBT-017 | Medium | Partially fixed | 822cf82 |
| MBT-018 | Medium | Partially fixed | c4f5772 |
| MBT-019 | Medium | Partially fixed | 1475e08 |
| MBT-020 | Medium | Fixed | c0e6d21 |
| MBT-021 | Medium | Partially fixed: deps bumped, container non-root; deps not hash-locked, no CI gate | e431186, 3b0a00d |
| MBT-022 | Low | Partially fixed | e13b1b0 |
| MBT-023 | Low | Fixed | ea8b76c |
| MBT-024 | Low | Fixed | ff68365 |
| MBT-025 | Info | Info (Semgrep triage / false positives) | - |
| MBT-026 | Info | Info (dead push handler, unauthenticated time sources) | - |
| MBT-027 | Low | Partially fixed | 1b59f1c |
| MBT-028 | Low | Fixed | bab8a24 |
| MBT-029 | Info | Info (flaky recovery tests fixed) | 580992c |
| MBT-030 | Info | Fixed (hardening: scripts fail closed) | 3c5e599 |
| MBT-031 | Medium | Partially fixed: server-issued device key still to design | c74a995 |
| MBT-032 | Low | Fixed | cdd67fe |
| MBT-033 | High | Partially fixed: inactive until a production lease key is pinned; offline vs expired text fixed | e0fa87a, 73ac9ed |
| MBT-034 | Medium-High | Partially fixed: offline rollback limited to one lease window | e0fa87a |
| MBT-035 | Medium | Partially fixed: crypto.secret no longer grants use in lease mode | e0fa87a |

Detail per finding: `SECURITY/findings_register.md`, `SECURITY/findings/MBT-0NN.md`, `SECURITY/REMEDIATION_LOG.md`.

## What Eugene must do on live systems

None of this was done here. Do it in order, on staging first.

1. **Lease signing key.** On a trusted offline machine run `python scripts/license_signing_key.py keygen --out <path outside the repo>/mbt_lease_ed25519.pem`. Back it up offline. Whoever holds it can issue licences.
2. **Portal secrets.** On the Portal host only, set `MBT_LICENSE_SIGNING_KEY` (and optionally `MBT_LICENSE_SIGNING_KID`, `MBT_LICENSE_LEASE_DAYS`, `MBT_LICENSE_GRACE_DAYS`). Never put it on a shop PC.
3. **Pin the public key.** Paste the output of `python scripts/license_signing_key.py pubkey <pem>` into `PINNED_LEASE_PUBLIC_KEYS` in `licensing/lease.py`. Confirm the legacy sunset date `LEGACY_TOKEN_SUNSET_UTC` (now 2027-03-31). Until this step, lease mode stays off and tills work as they do today.
4. **Deploy the Portal**, then apply these Supabase migrations (staging first):
   - `supabase/migrations/20261204100000_backup_key_escrow.sql` (MBT-010)
   - `supabase/migrations/20261204110000_sync_ingest_hardening.sql` (MBT-016)
   - `supabase/migrations/20261204120000_licence_vendor_only_writes.sql` (MBT-001)
5. **Update release key.** Run `python scripts/sign_update_release.py keygen`, keep the private key and passphrase offline, ship `deploy/update_pubkey.pem` / `.xml` in the installer and sign every release. Until then silent updates stay off and updates go through UAC.
6. **Container.** Deploy the new Dockerfile to a staging Fly app first and check that `fly ssh console -C "ps -o user,cmd -C gunicorn"` shows `mbt` and `/api/health` answers, then deploy production.
7. **Staging end-to-end test:** fresh activation, offline start, offline longer than the lease window (the banner should say "connect to the internet", not "expired"), revoke from the Portal, trial to paid upgrade, a lapsed org trying to approve a till (should get 403), sign-in while someone floods wrong passwords from other addresses, Portal licence pages still loading.
8. **Rebuild and ship the client** (PyInstaller + installer) from this branch after steps 3 and 5, with `MBT_ENV=production` in the shipped build (MBT-011). Windows smoke test: login lockout ladder, licence banner, `MBT_UpdateHelper.ps1`, DPAPI sealing.
9. **Release habit change:** `scripts/publish_release_3.py --publish` now needs `MBT_ALLOW_LIVE_SCRIPTS=1` and `MBT_CONFIRM_PRODUCTION=<Portal Supabase host>` (the host the guard prints). `--stamp-only` in BUILD.bat is unchanged.

## Residual risks

Most of the licence and cloud fixes do nothing until steps 1 to 5 are done. Until then a local attacker can still forge the licence store, and an org owner can still write licence rows straight through Supabase. Even after that, an offline till with its clock set back can run for up to one lease window plus grace (about 17 days). Device ids are still claimed by the client, not proven. Cloud identity on shop hosts (MBT-002) is only a stop-gap. The JWT still sits in localStorage. Nothing encrypts the SQLite file, so anyone with admin rights on the PC can still change it, and the audit chain only shows that it changed. Typed-in M-Pesa codes still need a manager to check them against the statement. An insider at the till can still keep a colleague locked out for short periods. The container, the PowerShell update helper and the GUI changes were checked by tests and code reading, not on real Windows or Fly.

## Confirmation

This work reduces specific, tested attack paths. It does **not** make MBT POS completely secure, and nobody should describe it that way. Anything not listed here was not found by this review, which is not the same as not existing. The cloud and Portal layer in particular was never tested against a live Supabase project.
