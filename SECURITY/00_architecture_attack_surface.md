# MBT POS - Architecture & Attack-Surface Map
Date: 2026-11-28 (Africa/Nairobi). Scope: STATIC review of the local QA copy `/workspace/mbt-pos-audit/src/mbt-pos` (v3.1.74 bundle `dist-3174` inspected for secrets/versions). No live system (edmus.mugobyte.com), live licence or real customer data was contacted. This document does **not** assert the system is secure.
## 1. Components
| # | Component | Tech | Runs where | Holds |
|---|---|---|---|---|
| C1 | Main Till (desktop) | PyQt5, in-process `APIClient` domain layer (desktop/utils/api_client.py, security.py) | Shop PC (Windows) | Business rules + role checks; direct SQLite access |
| C2 | Local DB | SQLite `mbt_pos.db` (WAL), users/roles, sales, stock, audit_log, mpesa_*, approvals | Shop PC data dir | All shop data; password + PIN hashes |
| C3 | Local Flask API | `backend/app.py` + `web/web_routes.py` blueprint + mpesa_routes, restock_http, issues_routes; JWT HS256 (`sid`,`shop`) and Supabase-JWT second path | Shop PC, binds 127.0.0.1:5050 | Route-level authn; delegates authz to C1 domain layer *or* does raw SQL |
| C4 | Public exposure | cloudflared tunnel (binary fetched from GitHub), `serve_unified_5052.py` proxy | Shop PC -> Cloudflare | Makes C3 internet-reachable; every request appears as 127.0.0.1 |
| C5 | Web dashboards | React/Vite: `web/dashboard-ui` (Live Dashboard), `web/mugobyte-platform` (Portal SPA) | Browser; served by C3 | JWT in localStorage |
| C6 | Licensing | `licensing/license_engine.py`, `license_service.py`, `cloud_onboarding.py`, `license_keygen.py` | Shop PC (+ Portal host for server half) | Local licence store `lc.db`, `crypto.secret` in ProgramData |
| C7 | Supabase | Postgres+RLS, PostgREST, Storage (backups), RPC `ingest_sync_batch`; tables organizations/org_members/licenses/license_activations/devices/remote_commands/sync_* | Cloud | Tenant data, licence truth (by design), backups |
| C8 | Portal host | Same Flask code with `service_key` present (`has_service_role()`), public activation endpoint | Vendor | service_role (bypasses RLS) |
| C9 | Payments | Daraja via separate payment service (`mpesa_service.py`, `daraja_secrets.py` DPAPI) | Shop PC + payment svc | Daraja secrets (DPAPI); STK ledger |
| C10 | Update/installer | NSIS `installer.nsi`, `backend/updater.py`, SYSTEM scheduled-task `MBT_UpdateHelper.ps1` | Shop PC | Elevated code path |
| C11 | Cloud backup/sync | `backend/cloud_backup/*` (encryption, restore_manager, sync_manager, device_manager) | Shop PC <-> Supabase | Backups (key derived from ids), device identity |

## 2. Trust boundaries
```
[Internet user] --TLS--> [Cloudflare] --tunnel--> [C3 Flask 127.0.0.1:5050] --in-proc--> [C1 domain layer] --> [C2 SQLite]
      |                                                        |  \--> [C6 licence engine] --(HTTPS, user JWT/RLS)--> [C7 Supabase]
      |                                                        \--> [C9 payment svc] --> Safaricom
[Browser SPA C5: token in localStorage] <----------------------/
[Local Windows user (cashier OS acct)] ==direct file access==> [C2 db, lc.db, crypto.secret, .jwt_secret, update job file]
[Platform user (any sign-up)] --Supabase JWT--> accepted by C3 token_required (no org/shop binding)
```
Key boundary weaknesses: (B1) local OS user == data owner (no file-level boundary: MBT-005/011/018); (B2) tunnel collapses all remote clients to 127.0.0.1 (MBT-013/023); (B3) Supabase identity is accepted by every shop API (MBT-003); (B4) shop-side code writes the licence tables with the customer's JWT (MBT-001); (B5) local session -> owner cloud identity (MBT-002).

