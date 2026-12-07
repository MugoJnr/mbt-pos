# MBT POS - Remediation Log (authorization quick-wins)

Branch: `security/authz-hardening` (local only, off the audit branch at `b3da4aa`). No push, no PR.
Scope: local source and disposable test fixtures only. No live shop, licence or customer data touched. **This log does not claim the system is secure**: MBT-001, MBT-005, MBT-006 (licence architecture) are deliberately untouched and remain open, as are the other findings not listed here.

Commits (oldest first): `ad338c5` + `88c2115` MBT-007 · `9aa2608` MBT-002 · `17f8606` MBT-003 · `901094e` MBT-004 · `c57dcec` MBT-014 · `fa2355a` MBT-012 · `e431186` MBT-021.
Second batch (2026-12-04): `90abe48` MBT-011 · `500dfe1` MBT-013 · `44e6fcf` MBT-015 · `c0e6d21` MBT-020 · `e13b1b0` MBT-022 · `ea8b76c` MBT-023 · `ff68365` MBT-024 · `bab8a24` MBT-028.
Third batch (2026-12-04): `41d5f31` MBT-009 · `83cb525` MBT-010 · `9f9f5ec` MBT-016 · `822cf82` MBT-017 · `c4f5772` MBT-018 · `1475e08` MBT-019 · `1b59f1c` MBT-027 · `c74a995` MBT-031.
Fourth batch (2026-12-04): `e0fa87a` MBT-033 · `94283b7` MBT-001 · `bc884ab` + `fc85bac` MBT-008.
Fifth batch / mop-up (2026-12-04): `580992c` MBT-029 tests · `cdd67fe` MBT-032 · `3b0a00d` MBT-021 · `73ac9ed` MBT-033 UX · `5e53125` MBT-001 · `3c5e599` MBT-030.

## Test results

| Run | Passed | Failed | Errors |
|---|---|---|---|
| Baseline (audit branch, Linux, `raw/fix/baseline_full.txt`) | 960 | 74 | 3 |
| After all fixes (`raw/fix/final_full.txt`) | 1013 | 70 | 3 |
| New regression tests (6 files, 49 tests) | 49 | 0 | 0 |
| Second batch: like-for-like baseline at `e431186` (no built `web/dashboard-ui/dist`, `raw/fix/base_e431186_full.txt`) | 1010 | 73 | 3 |
| Second batch: after MBT-011..028 (`raw/fix/final2_full.txt`, rerun `raw/fix/final2_full_run2.txt`) | 1063 | 74 | 3 |
| Second batch new regression tests (8 files, 54 tests) | 54 | 0 | 0 |
| Third batch: like-for-like baseline at `bab8a24` (`raw/fix3/head_bab8a24_full.txt`) | 1062 | 75 | 3 |
| Third batch: after MBT-009..031 (`raw/fix3/final3_full.txt`, with `MBT_TEST_PG_BIN` set) | 1126 | 75 | 3 |
| Third batch new regression tests (8 files, 64 tests) | 64 | 0 | 0 |
| Fourth batch: after MBT-033/001/008 (`raw/fix4/final4_full.txt`) | 1176 | 74 | 3 |
| Fifth batch: after mop-up (`raw/fix5/final5_full.txt`, with `MBT_TEST_PG_BIN` set) | 1211 | 73 | 3 |
| Fifth batch new regression tests (5 files, 34 tests) | 34 | 0 | 0 |

The 70 failures + 3 errors are pre-existing: Windows-only paths, PyQt/offscreen widgets, emergency-recovery and a few legacy assertions. Set comparison against the baseline: **0 new failures**. The failures that disappeared (3 `test_dashboard_release` tests) only started passing because building the web UI created the gitignored `web/dashboard-ui/dist`; `test_emergency_recovery::test_sign_and_verify` is flaky on baseline. Each regression test was also run against the unmodified baseline code and fails there (attack reproduced): MBT-002/003/004 14 of 24 tests fail on baseline (the other 10 are positive "legitimate behaviour still works" or new-module unit tests), MBT-014 3/3, MBT-012 8 of 12, MBT-007 per the earlier run.

Second batch: 1010 + 54 new tests = 1064; each full run showed 1063 because one test from `tests/test_emergency_recovery.py` fails at random. Run 1: `HttpRecoveryCase::test_shop_admin_is_denied_and_forgot_password_stays` (probe prints FORMAT); run 2: `RecoveryCase::test_sign_and_verify`. Both fail on the unmodified `e431186` worktree too (2 of 8 and 2 of 6 repeated runs). Cause: `backend/emergency_recovery.py` ALPHABET contains `L` while both tests forbid `[01ILO]`, so any code containing `L` fails. That is a pre-existing test/code mismatch and was not changed here. Set comparison of every other failure against the `e431186` baseline: **0 new failures**, none gone. The 3 `test_dashboard_release` tests counted as passing in the first batch need the gitignored built `dist`, which this tree does not have; that is the whole 1013 vs 1010 difference.

Existing test changed (not weakened): `tests/test_security_pin_audit_gate.py::test_s04` compared the stored PIN hash with `==`; salted hashes are not deterministic, so it now asserts `_pin_verify(correct)` is true, `_pin_verify(wrong)` is false and the stored value is not the plaintext.

## Tests-harness knobs (test-only, ignored by frozen/production builds)
- `MBT_TEST_ALLOW_UNACTIVATED_WRITES=1` (set by `tests/conftest.py` only): lets legacy fixtures write without a licence. `MBT_TEST_INSTANCE=1` alone no longer disables anything.
- `MBT_TEST_BCRYPT_ROUNDS`, `MBT_TEST_PIN_ITERATIONS`: lower hash cost in the source-tree suite; ignored when `sys.frozen` or `MBT_ENV=production` (tested).
- Second batch tuning knobs (production settings, all have safe defaults): `MBT_LOGIN_MAX_ATTEMPTS` (10), `MBT_LOGIN_IP_MAX_FAILURES` (30), `MBT_LOGIN_ACCOUNT_MAX_FAILURES` (50 per `MBT_LOGIN_ACCOUNT_WINDOW_SECONDS`=900), `MBT_LICACT_IP_KEY_MAX_FAILURES` (5/15 min), `MBT_LICACT_IP_MAX_FAILURES` (10/15 min), `MBT_LICACT_KEY_MAX_FAILURES` (10/h), `MBT_DARAJA_CALLBACKS_PER_MINUTE` (120), `MBT_DARAJA_UNMATCHED_PER_HOUR` (30), `MBT_DARAJA_CALLBACK_ALLOWED_IPS` (unset = no allow-list).

---

## MBT-007 - write gate fails open  → Fixed (code, regression test added)
- **Root cause:** `protected_write_block_reason` returned "allowed" when there was no token / never activated, on engine error, and whenever `MBT_TEST_INSTANCE=1`, in any build.
- **Fix:** unactivated or no token blocks with a clear message; engine errors block; the only bypass is a source-tree harness opt-in that is ignored for frozen builds and `MBT_ENV=production`. The licence screen and login stay reachable, so activation still works.
- **Files:** `licensing/license_engine.py`, `backend/app.py`, `desktop/utils/api_client.py`, `web/web_routes.py`, `backend/emergency_recovery.py`, `tests/conftest.py`.
- **Regression test:** `tests/test_authz_hardening_mbt007_write_gate.py` (10).
- **Retest:** 10/10 pass; fail on baseline.
- **Residual:** an attacker who can edit the local licence store still wins (MBT-005, untouched). Offline operation of an activated shop is unchanged.

