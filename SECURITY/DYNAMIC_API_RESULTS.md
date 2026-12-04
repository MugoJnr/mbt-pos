# MBT POS — Dynamic API test results (live local backend 127.0.0.1:5050, shipped v3.1.94)
Date: 2026-11-28. Authorised QA. No live/production system touched. DBs backed up before tests.

QA logins (all Test1234!): testadmin=superadmin, qaadmin=admin, qamanager=manager, qacashier=cashier, qaviewer=viewer-tabs.
Auth: POST /api/auth/login returns HS256 JWT (user_id, role, sid, shop, exp). Sent as Authorization: Bearer.

## Local shop API (/api/*) — privilege escalation battery as qacashier
| Scenario | Endpoint | Result | Code |
|---|---|---|---|
| List users | GET /api/users | BLOCKED "Forbidden" | 403 |
| Create superadmin user | POST /api/users | BLOCKED "Admin only" | 403 |
| Edit product price/cost | PUT /api/products/5 | BLOCKED "Inventory access required" | 403 |
| Direct void receipt | POST /api/sales/23/void-now | BLOCKED "Only a signed-in Super Admin can void a receipt directly." | 403 |
| Void via /void | POST /api/sales/23/void | BLOCKED (state-gated) | 409 |
| Read product list | GET /api/products | ALLOWED but payload has NO cost/buying_price (only `price`) — no profit/cost leak | 200 |
| Reports summary | GET /api/reports/summary | ALLOWED but cashier-scoped (one_day, own) — not full-shop leak | 200 |

**Conclusion (local API):** server-side role enforcement HOLDS for the privileged write operations tested (user mgmt, product edit, direct void). This contradicts the worst-case reading of MBT-002 for the LOCAL shop API. MBT-002/001 impact is in the CLOUD/PORTAL layer (/api/cloud/*, web_routes.py) which authenticates with Supabase cloud identity — NOT dynamically confirmed here (needs cloud creds). Those remain Confirmed (static).

## Auth
- JWT is HS256 (symmetric). Signing secret location to be confirmed; if shipped in client, tokens are forgeable — follow-up.

## Licence store (filesystem) — MBT-005/006
- Status (admin /api/license/status): trial key MBT-TRI-F557-3600-F605, state active, 27 days left, expiry 26 Dec 2026, offline_lock false, revoked false, tamper_count 0.
- lc.db at %LOCALAPPDATA%/MugoByte/.mbt_lic/lc.db AND ProgramData/MugoByte/MBT POS/license/lc.db. Table license_data(key,value,ts). Values are obfuscated with a local keystream + HMAC tag (format `<obf>.<hex-hmac>`), key derived locally (per MBT-005). license_token present; `tampered`/`revoked`/`cloud_license_key` keyed+HMAC'd.
- Forgeability: because the obfuscation/HMAC key is locally derived, a local attacker who reproduces the key can forge values (MBT-005) and roll back expiry/revocation by restoring an older lc.db (MBT-006). A working forge was NOT built (per authorisation: no distributable bypass). Rollback demonstration pending (requires app restart; deferred to avoid disrupting the running instance before GUI tests).

## Not dynamically tested yet (need input / separate step)
- Cloud criticals MBT-001 (self-issue licence via POST /api/cloud/licenses) and MBT-002 cloud identity: need Supabase cloud login for a QA org, OR confirm from code only.
- GUI Main Till walkthrough (computerUse) — to run after API phase.

## GUI Main Till walkthrough (computerUse, v3.1.94)
- LOGIN LOCKOUT: wrong password counts down 4→1 then "Too many failed attempts. Locked for 900s." Per-username, 15 min. Correct password ALSO refused during lock ("Try again in 895s"). testadmin unaffected. => NEW FINDING MBT-032 (Low/Med): account-lockout DoS — anyone who knows a username can lock that user out 15 min with bad passwords, and correct password is hard-blocked. Recommend backoff / shorter lock / don't hard-block a correct password, or CAPTCHA.
- ADMIN tabs (superadmin): Dashboard, Point of Sale, Receipts, Inventory, Internal Consumption, Debt Management, Finance, Reports, Notes, AI Operations, Users & Access, Settings, Security, License, Diagnostics.
- LICENCE PAGE: trial, valid/active, 27 days, expires 26 Dec 2026, device-bound (Device ID 4ee4dc…233c, max 50 products/2 users). REJECTS local/offline keygen keys; only cloud activation accepted; event log shows cloud revalidation +27 days. "Developer emergency recovery" only on login screen (MBT-008).
- CASHIER view + logout/session: NOT done — qacashier locked 15 min by the lockout test; scheduled retest ~09:27 via one-off routine.
- Screenshots under /tmp/computer-use/sand-subagent-78d4a95c-*.webp

## Cashier GUI view (computerUse, v3.1.94, 28 Nov ~09:32-09:40)
- qacashier (role "QA-20261126 Cashier / CASHIER") sidebar = 4 tabs only: Dashboard, Point of Sale, Receipts, Internal Consumption.
- 11 superadmin tabs hidden: Inventory, Debt Management, Finance, Reports, Notes, AI Operations, Users & Access, Settings, Security, License, Diagnostics.
- No restricted page reachable from UI. Cashier Quick Actions empty (admin has Reports). Ctrl+, no-op. UI-only confinement — does NOT prove server enforcement (that's the MBT-002 story; local /api/* did enforce in earlier API test).
- NOT tested: "Open assistant" (AI) button — unknown whether the assistant leaks admin data to a cashier. => follow-up.
- Logout: cashier Sign Out skips the "Sign out of MBT POS?" confirm that admin gets; after logout Alt+Left and F5 both stay on empty sign-in => session not restored. OK.
- UX: "Opening float" modal on every login; after Cancel a brief black screen before Dashboard (cosmetic). => minor UX note.
- Final: back as testadmin (SUPERADMIN). No sales/edits. v3.1.99 update banner present, not installed.