## 3. Where each security decision is made
| Decision | UI (PyQt/React) | Flask route | Domain layer (APIClient) | DB | Cloud (RLS/RPC) | Local licence client |
|---|---|---|---|---|---|---|
| Who is logged in | form | **JWT decode + web_sessions + shop claim** (backend/app.py:860) | `_check_pw` | users table | Supabase JWT (/auth/v1/user) | - |
| Role/permission for sensitive action | hides tabs (`_tab_open`) | `@token_required` only on many routes; some checks | **`has_permission` (security.py `_PERMISSIONS`)** in adjust_stock, execute_approval, voids, restock | none | - | - |
| Tenant / shop isolation | - | `shop` JWT claim vs `shop_instance_id`; `_resolve_request_org_id` | restock `_shop(actor)` | single-tenant file | **RLS** `is_org_member/is_org_admin` | - |
| Licence valid? | activation wall (UI) | `_block_protected_writes_when_licence_invalid` (backend/app.py ~150) | `_license_write_block` (api_client.py:1260) | - | licences table (writable by org admin!) | **engine state from lc.db** |
| Licence issuance/extension | - | /api/cloud/licenses[*] | - | - | RLS licenses_admin FOR ALL | local XOR/HMAC token |
| Money integrity | totals computed client-side | recomputed in routes/domain | domain layer | UNIQUE receipt numbers, few CHECKs | - | - |
| M-Pesa paid? | prompt UI | /api/mpesa/* (`can_operate/can_override`) | `mpesa_service` (status query) | UNIQUE receipt_code | - | - |
| Audit | - | `log_action` | `_audit` (fail-open) | insert-only triggers | not synced | - |

## 4. Attacker-manipulable assumptions
1. The caller's local role is trusted to choose cloud identity (`_cloud_user_id`).
2. Any valid Supabase session proves enough to call shop-local routes.
3. `org_id` empty means 'no filter' on service-role queries.
4. Licence files, `crypto.secret`, `highest_ts_seen`, `revoked` flag are honest because they are encrypted with keys the same user can derive.
5. `remote_addr` is the real client (it is always loopback behind the tunnel).
6. Client-supplied `device_id`, `device_aliases`, `email`, `source_version`, `payload_hash`, `plan`, `days` are accepted as truth.
7. Update hash fetched with the update is trusted as authenticity.
8. Backup encryption key is secret although derived from ids.
9. Environment variables (`MBT_TEST_INSTANCE`, `MBT_ALLOW_LOCAL_KEYS`, `MBT_ENV`) are controlled only by the vendor.
10. Manually typed M-Pesa codes are honest.

## 5. Auth model summary
- Local login: `POST /api/auth/login` -> bcrypt or salt:sha256 check -> JWT HS256 (secret from `.jwt_secret` auto-created or env), claims `user_id`, `sid`, `shop`; each request re-reads the user and `web_sessions` row. Rate limit 10/300 s per `remote_addr:username` (in-memory).
- Second path: Supabase JWT validated by calling `/auth/v1/user`; role = `app_metadata.platform_role` or `member`; no org/shop check.
- Permissions: `desktop/utils/security.py` (`_PERMISSIONS`, `NOT_GRANTABLE`, `has_permission`), `roles.py`, per-user `tab_permissions`. Superadmin PIN (PBKDF2 static salt) gates overrides.
- Cloud org authz: `platform_service.require_org_access` using the uid from `_cloud_user_id()`.

## 6. Route table (all 307 routes found by AST enumeration)
Columns: *Auth (tool)* = decorator/inner `token_required` detected by `tools/enum_routes.py`; *Role markers* = role/permission tokens found in the handler body; *Classification* = my manual assessment. 'TOKEN-ONLY' means no role/permission check was found in the handler itself (the check may live in a helper - noted where verified). Raw data: `raw/routes.json`, `raw/routes_no_authz_marker.json`.
| Method | Path | Auth (tool) | Role markers | Classification | Source |
|---|---|---|---|---|---|
| POST | `/api/auth/login` | NONE-DETECTED | ['role'] | PUBLIC by design (rate-limited, MBT-013) | backend/app.py:1046 |
| POST | `/api/auth/logout` | decorator:token_required | - | TOKEN (own session) | backend/app.py:1119 |
| GET | `/api/auth/me` | decorator:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1130 |
| GET,PUT | `/api/account/scroll` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1169 |
| POST | `/api/account/password` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1181 |
| POST | `/api/account/pin` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1201 |
| POST | `/api/sessions/open` | decorator:token_required | - | TOKEN (own session) | backend/app.py:1214 |
| GET | `/api/sessions` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1221 |
| POST | `/api/sessions/<sid>/revoke` | decorator:token_required | _role_is( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1231 |
| GET | `/api/till/signins` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1246 |
| POST | `/api/till/signins/<int:session_id>/end` | decorator:token_required | _role_is( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1256 |
| GET | `/api/permission-catalogue` | decorator:token_required | _can(, _shop_can(, get('role') | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1273 |
| GET | `/api/users` | decorator:token_required | _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1282 |
| POST | `/api/users` | decorator:token_required | _role_is( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1294 |
| PUT | `/api/users/<int:uid>` | decorator:token_required | ['role'], _actor_role, _can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1344 |
| DELETE | `/api/users/<int:uid>` | decorator:token_required | _actor_role, _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1452 |
| GET | `/api/products` | decorator:token_required | - | TOKEN; cost redacted by _redact_cost for non-cost roles | backend/app.py:1478 |
| POST | `/api/products` | decorator:token_required | _tab_open, get('role') | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1493 |
| PUT | `/api/products/<int:pid>` | decorator:token_required | _tab_open, get('role') | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1510 |
| GET | `/api/categories` | decorator:token_required | _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1537 |
| POST | `/api/categories` | decorator:token_required | _tab_open | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1546 |
| PUT | `/api/categories/<int:cid>` | decorator:token_required | _tab_open | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1557 |
| DELETE | `/api/categories/<int:cid>` | decorator:token_required | _tab_open | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1568 |
| DELETE | `/api/products/<int:pid>` | decorator:token_required | _tab_open, get('role') | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1581 |
| GET | `/api/sales` | decorator:token_required | _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1627 |
| POST | `/api/sales/void-request` | decorator:token_required | get('role'), has_permission | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1655 |
| POST | `/api/sales/<int:sale_id>/void` | decorator:token_required | get('role'), has_permission | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1655 |
| POST | `/api/sales/<int:sale_id>/void-request` | decorator:token_required | get('role'), has_permission | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1655 |
| POST | `/api/sales/<int:sale_id>/void-now` | decorator:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1695 |
| POST | `/api/sales` | decorator:token_required | _actor_role, _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:1732 |
| GET | `/api/sales/<int:sale_id>` | decorator:token_required | _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2063 |
| GET | `/api/sales/<int:sale_id>/document` | decorator:token_required | _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2113 |
| GET | `/api/sales/<int:sale_id>/document.pdf` | decorator:token_required | _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2133 |
| POST | `/api/sales/<int:sale_id>/document/print` | decorator:token_required | _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2154 |
| POST | `/api/sales/<int:sale_id>/document/kind` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2172 |
| GET | `/api/documents/payment` | decorator:token_required | _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2191 |
| GET | `/api/documents/payment.pdf` | decorator:token_required | _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2203 |
| GET | `/api/documents/logo` | decorator:token_required | - | TOKEN; read of non-secret settings (public_settings) | backend/app.py:2222 |
| GET | `/api/reports/summary` | decorator:token_required | _can(, _shop_can(, get('role') | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2235 |
| GET | `/api/settings` | decorator:token_required | - | TOKEN; read of non-secret settings (public_settings) | backend/app.py:2353 |
| PUT | `/api/settings` | decorator:token_required | _actor_role, _role_is( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2362 |
| GET | `/api/settings/meta` | decorator:token_required | - | TOKEN; read of non-secret settings (public_settings) | backend/app.py:2408 |
| GET | `/api/settings/history` | decorator:token_required | _role_is( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2415 |
| GET | `/api/settings/category-visuals` | decorator:token_required | - | TOKEN; read of non-secret settings (public_settings) | backend/app.py:2428 |
| PUT | `/api/settings/category-visuals` | decorator:token_required | _role_is( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2435 |
| POST | `/api/settings/device-commands` | decorator:token_required | _role_is( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2449 |
| GET | `/api/settings/device-commands/<int:command_id>` | decorator:token_required | - | TOKEN; read of non-secret settings (public_settings) | backend/app.py:2464 |
| GET | `/api/audit` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2513 |
| GET | `/api/audit/export` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2528 |
| GET | `/api/audit/<int:event_id>` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2565 |
| GET | `/api/sync/pending` | decorator:token_required | _role_is( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2631 |
| POST | `/api/sync/mark-sent` | decorator:token_required | _role_is( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2641 |
| GET | `/api/notes` | decorator:token_required | _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2658 |
| POST | `/api/notes` | decorator:token_required | _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2676 |
| PUT | `/api/notes/<int:nid>` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2699 |
| DELETE | `/api/notes/<int:nid>` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2724 |
| GET | `/api/backdate-requests` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2763 |
| POST | `/api/backdate-requests` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2777 |
| GET | `/api/backdate-requests/<int:request_id>` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2784 |
| PUT | `/api/backdate-requests/<int:request_id>` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2791 |
| POST | `/api/backdate-requests/<int:request_id>/submit` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2798 |
| POST | `/api/backdate-requests/<int:request_id>/withdraw` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2805 |
| POST | `/api/backdate-requests/<int:request_id>/return` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2812 |
| POST | `/api/backdate-requests/<int:request_id>/reject` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2819 |
| POST | `/api/backdate-requests/<int:request_id>/approve` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2826 |
| POST | `/api/backdate-requests/bulk-approve` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2833 |
| POST | `/api/backdate-requests/<int:request_id>/disapprove` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2840 |
| POST | `/api/dated-actions/<int:request_id>/approve` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2865 |
| POST | `/api/dated-actions/<int:request_id>/reject` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2872 |
| POST | `/api/dated-actions/<int:request_id>/cancel` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2879 |
| GET | `/api/requests-centre` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2893 |
| GET | `/api/requests-centre/<source>/<int:source_id>` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2906 |
| GET | `/api/cost-reconciliation` | decorator:token_required | _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2914 |
| POST | `/api/cost-reconciliation` | decorator:token_required | _can(, _shop_can( | TOKEN + role/permission marker in handler or domain layer | backend/app.py:2925 |
| GET | `/api/health` | NONE-DETECTED | - | PUBLIC health | backend/app.py:2951 |
| GET | `/api/issues/rules` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/issues_routes.py:26 |
| POST | `/api/issues/rules/<code>` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/issues_routes.py:46 |
| POST | `/api/issues/scan` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/issues_routes.py:68 |
| GET | `/api/issues` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/issues_routes.py:86 |
| GET | `/api/issues/summary` | inner:token_required | - | TOKEN + domain-layer check (issues service via _user()) | backend/issues_routes.py:109 |
| GET | `/api/issues/<int:issue_id>/events` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/issues_routes.py:125 |
| POST | `/api/issues/<int:issue_id>/dismiss` | inner:token_required | - | TOKEN + domain-layer check (issues service via _user()) | backend/issues_routes.py:142 |
| POST | `/api/issues/<int:issue_id>/snooze` | inner:token_required | - | TOKEN + domain-layer check (issues service via _user()) | backend/issues_routes.py:158 |
| POST | `/api/daraja/stk/callback` | NONE-DETECTED | - | PUBLIC (Safaricom) - FLAG MBT-022 | backend/mpesa_routes.py:51 |
| GET | `/api/mpesa/diagnostics` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:71 |
| GET | `/api/mpesa/summary` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:78 |
| GET | `/api/mpesa/profiles` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:85 |
| POST | `/api/mpesa/profiles` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:92 |
| POST | `/api/mpesa/profiles/<profile_id>/activate` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:100 |
| POST | `/api/mpesa/profiles/<profile_id>/deactivate` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:113 |
| POST | `/api/mpesa/profiles/<profile_id>/authenticate` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:120 |
| PUT | `/api/mpesa/service-token` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:127 |
| POST | `/api/mpesa/stk` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:138 |
| POST | `/api/mpesa/payments/<payment_id>/poll` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:154 |
| POST | `/api/mpesa/payments/<payment_id>/release` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:161 |
| GET | `/api/mpesa/payments` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:169 |
| GET | `/api/mpesa/incoming` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:182 |
| POST | `/api/mpesa/incoming` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:189 |
| POST | `/api/mpesa/incoming/<incoming_id>/match` | decorator:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/mpesa_routes.py:196 |
| GET,POST | `/api/restock-requests` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/restock_http.py:33 |
| GET | `/api/restock-requests/suggestions` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/restock_http.py:53 |
| GET | `/api/restock-requests/buyers` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/restock_http.py:68 |
| GET | `/api/restock-requests/products` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/restock_http.py:83 |
| GET,PUT | `/api/restock-requests/<int:request_id>` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/restock_http.py:98 |
| POST | `/api/restock-requests/<int:request_id>/lines` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/restock_http.py:118 |
| PUT,DELETE | `/api/restock-requests/<int:request_id>/lines/<int:line_id>` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/restock_http.py:133 |
| POST | `/api/restock-requests/<int:request_id>/submit` | NONE-DETECTED | - | token in helper `_action`; `restock.*` permission + shop check in restock_requests._can/_visible | backend/restock_http.py:173 |
| POST | `/api/restock-requests/<int:request_id>/return-to-draft` | NONE-DETECTED | - | token in helper `_action`; `restock.*` permission + shop check in restock_requests._can/_visible | backend/restock_http.py:177 |
| POST | `/api/restock-requests/<int:request_id>/assign` | NONE-DETECTED | - | token in helper `_action`; `restock.*` permission + shop check in restock_requests._can/_visible | backend/restock_http.py:181 |
| POST | `/api/restock-requests/<int:request_id>/purchase` | NONE-DETECTED | - | token in helper `_action`; `restock.*` permission + shop check in restock_requests._can/_visible | backend/restock_http.py:185 |
| POST | `/api/restock-requests/<int:request_id>/link-receipt` | NONE-DETECTED | - | token in helper `_action`; `restock.*` permission + shop check in restock_requests._can/_visible | backend/restock_http.py:189 |
| POST | `/api/restock-requests/<int:request_id>/receive` | inner:token_required | has_permission | TOKEN + role/permission marker in handler or domain layer | backend/restock_http.py:193 |
| POST | `/api/restock-requests/<int:request_id>/cancel` | NONE-DETECTED | - | token in helper `_action`; `restock.*` permission + shop check in restock_requests._can/_visible | backend/restock_http.py:244 |
| POST | `/api/restock-requests/<int:request_id>/archive` | NONE-DETECTED | - | token in helper `_action`; `restock.*` permission + shop check in restock_requests._can/_visible | backend/restock_http.py:248 |
| POST | `/api/restock-requests/<int:request_id>/reopen` | NONE-DETECTED | - | token in helper `_action`; `restock.*` permission + shop check in restock_requests._can/_visible | backend/restock_http.py:252 |
| POST | `/api/restock-requests/<int:request_id>/duplicate` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/restock_http.py:256 |
| POST | `/api/restock-requests/<int:request_id>/complete` | NONE-DETECTED | - | token in helper `_action`; `restock.*` permission + shop check in restock_requests._can/_visible | backend/restock_http.py:271 |
| GET,POST | `/api/restock-requests/<int:request_id>/document` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | backend/restock_http.py:275 |
| GET,POST,PUT,DELETE,OPTIONS,PATCH | `/api/<path:path>` | NONE-DETECTED | - | serve_unified_5052.py reverse proxy: forwards every header incl. Authorization to 127.0.0.1:5050 (dev/ops helper) | serve_unified_5052.py:13 |
| GET | `/assets/<path:filename>` | NONE-DETECTED | - | PUBLIC static | serve_unified_5052.py:32 |
| GET | `/` | NONE-DETECTED | - | PUBLIC SPA | serve_unified_5052.py:37 |
| GET | `/<path:path>` | NONE-DETECTED | - | PUBLIC SPA/static | serve_unified_5052.py:37 |
| GET | `/` | NONE-DETECTED | - | PUBLIC SPA | web/web_routes.py:103 |
| GET | `/assets/<path:filename>` | NONE-DETECTED | - | PUBLIC static | web/web_routes.py:116 |
| GET | `/static/<path:filename>` | NONE-DETECTED | - | PUBLIC static | web/web_routes.py:127 |
| GET | `/product-images/<path:filename>` | NONE-DETECTED | - | PUBLIC static | web/web_routes.py:140 |
| GET | `/api/product-images/<path:filename>` | NONE-DETECTED | - | PUBLIC static | web/web_routes.py:140 |
| GET | `/licenses` | NONE-DETECTED | - | PUBLIC SPA | web/web_routes.py:160 |
| GET | `/licenses/` | NONE-DETECTED | - | PUBLIC SPA | web/web_routes.py:160 |
| GET | `/<path:spa_path>` | NONE-DETECTED | - | PUBLIC SPA fallback | web/web_routes.py:166 |
| GET | `/api/platform/spa` | NONE-DETECTED | - | PUBLIC meta | web/web_routes.py:451 |
| GET | `/api/platform/organizations` | inner:token_required | - | TOKEN-ONLY; platform listings scoped by user | web/web_routes.py:463 |
| GET | `/api/platform/applications` | inner:token_required | - | TOKEN-ONLY; platform listings scoped by user | web/web_routes.py:472 |
| GET | `/api/platform/marketplace` | inner:token_required | - | TOKEN-ONLY; platform listings scoped by user | web/web_routes.py:481 |
| GET | `/api/cloud/config` | NONE-DETECTED | - | PUBLIC (returns cloud URL/anon config; anon key is public by design) | web/web_routes.py:507 |
| POST | `/api/cloud/auth/login` | NONE-DETECTED | - | PUBLIC (proxies Supabase auth) | web/web_routes.py:516 |
| POST | `/api/cloud/auth/session` | NONE-DETECTED | - | PUBLIC (token exchange) | web/web_routes.py:570 |
| POST | `/api/cloud/auth/register` | NONE-DETECTED | - | PUBLIC (open sign-up -> feeds MBT-001/003) | web/web_routes.py:602 |
| POST | `/api/cloud/auth/forgot-password` | NONE-DETECTED | - | PUBLIC | web/web_routes.py:624 |
| GET | `/api/cloud/mbt-pos/recovery/lookup` | NONE-DETECTED | - | token via _recovery_developer_call + platform_admin (server app_metadata) | web/web_routes.py:688 |
| POST | `/api/cloud/mbt-pos/recovery/issue` | NONE-DETECTED | - | token via _recovery_developer_call + platform_admin; test-developer bypass MBT-023 | web/web_routes.py:708 |
| GET | `/api/auth/recovery/context` | NONE-DETECTED | - | PUBLIC (shop identity facts, MBT-029) | web/web_routes.py:766 |
| POST | `/api/auth/recovery/redeem` | NONE-DETECTED | - | PUBLIC but HMAC code + lockout | web/web_routes.py:777 |
| POST | `/api/cloud/auth/resend-verification` | NONE-DETECTED | - | PUBLIC | web/web_routes.py:800 |
| POST | `/api/cloud/auth/refresh` | NONE-DETECTED | - | PUBLIC (refresh token in body) | web/web_routes.py:826 |
| GET | `/api/cloud/auth/me` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:863 |
| POST | `/api/cloud/auth/logout` | NONE-DETECTED | - | PUBLIC | web/web_routes.py:887 |
| POST | `/api/cloud/auth/update-password` | NONE-DETECTED | - | PUBLIC (needs recovery token) | web/web_routes.py:894 |
| GET | `/api/cloud/licenses` | inner:token_required | _is_platform_admin | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1071 |
| POST | `/api/cloud/licenses` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1090 |
| POST | `/api/cloud/licenses/activate` | inner:token_required | _is_platform_admin | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:1127 |
| POST | `/api/public/licenses/activate` | NONE-DETECTED | - | PUBLIC - FLAG MBT-015 | web/web_routes.py:1217 |
| POST | `/api/cloud/licenses/<license_id>/assign` | inner:token_required | _is_platform_admin | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:1283 |
| POST | `/api/cloud/licenses/claim` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1324 |
| GET | `/api/cloud/devices` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1366 |
| POST | `/api/cloud/devices/register` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:1383 |
| POST | `/api/cloud/devices/<device_id>/approve` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1437 |
| POST | `/api/cloud/devices/<device_id>/reject` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1461 |
| POST | `/api/cloud/devices/<device_id>/rename` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1485 |
| POST | `/api/cloud/devices/<device_id>/deactivate` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1508 |
| GET | `/api/cloud/devices/events` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1531 |
| POST | `/api/cloud/sync/batch` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1549 |
| POST | `/api/cloud/bootstrap` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1582 |
| POST | `/api/cloud/licenses/<license_id>/revoke` | inner:token_required | _authorize_license | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1617 |
| POST | `/api/cloud/licenses/<license_id>/suspend` | inner:token_required | _authorize_license | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1632 |
| POST | `/api/cloud/licenses/<license_id>/unsuspend` | inner:token_required | _authorize_license | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1647 |
| POST | `/api/cloud/licenses/<license_id>/renew` | inner:token_required | _authorize_license | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1662 |
| POST | `/api/cloud/licenses/<license_id>/force-validate` | inner:token_required | _authorize_license | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1679 |
| POST | `/api/cloud/licenses/<license_id>/transfer` | inner:token_required | _authorize_license | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1694 |
| GET | `/api/cloud/licenses/<license_id>/history` | inner:token_required | _authorize_license | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1714 |
| POST | `/api/cloud/commands` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1728 |
| GET | `/api/cloud/security-events` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1752 |
| GET | `/api/cloud/updates` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1783 |
| POST | `/api/cloud/updates` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:1816 |
| GET | `/api/cloud/reports` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1848 |
| POST | `/api/cloud/reports` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:1868 |
| GET | `/api/cloud/analytics/overview` | inner:token_required | _analytics_authorize | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1965 |
| GET | `/api/cloud/analytics/finance` | inner:token_required | _analytics_authorize | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:1991 |
| GET | `/api/cloud/analytics/sales` | inner:token_required | _analytics_authorize | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:2016 |
| GET | `/api/cloud/analytics/sales/<device_id>/<source_id>` | inner:token_required | _analytics_authorize | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:2055 |
| GET | `/api/cloud/analytics/debts` | inner:token_required | _analytics_authorize | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:2080 |
| GET | `/api/cloud/analytics/debt-payments` | inner:token_required | _analytics_authorize | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:2115 |
| GET | `/api/cloud/analytics/inventory` | inner:token_required | _analytics_authorize | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:2151 |
| GET | `/api/cloud/analytics/filters` | inner:token_required | _analytics_authorize | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:2182 |
| GET | `/api/cloud/analytics/export` | inner:token_required | _analytics_authorize | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:2198 |
| GET | `/api/cloud/analytics/debt-ageing` | NONE-DETECTED | - | token_required inside helper `_analytics_detail_response`; org membership + analytics role (via _cloud_user_id -> MBT-002) | web/web_routes.py:2288 |
| GET | `/api/cloud/analytics/debts/<device_id>/<source_id>` | NONE-DETECTED | - | token_required inside helper `_analytics_detail_response`; org membership + analytics role (via _cloud_user_id -> MBT-002) | web/web_routes.py:2294 |
| GET | `/api/cloud/analytics/debt-payments/<device_id>/<source_id>` | NONE-DETECTED | - | token_required inside helper `_analytics_detail_response`; org membership + analytics role (via _cloud_user_id -> MBT-002) | web/web_routes.py:2302 |
| GET | `/api/cloud/analytics/products/<device_id>/<source_id>` | NONE-DETECTED | - | token_required inside helper `_analytics_detail_response`; org membership + analytics role (via _cloud_user_id -> MBT-002) | web/web_routes.py:2310 |
| GET | `/api/cloud/analytics/suppliers` | NONE-DETECTED | - | token_required inside helper `_analytics_detail_response`; org membership + analytics role (via _cloud_user_id -> MBT-002) | web/web_routes.py:2318 |
| GET | `/api/cloud/analytics/activity` | NONE-DETECTED | - | token_required inside helper `_analytics_detail_response`; org membership + analytics role (via _cloud_user_id -> MBT-002) | web/web_routes.py:2324 |
| POST | `/api/cloud/analytics/custom-report` | inner:token_required | _require_, get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:2330 |
| GET | `/api/cloud/v1/health` | NONE-DETECTED | - | PUBLIC health | web/web_routes.py:2447 |
| GET | `/api/cloud/v1/licenses` | NONE-DETECTED | - | delegates to cloud_licenses_list / cloud_devices_list (token + org scope) | web/web_routes.py:2470 |
| GET | `/api/cloud/v1/devices` | NONE-DETECTED | - | delegates to cloud_licenses_list / cloud_devices_list (token + org scope) | web/web_routes.py:2475 |
| GET | `/api/cloud/v1/notifications` | inner:token_required | - | TOKEN + org check via _resolve_request_org_id/_authorize_license (identity = _cloud_user_id -> MBT-002); not admin-gated where admin=False | web/web_routes.py:2480 |
| GET | `/api/customers` | inner:token_required | _can(, _user_can( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:2817 |
| POST | `/api/customers` | inner:token_required | - | TOKEN-ONLY - FLAG MBT-003 (no role/permission check) | web/web_routes.py:2860 |
| PUT | `/api/customers/<int:cid>` | inner:token_required | - | TOKEN-ONLY - FLAG MBT-003 (no role/permission check) | web/web_routes.py:2885 |
| GET | `/api/debt/summary` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:2924 |
| GET | `/api/debt/invoices` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:2963 |
| POST | `/api/debt/invoices` | inner:token_required | _perm(, get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:2997 |
| POST | `/api/debt/invoices/<int:inv_id>/pay` | inner:token_required | _perm(, get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3018 |
| POST | `/api/debt/customers/<int:customer_id>/preview` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3067 |
| POST | `/api/debt/customers/<int:customer_id>/collect` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3088 |
| POST | `/api/debt/collections/<int:collection_id>/reverse` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3112 |
| GET | `/api/debt/customers/<int:customer_id>/statement` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3129 |
| GET | `/api/debt/payments` | inner:token_required | - | TOKEN-ONLY - FLAG MBT-003 (no role/permission check) | web/web_routes.py:3143 |
| GET | `/api/cloud/analytics/stock-receipts` | inner:token_required | _analytics_authorize | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3291 |
| GET | `/api/stock-receipts` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3322 |
| GET | `/api/departments` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3353 |
| POST | `/api/departments` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3366 |
| GET | `/api/products/<int:product_id>/cost-quote` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3381 |
| GET | `/api/consumptions` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3400 |
| POST | `/api/consumptions` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3421 |
| PUT | `/api/consumptions/<int:cid>` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3436 |
| GET | `/api/consumptions/<int:cid>` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3451 |
| POST | `/api/consumptions/<int:cid>/void` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3467 |
| POST | `/api/consumptions/<int:cid>/void-request` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3482 |
| GET | `/api/consumptions/report` | inner:token_required | has_permission | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3512 |
| GET,POST | `/api/consumptions/report/export` | inner:token_required | has_permission | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3536 |
| GET | `/api/inventory-valuation` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3588 |
| GET | `/api/products/<int:pid>/history` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3602 |
| GET | `/api/products/<int:pid>/sell-quote` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3615 |
| POST | `/api/products/<int:pid>/batch-allocation` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3636 |
| POST | `/api/security/superadmin-pin` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3657 |
| POST | `/api/security/authorise` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3673 |
| GET | `/api/requests-centre/pending-count` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3697 |
| GET | `/api/batches` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3708 |
| POST | `/api/cost-layers/<int:layer_id>/sell-price` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3722 |
| POST | `/api/products/<int:pid>/adjust` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3743 |
| GET | `/api/suppliers` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3785 |
| POST | `/api/suppliers` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3799 |
| PUT | `/api/suppliers/<int:sid>` | inner:token_required | get('role'), has_permission | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3831 |
| POST | `/api/products/<int:pid>/receive` | inner:token_required | get('role'), has_permission | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3859 |
| POST | `/api/sales/<int:sale_id>/return` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3907 |
| GET | `/api/debts/<int:invoice_id>/resolution` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3942 |
| POST | `/api/debts/<int:invoice_id>/cancel-sale` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3962 |
| POST | `/api/debt-payments/<int:payment_id>/reverse` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:3993 |
| POST | `/api/debt-payments/<int:payment_id>/reallocate` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4019 |
| POST | `/api/debts/<int:invoice_id>/write-off` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4045 |
| POST | `/api/stock-receipts` | inner:token_required | get('role'), has_permission | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4074 |
| POST | `/api/stock-receipts/<int:rid>/reverse` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4116 |
| POST | `/api/stock-receipts/<int:rid>/lines/<int:pid>` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4137 |
| GET | `/api/stock-receipts/<int:rid>/document` | inner:token_required | _can(, _user_can(, sees_product_cost | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4158 |
| GET | `/api/stock-receipts/<int:rid>` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4184 |
| GET | `/api/supplier-payables` | inner:token_required | has_permission | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4198 |
| POST | `/api/supplier-payments` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4217 |
| GET | `/api/suppliers/<int:sid>/statement` | inner:token_required | has_permission | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4246 |
| POST | `/api/stock-receipts/<int:rid>/backdate` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4264 |
| POST | `/api/stock-receipts/<int:rid>/header` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4281 |
| POST | `/api/stock-receipts/<int:rid>/requests` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4301 |
| GET | `/api/supplier-delivery-requests` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4319 |
| POST | `/api/supplier-delivery-requests/<int:request_id>` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4331 |
| POST | `/api/stock-receipts/<int:rid>/lines/<int:pid>/return` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4349 |
| GET | `/api/receipts` | inner:token_required | _can(, _receipts_tab_allowed, _user_can( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4387 |
| GET | `/api/receipts/<kind>/<int:record_id>` | inner:token_required | _can(, _receipts_tab_allowed, _user_can( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4426 |
| POST | `/api/receipts/<kind>/<int:record_id>/restore` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4459 |
| POST | `/api/products/<int:pid>/image` | inner:token_required | get('role'), has_permission | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4495 |
| DELETE | `/api/products/<int:pid>/image` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4524 |
| GET,POST | `/api/stock-adjustment-requests` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4543 |
| GET,POST | `/api/stocktakes` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4568 |
| GET | `/api/stocktakes/<int:stocktake_id>` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4586 |
| POST | `/api/stocktakes/<int:stocktake_id>/counts` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4599 |
| POST | `/api/stocktakes/<int:stocktake_id>/apply` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4615 |
| GET | `/api/sync/status` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4632 |
| POST | `/api/stock-adjustment-requests/<int:request_id>/review` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4643 |
| GET | `/api/reports/html` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:4667 |
| GET | `/api/version` | NONE-DETECTED | - | PUBLIC | web/web_routes.py:5195 |
| GET | `/api/dashboard-version` | NONE-DETECTED | - | PUBLIC | web/web_routes.py:5200 |
| GET | `/api/updates/status` | inner:token_required | - | TOKEN; read-only version info | web/web_routes.py:5206 |
| GET | `/api/void-requests` | inner:token_required | - | TOKEN + domain-layer permission (backend/void_requests.py via _void_user) | web/web_routes.py:5259 |
| GET | `/api/void-requests/<int:request_id>` | inner:token_required | - | TOKEN + domain-layer permission (backend/void_requests.py via _void_user) | web/web_routes.py:5273 |
| PUT | `/api/void-requests/<int:request_id>` | inner:token_required | - | TOKEN + domain-layer permission (backend/void_requests.py via _void_user) | web/web_routes.py:5287 |
| POST | `/api/void-requests/<int:request_id>/resubmit` | inner:token_required | - | TOKEN + domain-layer permission (backend/void_requests.py via _void_user) | web/web_routes.py:5306 |
| POST | `/api/void-requests/<int:request_id>/return` | inner:token_required | - | TOKEN + domain-layer permission (backend/void_requests.py via _void_user) | web/web_routes.py:5324 |
| GET | `/api/command-center/summary` | inner:token_required | _can(, _perm(, _user_can( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:5343 |
| GET | `/api/approvals` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:5518 |
| POST | `/api/approvals` | inner:token_required | _perm(, get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:5548 |
| POST | `/api/approvals/<int:aid>/approve` | NONE-DETECTED | - | token in helper `_review_approval`; permission in domain execute_approval | web/web_routes.py:5641 |
| POST | `/api/approvals/<int:aid>/reject` | NONE-DETECTED | - | token in helper `_review_approval`; permission in domain execute_approval | web/web_routes.py:5646 |
| POST | `/api/approvals/<int:aid>/escalate` | NONE-DETECTED | - | token in helper `_review_approval`; permission in domain execute_approval | web/web_routes.py:5651 |
| GET | `/api/notifications` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:5656 |
| POST | `/api/notifications/<int:nid>/read` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:5678 |
| POST | `/api/notifications/read-all` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:5693 |
| GET | `/api/health/detail` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:5708 |
| GET | `/api/live` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:5984 |
| GET | `/api/backup/status` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:6068 |
| POST | `/api/backup/run` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:6102 |
| GET | `/api/branches` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:6177 |
| POST | `/api/branches/<int:bid>/select` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:6209 |
| GET | `/api/ai/insights` | inner:token_required | _can(, _perm(, _user_can( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:6230 |
| POST | `/api/ai/chat` | inner:token_required | _can(, _perm(, _user_can( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:6310 |
| GET | `/api/reports/data` | inner:token_required | _perm( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:6765 |
| GET,POST | `/api/reports/export` | inner:token_required | _can(, _perm(, _user_can( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:6786 |
| GET | `/api/search` | inner:token_required | ['role'], _can(, _user_can( | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:7066 |
| GET | `/api/license/status` | inner:token_required | _can_view_license_details, _perm(, get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:7179 |
| GET | `/api/finance/summary` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:7238 |
| GET,POST | `/api/finance/expenses` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:7257 |
| POST | `/api/finance/expenses/<int:expense_id>/reverse` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:7274 |
| POST | `/api/finance/transfers` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:7289 |
| GET,POST | `/api/finance/journals` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:7301 |
| GET | `/api/finance/reports/trial-balance` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:7318 |
| GET | `/api/finance/reports/pnl` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:7331 |
| POST | `/api/print/direct` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:7355 |
| GET | `/api/print/pdf` | inner:token_required | - | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:7382 |
| GET | `/api/print/status` | inner:token_required | get('role') | TOKEN + role/permission marker in handler or domain layer | web/web_routes.py:7417 |

## 7. Other attack-surface notes

- **Integrity at rest**: audit_log insert-only triggers only (MBT-017); ~61 tables, ~13 FKs, 1 CHECK (MBT-018).
- **Idempotency**: sales have UNIQUE receipt numbers; M-Pesa has `idempotency_key` and unique `receipt_code`; cloud sync has `(org_id, idempotency_key)`; stock movements, debt payments and supplier payments rely on app-level checks (no unique client request id seen) - a replayed POST to /api/debt/payments-style creators (`/api/supplier-payments`, `/api/consumptions`, `/api/finance/expenses`) is *Suspected* double-apply; not exercised.
- **Secrets scan** (raw/gitleaks_*.json, secret_grep_tokens.txt): 66 commits + worktree: 3 distinct hits, all test fixtures (tests/test_cloud_auth_retry_gates.py:171, tests/test_activation_persistence.py:228,327); no Supabase service_role key, Daraja secret, signing key, or default password in source or in dist-3174. Daraja credentials live in a DPAPI blob outside the DB. The public Supabase anon key is expected to be public. `MBT_ENV=production` hard-fail is never set by shipped launchers (MBT-011).
- **Installer** (installer.nsi): InstallDir under Program Files (admin-writable only); licence dir ACL grants BUILTIN\Users Modify (L146); SYSTEM update helper registered (L152-170); manifest `mbt_pos.manifest` reviewed.
- **Tool deviations**: semgrep `--config auto` refused with metrics off -> explicit rule packs; pip-audit on unpinned requirements is not representative -> also audited the shipped dist-3174 pin list; two semgrep rules timed out on api_client.py (manual review instead).
- **Not done** (out of static scope): dynamic exploitation, live Supabase RLS verification, Windows ACL/registry inspection of a real install, PyQt UI review, fuzzing.