## MBT-002 - local sessions act as cloud org owner  → Partially fixed (stop-gap)
- **Root cause:** `_cloud_user_id()` returned the stored owner's Supabase id for any local session, so a cashier JWT passed `require_org_access` as the owner.
- **Fix:** new `backend/cloud_authz.py`. `cloud_identity_for_session` gives a Supabase session its own id; a local session gets the stored owner identity only if the account holds `settings.view` (manager/admin/superadmin), otherwise no identity (org access is denied, fail closed). `platform_role` / `platform_admin` is trusted only from server-validated sessions (a local role string can never claim it). Org-admin operations need explicit local permissions: licence create/assign/revoke/suspend/unsuspend/renew/force-validate/transfer → `license.manage` (superadmin); licence activate/claim, device register/approve/reject/rename/deactivate, remote commands, cloud bootstrap → `settings.edit` (admin+); sync batch accepts cloud sessions only (local → 403) and needs org admin; `POST /api/cloud/updates` (fleet update publishing; was open to any local `admin`/`superadmin`) → platform_admin only; analytics need `reports.view_all`, finance needs `accounting.view_reports`, and cost/profit visibility is AND-ed with `inventory.view_cost`.
- **Files:** `backend/cloud_authz.py` (new), `web/web_routes.py`, `tests/authz_support.py`.
- **Regression test:** `tests/test_authz_hardening_mbt002_cloud_identity.py` (9).
- **Retest:** 9/9 pass; 5 fail on baseline.
- **Residual / TODO:** (1) a manager/admin/superadmin local session still *borrows the stored owner's cloud identity* for org-scoped reads. Real fix: a per-request cloud login (the person authenticates to Supabase) or a scoped device token; needs an owner decision on how till staff relate to cloud accounts. (2) Checks are per route, not a central decorator, so a new cloud route can forget the gate; add a lint/test enumerating `/api/cloud/*` routes. (3) Making sync batch cloud-session-only assumes the till's own cloud login (owner/manager) does the upload; verify with a real device in QA before release. (4) Behaviour change: a **viewer** local account no longer gets cloud analytics; a **manager** can no longer approve devices or issue commands from the web UI.

## MBT-003 - any Supabase login accepted; missing role checks  → Fixed (code, regression test added)
- **Root cause:** `token_required` accepted any valid Supabase JWT for every route; `POST/PUT /api/customers` and `GET /api/debt/payments` had no permission check; the domain layer (`create_customer/update_customer`) had none either.
- **Fix:** on non-cloud-scoped paths a Supabase session is admitted only if it is the shop owner, a member of the shop's organisation, or a platform_admin (60s cache, any lookup error → denied, 403 "This account does not belong to this shop."). `/api/cloud/`, `/api/platform/`, `/api/public/`, `/api/auth/` keep doing their own org checks. `customer_write_denial` in `desktop/utils/security.py`: create needs `debt.create` or `debt.customer_manage`; setting a non-zero credit limit, `is_active`, or editing an existing customer needs `debt.customer_manage`. Same rule in the HTTP routes and in `APIClient.create_customer/update_customer` (blank/unknown roles denied). `GET /api/debt/payments` needs `debt.view` (all) or `debt.view_own` (only invoices/payments the cashier raised or collected).
- **Files:** `backend/app.py`, `desktop/utils/security.py`, `desktop/utils/api_client.py`, `web/web_routes.py`.
- **Regression test:** `tests/test_authz_hardening_mbt003_shop_binding_and_roles.py` (10).
- **Retest:** 10/10 pass; 5 fail on baseline (foreign Supabase user, cashier credit limit, viewer create, debt payments, domain layer).
- **Residual:** org members with platform role `member` are admitted to shop-local routes but have no local permissions, so they get 403 on permission-checked routes; routes with no permission check at all are still readable by them (audit the `_inner()` routes without `_perm`). Under `/api/cloud/*`, routes that read local SQLite rely on their own gate. The cashier-collects-debt flow (`debt.collect`) is unchanged.

## MBT-004 - no-org user sees other tenants' rows  → Fixed (code, regression test added)
- **Root cause:** `_resolve_request_org_id` returned `''` for a user with no org and the audit-logs, reports and notifications handlers then dropped the `org_id=eq.` filter and ran a service-role `select=*`.
- **Fix:** `_resolve_request_org_id` raises `PermissionError` for an empty identity (unless platform_admin); the three handlers return empty results when no org resolves and the caller is not platform_admin, and never issue the unfiltered query. PermissionErrors are no longer swallowed into a 200 with an error text in reports.
- **Files:** `web/web_routes.py`.
- **Regression test:** `tests/test_authz_hardening_mbt004_org_filter.py` (5), spies on `service_select` and asserts it is never called.
- **Retest:** 5/5 pass; 4 fail on baseline.
- **Residual:** a platform_admin with no org still gets the vendor-wide view by design. RLS on the cloud tables was not reviewed here (out of scope: local source only).

## MBT-014 - stored XSS in sales-report HTML  → Partially fixed
- **Root cause:** two f-string HTML generators (`/api/reports/html`, `/api/reports/export?format=html`) interpolated shop name, address, phone, currency, product, cashier, payment method and filter values raw; `date` was reflected; the second page is served inline on the app origin; JSON was embedded in `<script>` unescaped.
- **Fix:** `html.escape` on every interpolated value; JSON-in-script escaped (`< > & U+2028/9`); `date` validated as `YYYY-MM-DD` (400 otherwise); one nonced inline script; both responses carry their own CSP; Chart.js pinned with SRI (sha512 verified against the cdnjs-published value); the global `after_request` no longer overwrites a handler CSP and gives all other `/api/` responses `default-src 'none'`; `X-Content-Type-Options: nosniff`.
- **Files:** `web/web_routes.py`, `backend/app.py`.
- **Regression test:** `tests/test_authz_hardening_mbt014_report_xss.py` (3).
- **Retest:** 3/3 pass; 3/3 fail on baseline.
- **Residual (documented, not fixed):** the dashboard JWT (`mbt_token`) and user object are still in `localStorage` (`web/dashboard-ui/src/lib/api.ts`); an XSS anywhere else in the SPA would still read it. Moving to an HttpOnly + SameSite=Strict cookie needs a CSRF scheme, a login/logout change in `backend/app.py`, UI changes in both web apps and tunnel-host testing, so it is left for a deliberate change. The SPA/static CSP still allows `'unsafe-inline'` scripts (inline script in `mugobyte-platform/index.html` and the legacy templates); remove with nonces once those are refactored. React escapes by default; I did not audit the SPA for `dangerouslySetInnerHTML`.

## MBT-012 - weak credential hashing  → Fixed (code, regression test added)
- **Root cause:** `_hash_pw` produced `salt:sha256` (one round); compared with `==`; the shop Super-Admin PIN hash used PBKDF2-200k with a static salt in source.
- **Fix:** `_hash_pw` = bcrypt cost 12 with per-record salt (secrets over 72 bytes are SHA-256 pre-hashed rather than truncated); `_check_pw` verifies bcrypt and legacy `salt:sha256` with `hmac.compare_digest`; legacy hashes re-hash to bcrypt after a successful desktop login (`_upgrade_pw_hash_if_legacy`) and web login; `backend/app.py` `hash_pw/check_pw` delegate to the same code. PIN: `pbkdf2_sha256$600000$<random salt>$<hash>`, `_pin_verify` (constant-time) accepts the legacy static-salt hash too, the legacy hash is upgraded on PIN recovery; per-user Super Admin PINs (`superadmin_pin.py`, already per-user salted) now compare in constant time. All call sites that compared `_pin_hash(x) != stored` use `_pin_verify`.
- **Files:** `desktop/utils/api_client.py`, `desktop/utils/security.py`, `desktop/utils/superadmin_pin.py`, `backend/app.py`, `backend/report_export_service.py`, `tests/conftest.py`.
- **Regression test:** `tests/test_authz_hardening_mbt012_hashing.py` (12).
- **Retest:** 12/12 pass; 8 fail on baseline.
- **Residual / TODO:** (1) the shop-wide PIN hash only upgrades when it is next used via recovery or changed; accounts that never log in stay on the legacy hash. (2) The 4-6 digit keyspace is still brute-forceable offline from a DB copy regardless of the KDF (salting removes the shared lookup table only); attempt counters help online only. (3) Rolling back to an older build after upgrade: old builds read bcrypt (they already accepted `$2b$`), but not the new PIN format. (4) `command_center` (remote set-PIN) writes `users.pin_hash` without `pin_salt`, which the per-user verifier cannot read: pre-existing, noted only.

