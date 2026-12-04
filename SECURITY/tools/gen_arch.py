import json
routes=json.load(open('raw/routes.json'))
nomark={(tuple(m),p,f,l) for m,p,f,l in json.load(open('raw/routes_no_authz_marker.json'))}
PUBLIC={'/api/auth/login':'PUBLIC by design (rate-limited, MBT-013)','/api/health':'PUBLIC health','/':'PUBLIC SPA','/assets/<path:filename>':'PUBLIC static','/static/<path:filename>':'PUBLIC static','/product-images/<path:filename>':'PUBLIC static','/api/product-images/<path:filename>':'PUBLIC static','/licenses':'PUBLIC SPA','/licenses/':'PUBLIC SPA','/<path:spa_path>':'PUBLIC SPA fallback','/api/platform/spa':'PUBLIC meta','/api/cloud/config':'PUBLIC (returns cloud URL/anon config; anon key is public by design)','/api/cloud/auth/login':'PUBLIC (proxies Supabase auth)','/api/cloud/auth/session':'PUBLIC (token exchange)','/api/cloud/auth/register':'PUBLIC (open sign-up -> feeds MBT-001/003)','/api/cloud/auth/forgot-password':'PUBLIC','/api/cloud/auth/resend-verification':'PUBLIC','/api/cloud/auth/refresh':'PUBLIC (refresh token in body)','/api/cloud/auth/logout':'PUBLIC','/api/cloud/auth/update-password':'PUBLIC (needs recovery token)','/api/cloud/mbt-pos/recovery/lookup':'token via _recovery_developer_call + platform_admin (server app_metadata)','/api/cloud/mbt-pos/recovery/issue':'token via _recovery_developer_call + platform_admin; test-developer bypass MBT-023','/api/auth/recovery/context':'PUBLIC (shop identity facts, MBT-029)','/api/auth/recovery/redeem':'PUBLIC but HMAC code + lockout','/api/public/licenses/activate':'PUBLIC - FLAG MBT-015','/api/cloud/v1/health':'PUBLIC health','/api/version':'PUBLIC','/api/dashboard-version':'PUBLIC','/api/daraja/stk/callback':'PUBLIC (Safaricom) - FLAG MBT-022','/api/<path:path>':'serve_unified_5052.py reverse proxy: forwards every header incl. Authorization to 127.0.0.1:5050 (dev/ops helper)'}
def classify(r):
    p=r['path']; key=(tuple(r['methods']),p,r['file'].split('/')[-1],r['line'])
    if r['auth']=='NONE-DETECTED':
        if p in PUBLIC: return PUBLIC[p]
        if p.startswith('/api/cloud/analytics/'): return 'token_required inside helper `_analytics_detail_response`; org membership + analytics role (via _cloud_user_id -> MBT-002)'
        if p.startswith('/api/cloud/v1/licenses') or p.startswith('/api/cloud/v1/devices'): return 'delegates to cloud_licenses_list / cloud_devices_list (token + org scope)'
        if p.startswith('/api/approvals/'): return 'token in helper `_review_approval`; permission in domain execute_approval'
        if p.startswith('/api/restock-requests/'): return 'token in helper `_action`; `restock.*` permission + shop check in restock_requests._can/_visible'
        if p.startswith('/assets') or p=='/' or p.startswith('/<'): return 'PUBLIC SPA/static'
        return 'NONE-DETECTED - manual review needed'
    if key in nomark:
        if p in ('/api/customers','/api/customers/<int:cid>') : return 'TOKEN-ONLY - FLAG MBT-003 (no role/permission check)'
        if p=='/api/debt/payments': return 'TOKEN-ONLY - FLAG MBT-003 (no role/permission check)'
        if p.startswith('/api/cloud/'): return 'TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False'
        if p.startswith('/api/platform/'): return 'TOKEN-ONLY; platform listings scoped by user'
        if p.startswith('/api/void-requests'): return 'TOKEN + domain-layer permission (backend/void_requests.py via _void_user)'
        if p.startswith('/api/issues/'): return 'TOKEN + domain-layer check (issues service via _user())'
        if p in ('/api/auth/logout','/api/sessions/open'): return 'TOKEN (own session)'
        if p=='/api/products': return 'TOKEN; cost redacted by _redact_cost for non-cost roles'
        if p.startswith('/api/settings') or p=='/api/documents/logo': return 'TOKEN; read of non-secret settings (public_settings)'
        if p=='/api/updates/status': return 'TOKEN; read-only version info'
        return 'TOKEN-ONLY (candidate; manual review)'
    return 'TOKEN + role/permission marker in handler or domain layer'
