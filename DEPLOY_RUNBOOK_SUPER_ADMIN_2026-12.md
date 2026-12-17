# Deploy runbook: super-admin seed fix and deployment checks (December 2026)

This runbook covers the branch `fix/super-admin-seed-policy`. Nothing here has been run on the VPS. Each step says whether it is read-only. Keep every secret (passwords, `MONGO_URL`, JWT secret, MSG91/Razorpay keys, signing files) out of Git, chat and screenshots.

## What the code change does

- **Startup no longer fails on an unused password.** `core/seed.py` only checks `SUPER_ADMIN_PASSWORD` when it will actually be written: creating the first admin, promoting an existing non-admin account, or a one-off `ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP=true` restart. If the configured admin already exists, an old short password left in `.env` is ignored and an INFO line says it can be removed. Before this change, that case logged `Super admin seed failed: SUPER_ADMIN_PASSWORD must be a unique password of at least 12 characters` on every restart.
- **One shared policy** (`core/admin_password_policy.py`): at least 12 characters, not a placeholder such as `REPLACE_WITH_UNIQUE_12_PLUS_CHARACTER_PASSWORD` (which the old check accepted), not a known password such as `Bill4Pe@2026`, and not the admin email. Error messages never contain the password.
- **`scripts/set_admin_password.py`** sets or rotates the admin password through a hidden prompt, so the password never needs to sit in `.env`.
- **`scripts/check_upgrade.py`** (read-only) uses the same policy, reports when `SUPER_ADMIN_PASSWORD` can be removed, and warns when `APP_ENV`/`ENV` is not `production` (in that case Demo OTP codes can show on screen without the server opt-in).
- `/api/auth/public-settings` now falls back to `production`, not `development`, if the OTP mode is ever missing.

The OTP display rules did not change. The server returns `development_otp`/`demo_hint` (which the web toast and iOS show on screen) only when the effective OTP mode is Demo. On a server with `APP_ENV=production`, Demo is only possible when `OTP_ALLOW_DEMO_IN_PRODUCTION=true` is set in the server environment. The 23 October notes (`OTP_SCREEN_COMPATIBILITY.md`) set that flag to `true` on purpose because MSG91 was not ready. **So production screens hide OTPs only after step 5 below.**

## 1. Read-only checks (run first, change nothing)

Run as the user that owns the PM2 process. Paste only the non-secret output.

```bash
pm2 describe bill4pe-api | grep -Ei 'exec cwd|script path|interpreter'
cd /var/www/bill4pe-release-v3/backend && pwd
git rev-parse --show-toplevel HEAD && git branch --show-current && git status --short
git remote get-url origin | sed -E 's|.*/||'
nginx -T 2>/dev/null | grep -E 'server_name.*bill4pe|^[[:space:]]*(root|proxy_pass) '
curl -fsS http://127.0.0.1:8000/api/health
curl -fsS http://127.0.0.1:8000/api/v2/version
pm2 logs bill4pe-api --lines 300 --nostream | grep -E 'Super admin seed|Platform admin' | tail -5
grep -cE '^(APP_ENV|OTP_MODE|OTP_ALLOW_DEMO_IN_PRODUCTION|SUPER_ADMIN_EMAIL|SUPER_ADMIN_PASSWORD|ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP)=' .env
grep -E '^(APP_ENV|OTP_MODE|OTP_ALLOW_DEMO_IN_PRODUCTION|ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP)=' .env
pm2 env "$(pm2 id bill4pe-api | tr -dc 0-9)" 2>/dev/null | grep -E '^(APP_ENV|ENV|OTP_|SUPER_ADMIN_EMAIL|ROTATE_)' | sed -E 's/=.*/=<set>/'
```

The last command only shows which names PM2 overrides, not their values. A PM2 override wins over `.env` (`load_dotenv(override=False)`), so change the value where it is actually set.

Decide the deploy path from the results:

| Result | Path |
| --- | --- |
| `exec cwd` is `/var/www/bill4pe-release-v3/backend`, it is a Git checkout of `bill4pe`, `git status --short` is empty | **A. Git fast-forward** in place (step 3A). |
| `exec cwd` is another directory (for example the old `/var/www/bill4pe/backend`), or there are uncommitted changes | **B. Prepare a new release directory** and switch PM2 to it (step 3B). Do not overwrite the running directory. |
| No Git metadata | Compare deployed files with commit `0a3212f` first (`diff -rq` against a fresh clone, excluding `.env`, `venv`, `private_uploads`) and report differences before anything else. |

`/api/health` passing does not verify payments, OTP delivery or admin sign-in.

## 2. Record the deployed commit and rollback point (before any change)

```bash
cd <exec cwd from step 1>
date -u +%FT%TZ | tee -a ~/bill4pe-deploys.log
git rev-parse HEAD | tee -a ~/bill4pe-deploys.log      # the ROLLBACK commit
pwd | tee -a ~/bill4pe-deploys.log                     # the ROLLBACK directory
cp -p .env ~/bill4pe-env-backup-$(date +%Y%m%d%H%M)    # private copy, chmod 600, never in Git
chmod 600 ~/bill4pe-env-backup-*
mongodump --uri "$MONGO_URL" --db "$DB_NAME" --collection users --out ~/bill4pe-users-$(date +%Y%m%d%H%M)
```