## MBT-021 - vulnerable dependencies  → Partially fixed
- **Fix:** `npm audit fix` in `web/dashboard-ui` (seroval 1.5.x → 1.8.2, vite 6.4.6, browserslist, source-map-js; lockfile only) and in `web/mugobyte-platform` (same, plus `zod` ^3.24 → ^4.6.7; `src/` imports no zod, `@hookform/resolvers` 5.2 supports it). `requirements.txt` floors: `werkzeug>=3.1.9`, `cryptography>=50.0.0`, `setuptools>=84.1.0` (highest fix across the 6 setuptools advisories).
- **Verification:** both projects `npm audit` = 0 vulnerabilities, `npm run build` passes; `tsc --noEmit` reports the same 21 pre-existing errors before and after in mugobyte-platform. The Python suite ran on werkzeug 3.1.9 and cryptography 50.0.2. No upgrade regressed, so nothing needed pinning back.
- **Regression test:** not applicable (dependency change); evidence above.
- **Residual / TODO:** Python requirements are floors, not a hash-locked lockfile; the shipped PyInstaller bundle must be rebuilt to actually carry the new versions (the `dist-*` directories were not changed); `deploy/Dockerfile` still runs as root; no CI audit gate; no dashboard-ui test script exists, so the UI was verified by build only.

---

## Second batch (2026-12-04)

Same branch, same rules: local source only, no push, no PR. Not touched: licence crypto core / lc.db integrity (MBT-001/005/006/008/033/034/035) and the data-integrity/supply-chain batch (MBT-009/010/016/017/018/019/027/031). "Fails on baseline" = the test file copied into a clean worktree at `e431186` and run there.

## MBT-011 - JWT secret plaintext; token user_id not bound to session  → Partially fixed
- **Root cause:** `token_required` checked only that the token's `sid` existed and was not revoked, never that the session row belonged to the token's `user_id`, so anyone holding the secret could sign `{user_id: <superadmin>, sid: <a cashier's live sid>}`. `config/.jwt_secret` was plain text.
- **Fix:** `web_session_active(conn, sid, user_id)` compares the session row's `user_id` with the token's; `token_required` passes the DB user's id (fails closed on mismatch, missing row, or revoked). `runtime_security.py` seals secret files with Windows DPAPI (current-user scope, `dpapi:v1:` prefix, no UI). Legacy plain files are read as before and re-written sealed on first use (verify-and-upgrade; the value does not change, so existing sign-ins and the cloud identity encrypted with it keep working). A sealed JWT secret that cannot be read (other account / copied folder) is moved aside as `.jwt_secret.unreadable-<ts>` and a new one is made (local sign-ins end, cloud asks to sign in again; restoring the file restores the old state). The activation HMAC secret is never silently replaced; it raises instead. Non-Windows keeps the plain file with 0600.
- **Files:** `runtime_security.py`, `desktop/utils/account_sessions.py`, `backend/app.py`.
- **Regression test:** `tests/test_authz_hardening_mbt011_jwt_session.py` (8).
- **Retest:** 8/8 pass; 6 of 8 fail on baseline (forged user_id/sid accepted with 200; sealing hooks absent). The two positive tests (real superadmin/cashier sign-in, logout) pass on both.
- **Residual / TODO:** (1) DPAPI current-user scope does not stop malware running as the till's own Windows user; it stops copies, backups and other accounts. (2) `MBT_ENV=production` is still not set by the launchers: doing so makes `MBT_JWT_SECRET` mandatory and would stop every desktop install that has no such variable, so it needs an installer change that provisions the secret first. (3) Token life is still 8 h (`MBT_JWT_TTL_SECONDS`), no rotation. (4) Desktop till tokens (7 days, no sid) are still minted with the same secret; they are refused by the web API (no sid) but anyone holding the secret can still mint one for the in-process `APIClient`. (5) The DPAPI path was exercised with a stub on Linux; it needs a real Windows smoke test (upgrade of an existing plain `.jwt_secret`) before release.

## MBT-013 - limits keyed on remote_addr (loopback behind the tunnel); in-memory  → Fixed (code, regression test added)
- **Root cause:** behind cloudflared every request is `127.0.0.1`, so the login limiter (`remote_addr:username`) put all visitors in one bucket per username, the same for the cloud login; counts were lost on restart; audit and web-session IPs were always loopback.
- **Fix:** `backend/request_ip.py`: `client_ip()` trusts `CF-Connecting-IP` only when the peer is loopback (Cloudflare overwrites it at the edge); a non-loopback peer always uses `remote_addr`; a forwarded loopback request without a valid CF IP gets one shared `forwarded-unknown` bucket. `backend/login_limiter.py`: failures only are counted in three buckets: IP+account (10/5 min, cleared by a correct password), IP across accounts (30/5 min, spray), account across IPs (50/15 min, distributed). Counts persist in `login_failures.db` next to the shop DB (timeout 1 s); if that file cannot be used the same counts live in memory, so the limit never switches off. Used by `/api/auth/login` and `/api/cloud/auth/login` (cloud: only Supabase 4xx credential errors count, not outages). Audit `ip_address` and `web_sessions.ip` now record the visitor IP.
- **Files:** `backend/request_ip.py` (new), `backend/login_limiter.py` (new), `backend/app.py`, `web/web_routes.py`.
- **Regression test:** `tests/test_authz_hardening_mbt013_rate_limit_ip.py` (10).
- **Retest:** 10/10 pass; 8 of 10 fail on baseline (owner locked out by another visitor, counts lost on restart, spray and distributed guessing unlimited, cloud login shared bucket, session IP loopback). Pass on both: forged CF header from a non-loopback peer is ignored; local till login works.
- **Residual:** the account bucket is still a lock-out lever for an attacker with many IPs (50 failures in 15 min block that account for everyone); no alerting on lock-outs; no CAPTCHA. If Flask is ever bound to 0.0.0.0 on a LAN, a LAN host is keyed on its own address (correct) but a local process can still spoof `CF-Connecting-IP` over loopback.

## MBT-015 - public licence activation: oracle, no throttle, 48-bit keys  → Partially fixed
- **Root cause:** `/api/public/licenses/activate` answered 404 "License key not found" vs 403 "reserved for <email>", had no throttling, and `generate_license_key` used 12 hex characters (48 bits).
- **Fix:** unknown key, wrong email and any activation error that names an e-mail (or a 404/LookupError/PermissionError) return the same 403 message and never echo the reserved address; e-mail compared with `hmac.compare_digest`. Failures are throttled per visitor IP+key (5/15 min), per IP (10/15 min) and per key (10/h) using the MBT-013 limiter (persisted); 429 with Retry-After. Input lengths capped (key 64, device id 128, e-mail 254). New keys: `MBT-PRE-XXXX-XXXX-XXXX-XXXX-XXXX` (80 random bits); older three-group keys stay valid (nothing parses the group count; checked the desktop, web UI and tests). Licence crypto (`license_engine.py`) not touched.
- **Files:** `web/web_routes.py`, `backend/cloud/license_server.py`, `backend/login_limiter.py` (custom rules).
- **Regression test:** `tests/test_authz_hardening_mbt015_public_activation.py` (6).
- **Retest:** 6/6 pass; 5 of 6 fail on baseline. The positive test (owner with the right e-mail activates) passes on both.
- **Residual / TODO:** (1) `email` is still an unauthenticated claim and `device_id` is still caller-chosen (seat griefing by someone who has the key); the real fix is "assigned keys need a signed-in verified account" plus server-issued device identity (MBT-031, design batch). (2) A key holder still gets specific status messages (revoked/expired/device limit) by design. (3) Throttle state lives on the Portal host's disk, per host; several Portal instances do not share counts. (4) No CAPTCHA.

## MBT-020 - cloudflared downloaded and run unverified  → Fixed (code, regression test added)
- **Root cause:** `web_launcher.download_cloudflared` and `cloudflare_setup.download_cloudflared` fetched `releases/latest/download/...` with `urlretrieve` straight into place and ran it; BUILD.bat bundled the same unverified `latest`.
- **Fix:** `backend/cloudflared_pin.py` pins cloudflared **2026.11.2** with SHA-256 for windows-amd64, linux-amd64 and linux-arm64 (taken from the GitHub asset digests, matched against the release notes, and re-computed here by downloading the three files). Download goes to `<dest>.part`, is hashed, on Windows also needs `Get-AuthenticodeSignature` = Valid with a Cloudflare subject (if PowerShell cannot run, the pinned hash alone decides), then is moved into place; on any failure the part file is deleted and nothing runs. macOS has no pinned build: manual install message instead of the old broken tgz-as-binary write. BUILD.bat uses the pinned URL, checks hash + signature, and replaces an existing `tools\cloudflared.exe` that does not match.
- **Files:** `backend/cloudflared_pin.py` (new), `backend/cloudflare_setup.py`, `web_launcher.py`, `BUILD.bat`.
- **Regression test:** `tests/test_authz_hardening_mbt020_cloudflared_pin.py` (5).
- **Retest:** 5/5 pass; 5/5 fail on baseline (both download paths accepted a tampered binary; pin module absent).
- **Residual / TODO:** (1) A binary already on disk from an older build (`latest`) is not re-verified, so existing tunnels are not broken; it is replaced only when missing. (2) The bundled copy inside the installed app is trusted as part of the app. (3) `cloudflared_exe` in the user-writable web config can still point at any file (local attacker). (4) Updating cloudflared now needs a code change (version + hashes in two places). (5) BUILD.bat changes were not executed here (no Windows); run one build to confirm.

