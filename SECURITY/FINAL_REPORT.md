# MBT POS: Final Security Assessment Report (brief section 23)

- Product: MBT POS (Main Till desktop app, Web Dashboard, Flask backend/API, local SQLite, Supabase Portal, licensing)
- Report date: 5 Dec 2026 (Africa/Nairobi, UTC+3)
- Assessed build: shipped v3.1.94 on the QA box, source audit branch `audit-v3.1.93` at `b3da4aa`
- Fixed code: local branch `security/authz-hardening`, tip `5b9d449` (lease public key pinned). Not pushed, no PR.
- Prepared for: Eugene Mugo, MugoByte Technologies

## 1. Overall security assessment

MBT POS is now **hardened, not completely secure**.

Before this work, three things were badly wrong. Anyone with local file access could forge the licence store and extend or un-revoke a licence. Any customer who owned an org could create or extend their own licence through the cloud layer. And a cashier session on the shop host could borrow the owner's cloud identity. In the code on the branch, these are now closed or contained: licences are signed leases that the client can only verify, licence writes are vendor-only, and cloud identity is derived per request.

The picture has three limits you should know about:

1. Several of the biggest fixes do nothing on a live shop until you do work on live systems. The Portal needs the signing key and three database migrations. The client must be rebuilt with the pinned key and `MBT_ENV=production`. Until then, the old weaknesses are still there.
2. The cloud and Portal layer was never tested against a live Supabase project. The two Critical cloud findings were confirmed by reading code and policies, and the fixes were tested with mocks and local databases, not end to end.
3. Some risks were reduced, not removed (see section 17).

Of the 35 findings (MBT-001 to MBT-035): **12 Fixed, 20 Partially fixed, 3 Info, 0 left untouched.** "Partially fixed" always has a named reason in the tables below.