The `mongodump` line needs `MONGO_URL`/`DB_NAME` exported in that shell from the service environment; do not type them into history in plain text if you can avoid it. Only the `users` collection is touched by the admin fix.

## 3. Update the code

**3A. Git fast-forward (same directory)**

```bash
cd /var/www/bill4pe-release-v3
git fetch origin
git merge --ff-only origin/main          # after the PR is merged
git rev-parse HEAD | tee -a ~/bill4pe-deploys.log
cd backend && ./venv/bin/python -m pip install -r requirements.txt
./venv/bin/python scripts/check_upgrade.py
```

**3B. New release directory**

```bash
git clone https://github.com/PyTech95/bill4pe /var/www/bill4pe-release-v4
cd /var/www/bill4pe-release-v4/backend
python3 -m venv venv && ./venv/bin/python -m pip install -r requirements.txt
cp -p <current exec cwd>/.env .env && chmod 600 .env
ln -s <current exec cwd>/private_uploads private_uploads   # only if receipts are stored on disk there
./venv/bin/python scripts/check_upgrade.py
```

`check_upgrade.py` must show no `[FAIL]` before restarting. Expected admin lines: either nothing, or `[INFO] ... SUPER_ADMIN_PASSWORD is unused and can be removed`.

## 4. Fix the super-admin configuration

1. Keep `SUPER_ADMIN_EMAIL` set to the real admin email and `ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP=false`.
2. If the admin account already exists: remove the `SUPER_ADMIN_PASSWORD=` line (or leave it empty). It is no longer needed.
3. If you need to set or change the admin password, or no admin exists yet:
   ```bash
   cd <release>/backend
   ./venv/bin/python scripts/set_admin_password.py            # existing admin
   ./venv/bin/python scripts/set_admin_password.py --create   # first admin only
   ```
   Enter a new unique password of 12+ characters at the hidden prompt and store it in a password manager.
4. Restart and confirm the seed line:
   ```bash
   pm2 restart bill4pe-api --update-env       # path A
   pm2 logs bill4pe-api --lines 100 --nostream | grep -E 'Super admin seed|Platform admin'
   ```
   For path B, change the PM2 process to the new directory with the same interpreter/args as `pm2 describe` showed (for example `pm2 delete bill4pe-api && pm2 start <same command> --name bill4pe-api --cwd /var/www/bill4pe-release-v4/backend && pm2 save`). Expected log: `Super admin seeded/verified (uid=...)`, and no `Super admin seed failed`.

## 5. Hide OTPs on production screens (needs MSG91)

Do this only once MSG91 live OTP works, otherwise phone login stops.

1. Put the real `MSG91_AUTH_KEY` (or the key in Super Admin settings) and `MSG91_OTP_TEMPLATE_ID` in the service environment.
2. Set `APP_ENV=production`, `OTP_MODE=production`, `OTP_ALLOW_DEMO_IN_PRODUCTION=false`.
3. In Super Admin > Settings, switch OTP mode to **Live**.
4. Run `scripts/check_upgrade.py` (no MSG91 `[FAIL]`), then `pm2 restart bill4pe-api --update-env`.
5. Check that no code is returned:
   ```bash
   curl -s https://bill4pe.com/api/v2/auth/public-settings          # "otp_mode":"production"
   curl -s -X POST https://bill4pe.com/api/v2/auth/otp/request -H 'Content-Type: application/json' \
        -d '{"phone":"<your own test number>"}' | grep -c development_otp   # must print 0
   ```
   The SMS must arrive on that phone, and the web, Android and iOS login screens must not show the code.

If MSG91 is still not ready, the screen OTP stays visible by the operator's earlier choice. That keeps login working but does not verify phone ownership.

## 6. Acceptance checks

- Admin sign-in on https://bill4pe.com with the admin email and new password; the Super Admin dashboard and manual receipt review load.
- OTP delivery as in step 5, with a real phone, on web, Android and iOS (TestFlight).
- Smoke test after the restart: `/api/health`, `/api/v2/version`, email login, phone login, wallet balance unchanged for a test account, one receipt upload reaches review. Old Android (`/api/...`) and iOS (`/api/v2/...`) both.
- Append to `~/bill4pe-deploys.log`: new commit, directory, time, result of each check.

## 7. Rollback

- **Path A:** `cd /var/www/bill4pe-release-v3 && git checkout <ROLLBACK commit> && cp -p ~/bill4pe-env-backup-<time> backend/.env && pm2 restart bill4pe-api --update-env`.
- **Path B:** point PM2 back at the ROLLBACK directory with the original command, then `pm2 save`. The old directory and `.env` were never changed.
- The code change adds no migration. The only data it writes is the admin's password hash, role and active flag. If the admin password must be reverted, run `scripts/set_admin_password.py` again rather than restoring the whole `users` dump, which would also revert real users' changes since the dump.
- Rolling back the code restores the old seed check, so remove or fix a weak `SUPER_ADMIN_PASSWORD` in `.env` at the same time, or the old error line comes back (it is logged, it does not stop the API).