out=["# MBT POS - Architecture & Attack-Surface Map\n",
"Date: 2026-11-28 (Africa/Nairobi). Scope: STATIC review of the local QA copy `/workspace/mbt-pos-audit/src/mbt-pos` (v3.1.74 bundle `dist-3174` inspected for secrets/versions). No live system (edmus.mugobyte.com), live licence or real customer data was contacted. This document does **not** assert the system is secure.\n",
"## 1. Components\n",
"| # | Component | Tech | Runs where | Holds |\n|---|---|---|---|---|\n"
"| C1 | Main Till (desktop) | PyQt5, in-process `APIClient` domain layer (desktop/utils/api_client.py, security.py) | Shop PC (Windows) | Business rules + role checks; direct SQLite access |\n"
"| C2 | Local DB | SQLite `mbt_pos.db` (WAL), users/roles, sales, stock, audit_log, mpesa_*, approvals | Shop PC data dir | All shop data; password + PIN hashes |\n"
"| C3 | Local Flask API | `backend/app.py` + `web/web_routes.py` blueprint + mpesa_routes, restock_http, issues_routes; JWT HS256 (`sid`,`shop`) and Supabase-JWT second path | Shop PC, binds 127.0.0.1:5050 | Route-level authn; delegates authz to C1 domain layer *or* does raw SQL |\n"
"| C4 | Public exposure | cloudflared tunnel (binary fetched from GitHub), `serve_unified_5052.py` proxy | Shop PC -> Cloudflare | Makes C3 internet-reachable; every request appears as 127.0.0.1 |\n"
"| C5 | Web dashboards | React/Vite: `web/dashboard-ui` (Live Dashboard), `web/mugobyte-platform` (Portal SPA) | Browser; served by C3 | JWT in localStorage |\n"
"| C6 | Licensing | `licensing/license_engine.py`, `license_service.py`, `cloud_onboarding.py`, `license_keygen.py` | Shop PC (+ Portal host for server half) | Local licence store `lc.db`, `crypto.secret` in ProgramData |\n"
"| C7 | Supabase | Postgres+RLS, PostgREST, Storage (backups), RPC `ingest_sync_batch`; tables organizations/org_members/licenses/license_activations/devices/remote_commands/sync_* | Cloud | Tenant data, licence truth (by design), backups |\n"
"| C8 | Portal host | Same Flask code with `service_key` present (`has_service_role()`), public activation endpoint | Vendor | service_role (bypasses RLS) |\n"
"| C9 | Payments | Daraja via separate payment service (`mpesa_service.py`, `daraja_secrets.py` DPAPI) | Shop PC + payment svc | Daraja secrets (DPAPI); STK ledger |\n"
"| C10 | Update/installer | NSIS `installer.nsi`, `backend/updater.py`, SYSTEM scheduled-task `MBT_UpdateHelper.ps1` | Shop PC | Elevated code path |\n"
"| C11 | Cloud backup/sync | `backend/cloud_backup/*` (encryption, restore_manager, sync_manager, device_manager) | Shop PC <-> Supabase | Backups (key derived from ids), device identity |\n",
"\n## 2. Trust boundaries\n",
"```\n[Internet user] --TLS--> [Cloudflare] --tunnel--> [C3 Flask 127.0.0.1:5050] --in-proc--> [C1 domain layer] --> [C2 SQLite]\n      |                                                        |  \\--> [C6 licence engine] --(HTTPS, user JWT/RLS)--> [C7 Supabase]\n      |                                                        \\--> [C9 payment svc] --> Safaricom\n[Browser SPA C5: token in localStorage] <----------------------/\n[Local Windows user (cashier OS acct)] ==direct file access==> [C2 db, lc.db, crypto.secret, .jwt_secret, update job file]\n[Platform user (any sign-up)] --Supabase JWT--> accepted by C3 token_required (no org/shop binding)\n```\n",
"Key boundary weaknesses: (B1) local OS user == data owner (no file-level boundary: MBT-005/011/018); (B2) tunnel collapses all remote clients to 127.0.0.1 (MBT-013/023); (B3) Supabase identity is accepted by every shop API (MBT-003); (B4) shop-side code writes the licence tables with the customer's JWT (MBT-001); (B5) local session -> owner cloud identity (MBT-002).\n",
"\n## 3. Where each security decision is made\n",
"| Decision | UI (PyQt/React) | Flask route | Domain layer (APIClient) | DB | Cloud (RLS/RPC) | Local licence client |\n|---|---|---|---|---|---|---|\n"
"| Who is logged in | form | **JWT decode + web_sessions + shop claim** (backend/app.py:860) | `_check_pw` | users table | Supabase JWT (/auth/v1/user) | - |\n"
"| Role/permission for sensitive action | hides tabs (`_tab_open`) | `@token_required` only on many routes; some checks | **`has_permission` (security.py `_PERMISSIONS`)** in adjust_stock, execute_approval, voids, restock | none | - | - |\n"
"| Tenant / shop isolation | - | `shop` JWT claim vs `shop_instance_id`; `_resolve_request_org_id` | restock `_shop(actor)` | single-tenant file | **RLS** `is_org_member/is_org_admin` | - |\n"
"| Licence valid? | activation wall (UI) | `_block_protected_writes_when_licence_invalid` (backend/app.py ~150) | `_license_write_block` (api_client.py:1260) | - | licences table (writable by org admin!) | **engine state from lc.db** |\n"
"| Licence issuance/extension | - | /api/cloud/licenses[*] | - | - | RLS licenses_admin FOR ALL | local XOR/HMAC token |\n"
"| Money integrity | totals computed client-side | recomputed in routes/domain | domain layer | UNIQUE receipt numbers, few CHECKs | - | - |\n"
"| M-Pesa paid? | prompt UI | /api/mpesa/* (`can_operate/can_override`) | `mpesa_service` (status query) | UNIQUE receipt_code | - | - |\n"
"| Audit | - | `log_action` | `_audit` (fail-open) | insert-only triggers | not synced | - |\n",
"\n## 4. Attacker-manipulable assumptions\n",
"1. The caller's local role is trusted to choose cloud identity (`_cloud_user_id`).\n2. Any valid Supabase session proves enough to call shop-local routes.\n3. `org_id` empty means 'no filter' on service-role queries.\n4. Licence files, `crypto.secret`, `highest_ts_seen`, `revoked` flag are honest because they are encrypted with keys the same user can derive.\n5. `remote_addr` is the real client (it is always loopback behind the tunnel).\n6. Client-supplied `device_id`, `device_aliases`, `email`, `source_version`, `payload_hash`, `plan`, `days` are accepted as truth.\n7. Update hash fetched with the update is trusted as authenticity.\n8. Backup encryption key is secret although derived from ids.\n9. Environment variables (`MBT_TEST_INSTANCE`, `MBT_ALLOW_LOCAL_KEYS`, `MBT_ENV`) are controlled only by the vendor.\n10. Manually typed M-Pesa codes are honest.\n",
"\n## 5. Auth model summary\n",
"- Local login: `POST /api/auth/login` -> bcrypt or salt:sha256 check -> JWT HS256 (secret from `.jwt_secret` auto-created or env), claims `user_id`, `sid`, `shop`; each request re-reads the user and `web_sessions` row. Rate limit 10/300 s per `remote_addr:username` (in-memory).\n- Second path: Supabase JWT validated by calling `/auth/v1/user`; role = `app_metadata.platform_role` or `member`; no org/shop check.\n- Permissions: `desktop/utils/security.py` (`_PERMISSIONS`, `NOT_GRANTABLE`, `has_permission`), `roles.py`, per-user `tab_permissions`. Superadmin PIN (PBKDF2 static salt) gates overrides.\n- Cloud org authz: `platform_service.require_org_access` using the uid from `_cloud_user_id()`.\n",
"\n## 6. Route table (all %d routes found by AST enumeration)\n"%len(routes),
"Columns: *Auth (tool)* = decorator/inner `token_required` detected by `tools/enum_routes.py`; *Role markers* = role/permission tokens found in the handler body; *Classification* = my manual assessment. 'TOKEN-ONLY' means no role/permission check was found in the handler itself (the check may live in a helper - noted where verified). Raw data: `raw/routes.json`, `raw/routes_no_authz_marker.json`.\n",
"| Method | Path | Auth (tool) | Role markers | Classification | Source |\n|---|---|---|---|---|---|\n"]
for r in sorted(routes,key=lambda r:(r['file'],r['line'])):
    rm=', '.join(r['role_markers'][:3]).replace('|','/') or '-'
    out.append(f"| {','.join(r['methods'])} | `{r['path']}` | {r['auth']} | {rm} | {classify(r)} | {r['file']}:{r['line']} |\n")
