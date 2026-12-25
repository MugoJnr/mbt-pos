# Unattended desktop updates (MBT POS)

## Behavior

1. POS downloads `MBT_POS_Setup.exe` in the background (resumable + retries).
2. SHA-256 and the RSA-3072 PKCS1v15 release signature are checked against `deploy/update_pubkey.pem` before anything runs.
3. When the POS is idle (empty cart, no modal/popup, no critical/backup busy), it installs silently and restarts **only if install succeeds**.
4. Shop database and config stay in `%LOCALAPPDATA%\MugoByte\MBT POS`. Program files for new installs live in `%LOCALAPPDATA%\Programs\MugoByte\MBT POS`.

## Per-user install, no UAC

From 3.1.121 the Windows installer uses `RequestExecutionLevel user`. Fresh installs and later silent updates write only to the cashier profile, so Windows does not show a UAC prompt.

Existing Program Files shops:

- The 3.1.120 updater still launches the new setup through the already-registered `MBT_POS_UpdateHelper` task (SYSTEM, no UAC).
- That elevated run writes the per-user copy, refreshes the leftover Program Files tree so the old launcher can restart, and retargets shortcuts.
- 3.1.121 started from Program Files immediately hands off to the per-user `MBT_POS.exe`.
- After that, updates run as the cashier with `/S` and do not need the helper.

Shop data, license, settings, and backups are not moved. `%LOCALAPPDATA%\MugoByte\MBT POS` stays the data root.

## Dashboard Update Now

`POST /api/updates/install` is admin/superadmin only. It records who asked, from/to versions, and status. The till downloads, verifies, waits if a cart or sale is open, then installs and reopens. The dashboard polls `/api/updates/status` for downloading, verifying, waiting for the sale, installing, restarting, or failed.

## Legacy helper

The SYSTEM helper remains only for leftover Program Files installs that have not yet migrated. It still refuses unsigned or downgrade jobs.

## Publishing a release

Installers are served from the public repository `MugoJnr/mbt-pos-releases` (no source code). The till tries that feed first and falls back to `MugoJnr/mbt-pos` while the source repository is still public.

Always publish checksum and signature with the installer.
