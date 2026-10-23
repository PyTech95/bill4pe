# Existing screen OTP compatibility — 23 October 2026

The operator is retaining the existing on-screen OTP flow for now. MSG91 credentials/template are not available yet. This patch permits that explicit temporary choice without changing the whole application's production environment or its payment/security settings.

## Behavior

- Default production behavior still requires live SMS. There is no automatic fallback when MSG91 is missing or fails.
- `OTP_ALLOW_DEMO_IN_PRODUCTION=true` is a server-only permission for the Admin's Demo/Live choice. It cannot be enabled through a request or the settings database.
- With that permission, Admin Demo mode (or `OTP_MODE=development` when no stored mode exists) generates the same random four-digit code on screen. Admin Live mode continues to require real MSG91 configuration.
- Existing Android/web receives `mode: development` and `development_otp`; installed iOS receives an additional `demo_hint` displaying the same code. Expiry, resend limits and single-use behavior remain.
- Both `/api` and `/api/v2` use the same users, database and balances. No migration or startup hook was added by this patch.

**Screen OTP does not verify phone ownership. Someone entering another person's number can receive its login code. This compatibility setting is the operator's requested existing behavior, not certification of production security or App Review readiness.** `check_release.py` intentionally continues to reject demo OTP for a release-readiness check.

## Apply to the existing backend repository

This patch follows server commit `bf5bf04`. Copy its `backend` directory and Markdown files into the existing **PyTech95/bill4pe** repository, merging directories. Do not put these files in the iOS repository, create a nested backend folder, or replace private `.env` files.

Review and push the explicitly listed files:

```bash
git diff --check
git add -- backend/services/app_settings.py backend/services/otp.py backend/scripts/check_upgrade.py backend/routers/auth.py backend/tests/test_otp_production_policy.py backend/tests/test_upgrade_preflight.py backend/tests/test_screen_otp_routes.py backend/.env.production.example DEPLOY_COMPATIBILITY.md OTP_DELIVERY_FIX.md OTP_SCREEN_COMPATIBILITY.md
git diff --cached --stat
git commit -m "Preserve explicit screen OTP and installed iOS compatibility"
git push origin main
```

Do not commit `backend/.env`, runtime backups, API keys or payment proofs. `.env.production.example` contains placeholders only and was already tracked by `bf5bf04`.

## Prepare the new VPS release without switching traffic

```bash
cd /var/www/bill4pe-release-v3
git fetch origin
git merge --ff-only origin/main
git --no-pager log -1 --oneline
nano /var/www/bill4pe-release-v3/backend/.env
```

Merge/update these three lines in the **new release** only; retain the existing MongoDB configuration, JWT secret and all other working settings:

```env
APP_ENV=production
OTP_MODE=development
OTP_ALLOW_DEMO_IN_PRODUCTION=true
```

Existing Admin OTP mode must stay **Demo** for screen OTP. Stored Admin Live mode takes priority over `OTP_MODE`; the permission flag never silently reverses it. No MSG91 setup is required for explicit Demo mode.

Run the read-only preflight in the isolated release environment:

```bash
cd /var/www/bill4pe-release-v3/backend
./venv/bin/python scripts/check_upgrade.py
```

Expected OTP result: a clear `WARN` that screen OTP is explicitly enabled, with no missing-MSG91 failure while Demo is effective. Report only the non-secret check output. Do not alter the old `/var/www/bill4pe/backend/.env` or restart the old PM2 process at this preparation step.

This is not the cutover command. The last inspected PM2 process still served `/var/www/bill4pe/backend`, and `/api/v2/version` returned 404. It must be switched to the prepared release with the actual launch configuration and receipt-storage path preserved. A plain restart of the existing old configuration does not change its code directory. Validate both API aliases, old Android/web, and installed iOS after the controlled switch. No new iOS build is required solely for this backend patch; actual installed-build testing is still necessary.

## Later, when the operator requests live SMS

Configure real MSG91 key/template, choose Admin Live mode, then test actual SMS and verification. Set `OTP_ALLOW_DEMO_IN_PRODUCTION=false` and `OTP_MODE=production` in the real service environment and restart deliberately. Existing screen codes are rejected once the production opt-in is disabled. No change is being made to live SMS now.

## Validation

56 focused OTP/preflight tests passed. The 15 isolated backend regression suites passed with 278 tests, and 8 additional route tests passed: **286 distinct tests** in total. Tests use mocked providers/in-memory databases; none of these results claim a VPS cutover, actual SMS delivery, physical-device testing or Apple approval. No dependency, native iOS, billing or wallet implementation was changed by this patch.
