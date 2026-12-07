# MBT POS — Licence Attack Report (cracking / backdating / reverse engineering)
Scope: authorised QA, isolated box only. Target: installed v3.1.94 + source audit-v3.1.93@b3da4aa.
All destructive work on COPIES in /tmp/mbtqa. Real lc.db stores verified UNCHANGED (sha256 match).
Date: 28 Nov 2026.

## Headline verdict
The LOCAL licence store's integrity is **fully defeatable by anyone with local access or insider/file access** to the PC. I decrypted the real store and produced HMAC-valid forged entries (cleared `revoked`, cleared `tampered`, extended expiry to 2036 / 3650 days) that the engine's own verification accepts — on a copy. This is inherent: the integrity key is a *local symmetric secret*.
What HOLDS: offline self-signed keygen keys are rejected (disabled in prod); activation requires cloud; there is genuine anti-rollback logic (trusted-time anchor + high-water mark) that stops a *naive* clock change. But that anti-rollback lives in the same forgeable store, so it does not stop an attacker who can forge the store.
What is UNPROVEN here: server-side entitlement enforcement in the cloud/portal layer (needs a QA Supabase login). The local findings below do not depend on the cloud.

## 1. Licence cracking / token forgery — CONFIRMED (High)  [MBT-033]
Mechanism (fully reverse-engineered from licensing/license_engine.py):
- Store value format: `base64(XOR(json, K)) . HMAC_SHA256(K, enc)` where `K = PBKDF2-SHA256(device_id, secret, 100000, 32)`.
- `secret` resolves to, in order: env `MBT_ACTIVATION_HMAC_SECRET`; **`crypto.secret` plaintext file sitting next to lc.db**; legacy config file; **`sha256("mbt-pos-local-v2:" + Windows MachineGuid)`** (deterministic, registry-readable); else random.
- `device_id` is in `device.id` next to lc.db.
Because both inputs to K are locally readable (and the fallback is derivable from the registry even if crypto.secret is deleted), an attacker reconstructs K and XOR (a reversible stream cipher) + HMAC are trivially forgeable.
PoC result (on COPY): decrypted real `revoked/tampered/highest_ts_seen/last_checked_ts/license_token` (all HMAC-verified True), then wrote forged `revoked=False`, `tampered=False`, and a licence token expiring 2036-11-25 (dur 3650) — all re-verified True by the same code path.
Impact: clear a revocation flag, clear tamper lockout, and extend/alter expiry offline. Defeats local enforcement of revoke and expiry.
Fix: move trust to the server. Issue **asymmetric** (Ed25519/RSA) short-lived signed leases; ship only the PUBLIC key in the client; client verifies signature, never re-signs. Local store becomes an untrusted cache. Keep a server-side entitlement check for any sensitive op. Symmetric local HMAC can only ever deter casual tampering, never a motivated local attacker.

## 2. Date / clock rollback (backdating) — CONFIRMED defeatable via (1) (Medium–High)  [MBT-034]
Good: `_authorization_now()` uses a `highest_ts_seen` high-water mark so a backward system clock cannot push expiry further away; internet time anchors (worldclockapi etc.) give a trusted "now" when online; backward-clock events are logged and tamper-counted.
Gap: `highest_ts_seen` and `last_checked_ts` live in the same locally-forgeable store. An attacker who can forge the store (see 1) simply rewinds the high-water mark and extends expiry, so the anti-rollback is bypassable offline. The time anchor only bites when the app is online, and offline operation is a supported mode.
Fix: anchor the high-water mark server-side (last-seen time returned in the signed lease); require periodic online revalidation for continued entitlement; refuse to run indefinitely offline past a signed grace window.

## 3. Reverse engineering — CONFIRMED (Medium, enabler)  [MBT-035]
- `crypto.secret` is stored in **plaintext** beside lc.db — direct key disclosure to any local reader.
- The MachineGuid fallback means wiping crypto.secret does not revoke the key; it is recomputable from `HKLM\...\MachineGuid`.
- The whole scheme (PBKDF2 params, XOR, HMAC) is recoverable from the bundled .pyc in the installed app (PyInstaller) with standard tooling; nothing about the algorithm is secret.
Impact: an attacker needs no cloud access and no cracking of crypto — just file read — to own the local licence state.
Fix: as (1); additionally stop persisting a usable secret on disk. With asymmetric leases there is no local secret worth stealing.

## Notes / limits
- Did NOT modify real stores; did NOT create a distributable crack or build; PoC confined to /tmp copies on this box.
- Cloud/portal entitlement enforcement (the thing that would make the above "cosmetic") is NOT confirmed — needs a QA Supabase/portal login to test live. Until then, treat offline enforcement as broken and server enforcement as unverified.