Count of findings by severity (from `findings_register.md`; MBT-033/034/035 were added after the register's own count of 32):

| Severity | Count | Fixed | Partially fixed | Info |
|---|---|---|---|---|
| Critical | 2 | 0 | 2 | 0 |
| High | 8 (7 plus MBT-033) | 4 | 4 | 0 |
| Medium-High | 1 (MBT-034) | 0 | 1 | 0 |
| Medium | 14 (13 plus MBT-035) | 3 | 11 | 0 |
| Low | 6 | 4 | 2 | 0 |
| Info | 4 (MBT-025/026/029/030) | 1 (MBT-030) | 0 | 3 |
| **Total** | **35** | **12** | **20** | **3** |

## 2. Attack-surface map

Short version. Full map, route table (307 routes), trust boundaries and the list of "attacker-manipulable assumptions" are in `SECURITY/00_architecture_attack_surface.md`.

- **Main Till** (PyQt5): business rules and role checks live in the in-process domain layer (`APIClient`, `security.py`), not only in the screens.
- **Local Flask API** on 127.0.0.1:5050: JWT sign-in, plus a second path that accepts Supabase logins. Exposed to the internet through a Cloudflare tunnel, which makes every remote request look like 127.0.0.1.
- **Local SQLite** `mbt_pos.db` and the licence store `lc.db`: same folder permissions as the Windows user running the till.
- **Web Dashboards** (React): JWT in localStorage.
- **Portal / Supabase**: licence truth, org membership, sync ingest, backups, remote commands. Row-level security is the gate on shop hosts. The Portal host uses the service role.
- **Payments**: Daraja through a separate payment service. The callback never settles a sale on its own.
- **Update chain**: installer, `updater.py`, SYSTEM-level update helper.
- Boundaries that were weak at the start: local OS user equals data owner; tunnel hides the real client address; any Supabase identity was accepted by every shop; shop-side code wrote licence tables with the customer's token; a local session could become the owner's cloud identity.

## 3. Number of tests attempted

Automated suite (Python, run on the Linux QA box; the Windows-only and PyQt tests fail there for environment reasons, and they failed before any fix):

| Run | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|
| Baseline, audit branch (`raw/fix/baseline_full.txt`) | 960 | 74 | 3 | n/a in log |
| After batch 1, authz quick wins | 1013 | 70 | 3 | |
| After batch 2, MBT-011 to 028 | 1063 | 74 | 3 | |
| After batch 3, data integrity and supply chain | 1126 | 75 | 3 | |
| After batch 4, licence redesign | 1176 | 74 | 3 | 6 |
| After batch 5, mop-up (`raw/fix5/final5_full.txt`, at `3c5e599`) | **1211** | 73 | 3 | 6 |
| Re-run for this report at `5b9d449` (`/tmp/final_5b9d449.txt`, not copied into the repo) | 1205 | 76 | 3 | 9 |

Notes on the last row. It was run without the `MBT_TEST_PG_BIN` PostgreSQL helper that the earlier full runs used, which explains 3 extra skips. It also shows **3 new failures** compared with `3c5e599`, all caused by pinning the production lease key: `test_authz_hardening_mbt033_signed_lease.py::NoKeyPinnedKeepsOldBehaviour::test_without_a_pinned_key_activation_works_as_before`, and two in `test_license_enforcement.py` (`test_expired_licence_cannot_open_protected_operations`, `test_http_sale_blocked_when_expired_and_login_stays_available`). They assume no key is pinned. With a key pinned, an expired or unleased till now shows "connect to the internet" instead of "expired", and old-style activation needs a lease. That is the intended behaviour, but those three tests need their fixtures updated to use the test key hook. This was **not done** in this docs commit. Follow-up: fixed in the next commit (`test: align licence enforcement tests with pinned lease public key`); the key stays pinned and the full suite is back to 1212 passed with 0 new failures.

New regression tests added on the branch:
- 30 test files named `tests/test_authz_hardening_*.py`, 239 test functions.
- The batch tables in `REMEDIATION_LOG.md` report 250 new tests in total (49 + 54 + 64 + 49 + 34), which also counts tests added or updated outside those 30 files.
- At least 175 of these tests fail against the unfixed code (the "fails on baseline" counts in the log, summed; MBT-007 and the container test count are not given as numbers, so they are left out). Each was run against the previous code to prove the attack is reproduced and then stopped.

Manual and dynamic tests, outside the suite:
- 7 local-API privilege escalation scenarios as a cashier (section 11).
- GUI walkthroughs of the Main Till as superadmin and as a cashier (section 18).
- Licence store forgery and rollback analysis on copies (section 9).
- Static tools: Semgrep (36 findings triaged), Gitleaks (66 commits plus working tree), npm audit (2 packages), pip-audit on the shipped bundle versions, Trivy filesystem scan, and an AST enumeration of all 307 routes.

## 4. Number of attacks successfully simulated

Being strict about what "simulated" means here:

| # | Attack | How it was shown | Result |
|---|---|---|---|
| 1 | Licence store forgery (MBT-033/005) | Real store decrypted, then valid forged values written to a **copy** in `/tmp/mbtqa`. The engine's own verifier accepted `revoked=False`, `tampered=False`, and a token expiring 2036 | Worked on v3.1.94. Real stores verified unchanged by sha256. |
| 2 | NaN payment (MBT-028) | `POST /api/sales` with split payment, `cash_paid: 1`, `total: "nan"` on an 80 KES item | Worked on baseline: the sale was recorded as 1 KES paid. Blocked now. |
| 3 | Login lockout DoS (MBT-032) | GUI on v3.1.94: bad passwords locked a user for 900 s, and the correct password was refused during the lock | Worked on v3.1.94. Fixed. |
| 4 | Forged backup install (MBT-010) | Probe on baseline installed a forged, id-derived backup | Worked on baseline. Fixed in code. |
| 5 | Sync row frozen (MBT-016) | Baseline SQL function accepted a device from another org and froze a row at version 2^62 | Worked on baseline. Migration needed live. |
| 6 | Unsigned unattended install (MBT-009) | Test on baseline: unsigned release went ahead | Worked on baseline. Fixed in code. |
| 7 | Other attack tests that passed on baseline code | See the "fails on baseline" counts in section 3 (forged JWT user_id/sid accepted, distributed password guessing unlimited, tampered cloudflared accepted, mock M-Pesa result settling a sale, and so on) | Reproduced in a test harness, not against live systems |

**Not proven live:** the cloud criticals (MBT-001 self-issuing a licence, MBT-002 cloud identity from a cashier) and the Portal side of licence enforcement. They are confirmed by static reading of code and RLS policy text only. The local cashier API battery in section 11 actually held, which narrows MBT-002 to the cloud routes.

No distributable crack, keygen or bypass was built. All destructive work was on copies.

## 5. Critical findings

| ID | Title | Status |
|---|---|---|
| MBT-001 | Licence authority sits with the customer: org owners/admins can create, extend and re-activate their own licences | Partially fixed. Code is done (vendor-only issuance, server-signed leases, entitlement gate on sync, device approve, seat transfer, remote commands, report upload). Needs the RLS migration deployed and the signing key on the Portal. |
| MBT-002 | Local till users, including cashiers, act as the cloud org owner through `_cloud_user_id()` | Partially fixed (stop-gap). A cashier now gets no cloud identity. Managers and admins still borrow the stored owner identity for org-scoped reads. |

## 6. High findings

| ID | Title | Status |
|---|---|---|
| MBT-003 | Any Supabase account accepted by every shop's local API; some routes had no role check | Fixed |
| MBT-004 | No-organisation user saw other tenants' audit logs, reports, notifications | Fixed |
| MBT-005 | Local licence store forgeable (co-located, derivable key; folder is Users:Modify) | Partially fixed. Signed leases in code. Pubkey now pinned. Old tokens stay readable until the legacy sunset (2027-03-31). Becomes real once a build with the pin ships and the Portal signs leases. |
| MBT-006 | Revocation, expiry and offline grace were soft (blocked network, lc.db snapshot restore, clock changes) | Partially fixed. Same activation condition as MBT-005. |
| MBT-007 | Write gate failed open for never-activated installs and could be disabled by an environment flag | Fixed |
| MBT-008 | Licence key doubled as an admin password reset credential, and managers could read the full key | Fixed |
| MBT-009 | Update chain trusted SHA-256 from the same server; elevated helper read a user-writable job file | Partially fixed. Needs signed releases. Update public key is now in `deploy/update_pubkey.pem`; the private key is offline. |
| MBT-033 | Local licence store integrity forgeable (the attack report's view of MBT-005) | Partially fixed. Also, "needs internet" no longer shows as "expired". |
| MBT-034 (Medium-High) | Clock rollback protection bypassable by forging the store | Partially fixed. Rollback is limited to one lease window plus grace (about 17 days). |

## 7. Medium findings

| ID | Title | Status |
|---|---|---|
| MBT-010 | Cloud backup key derived from non-secret ids | Partially fixed. Needs the escrow migration. |
| MBT-011 | JWT secret in plaintext; token user_id not bound to session | Partially fixed. Binding and DPAPI sealing done. `MBT_ENV=production` is not yet in the shipped build. |
| MBT-012 | Weak password and PIN hashing | Fixed |
| MBT-013 | Rate limits and audit IPs keyed on loopback address; in-memory | Fixed |
| MBT-014 | Stored XSS in sales-report HTML; JWT in localStorage; loose CSP | Partially fixed. XSS and CSP fixed. JWT still in localStorage. |
| MBT-015 | Public licence activation: oracle, no throttle, 48-bit keys, caller-chosen device id and email | Partially fixed. Oracle removed, throttled, 80-bit keys. Email and device id are still caller-supplied. |
| MBT-016 | Sync ingest trusted client payload hash, version and device | Partially fixed. Needs the sync migration. Devices are not cryptographically authenticated. |
| MBT-017 | Audit log: droppable triggers, no hash chain, fail-open writes | Partially fixed. Hash chain, signed anchor, fail-closed privileged writes. No off-box copy. |
| MBT-018 | Business rules only in app code; few DB constraints | Partially fixed. Guard triggers added. File is not encrypted. |
| MBT-019 | Typed M-Pesa codes accepted unverified; mock results counted as verified | Partially fixed. Typed codes still need manager review. |
| MBT-020 | cloudflared downloaded and run without a checksum | Fixed |
| MBT-021 | Vulnerable and unpinned dependencies; container ran as root | Partially fixed. Versions bumped, container non-root. Python deps floored, not hash-locked. No CI audit gate. |
| MBT-031 | Weak device identity; client-chosen aliases could match another seat | Partially fixed. Server-issued device key is still to be designed. |
| MBT-035 | `crypto.secret` plaintext on disk plus MachineGuid-derivable fallback | Partially fixed. No longer grants use in lease mode. File still exists. |

## 8. Low findings (and Info)

| ID | Title | Status |
|---|---|---|
| MBT-022 | Daraja STK callback unauthenticated and unthrottled | Partially fixed. Size cap, throttle, optional IP allow-list. No path secret. |
| MBT-023 | Developer authentication bypass in production code | Fixed |
| MBT-024 | PostgREST filters built by string concatenation | Fixed |
| MBT-027 | Restore replaced the whole DB after only an integrity check | Partially fixed. Shop-table check, owner confirmation for rollback or another shop's data, restore audited. |
| MBT-028 | NaN/Infinity accepted in request numbers | Fixed |
| MBT-032 | Login lockout DoS | Fixed |
| MBT-025 (Info) | Semgrep triage, 36 findings, mostly false positives | Info |
| MBT-026 (Info) | Dead licence push handler; unauthenticated time sources | Info |
| MBT-029 (Info) | Emergency recovery design notes; flaky tests | Info. Test flake fixed. |
| MBT-030 (Info) | Maintenance scripts pointed at the live shop with service-role keys | Fixed (they now refuse by default) |

## 9. Licence security findings

Full write-up: `SECURITY/LICENCE_ATTACK_REPORT.md` and `SECURITY/CURSOR_FIX_PROMPT_licensing.md`.

**What was found (28 Nov, on v3.1.94):**
- Store values were `base64(XOR(json, K))` plus `HMAC_SHA256(K, ...)`, with `K = PBKDF2-SHA256(device_id, secret, 100000, 32)`. The `secret` came from an env var, a plaintext `crypto.secret` file next to `lc.db`, a legacy file, or `sha256("mbt-pos-local-v2:" + Windows MachineGuid)`. Both inputs are readable locally, so the key can be rebuilt. XOR is reversible and the HMAC uses the same key. Result: a local attacker forges any store value (MBT-033, MBT-005).
- Backdating: the engine has a real anti-rollback design (high-water mark `highest_ts_seen`, trusted internet time, tamper counter). It stops a naive clock change. But the high-water mark sat in the same forgeable store, so a forger just rewinds it (MBT-034, MBT-006).
- Reverse engineering: the whole scheme can be recovered from the PyInstaller bundle with normal tools. `crypto.secret` is plaintext. Wiping it does not help because of the MachineGuid fallback (MBT-035).
- What held: offline keygen keys are rejected in the shipped build; activation needs the cloud.
- Cloud side: org owners could write `licenses` directly, so licence issuance was in the customer's hands (MBT-001). The licence key could reset the admin password and was shown in full to managers (MBT-008). Public activation leaked whether a key existed and used 48-bit keys (MBT-015).

**What was done:**
- `e0fa87a`: asymmetric signed leases. The Portal signs with Ed25519, the client only verifies. The local store is treated as an untrusted cache. Forged lifetime tokens, `revoked=False` rewrites and MachineGuid-rebuilt stores no longer grant use in lease mode.
- `94283b7`, `5e53125`: vendor-only create/renew/unsuspend, lease endpoint built from server rows only, entitlement gate on cloud writes.
- `bc884ab`, `fc85bac`: licence-key password reset removed, key masked.
- `44e6fcf`: one answer for unknown key or wrong email, throttled, 80-bit keys.
- `73ac9ed`: "connect to the internet" is shown when a lease only needs revalidating; "License expired" only when it really is.
- **Lease public key is now pinned** in `licensing/lease.py` as kid `mbt-lease-1` (commit `5b9d449`). The private key was generated offline and lives at `/workspace/mbt-pos-audit/handoff/mbt_lease_ed25519.pem`. It is not in the repo and is not reproduced here. Whoever holds it can issue licences.

**Still true:** lease mode only protects a shop once the Portal signs leases (it needs `MBT_LICENSE_SIGNING_KEY`) and a client built from this branch is installed. Offline with the clock set back, a till can run for about one lease window plus grace (about 17 days). Device ids are still claimed by the client (MBT-031).

## 10. Reverse-engineering findings

- Licence algorithm, PBKDF2 parameters, XOR layer and HMAC were fully recovered from source and the shipped bundle. Nothing about the scheme is secret.
- `device.id` and `crypto.secret` sit in plaintext beside `lc.db`. The MachineGuid fallback can be recomputed from the registry.
- `licensing/lease.py` and `license_engine.py` now hold only public keys. A test checks that no private key is present in the client modules.
- Update chain: before the fix, SHA-256 from the same server was the only check on the update, and the elevated helper read a job file any local user could write (MBT-009). Now silent elevated installs need an offline RSA release signature, the helper re-checks it, refuses downgrades, and reads jobs from ProgramData.
- Secrets scan: Gitleaks over 66 commits plus the working tree found only 3 test-fixture hits. No `service_role` key or JWT in the source or in the v3.1.74 bundle that was inspected.
- Residual: a determined attacker can still patch the client binary to skip checks. Server-side entitlement (once live) is what limits the damage, not the client.

## 11. Privilege escalation findings

Local API battery as `qacashier` on shipped v3.1.94 (`DYNAMIC_API_RESULTS.md`):

| Scenario | Result |
|---|---|
| List users | Blocked, 403 |
| Create a superadmin | Blocked, 403 |
| Edit product price or cost | Blocked, 403 |
| Direct void of a receipt | Blocked, 403 |
| Void via `/void` | Blocked (needs approval state), 409 |
| Read product list | Allowed, with no cost or buying price in the payload |
| Reports summary | Allowed, but limited to the cashier's own one-day view |

So server-side role checks on the local API held for the privileged writes that were tested. The weak spot was elsewhere:

- **MBT-002 (cloud routes):** a cashier's local session was mapped to the owner's Supabase identity, so org-admin checks passed as the owner. Stop-gap fix `9aa2608`: a local session gets the stored owner identity only if it holds `settings.view`; a cashier gets none. Org-admin operations need explicit permissions. Platform-admin rights are trusted only from a server-validated Supabase session. Residual: managers and admins still borrow the owner's cloud identity for reads, and the check is per route rather than one central gate.
- **MBT-003:** any Supabase account was accepted by any shop's API. Now only the shop owner, org members and platform admins are admitted. Customers and debt payments got missing role checks.
- **MBT-004:** a user with no org saw other tenants' rows on the Portal host. Now gets none.
- **MBT-008:** licence key could reset the admin password. Removed.
- **MBT-011:** forged `user_id` or `sid` in a token was accepted (6 of 8 tests fail on baseline). Now bound to the session.

Not tested: the cashier's "Open assistant" (AI) button, and a direct call of every admin endpoint with a cashier token (only the 7 above).

## 12. Database findings

- MBT-018: nearly all business rules lived in app code. Guard triggers now refuse new negative stock or prices, negative line signs, changed receipt numbers or debt payments, negative debt balances and unknown roles. Existing bad data is not refused, so old shops keep working. A dropped guard is audited and put back at start.
- MBT-017: audit log now has an HMAC hash chain and a signed anchor file with its own DPAPI-sealed key. A start-up check records `AUDIT_CHAIN_BROKEN`. Privileged audit writes fail closed. There is still no off-box copy.
- MBT-027: restore refuses non-shop files, asks the owner before rolling a shop back or replacing it with another shop's data, and records the restore.
- MBT-010: backups use a random per-business key with owner-only escrow, and restore rejects other-business or tampered backups. Needs the escrow migration.
- MBT-016: server-side payload hash, version range, future-timestamp checks, device-in-org check, insert-only raw batch ledger. Needs the sync migration.
- MBT-024: PostgREST filters now escape every value.
- Residual: **SQLite is not encrypted.** Anyone with admin rights on the PC can edit it. The audit chain shows that something changed, it does not stop it.

## 13. API findings

- MBT-013: limits and audit IPs now use the real visitor address (`CF-Connecting-IP` only trusted from loopback), persisted per IP+account, per IP and per account.
- MBT-015: public activation is throttled and gives one answer for bad key or wrong email.
- MBT-022: STK callback capped at 16 KB, throttled, unmatched callbacks capped, optional Safaricom IP allow-list.
- MBT-023: developer test sign-in is dead in frozen builds and `MBT_ENV=production`, and refused for tunnelled requests.
- MBT-028: JSON `NaN` and `Infinity` are rejected app-wide, with finite checks on totals, tenders, quantities and credit limits.
- MBT-014: sales reports are HTML-escaped; CSP uses nonces; Chart.js has SRI; API responses get a strict CSP.
- MBT-032: login lockout no longer locks the real user out (web: a known sign-in address is not blocked by the account-wide bucket alone; till: progressive backoff from 30 s to 15 min).
- MBT-001 gate: shared `_cloud_entitlement_denied` on the paid cloud writes. Revoke, suspend, deactivate and reads are deliberately not gated.
- MBT-030: 16 live or service-role scripts now exit unless `MBT_ALLOW_LIVE_SCRIPTS=1` and a local or staging target, or `MBT_CONFIRM_PRODUCTION=<exact host>`. `publish_release_3.py --publish` needs both variables from now on.
- Route enumeration: 307 routes, raw data in `raw/routes.json` and `raw/routes_no_authz_marker.json`. Routes with no role marker were reviewed by hand, not all dynamically tested.

## 14. Offline-mode findings

- Before: a forged store let a till run offline forever, and a restored older `lc.db` brought back an old expiry or cleared a revocation.
- After (lease mode): the till needs a valid signed lease. Offline use is limited to the lease window plus grace. The cashier sees "connect to the internet" for revalidation and "License expired" only for a real expiry.
- Before the pin, lease mode was off so no shop was stranded. With the pin in `5b9d449`, lease mode turns on **when a build from this branch ships**. Do the Portal step first, or tills will show "connect to the internet" and block new sales.
- Offline/sync replay and duplicate-transaction races were **not** dynamically tested. Sync ingest was hardened (MBT-016) and tested locally only.
- Residual: with the clock set back, an offline till can still work for up to one lease window plus grace.

## 15. Financial fraud findings

- **MBT-028 (real money bug):** on baseline, a mixed payment with `cash_paid: 1` and `total: "nan"` for an 80 KES item skipped the split-cover check and was recorded as 1 KES paid, because every comparison with NaN is false. Now rejected, with finite checks on totals, tenders, line quantities, quotes, receive qty and cost, approval amounts and credit limits. The JSON constants are refused app-wide. 4 of the 7 tests fail on baseline.
- **MBT-019 (M-Pesa):** mock results were counted as verified and a payment-service response could inject a decision. Now mock is refused in frozen builds and in `MBT_ENV=production`, stored mock verifications cannot settle a sale there, and service responses cannot inject a Daraja decision. **Typed-in codes still count as "manual"** and are queued for a manager to check against the statement. That review step is a human control and can be skipped.
- **Positive control:** the Daraja callback never settles a sale on its own. Settlement needs a status query, an exact amount and a unique receipt code.
- MBT-018: DB triggers stop negative prices and quantities, edited receipt numbers and edited debt payments.
- MBT-017: audit chain makes silent edits to the audit log visible.
- MBT-003: cashiers can no longer set credit limits; debt payments and customer writes need permissions.
- MBT-001/licence: a customer can no longer give themselves a lifetime licence through the cloud (once the migration is live).
- Not tested dynamically: void/refund abuse paths beyond the 2 void tests in section 11, race conditions on double submit, stock manipulation through sync.

## 16. Fixes implemented

35 commits on `security/authz-hardening`, base `b3da4aa`, tip `5b9d449` (114 files changed, about 9,500 lines added and 640 removed, excluding the `SECURITY/` docs). Local only.

| Batch | Commits |
|---|---|
| 1 Authz quick wins | `ad338c5` + `88c2115` MBT-007, `9aa2608` MBT-002, `17f8606` MBT-003, `901094e` MBT-004, `c57dcec` MBT-014, `fa2355a` MBT-012, `e431186` MBT-021 |
| 2 Hardening | `90abe48` MBT-011, `500dfe1` MBT-013, `44e6fcf` MBT-015, `c0e6d21` MBT-020, `e13b1b0` MBT-022, `ea8b76c` MBT-023, `ff68365` MBT-024, `bab8a24` MBT-028 |
| 3 Data integrity and supply chain | `41d5f31` MBT-009, `83cb525` MBT-010, `9f9f5ec` MBT-016, `822cf82` MBT-017, `c4f5772` MBT-018, `1475e08` MBT-019, `1b59f1c` MBT-027, `c74a995` MBT-031 |
| 4 Licence redesign | `e0fa87a` MBT-033/005/006/034/035, `94283b7` MBT-001, `bc884ab` + `fc85bac` MBT-008 |
| 5 Mop-up | `580992c` MBT-029, `cdd67fe` MBT-032, `3b0a00d` MBT-021, `73ac9ed` MBT-033 text, `5e53125` MBT-001 gate, `3c5e599` MBT-030 |
| 6 Keys and docs | `5b9d449` pin lease public key (kid `mbt-lease-1`), ship `deploy/update_pubkey.pem`, add `SECURITY/` documents |

New Supabase migrations in the branch (not deployed anywhere):
- `supabase/migrations/20261204100000_backup_key_escrow.sql` (MBT-010)
- `supabase/migrations/20261204110000_sync_ingest_hardening.sql` (MBT-016)
- `supabase/migrations/20261204120000_licence_vendor_only_writes.sql` (MBT-001)

No private key is committed anywhere. Tests make a fresh Ed25519 key in memory per run.

## 17. Remaining risks

Needs you on live systems (nothing below was done from here, in this order, staging first):

1. **Portal signing key.** Set `MBT_LICENSE_SIGNING_KEY` (the lease private key, kid `mbt-lease-1`) on the Portal host only, never on a shop PC. Optionally `MBT_LICENSE_SIGNING_KID`, `MBT_LICENSE_LEASE_DAYS`, `MBT_LICENSE_GRACE_DAYS`. Back the key up offline.
2. **Three Supabase migrations** listed in section 16. Until the licence one is deployed, an org owner can still write licence rows straight through Supabase.
3. **Update release key.** Public key is in `deploy/update_pubkey.pem`. Private key and passphrase stay offline in the handoff folder. Every release must be signed, or updates fall back to the UAC prompt.
4. **Rebuild and ship the client** from this branch with `MBT_ENV=production` (MBT-011), then smoke-test on Windows (login lockout, licence banner, `MBT_UpdateHelper.ps1`, DPAPI sealing).
5. **Container.** Deploy the non-root Dockerfile to a staging Fly app first.
6. **Fix the 3 tests** that assume no key is pinned (section 3).
7. **Staging end-to-end test:** fresh activation, offline start, offline beyond the lease window, revoke from the Portal, trial to paid upgrade, a lapsed org trying to approve a till (expect 403), password flooding from other addresses, Portal licence pages.

Risks that remain even after all of that:
- **Live Portal and Supabase were never dynamically tested.** MBT-001 and MBT-002 are confirmed by reading code and policy text, and fixed against mocks and local databases.
- **JWT is still kept in localStorage** (MBT-014), so any future XSS can steal it.
- **Device ids are still client-claimed** (MBT-031, MBT-015, MBT-016). Cloned images collide and a device is not cryptographically authenticated.
- **SQLite is unencrypted** (MBT-018). An admin on the PC can change data. The audit chain only reveals it.
- Audit log has no off-box copy (MBT-017).
- Typed M-Pesa codes depend on a manager checking the statement (MBT-019).
- A manager or admin local session still borrows the owner's cloud identity for reads (MBT-002).
- Offline rollback is bounded to about 17 days, not zero.
- Python dependencies are floored, not hash-locked, and there is no CI audit gate (MBT-021). `npm audit` raw files in `raw/` still list findings from before the bumps; the post-fix result was 0.
- An insider at the till can still keep a colleague locked out for short periods.
- The GUI changes, the PowerShell update helper, DPAPI sealing and the container were checked by tests and code reading, not on real Windows or Fly.
- A client binary can be patched by a determined local attacker. Only the server-side lease limits that.

## 18. Main Till test results

Shipped v3.1.94 on the QA box, authorised QA accounts only (`DYNAMIC_API_RESULTS.md`):

- **Login lockout:** wrong password counted down 4, 3, 2, 1, then "Locked for 900s". The correct password was also refused during the lock. This became MBT-032 and is fixed in source (not retested in the GUI on a rebuilt Windows client).
- **Superadmin tabs:** Dashboard, Point of Sale, Receipts, Inventory, Internal Consumption, Debt Management, Finance, Reports, Notes, AI Operations, Users & Access, Settings, Security, License, Diagnostics.
- **Cashier view:** only 4 tabs (Dashboard, Point of Sale, Receipts, Internal Consumption). The other 11 are hidden and no restricted page was reachable from the UI. This is UI confinement only and does not prove server enforcement. The API battery in section 11 covers that.
- **Licence page:** trial, active, 27 days left, device-bound, limits 50 products and 2 users. Offline or local keygen keys are rejected; only cloud activation works. Status lock flags were all false.
- **Sessions:** after cashier sign-out, Alt+Left and F5 both stayed on the sign-in screen (session not restored).
- **Local API battery:** section 11. Server-side role checks held.
- **Minor UX notes:** cashier sign-out skips the confirm dialog that admins get; a brief black screen after cancelling the opening-float modal.
- Receipt printing was reviewed from code (ESC/POS over Windows RAW spooler, LAN 9100, USB/serial, file sink; no OS dialog on thermal paths). It was not tested on a physical printer.
- Not done: the "Open assistant" button as a cashier; GUI retest of the fixed build on Windows.

## 19. Web Dashboard test results

- Static: the React apps (`web/dashboard-ui`, `web/mugobyte-platform`) keep the JWT in localStorage (MBT-014, unchanged). Inline-script CSP was tightened with nonces and SRI on Chart.js.
- Stored and reflected XSS in generated sales reports was confirmed in code (the restock documents escaped correctly, the sales report did not). Fixed. 3 of 3 tests fail on the old code.
- Dependencies: `npm audit` before the bumps reported 1 critical (dashboard-ui) and 1 critical plus 1 high (mugobyte-platform). After `e431186`, `npm audit` showed 0 vulnerabilities and `npm run build` passed in both.
- The dashboard was **not** driven in a real browser session as part of this assessment, and no live dashboard (for example the live shop host) was tested.
- Server-side, the routes the dashboard calls are covered by the API results in sections 11 to 13.

## 20. Regression test results

- Suite at `3c5e599` (last full run with the same setup as earlier batches): **1211 passed**, 73 failed, 3 errors, 6 skipped. Against the previous batch: 0 new failures.
- The 73 failures and 3 errors existed before any fix: Windows-only paths, PyQt/offscreen widgets, and a few old assertions (listed in `raw/fix*/`). One failure, a random emergency-recovery test, was fixed in `580992c`: 26 back-to-back runs, 18/18 each time.
- Re-run at `5b9d449` for this report: 1205 passed, 76 failed, 3 errors, 9 skipped. Three of the extra failures are caused by pinning the key (tests assume no pinned key, see section 3). The remaining three extra skips are down to the missing `MBT_TEST_PG_BIN`. This was a one-time run and not a clean like-for-like comparison.
- Every new regression test was run against the unfixed code to prove the attack worked there (for example MBT-001: 16 of 19 fail on old code; MBT-033: 18 of 25; MBT-018: 14 of 15; MBT-012: 8 of 12).
- Tests that pass on both old and new code are the positive ones ("a legitimate user still works"), kept on purpose to catch hangs and regressions.
- The Portal flow was tested with mocks. Nothing here replaces the staging end-to-end test in section 17.

## 21. Screenshots and supporting evidence

All paths are under `/workspace/mbt-pos-audit/SECURITY/` unless stated. A copy of this report and the main documents also ships in the repo under `SECURITY/`.

| Item | Where |
|---|---|
| Findings register (counts, status, tests) | `findings_register.md`, one file per finding in `findings/MBT-0NN.md` |
| Remediation log (per fix: root cause, files, test, retest, residual) | `REMEDIATION_LOG.md` |
| Final status sheet and the live-systems checklist | `FIX_STATUS_2026-12-04.md` (head note updated to `5b9d449`) |
| Dynamic API battery, GUI walkthrough, licence store inspection | `DYNAMIC_API_RESULTS.md` |
| Licence cracking, backdating and reverse engineering | `LICENCE_ATTACK_REPORT.md` |
| Cursor fix prompt for the licence work | `CURSOR_FIX_PROMPT_licensing.md` |
| Architecture and attack surface (307 routes) | `00_architecture_attack_surface.md` |
| Full test logs per batch | `raw/fix/`, `raw/fix3/`, `raw/fix4/`, `raw/fix5/` (`final5_full.txt` is the 1211 run) |
| Tool output | `raw/semgrep_*.log`, `raw/gitleaks_*.json`, `raw/npm_audit_*.json`, `raw/pip_audit*.json`, `raw/trivy_fs.json`, `raw/routes.json` |
| GUI screenshots | `/tmp/computer-use/sand-subagent-78d4a95c-*.webp` on the box. These are temporary files and may be gone after a box reset. They are not in the repo. |
| Licence forge PoC | Ran only on **copies in `/tmp/mbtqa`**. Real `lc.db` files were verified unchanged by sha256. No PoC tool was kept or built for distribution. |
| Handoff (patches, bundle, keys) | `/workspace/mbt-pos-audit/handoff/` (private keys stay there, never commit them) |
| Update public key | `deploy/update_pubkey.pem` in the repo |
| Lease public key | pinned in `licensing/lease.py` as kid `mbt-lease-1`. The private key is at `/workspace/mbt-pos-audit/handoff/mbt_lease_ed25519.pem`. It must never be pasted, committed or put on a shop PC. |

## Honesty statement

MBT POS is **not completely secure**, and nobody should describe it that way.

**Scope.** Static review of the source, local dynamic tests on a QA copy and on the shipped v3.1.94 on the QA box, and tests run on the hardened branch. No live shop, live licence, live Supabase or Portal project, or customer data was touched or changed.

**Limitations.** The cloud and Portal layer was never exercised live. The Windows-only pieces (DPAPI sealing, the PowerShell update helper, GUI changes) and the container were checked by tests and code reading, not on real Windows or Fly. The web dashboard was not browser-tested. Offline sync replay, race conditions and a full cashier-versus-every-admin-endpoint sweep were not run. Findings in this report were found by this review. Anything not listed was not found, and that is not the same as not existing.

**Residual risk.** The licence and cloud fixes protect nothing until the live steps in section 17 are done. After that, the risks listed in section 17 remain: JWT in localStorage, client-claimed device ids, an unencrypted SQLite file, manual M-Pesa codes, owner-identity borrowing by managers, and a bounded offline window.