out.append("""
## 7. Other attack-surface notes

- **Integrity at rest**: audit_log insert-only triggers only (MBT-017); ~61 tables, ~13 FKs, 1 CHECK (MBT-018).
- **Idempotency**: sales have UNIQUE receipt numbers; M-Pesa has `idempotency_key` and unique `receipt_code`; cloud sync has `(org_id, idempotency_key)`; stock movements, debt payments and supplier payments rely on app-level checks (no unique client request id seen) - a replayed POST to /api/debt/payments-style creators (`/api/supplier-payments`, `/api/consumptions`, `/api/finance/expenses`) is *Suspected* double-apply; not exercised.
- **Secrets scan** (raw/gitleaks_*.json, secret_grep_tokens.txt): 66 commits + worktree: 3 distinct hits, all test fixtures (tests/test_cloud_auth_retry_gates.py:171, tests/test_activation_persistence.py:228,327); no Supabase service_role key, Daraja secret, signing key, or default password in source or in dist-3174. Daraja credentials live in a DPAPI blob outside the DB. The public Supabase anon key is expected to be public. `MBT_ENV=production` hard-fail is never set by shipped launchers (MBT-011).
- **Installer** (installer.nsi): InstallDir under Program Files (admin-writable only); licence dir ACL grants BUILTIN\\Users Modify (L146); SYSTEM update helper registered (L152-170); manifest `mbt_pos.manifest` reviewed.
- **Tool deviations**: semgrep `--config auto` refused with metrics off -> explicit rule packs; pip-audit on unpinned requirements is not representative -> also audited the shipped dist-3174 pin list; two semgrep rules timed out on api_client.py (manual review instead).
- **Not done** (out of static scope): dynamic exploitation, live Supabase RLS verification, Windows ACL/registry inspection of a real install, PyQt UI review, fuzzing.
""")
open('00_architecture_attack_surface.md','w').write(''.join(out))
print(len(''.join(out)))