## MBT-022 - Daraja STK callback unauthenticated/unthrottled  → Partially fixed
- **Root cause:** `/api/daraja/stk/callback` accepted any size and any rate; every unknown checkout id added a `mpesa_callbacks` and a `mpesa_incoming` row.
- **Fix:** body capped at 16 KB (413; read with a bounded `stream.read`, JSON parsed with NaN/Infinity refused); 120 callbacks/min per visitor IP (429, memory bounded); callbacks that match no prompt are stored up to 30/hour, after that acknowledged (`ResultCode 0`, so Safaricom does not retry) but not stored; optional allow-list `MBT_DARAJA_CALLBACK_ALLOWED_IPS`. Settlement logic unchanged: a callback still never marks a sale paid.
- **Files:** `backend/mpesa_routes.py`, `backend/mpesa_service.py`.
- **Regression test:** `tests/test_authz_hardening_mbt022_stk_callback.py` (5).
- **Retest:** 5/5 pass; 5/5 fail on baseline (4 attack tests, plus the positive test whose setUp uses the new limiter hook). `tests/test_daraja_client.py` still passes.
- **Residual / TODO:** no secret path token: Daraja takes the CallBackURL per request, so a random token could be appended, but profiles can point at an external gateway URL and in-flight prompts at upgrade would lose callbacks; needs an owner decision and a sandbox test with Safaricom. Safaricom IP ranges are not hard-coded (they change); the allow-list is off unless configured. A flood of matched-looking callbacks for real checkout ids still writes evidence (deduplicated by payload hash).

## MBT-023 - developer auth bypass in production code  → Fixed (code, regression test added)
- **Root cause:** `_test_developer_user` (app) and `_recovery_test_developer` (web) honoured `MBT_TEST_INSTANCE` + `MBT_RECOVERY_TEST_AUTH` + token for any loopback `remote_addr`, which every tunnelled visitor has; `MBT_ENV=production` did not switch it off. (A frozen-build check had already been added with MBT-007.)
- **Fix:** one gate, `backend/dev_auth.py`: dead when `sys.frozen` or `MBT_ENV=production`; needs both variables and a 32+ character token (constant-time compare); the caller must be loopback **and** carry no forwarding header (`CF-Connecting-IP`, `CF-Ray`, `X-Forwarded-For`, `X-Real-IP`, `Forwarded`). Used by the app decorator, the web recovery helper and `developer_recovery_decision`.
- **Files:** `backend/dev_auth.py` (new), `backend/app.py`, `web/web_routes.py`, `backend/emergency_recovery.py`.
- **Regression test:** `tests/test_authz_hardening_mbt023_dev_auth.py` (6).
- **Retest:** 6/6 pass; 3 fail on baseline (tunnelled request accepted by both helpers; production mode ignored). Frozen-build, bad-token and direct-local QA tests pass on both (frozen was already fixed under MBT-007). The emergency-recovery HTTP probe (QA harness) still works.
- **Residual:** the code path still ships in the release bundle (inert); fully stripping it needs a build flag. A process on the till that can set environment variables and call loopback directly is out of scope (it already owns the machine).

