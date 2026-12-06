# Cursor task: harden MBT POS licensing (fix MBT-033/034/035 + portal enforcement) without regressions

## Role & goal
You are a senior security engineer working on MBT POS (Python 3.11 + PyQt5 desktop "Main Till", Flask backend, React web dashboard, Supabase cloud/portal). Fix three confirmed licensing weaknesses and close the server-side gap, **intelligently and conservatively**. The #1 rule: do not break activation, offline operation, reinstall-survival, or the portal. Every change ships with tests and a verified before/after. Work on a branch; do not push or open a PR until I say so.

## Confirmed findings to fix (do not re-debate them; PoC already proved them)
1. **MBT-033 (High) — local store integrity is forgeable.** `lc.db` values use `base64(XOR(json,K)).HMAC_SHA256(K,enc)` where `K = PBKDF2(device_id, secret)`. The `secret` is a local symmetric value: a plaintext `crypto.secret` next to `lc.db`, or deterministically `sha256("mbt-pos-local-v2:"+MachineGuid)`. Anyone with local file/registry read reconstructs K and forges any value (clear `revoked`, clear `tampered`, extend `expires_at`). Symmetric local crypto can never stop a local attacker.
2. **MBT-034 (Med-High) — clock rollback bypass.** Anti-rollback (high-water mark `highest_ts_seen`, trusted internet time anchors) is sound in spirit but the high-water mark lives in the same forgeable store, so forging the store defeats it; offline mode has no server anchor.
3. **MBT-035 (Med) — key material on disk.** `crypto.secret` is plaintext; deleting it doesn't revoke (recomputable from MachineGuid); the scheme is recoverable from the bundled `.pyc`.

## The fix (architecture — implement this, not a bigger symmetric secret)
Move trust to the server with **asymmetric, short-lived signed leases**:
- Server (portal/`backend/cloud/license_server.py`) holds a private signing key (Ed25519 preferred; RSA-2048 acceptable). It issues a **signed lease**: `{device_id, org_id, plan, entitlements, issued_at, not_after, nonce}` signed with the private key. Leases are short-lived (e.g. 7–30 days) with a server-controlled `not_after`.
- Client (`licensing/license_engine.py`) ships **only the public key** (embedded/pinned, not in the forgeable store). It **verifies** the lease signature; it **never signs** anything. The local store (`lc.db`) becomes an **untrusted cache** of the last valid lease — tampering with it only invalidates it (signature fails), it cannot upgrade entitlements.
- **Offline operation:** allowed only within the signed `not_after` window (the lease *is* the offline grant). Past that, require online revalidation before continuing. Keep a small, signed, server-anchored clock skew allowance; stop trusting the local clock for anything that extends entitlement.
- **Revocation:** server marks the device revoked; the next lease fetch returns revoked and the client hard-locks. Do not rely on a locally-stored `revoked` boolean for the security decision — treat absence of a fresh valid lease as "not entitled" for sensitive operations.
- **Server-side enforcement (portal):** sensitive/entitlement-gated operations in the cloud/portal API (`/api/cloud/*`) must check entitlement **on the server**, keyed to the authenticated org/device — not trust a client-sent plan/flag. Confirm a forged or stale client cannot call a gated cloud endpoint and have it honoured.

## Hard constraints — do NOT cause regressions or hangs
- **Backward compatibility:** existing activated installs (current `lc.db`/`crypto.secret`) must keep working through a migration path — on first run under the new scheme, exchange the old state for a signed lease from the server; never strand a paying customer. Keep read-compat for the legacy format during a deprecation window.
- **No new blocking/hangs:** all network calls (lease fetch, time anchor, revalidation) must have **timeouts, retries with backoff, and a circuit breaker** (see `backend/cloud/net_gate.py`, `circuit_breaker.py`). A slow/unreachable server must never freeze app startup or the POS screen. Offline-with-valid-lease must start instantly with zero network calls on the hot path.
- **Fail-safe, not fail-open and not brick:** if the server is unreachable but a valid unexpired lease exists, run. If the lease is expired and server is unreachable, degrade gracefully (clear message, grace countdown) — do not crash, do not silently grant.
- **Don't touch unrelated code.** Keep the diff focused on licensing + the specific cloud endpoints. No drive-by refactors.
- **Secrets:** never commit the private key or any secret to the repo. Private key lives only on the server/env. Client gets the public key only.

## Required testing & verification (this is not optional)
1. **Regression — attacks now fail.** Add tests that reproduce the three attacks and assert they are now rejected:
   - Forge `revoked=False` / `tampered=False` / extended `expires_at` in a copied `lc.db` → engine must reject (signature invalid) and not grant entitlement.
   - Rewind `highest_ts_seen` + set clock backward → no extra entitlement; expiry governed by signed `not_after`.
   - Delete `crypto.secret` / reconstruct from MachineGuid → cannot mint a valid lease (no private key on client).
2. **Functional — nothing broke.** Prove the normal flows still work: fresh activation online; app start **offline** with a valid lease (fast, no hang); reinstall-survival; trial→paid upgrade; revocation propagates and hard-locks; expiry→renewal.
3. **Portal licensing.** Test the cloud/portal path end-to-end on a QA org: lease issuance, revalidation, revocation, and that a gated `/api/cloud/*` operation is refused for a client without a valid server-side entitlement (not just UI-hidden).
4. **"Still in good position" smoke test.** After the fixes, run the existing test suite (`tests/`) and a boot smoke test of Main Till + web dashboard; report anything that regressed. Confirm startup time and offline startup are unchanged (no added latency on the hot path).
5. Document each fix in `SECURITY/REMEDIATION_LOG.md` (root cause, change, files, regression test, before/after retest result, residual risk). Be honest about anything only verifiable with the live portal.

## Deliverables
- A focused branch with the changes + tests, all tests green.
- Updated `REMEDIATION_LOG.md`.
- A short summary: what changed, what each regression test proves, what still needs the live portal to confirm.
- Do **not** push or open a PR until I review. Do **not** create or distribute a working bypass or modified build outside the QA box.