## MBT-024 - PostgREST filters built from unescaped input  → Fixed (code, regression test added)
- **Root cause:** `reset_admin_via_license_key` built `license_key=eq.{clean_key}&is_active=eq.true` unescaped; more generally values in `or=(...)` and ilike searches were only URL-encoded, and PostgREST decodes before parsing, so `,` `(` `)` in a search term or source id added conditions; several other sites interpolated ids raw.
- **Fix:** `backend/cloud/pgrest.py`: `eq_value` (URL-encode everything), `list_value` (PostgREST double-quoted literal, `\` and `"` escaped, then encoded) for values inside `or=(...)`, `ilike_list` for contains-searches inside `or=(...)` (user `*` removed). Applied to every raw `=eq.{...}` in production code (licence server, platform service, command centre, web routes, auth service, Supabase client, APIClient; ids from DB rows are unchanged by encoding) and to all `or=(...)` constructions (sale detail, debt detail, debt payments, customer/q searches). The licence-key reset only queries the cloud for keys matching `[A-Z0-9-]{4,64}`. Maintenance `scripts/` not changed.
- **Files:** `backend/cloud/pgrest.py` (new), `backend/cloud/platform_service.py`, `backend/cloud/license_server.py`, `backend/cloud/command_center.py`, `backend/cloud_backup/auth_service.py`, `backend/cloud_backup/supabase_client.py`, `desktop/utils/api_client.py`, `web/web_routes.py`.
- **Regression test:** `tests/test_authz_hardening_mbt024_postgrest_filters.py` (7).
- **Retest:** 7/7 pass; 6 of 7 fail on baseline. The positive test (well-formed key still queries the cloud with the same query string) passes on both. Cloud/analytics/licence/debt/sync test files: 252 pass, 1 failure that is also on baseline.
- **Residual / TODO:** the double-quoted `or=(...)` form was verified as query text only; run the analytics sale/debt detail and a customer search once against a QA Supabase to confirm PostgREST returns the same rows. Searches containing `*` no longer act as wildcards. A future f-string filter can still forget the helper; consider a lint rule for `=eq.{` without `_pg_eq`.

## MBT-028 - float() accepts NaN/Infinity  → Fixed (code, regression test added)
- **Root cause:** `float('nan')`/`float('inf')` and the JSON constants `NaN`/`Infinity` pass the existing try/except, and every comparison with NaN is False. Retest found a real money case on baseline: `POST /api/sales` with `payment_method: mixed`, `cash_paid: 1`, `total: "nan"` for an 80 KES item was **recorded** (cover check skipped, `total` stored as text `nan`); `amount_paid: "nan"` was stored too.
- **Fix:** `backend/num_input.py` (`finite_float`, `non_finite_field`, `strict_json_loads`). The Flask app's JSON provider refuses the NaN/Infinity constants for every request body (400). `create_sale` refuses non-finite top-level money fields, line fields and tender amounts before any write. Finite checks on cost-quote and sell-quote `qty`, receive-stock quantity and unit cost, approval `amount` (was silently 0), web customer `credit_limit` (APIClient create/update too), and the wheel settings. The STK callback parser refuses NaN too.
- **Files:** `backend/num_input.py` (new), `backend/app.py`, `web/web_routes.py`, `desktop/utils/api_client.py`, `backend/mpesa_routes.py`.
- **Regression test:** `tests/test_authz_hardening_mbt028_finite_numbers.py` (7).
- **Retest:** 7/7 pass; 4 of 7 fail on baseline (NaN total skips the split-cover check, NaN amount_paid stored, NaN/inf quote qty, Infinity credit limit). The NaN line quantity and JSON `NaN` constant tests already returned 400 on baseline (line validation catches them); kept as defence in depth. The positive test passes on both.
- **Residual / TODO:** the desktop till's direct `APIClient` sale path takes numbers from widgets and was not changed; other `float(data...)` uses in less critical routes may remain (the audit grep covered the request-derived ones in `backend/app.py`, `web/web_routes.py`, `backend/mpesa_routes.py`). Existing rows that already contain `nan` text (if any) are not cleaned up.

---

## Third batch (2026-12-04)

Same branch, same rules: local source only, no push, no PR, no live system touched, `tools/gen.py` not run. Not touched: licence crypto core / lc.db integrity (MBT-001/005/006/008/033/034/035) and `licensing/license_engine.py`. "Fails on baseline" = the test file copied into a clean worktree at `bab8a24` and run there.

Full suite: 1126 passed, 75 failed, 3 errors, 6 skipped (`raw/fix3/final3_full.txt`) against 1062 / 75 / 3 / 6 at `bab8a24` (`raw/fix3/head_bab8a24_full.txt`). 1062 + 64 new tests = 1126. Set comparison of failures and errors against `bab8a24`: **0 new, none gone**. Against `raw/fix/final2_full.txt` the only difference is the known flaky `test_emergency_recovery::RecoveryCase::test_sign_and_verify` (ALPHABET contains `L`, see above), which also fails at `bab8a24`. The 6 skips are pre-existing (offline-launch and local-db fixtures). The three PostgreSQL tests for MBT-016 run only when `MBT_TEST_PG_BIN` points at PostgreSQL server binaries (a throwaway PostgreSQL 17 extracted under `work/fix3/pgroot`, not installed system-wide); without it they skip.

Deployment steps this batch needs and that were **not** done (owner action, live systems): apply `supabase/migrations/20261204100000_backup_key_escrow.sql` and `20261204110000_sync_ingest_hardening.sql`; generate an update release key with `scripts/sign_update_release.py keygen`, ship `deploy/update_pubkey.pem/.xml` in the installer and sign each release.

## MBT-009 - update chain trusts SHA-256 from the same server; helper reads a user-writable job  → Partially fixed (code done; needs a release key before silent updates come back)
- **Root cause:** the only check on a downloaded installer was a SHA-256 published next to it on the same server, and the elevated helper ran an installer path taken from a job file the till user could write. The job also sat in SYSTEM's LOCALAPPDATA in the helper, so the helper most likely never found it.
- **Fix:** new `backend/update_signing.py`: offline RSA-3072 release signature (PKCS#1 v1.5, SHA-256) over `MBT-POS-UPDATE-V1\n<version>\n<sha256>\n`, keys pinned in code or `<exe dir>/deploy/update_pubkey.pem` (frozen builds only, RSA >= 3072). The updater fetches the `.sig` sidecar; a bad signature is always refused; an unsigned release is refused for unattended install and falls back to the normal UAC prompt for a manual update. The job file and stage folder moved to `ProgramData\MugoByte\MBT POS\update_jobs`. `MBT_UpdateHelper.ps1` copies the installer into a SYSTEM+Administrators-only stage folder, hashes and signature-checks that copy (RSACryptoServiceProvider with `update_pubkey.xml` next to the script), refuses downgrades against the HKLM installed version and only accepts installers from `C:\Users` or the ProgramData updates folder (new exit codes 8-11). `scripts/sign_update_release.py` makes the key pair (private key passphrase-encrypted) and signs releases. `installer.nsi` ships the public key and creates the job folder.
- **Files:** `backend/update_signing.py` (new), `backend/updater.py`, `deploy/MBT_UpdateHelper.ps1`, `installer.nsi`, `scripts/sign_update_release.py` (new).
- **Regression test:** `tests/test_authz_hardening_mbt009_update_signature.py` (9).
- **Retest:** 9/9 pass; 9/9 fail on baseline (core: an unsigned unattended install went ahead).
- **Residual:** no release key exists yet, so unattended silent updates stay off until one is made and shipped; manual updates still work through UAC. No Authenticode certificate (external blocker). The PowerShell helper was checked statically only (no PowerShell on the Linux box) and needs a Windows smoke test. Whoever holds the private key and passphrase can sign anything.

## MBT-010 - backup key derived from non-secret ids; restore trusts the result  → Partially fixed (activates when the escrow migration is deployed)
- **Root cause:** the backup AES key came from business/device identifiers anyone with the identity file or portal data could rebuild, so a forged backup could be encrypted and restored; nothing tied a backup to its business.
- **Fix:** `backend/cloud_backup/backup_keys.py`: a random 256-bit key per business, kept in an owner-only escrow table (`backup_key_escrow`, select/insert RLS, no update/delete) and sealed locally. New v2 envelope (`MBTB2`) authenticates a header (business id, key id) as AES-GCM AAD. Restore refuses a v2 backup for another business or with a changed header; an old-format backup that only opens with the id-derived key needs the owner's confirmation once the business has an escrowed key (`RestoreConfirmationRequired('legacy_format')`, confirmation dialog in the backup panel). If escrow is not reachable, backups stay in the old format so nobody ends up with a backup they cannot open. Side fix: AES-GCM `InvalidTag` used to escape the candidate loop and crash a password restore whose first candidate key was wrong.
- **Files:** `backend/cloud_backup/backup_keys.py` (new), `encryption.py`, `restore_manager.py`, `sync_manager.py`, `desktop/tabs/cloud_backup_panel.py`, `supabase/migrations/20261204100000_backup_key_escrow.sql` (new).
- **Regression test:** `tests/test_authz_hardening_mbt010_backup_key.py` (7).
- **Retest:** 7/7 pass; 7/7 fail on baseline. A probe on baseline installed a forged id-derived backup.
- **Residual:** nothing changes until the migration is deployed. The owner's cloud token and cloud staff with database access can read the escrow. Password-protected backup mode is unchanged. The setup wizard shows a message instead of offering the old-format confirmation.

## MBT-016 - sync ingest trusts client payload_hash, source_version and device  → Partially fixed (SQL part needs deploying)
- **Root cause:** `ingest_sync_batch` took the client's `payload_hash` and `source_version` as given and did not check that the device belonged to the org, so one bad batch could freeze a row with a huge version or post into another org.
- **Fix:** the Flask route now runs `clean_sync_entities` first: payload hash recomputed server-side, `source_version` must be 1..2^31-1, timestamps at most one day in the future, bad batches get 400. The device-approved check is kept. Migration `20261204110000_sync_ingest_hardening.sql` replaces the SQL function: device must be in the org, active and approved; hash computed in SQL; version range enforced; a jump of more than 1,000,000 over the stored version is skipped and counted; future timestamps refused; every batch written to an insert-only `sync_batch_ledger`.
- **Files:** `backend/cloud/platform_service.py`, `supabase/migrations/20261204110000_sync_ingest_hardening.sql` (new).
- **Regression test:** `tests/test_authz_hardening_mbt016_sync_ingest.py` (8; 3 run against a throwaway local PostgreSQL 17 when `MBT_TEST_PG_BIN` is set).
- **Retest:** 8/8 pass; 6/8 fail on baseline. On baseline the SQL function accepted a device from another org and froze a row at version 2^62. The positive tests pass on both.
- **Residual:** devices are still not cryptographically authenticated, so an org admin can post as any approved device in their org (see MBT-031); entity contents are still client-asserted; the SQL part does nothing until deployed.

## MBT-017 - audit log: droppable triggers, no hash chain, fail-open writes  → Partially fixed
- **Root cause:** `audit_log` relied only on BEFORE UPDATE/DELETE triggers that anyone with the DB file can drop, there was no chain to show rows were removed or edited, and `_audit` swallowed every error, so a privileged action could succeed with no audit row.
- **Fix:** `desktop/utils/audit_chain.py`: an HMAC-SHA256 chain over every audit row in a new `audit_chain` table (with its own no-update/no-delete triggers) plus a signed `<db>.audit_anchor` file holding the last sealed id and hash. The key is a separate local secret (`MBT_AUDIT_CHAIN_KEY` or `config/.audit_chain_key`, DPAPI-sealed on Windows, gitignored). At start-up the chain is verified; problems are recorded once per distinct problem as `AUDIT_CHAIN_BROKEN`, then new rows are sealed. `_audit` now returns success, and privileged actions written inside a caller's transaction raise `AuditWriteError` when the audit insert fails, so the action rolls back instead of going through unaudited. Failed/denied/blocked events stay best-effort.
- **Files:** `desktop/utils/audit_chain.py` (new), `desktop/utils/api_client.py`, `runtime_security.py`, `.gitignore`.
- **Regression test:** `tests/test_authz_hardening_mbt017_audit_chain.py` (6).
- **Retest:** 6/6 pass; 6/6 fail on baseline.
- **Residual:** someone running as the till's Windows user can read the key and rebuild the chain, or delete the anchor and chain table together (detected only as a missing anchor). No off-box copy or checkpoint yet. History written before the upgrade is sealed as found, so earlier tampering is not detectable.

## MBT-018 - business rules only in application code; few DB constraints  → Partially fixed
- **Root cause:** stock, prices, sale lines, receipt numbers, debt payments and roles were only checked in Python, so a direct SQLite edit (or a code path that skips the check) could write any value.
- **Fix:** `desktop/utils/db_guards.py` installs BEFORE INSERT/UPDATE triggers on every start: no negative stock or prices, sale-line quantity/price signs, receipt numbers cannot change once set, debt payments cannot be edited, debt balances cannot go negative, only known user roles. Only new bad values are refused (an old row that already breaks a rule can still be read and corrected), so older shop databases keep working. A guard that was dropped since the last start is recorded as `DB_GUARD_MISSING` and put back.
- **Files:** `desktop/utils/db_guards.py` (new), `desktop/utils/api_client.py`.
- **Regression test:** `tests/test_authz_hardening_mbt018_db_guards.py` (15).
- **Retest:** 15/15 pass; 14 of 15 fail on baseline (the bad writes go through there). The positive test passes on both.
- **Residual:** triggers can still be dropped by anyone with the file; that is only detected and repaired at the next start. No SQLCipher or file ACL change. Foreign-key enforcement was not switched on because orphan rows in older databases could break start-up.

## MBT-019 - typed M-Pesa codes accepted unverified; mock results count as verified  → Partially fixed
- **Root cause:** a `mock` provider result was treated as verified on a real till, a stored mock verification could settle a sale, the payment-service response could carry its own `_direct_decision`, and typed-in codes were never reviewed.
- **Fix:** `mpesa_daraja.mock_allowed()` is false in frozen builds and when `MBT_ENV` is `prod`/`production`; there a mock STK acknowledgement becomes "unknown" (not "prompt sent"), a mock status result is refused, and `prepare_sale_mpesa` only accepts `verified_daraja`. `poll_payment` ignores `_direct_decision` in payment-service responses. Typed-in codes stay `manual` and are listed for a manager: `GET /api/mpesa/manual/unreconciled` and `POST /api/mpesa/payments/<id>/reconcile` (manager-only, records who checked it against the statement and the result); the payments summary shows the unreconciled manual total.
- **Files:** `backend/mpesa_daraja.py`, `backend/mpesa_service.py`, `backend/mpesa_routes.py`.
- **Regression test:** `tests/test_authz_hardening_mbt019_mpesa_verification.py` (6).
- **Retest:** 6/6 pass; 5 of 6 fail on baseline (mock prompt accepted, injected decision accepted, stored mock verification settled a sale, typed code not queued). Existing M-Pesa tests still pass.
- **Residual:** typed-in codes are still allowed at checkout (queued for review, not blocked); there is no strict "manager approval before sale" mode. There is no desktop screen for the review list yet (API only). A compromised payment service can still claim `verified_daraja`.

## MBT-027 - restore replaces the whole DB after only integrity_check  → Partially fixed
- **Root cause:** `install_verified_snapshot` accepted any SQLite file that passed `PRAGMA integrity_check`. Restoring an older copy brought back removed users, old password hashes and prices and erased later sales and audit rows without a warning; another shop's database or a non-shop file was accepted the same way, and nothing recorded the restore.
- **Fix:** before the swap the snapshot is compared with the live database. When the live file is a shop database, the snapshot must have the shop tables (`users`, `products`, `sales`, `audit_log`) or it is refused. When the live shop has sales, a snapshot from a different `shop_instance_id` needs confirmation (`foreign_shop`) and a snapshot older than live sales needs confirmation (`rollback`, the message says how many sales will be removed); the backup panel asks the owner and retries with the flag. After the swap a `DATABASE_RESTORED` row (previous copy, newest sales on both sides, sales rolled back, other shop yes/no) is written into the restored audit log and the audit chain is re-sealed; a chain from another PC's key is kept aside as `audit_chain_before_restore_<time>`. A fresh install (no sales) restores without questions.
- **Files:** `backend/cloud_backup/restore_manager.py`, `desktop/utils/audit_chain.py`, `desktop/tabs/cloud_backup_panel.py`.
- **Regression test:** `tests/test_authz_hardening_mbt027_restore_checks.py` (6).
- **Retest:** 6/6 pass; 4 of 6 fail on baseline (older copy, other shop and non-shop file replaced the live DB; no audit record). The fresh-install and newer-copy positive tests pass on both.
- **Residual:** confirmation is by whoever can open the backup panel; there is no Super Admin PIN step. If the setup wizard ever restores over a shop that already has sales, it shows the confirmation message as an error and the owner has to use the backup panel. "Older" is judged by sale timestamps, so a copy with no sales on a live shop counts as rolling back every sale.

## MBT-031 - weak device identity; client-chosen aliases match another seat  → Partially fixed
- **Root cause:** `activate()`/`validate()` matched an existing seat on any id in the client's `device_aliases` list and expanded aliases through any `devices` row in any org. Anyone holding a key could send their own id plus the shop's 32-bit `MBT-PC-XXXXXXXX` and get "Already activated" with that PC's token; a new seat could also be stored under another PC's id and overwrite its row. PCs without a MachineGuid got a 4-character `random.choice` id.
- **Fix:** the licence server keeps the primary id; a hardware-fingerprint alias (40/64 hex, a hash of the MachineGuid) is still used; an `MBT-PC-*` alias only counts when a `devices` row in the licence's org links it to the primary id. Alias expansion through `devices` is limited to the licence's org. Aliases must look like an MBT-PC id or a fingerprint, at most 4. A new seat only takes a client-hinted MBT-PC id when no row on that licence already has it. The email-claim path uses the same check. Fallback device ids use `secrets` with 8 characters. Existing seats keep their stored ids, so activated shops are not affected.
- **Files:** `backend/cloud/license_server.py`, `backend/cloud/platform_service.py`, `backend/cloud_backup/device_manager.py`.
- **Regression test:** `tests/test_authz_hardening_mbt031_device_aliases.py` (7).
- **Retest:** 7/7 pass; 6 of 7 fail on baseline. The positive test (same PC heartbeat, regenerated MBT-PC id found via its fingerprint, linked alias) passes on both. Existing activation/claim tests still pass.
- **Residual (design work left):** the primary device id and the fingerprint are still client-asserted strings, so someone with the key who learns a shop's id or fingerprint can still present it. Cloned VM images still share an id. The recommended fix (server-issued random device id plus a DPAPI/TPM-protected device key pair that signs each heartbeat) needs client, server and migration work and touches the licence workstream, so it was not done here. A legacy seat on a licence whose org differs from the shop's registering org can no longer be found through a regenerated MBT-PC id; that PC would ask for a free seat instead.

---

## Fourth batch (2026-12-04)

Same branch and rules: local source only, no push, no PR, no live system, live licence, live Supabase/Portal or customer data touched, `tools/gen.py` not run. No private key is committed anywhere; tests make a fresh Ed25519 key per run in memory. "Fails on baseline" = the new test files copied into a clean worktree at `c74a995` and run there (`raw/fix4/new_tests_on_baseline_c74a995.txt`; 38 of the 49 new tests fail there, one line per failure in `new_tests_on_baseline_reasons.txt`).

Commits: `e0fa87a` (MBT-033 lease core and legacy compat), `94283b7` (MBT-001 issuance, lease endpoint, gated sync, RLS migration), `bc884ab` and `fc85bac` (MBT-008).

Full suite: 1176 passed, 74 failed, 3 errors, 6 skipped (`raw/fix4/final4_full.txt`) against 1127 / 74 / 3 / 6 at `c74a995` (`raw/fix4/head_c74a995_full.txt`). 1127 + 49 new tests = 1176. Set comparison of failures and errors: **0 new apart from random flakes**. Two tests in `test_emergency_recovery.py` flip between runs on both trees because the generated code is random: the known `RecoveryCase::test_sign_and_verify` (failed here, passed at `c74a995`) and `HttpRecoveryCase::test_shop_admin_is_denied_and_forgot_password_stays` (passed here, failed at `c74a995`). Four back-to-back runs of that file on this tree gave 1, 1, 2 and 0 failures. That is also why the `c74a995` run shows 74 failures against batch 3's 75. Two existing tests asserted the old vulnerable behaviour and were changed, not weakened: `test_authz_hardening_mbt002_cloud_identity.py::test_superadmin_keeps_licence_admin` (a local superadmin creating a licence got 201) is now `test_superadmin_passes_local_gate_but_cannot_self_issue` (403), and `test_authz_hardening_mbt024_postgrest_filters.py::test_well_formed_key_still_queries_the_cloud` (it went through the removed licence-key reset) now checks that no cloud query runs.

How the new licensing works: the Portal holds an Ed25519 private key and signs short leases `MBTL1.<kid>.<payload>.<sig>` over `{license_id, org_id, device_id(s), plan, entitlements, status, license_expires_at, issued_at, not_after (14 days), grace_until (+3 days), nonce, client_nonce}`. `not_after` and `grace_until` never pass the licence expiry. The till ships only public keys (`licensing/lease.py`, `PINNED_LEASE_PUBLIC_KEYS`). lc.db and crypto.secret are now an untrusted cache: a valid lease is checked locally (about 0.01 ms once cached, zero network calls on the hot path); refresh happens in the background when less than half the window is left, with (3 s, 15 s) timeouts and a circuit breaker (3 failures, cool-down 60 s doubling to 1 h). Between `not_after` and `grace_until` the till keeps selling and asks for internet; after that, or with no lease, it degrades to read-only with "connect to the internet to renew", no crash, no silent grant. A signed revocation hard-locks. Replies with the wrong nonce, another PC's device id, a bad signature or an older `issued_at` than the cached lease are refused. Server time from a fresh lease feeds the trusted-time cache.

Lease mode switches on only when at least one production public key is pinned. Until then the till behaves exactly as before. That is deliberate so nothing strands a paying customer before the Portal can sign.

Deployment steps this batch needs and that were **not** done (owner action, live systems):
1. On a trusted machine run `python scripts/license_signing_key.py keygen --out <path outside the repo>/mbt_lease_ed25519.pem` (written 0600, refuses paths inside the repo). Keep it offline and backed up; whoever holds it can issue licences.
2. Set on the Portal only: `MBT_LICENSE_SIGNING_KEY` (the PEM or base64 seed), optional `MBT_LICENSE_SIGNING_KID` (default `mbt-lease-1`), `MBT_LICENSE_LEASE_DAYS` (1..30, default 14), `MBT_LICENSE_GRACE_DAYS` (0..7, default 3). Never on shop PCs.
3. Paste the output of `scripts/license_signing_key.py pubkey <pem>` into `PINNED_LEASE_PUBLIC_KEYS` in `licensing/lease.py` (kid → base64 raw key). Rotation: add the new kid, keep the old one until every till has a new lease.
4. Choose `LEGACY_TOKEN_SUNSET_UTC` (currently `2027-03-31`). After that date a till with only an old local token must get online once.
5. Deploy the Portal first, then apply `supabase/migrations/20261204120000_licence_vendor_only_writes.sql` (plus the batch 3 migrations), then ship the client build.
6. End-to-end test on staging: fresh activation, offline start, unplug for longer than the window, revoke from the Portal, trial to paid upgrade.
Test-only knob: `MBT_TEST_LEASE_PUBKEYS` (JSON kid → key) is honoured only when not frozen and `MBT_ENV` is not `production`.

## MBT-033 / MBT-005 - local licence store forgeable (symmetric local secret)  → Partially fixed (code done; inert until a production public key is pinned)
- **Root cause:** licence state in lc.db was protected by a symmetric key that sits next to it (crypto.secret) or can be rebuilt from the MachineGuid. Anyone on the PC could write a lifetime, unrevoked token.
- **Fix:** in lease mode only a lease signed by a pinned key grants use. The legacy store is still read (plan, key, cloud mirror) but cannot make the till valid, change the plan or undo a signed revocation. `get_status_dict` reports `requires_online`, `needs_online` and a `lease` block.
- **Files:** `licensing/lease.py` (new), `licensing/license_engine.py`, `licensing/license_service.py`, `licensing/cloud_onboarding.py`, `scripts/license_signing_key.py` (new), `tests/lease_support.py` (new).
- **Regression test:** `tests/test_authz_hardening_mbt033_signed_lease.py` (25).
- **Retest:** 25/25 pass; 18 of 25 fail on baseline (a forged lifetime token was valid, `revoked=False` undid a revocation, a forged token turned a basic lease into lifetime, a MachineGuid-rebuilt store granted use). The functional and unit tests among the 18 fail on baseline mainly because the lease code does not exist there; the attack tests fail with the attack succeeding. The 7 that pass on both are positive or "still refused" cases (edited lease, other-PC lease, forged HMAC token, local-key lease, fresh activation, offline fast start, no-key legacy behaviour).
- **Residual:** nothing changes until step 3 above. Until the sunset a forged legacy token still works on a till that has no lease yet (capped at the sunset date and flagged needs_online). The store and crypto.secret are still forgeable as files; they just stop mattering. DPAPI/ACL hardening of the store folder was not done.

## MBT-034 / MBT-006 - clock rollback, blocked network and snapshot restore keep a licence alive  → Partially fixed (same activation condition)
- **Root cause:** expiry, grace and the clock high-water mark all lived in the forgeable store, and revocation needed the till to reach the server.
- **Fix:** expiry is the signed `not_after`/`grace_until`; "now" is never earlier than the signed `issued_at`, so rewinding the clock or the high-water mark gains nothing past one window. `enforce_offline_grace` uses the lease decision. Revocation is a signed record that locks until the Portal issues a newer lease; an unsigned refusal never removes a good lease (so a hostile network cannot lock a paying shop).
- **Regression test:** same file (clock-rollback, revocation, expired-lease degrade, grace window, upgrade, replay tests).
- **Retest:** included in the counts above.
- **Residual:** with the clock set back and the network blocked, a till can still run up to one lease window plus grace (at most 17 days with defaults) on the plan it already paid for. Revocation reaches a till only when it next talks to the Portal, so worst case is the same window.

## MBT-035 - crypto.secret on disk, MachineGuid fallback  → Partially fixed
- **Fix:** in lease mode no local secret can mint use; deleting or rebuilding crypto.secret neither grants nor strands a till with a valid lease (tested).
- **Residual:** the file and the derivation still exist because legacy reads need them during the deprecation window. Remove both after the sunset.

## MBT-001 - customers can create, extend and re-activate their own licences  → Partially fixed (code done; needs the RLS migration deployed and the signing key on the Portal)
- **Root cause:** `POST /api/cloud/licenses`, `/renew` and `/unsuspend` accepted any org owner/admin, the till wrote licence rows with the owner's JWT, and Supabase RLS let org admins write `licenses` and `license_activations`.
- **Fix:** create/renew/unsuspend need a trusted `platform_admin` (from Supabase `app_metadata` only) on the Portal (service role); renew days clamped to 1..3650. Shop PCs always activate through the Portal's public activation endpoint and never write licence rows. New `POST /api/public/licenses/lease` (rate-limited) builds leases from server rows only: no seat or unknown key gets 403 with nothing signed, a revoked/suspended/moved seat gets a signed revocation, an expired licence says expired, and a host without the signing key returns 503. `transfer_device` needs the old device to hold an active seat. `/api/cloud/sync/batch` on the Portal checks `org_has_entitlement` (active or trial, in date, and an active seat if the device has any) and returns 403 `not_entitled`. Migration `20261204120000_licence_vendor_only_writes.sql` drops the org-admin write policies and revokes insert/update/delete/truncate on `licenses`, `license_activations` and `license_history` from anon and authenticated.
- **Files:** `backend/cloud/lease_signer.py` (new), `backend/cloud/license_server.py`, `backend/cloud/platform_service.py`, `web/web_routes.py`, `backend/app.py`, `supabase/migrations/20261204120000_licence_vendor_only_writes.sql` (new).
- **Regression test:** `tests/test_authz_hardening_mbt001_licence_issuer.py` (19); `tests/test_authz_hardening_mbt002_cloud_identity.py` updated.
- **Retest:** 19/19 pass; 16 of 19 fail on baseline (org owner got 201 on create and 200 on renew/unsuspend, an unentitled org's sync returned 200, a transfer from a seatless device minted a seat; the lease endpoint did not exist). Owner revoke, real-seat transfer and entitled sync pass on both.
- **Residual:** the migration is not deployed, so the database still allows the old writes until it is. After it is deployed, revoke/suspend/assign from a shop host with the owner's JWT will fail and must go through the Portal. Org admins can still suspend their own licence and then need the vendor to unsuspend. Only `/api/cloud/sync/batch` is entitlement-gated; other `/api/cloud/*` reads are still gated by org membership only. The Portal flow was tested with mocks, not end to end.

## MBT-008 - licence key resets the admin password; managers see the full key  → Fixed (code, regression test added)
- **Root cause:** `reset_admin_via_license_key` reset the admin password for anyone holding the key, and `/api/license/status` and the Portal security-events history returned the raw key.
- **Fix:** the licence-key reset is replaced by an audited refusal (`LICENSE_KEY_RESET_REFUSED`, 410) pointing at the Super Admin PIN reset and Developer Emergency Recovery; the login dialog hides the key mode. The status dict and security-events history return a masked hint (`MBT-••••-9Z9Z`).
- **Files:** `desktop/utils/api_client.py`, `desktop/main.py`, `licensing/license_engine.py`, `web/web_routes.py`.
- **Regression test:** `tests/test_authz_hardening_mbt008_licence_key_reset.py` (5); `tests/test_authz_hardening_mbt024_postgrest_filters.py` updated.
- **Retest:** 5/5 pass; 4 of 5 fail on baseline (the key reset the password; the full key was returned twice). PIN reset passes on both.
- **Residual:** the Portal licence list still shows the full key to org owners and admins of their own org (they need it to activate PCs). Shops that relied on key reset need the PIN or emergency recovery set up first.

---

## Fifth batch: mop-up (2026-12-04)

Same rules: local source only, no push, no PR, no live system, licence, Supabase/Portal or customer data touched, `tools/gen.py` not run. "Fails on baseline" = the changed source files stashed and the new test run against the previous code on this branch.

Full suite: 1211 passed, 73 failed, 3 errors, 6 skipped (`raw/fix5/final5_full.txt`) against 1176 / 74 / 3 / 6 at `fc85bac` (`raw/fix4/final4_full.txt`). 1176 + 34 new tests + 1 flaky test now passing = 1211. Set comparison of failures and errors: **0 new**; the only one gone is `test_emergency_recovery::RecoveryCase::test_sign_and_verify` (the alphabet flake, fixed below). The remaining 73 + 3 are the same pre-existing Windows-only / PyQt widget / legacy-assertion failures as before.

## MBT-029 (tests) - emergency-recovery tests failed at random  → Fixed
- **Root cause:** `ALPHABET` has 32 symbols including `L` (codes use the first 31), but its comment, `test_sign_and_verify` and `emergency_recovery_http_probe.py` said codes never contain `L`, so roughly one run in three failed.
- **Fix:** tests and probe now forbid only `0 O 1 I`, matching the code. Comment corrected with a warning that editing the string changes every code. The alphabet was not changed: the issuer and every shop would have to update together or codes issued during the switch would stop matching.
- **Retest:** 26 back-to-back runs of `tests/test_emergency_recovery.py`, 18/18 each time.

## MBT-032 - login lockout DoS  → Fixed (code, regression test added)
- **Root cause:** the lock applied to every attempt for a username, correct password included. Till: 5 wrong passwords locked it (900 s shipped, 60 s source). Web: failures from many addresses filled the account-wide bucket and locked the owner out from everywhere.
- **Fix:** web and cloud sign-in remember addresses that signed in successfully (30 days, `login_known_sources` in `login_failures.db`); such an address is not refused because of the account-wide bucket alone, and is held to 3 own failures while the account is under attack (`MBT_LOGIN_TRUSTED_MAX_FAILURES`). Unknown addresses and all other buckets are unchanged. Till: progressive backoff 30 s, 60 s ... 15 min (reset by a good sign-in or an hour without locks); the lock still refuses every password so guessing stays bounded; `challenge_recommended` is returned from the second lock in a row as a hook for a CAPTCHA or manager-PIN step.
- **Files:** `backend/login_limiter.py`, `backend/app.py`, `web/web_routes.py`, `desktop/utils/api_client.py`.
- **Regression test:** `tests/test_authz_hardening_mbt032_login_lockout_dos.py` (8).
- **Retest:** 8/8 pass; 5 of 8 fail on baseline (owner locked out from the usual address; fixed 60 s lock with no ladder). `test_login_lockout.py`, MBT-013 tests, session-token and PIN-gate tests unchanged and passing.
- **Residual:** an insider at the till can still keep re-locking an account. Known sources are IPs, so someone sharing the shop's public IP counts as known (3 tries while under attack). No CAPTCHA is wired to the hook yet.

## MBT-021 residual - Dockerfile ran as root  → Partially fixed (whole finding)
- **Fix:** user `mbt` (uid/gid 10001); only `/data` and `/app/config` are owned by it, code stays root-owned. `deploy/docker_entrypoint.py` is the ENTRYPOINT (CMD unchanged): as root it gives the mounted volume to `mbt`, drops root for good and execs gunicorn, refusing to start if the drop fails; as non-root it just runs the command. A bare `USER mbt` was not used because the Fly volume (`fly.toml` `[[mounts]]`) is root-owned and the live Portal would lose write access to its data on the next deploy.
- **Regression test:** `tests/test_authz_hardening_mbt021_container_user.py` (7).
- **Residual:** image not built here (no Docker on the box): smoke-test on a staging Fly app. Scanners that only look for a USER line may still flag it. Python deps still floored, not hash-locked; no CI audit gate.

## MBT-033 UX residual - "needs internet" shown as "License expired"  → Fixed
- **Root cause:** the cashier banner, licence tab and activation screen said "License expired - renew to continue" for every `STATE_EXPIRED`, including a paid-up till whose lease had simply run past grace while offline.
- **Fix:** `license_engine.expired_state_text(status)` / `status_needs_online(status)` decide from the lease decision (or the legacy offline lock) and return either "License expired - renew to continue" or "Offline too long - connect to the internet". Used by `desktop/main.py` (banner + modal), `desktop/tabs/license_tab.py` and `licensing/activation_ui.py`. The write-block message (`LEASE_NEEDS_ONLINE_MESSAGE`) already made the distinction.
- **Regression test:** `tests/test_authz_hardening_mbt033_expired_vs_offline_text.py` (6; all fail on baseline).
- **Residual:** the GUI itself was not exercised (no Windows/PyQt run). The tampered/revoked status-bar strings still contain old mojibake (`Ã¢â‚¬â€`) in `desktop/main.py`; cosmetic, not changed.

## MBT-001 residual - only sync checked entitlement  → still Partially fixed (whole finding)
- **Fix:** shared `_cloud_entitlement_denied(org_id, device_id='')` (Portal host only, platform admins pass, 503 if the check errors). Applied to device approve, seat transfer, remote commands (except revoke/suspend/refresh/force-validate/disable-user/backup/logs/verify) and cloud report upload; sync now uses the helper too.
- **Already gated, left alone:** create/renew/unsuspend (vendor-only), updates publish (platform admin). **Not gated on purpose:** revoke/suspend/deactivate/reject (reduce access), activate/claim/assign/register (needed to become entitled), all GETs.
- **Regression test:** `tests/test_authz_hardening_mbt001_entitlement_gate.py` (6; 2 fail on baseline). Existing MBT-001 tests pass.
- **Residual:** shop hosts (no service role) still rely on RLS, and the vendor-only migration is not deployed. Device ids are still client-asserted (MBT-031).

## MBT-030 - live maintenance scripts  → Fixed (hardening)
- **Fix:** `scripts/_live_guard.py`; 16 service-role / live-write scripts exit 2 unless `MBT_ALLOW_LIVE_SCRIPTS=1` and the target is local/staging, or `MBT_CONFIRM_PRODUCTION=<exact production host>`. `publish_release_3.py` guards `--publish` only, so `--stamp-only` (BUILD.bat) and the release tests still work.
- **Regression test:** `tests/test_authz_hardening_mbt030_live_script_guard.py` (7, includes subprocess runs that must exit 2).
- **Residual:** scripts still in the product repo; anyone who sets both variables can run them; browser-automation scripts against the live site are not guarded. **Release process change:** `publish_release_3.py --publish` now needs `MBT_ALLOW_LIVE_SCRIPTS=1` and `MBT_CONFIRM_PRODUCTION=<Portal Supabase host>`.

