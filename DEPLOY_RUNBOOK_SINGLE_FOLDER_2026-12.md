# Runbook: merge `/var/www/bill4pe` and `/var/www/bill4pe-release-v3` into one folder (December 2026)

**सार (Hindi):** हाँ, एक ही folder रखना possible है। Final folder `/var/www/bill4pe` रहेगा, जो GitHub repo `PyTech95/bill4pe` से जुड़ा git checkout है। पहले नीचे Step 1 का read-only command चलाकर output भेजें। उसके बाद backup (code + nginx + PM2 + पूरा MongoDB dump), फिर live `.env`, uploads और certs को `/var/www/bill4pe` में लाना, नया venv और frontend build, फिर PM2 और nginx को इस folder पर switch करना। `bill4pe-release-v3` को तुरंत delete नहीं करेंगे: 7 दिन rollback के लिए रहेगा, फिर archive। Database नहीं बदलता, दोनों folders एक ही MongoDB use करते हैं (Step 1 में confirm होगा)।

Nothing here has been run on the VPS. Run each step yourself, in order, and stop at any **STOP** line. Steps 1 and 2 change nothing that serves traffic. Keep every secret (`MONGO_URL` password, `JWT_SECRET`, MSG91/Razorpay/Gemini keys, Apple files, Android signing files) out of Git, chat and screenshots.

## Why there are two folders

- `/var/www/bill4pe` is the original git clone. The September deploy notes (`DEPLOY_WEB_BACKEND_2026-09-10.md`) ran the backend and built the website from here.
- `/var/www/bill4pe-release-v3` was made as a separate release checkout (`DEPLOY_COMPATIBILITY.md`), very likely with `git worktree add` from `/var/www/bill4pe`. If so, its `.git` is a small file that points back into `/var/www/bill4pe/.git`, so **deleting or moving `/var/www/bill4pe` would break git in release-v3**.
- The PM2 app `bill4pe-api` was last seen running from `/var/www/bill4pe-release-v3/backend`, but nginx may still serve the website from `/var/www/bill4pe/frontend/build`. In that case the website shows an old build while the API is new, which is one way old amounts (like the ₹50 welcome bonus) can keep showing.

## Target end state

| Item | After this runbook |
| --- | --- |
| Code | `/var/www/bill4pe`, a clean git checkout of `PyTech95/bill4pe` `main` |
| Backend | PM2 `bill4pe-api`, cwd `/var/www/bill4pe/backend`, venv `/var/www/bill4pe/backend/venv`, same host/port as today |
| Website | nginx `root` `/var/www/bill4pe/frontend/build`, `/api/` and `/api/v2/` proxied to the same backend as today |
| Config | `/var/www/bill4pe/backend/.env` = today's live (release-v3) `.env` |
| Files | `backend/private_uploads`, `backend/certs` and any other on-disk data from both folders, live copy wins |
| Database | unchanged (same `MONGO_URL` / `DB_NAME`) |
| `bill4pe-release-v3` | kept for 7 days as rollback, then moved to `/root/bill4pe-archive` |

The code version does not change during the merge: `/var/www/bill4pe` is put on the exact commit release-v3 runs. Code changes (PRs #3, #4, #5) are deployed separately afterwards with "Future deploys" below. One change at a time makes any problem easy to trace.

## 1. Inspect (read-only, run first)

Run as root. It writes a report to `~/bill4pe-inspect-<time>.txt` and prints it. It prints `.env` **key names** and short hashes only, never secret values. Paste the whole output in the thread.

```bash
OUT=~/bill4pe-inspect-$(date +%Y%m%d-%H%M).txt
{
echo "== date"; date -u
echo "== pm2 processes (name status cwd script interpreter args)"
pm2 jlist | python3 -c 'import json,sys
for p in json.load(sys.stdin):
    e=p["pm2_env"]; print(p["name"], e.get("status"), e.get("pm_cwd"), e.get("pm_exec_path"), e.get("exec_interpreter"), " ".join(map(str, e.get("args") or [])))'
echo "== env names PM2 sets for bill4pe-api (names only)"
pm2 env "$(pm2 id bill4pe-api | tr -dc 0-9)" 2>/dev/null | grep -oE '^[A-Za-z_][A-Za-z0-9_]*' | sort -u | tr '\n' ' '; echo
echo "== listening ports"; ss -ltnp | grep -E ':(80|443|3000|8000|8001|8010)\b'
echo "== python backend processes and their folders"
for p in $(pgrep -f 'uvicorn|gunicorn|server:app'); do echo "$p cwd=$(readlink /proc/$p/cwd) cmd=$(tr '\0' ' ' </proc/$p/cmdline | cut -c1-200)"; done
echo "== nginx: files, server names, roots, proxies"
nginx -T 2>/dev/null | grep -nE 'configuration file|server_name|^[[:space:]]*(root|alias|proxy_pass)[[:space:]]'
echo "== systemd units / cron mentioning bill4pe"
systemctl list-units --all --no-pager 2>/dev/null | grep -iE 'bill4pe|uvicorn' || echo none
crontab -l 2>/dev/null | grep -n bill4pe || echo "root crontab: none"
grep -rln bill4pe /etc/cron* /etc/systemd/system 2>/dev/null || echo "/etc cron/systemd: none"
for d in /var/www/bill4pe /var/www/bill4pe-release-v3; do
  echo; echo "================ $d"
  ls -la "$d" | head -40
  echo "-- .git is:"; if [ -f "$d/.git" ]; then cat "$d/.git"; elif [ -d "$d/.git" ]; then echo "directory (main clone)"; else echo "MISSING"; fi
  echo "-- commit/branch/remote"
  git -C "$d" log -1 --format='%H %ci %s' 2>&1 | head -1
  git -C "$d" branch --show-current 2>&1
  git -C "$d" remote -v 2>&1 | sed -E 's#://[^@/]*@#://#' | head -2
  echo "-- uncommitted changes (first 30)"; git -C "$d" status --short 2>&1 | head -30
  echo "-- worktrees"; git -C "$d" worktree list 2>&1
  echo "-- data folders"
  for sub in backend/private_uploads backend/uploads backend/certs backend/static frontend/build; do
    [ -e "$d/$sub" ] && echo "$sub: $(find "$d/$sub" -type f | wc -l) files, $(du -sh "$d/$sub" | cut -f1), newest $(find "$d/$sub" -type f -printf '%TY-%Tm-%Td\n' | sort | tail -1)"
  done
  echo "-- venvs"; ls -d "$d"/backend/venv "$d"/backend/.venv* 2>/dev/null; ls -l "$d"/backend/venv/bin/python* 2>/dev/null | head -3
  echo "-- backend .env key names"; grep -oE '^[A-Za-z_][A-Za-z0-9_]*=' "$d/backend/.env" 2>/dev/null | tr -d = | sort | tr '\n' ' '; echo
  grep -E '^(DB_NAME|APP_ENV|ENV|OTP_MODE|OTP_ALLOW_DEMO_IN_PRODUCTION|WELCOME_BONUS|REFERRAL_BONUS)=' "$d/backend/.env" 2>/dev/null
  for k in MONGO_URL JWT_SECRET; do echo "$k hash: $(grep -E "^$k=" "$d/backend/.env" 2>/dev/null | sha256sum | cut -c1-12)"; done
  echo "-- .env lines that contain a /var/www path (key and path only)"
  grep -oE '^[A-Za-z_]+=.*/var/www/[^ ,"]*' "$d/backend/.env" 2>/dev/null || echo none
  echo "-- frontend .env (public build values)"; grep -E '^REACT_APP_' "$d/frontend/.env" 2>/dev/null || echo none
done
echo; echo "== health"
for u in http://127.0.0.1:8000/api/health http://127.0.0.1:8000/api/v2/version https://bill4pe.com/api/v2/version https://bill4pe.com/api/v2/auth/public-settings; do echo "$u -> $(curl -s -m 10 "$u" | cut -c1-200)"; done
echo "== tools and disk"
python3 --version; ls /usr/bin/python3.* 2>/dev/null | tr '\n' ' '; echo
node -v 2>/dev/null; npm -v 2>/dev/null; yarn -v 2>/dev/null
mongodump --version 2>/dev/null | head -1 || echo "mongodump not installed"
df -h /var/www /root | sed 1d
} 2>&1 | tee "$OUT"
```

### Decide from the report

| What the report shows | What to do |
| --- | --- |
| PM2 `bill4pe-api` cwd is `/var/www/bill4pe-release-v3/backend`, both `.env` files have the same `DB_NAME` and the same `MONGO_URL hash`, and only one python backend process is running | Normal case. Continue with Step 2. |
| `DB_NAME` or `MONGO_URL hash` differ between the two folders | **STOP.** The two folders talk to different databases, and merging needs a data decision first. Send the report. |
| Two python backends are running (one from each folder), or a systemd unit/cron job starts one from `/var/www/bill4pe` | **STOP.** Send the report. We decide which one gets traffic before anything moves. |
| `git status` in `/var/www/bill4pe-release-v3` shows changed files, or its commit is not on GitHub `main` | **STOP.** Live code has changes that are not in GitHub. Send the list; they must be committed to GitHub first so nothing is lost. |
| `git status` in `/var/www/bill4pe` shows changed files | Fine. They are saved in the Step 2 backup and stashed in Step 3. Mention them in the thread. |
| `mongodump not installed` | Install the MongoDB Database Tools before Step 2 (`apt-get install mongodb-database-tools` after adding MongoDB's apt repo, or the `.deb` from mongodb.com). Do not skip the database backup. |
| PM2 sets app variables (for example `MONGO_URL`, `JWT_SECRET`, `APP_ENV`) that are not in the release-v3 `.env` key list | Add those to the new `.env` in Step 3c. Recreating the PM2 process loses PM2-only variables. |

## 2. Back up everything (no traffic impact)

```bash
TS=$(date +%Y%m%d-%H%M); B=/root/bill4pe-backup-$TS
mkdir -p "$B" && chmod 700 "$B" && echo "$TS" > /root/bill4pe-merge-ts
EX="--exclude=*/node_modules --exclude=*/venv --exclude=*/.venv* --exclude=*/__pycache__"
tar $EX -czf "$B/bill4pe.tgz" -C /var/www bill4pe
tar $EX -czf "$B/bill4pe-release-v3.tgz" -C /var/www bill4pe-release-v3
cp -a /etc/nginx "$B/nginx-etc"
pm2 save && cp -p ~/.pm2/dump.pm2 "$B/dump.pm2"
pm2 describe bill4pe-api > "$B/pm2-describe-bill4pe-api.txt"
crontab -l > "$B/crontab.txt" 2>/dev/null
ENVF=/var/www/bill4pe-release-v3/backend/.env
MURL=$(grep -E '^MONGO_URL=' "$ENVF" | cut -d= -f2- | sed -E 's/^["'\'']|["'\'']$//g')
DBN=$(grep -E '^DB_NAME=' "$ENVF" | cut -d= -f2- | sed -E 's/^["'\'']|["'\'']$//g')
mongodump --uri "$MURL" --db "$DBN" --gzip --archive="$B/mongo-$DBN.archive.gz" && echo "MONGODUMP OK"
unset MURL
ls -lh "$B"; tar -tzf "$B/bill4pe.tgz" | wc -l; tar -tzf "$B/bill4pe-release-v3.tgz" | wc -l
```

**STOP** unless you see `MONGODUMP OK`, both `.tgz` files have a non-zero size and file count, and `dump.pm2` is listed. Then copy the backup off the server from your own computer, for example `scp -r root@<server>:/root/bill4pe-backup-<TS> .`. The backup contains `.env` secrets: keep it private.

Note the PM2 values from `pm2-describe-bill4pe-api.txt` (`script path`, `interpreter`, `script args`, `exec cwd`). Step 4 recreates the process with the same host, port and options.

## 3. Prepare `/var/www/bill4pe` (no traffic impact)

Nothing here touches the running backend. The website keeps serving the existing build until Step 4.

**3a. Put the code on the live commit**

```bash
TS=$(cat /root/bill4pe-merge-ts)
LIVE=$(git -C /var/www/bill4pe-release-v3 rev-parse HEAD); echo "live commit $LIVE"
cd /var/www/bill4pe
git status --short                     # if not empty, the next line keeps those edits recoverable
[ -n "$(git status --short)" ] && git stash push -u -m "server-local-before-merge-$TS"
git fetch origin
git rev-parse origin/main
git checkout main && git merge --ff-only "$LIVE" && git log -1 --oneline
```

If `git rev-parse origin/main` equals `LIVE`, `main` is now exactly the live code. If `merge --ff-only` refuses, **STOP** and send the output (the live commit is not a plain descendant of `main`).

**3b. Copy on-disk data from the live folder** (dry run first, then real)

```bash
for sub in backend/private_uploads backend/uploads backend/certs backend/static; do
  [ -d "/var/www/bill4pe-release-v3/$sub" ] || continue
  echo "== $sub (dry run)"; mkdir -p "/var/www/bill4pe/$sub"
  rsync -anc --itemize-changes "/var/www/bill4pe-release-v3/$sub/" "/var/www/bill4pe/$sub/" | tail -20
done
```

Lines starting `>f+++` are new files, `>f.st` or `>fc` are files that differ (live copy will win). No `--delete` is used, so files that exist only in the old folder are kept. When the list looks right, run the same loop with `-ac` instead of `-anc --itemize-changes`:

```bash
for sub in backend/private_uploads backend/uploads backend/certs backend/static; do
  [ -d "/var/www/bill4pe-release-v3/$sub" ] && rsync -ac "/var/www/bill4pe-release-v3/$sub/" "/var/www/bill4pe/$sub/"
done
```

**3c. Use the live configuration**

```bash
cd /var/www/bill4pe
cp -p /var/www/bill4pe-release-v3/backend/.env backend/.env && chmod 600 backend/.env
sed -i 's#/var/www/bill4pe-release-v3/#/var/www/bill4pe/#g' backend/.env
[ -f /var/www/bill4pe-release-v3/frontend/.env ] && cp -p /var/www/bill4pe-release-v3/frontend/.env frontend/.env
grep -E '^REACT_APP_(BACKEND_URL|PUBLIC_WEB_URL)=' frontend/.env   # both must be https://bill4pe.com
git status --short                                                   # .env files must NOT appear (they are ignored)
```

If the Step 1 report listed PM2-only variables, add them to `backend/.env` now with `nano backend/.env`. If a `.env` file appears in `git status`, **STOP**: it would be at risk of being committed.

**3d. Fresh Python environment**

Use the same Python version as the live venv (Step 1 shows it, for example `python3.12`).

```bash
cd /var/www/bill4pe/backend
[ -d venv ] && mv venv "venv.before-merge-$(cat /root/bill4pe-merge-ts)"
python3.12 -m venv venv
./venv/bin/python -m pip install --upgrade pip
./venv/bin/python -m pip install -r requirements.txt
./venv/bin/python -m compileall -q .
./venv/bin/python -c "import server; print('import OK')"
./venv/bin/python scripts/check_upgrade.py
```

`check_upgrade.py` is read-only. **STOP** on any `[FAIL]`. Do not start a second copy of the server for testing: its startup jobs (auto-billing, account deletion maintenance) would run next to the live ones.

**3e. Build the website into a side folder**

```bash
cd /var/www/bill4pe/frontend
npm ci --legacy-peer-deps || npm install --legacy-peer-deps
BUILD_PATH=build-next npm run build
ls build-next/index.html && grep -o 'bill4pe.com' -m1 build-next/static/js/main.*.js
```

The live `build` folder is not touched yet.

## 4. Cutover (short interruption, about 10 to 30 seconds)

Do this at a quiet time. Have `pm2-describe-bill4pe-api.txt` open.

**4a. nginx.** Open the bill4pe site file that Step 1 listed (`configuration file ...`). Change only paths that point into `/var/www/bill4pe-release-v3/...` so they point to the same place under `/var/www/bill4pe/...` (normally `root /var/www/bill4pe/frontend/build;`). Leave `proxy_pass`, SSL and `server_name` as they are. Then:

```bash
nginx -t
```

Do not reload yet if `nginx -t` fails; fix or restore the file from `$B/nginx-etc`.

**4b. Switch website build, backend and nginx**

```bash
TS=$(cat /root/bill4pe-merge-ts)
cd /var/www/bill4pe/frontend && { [ -d build ] && mv build "build.before-merge-$TS"; mv build-next build; }
pm2 stop bill4pe-api && pm2 delete bill4pe-api
cd /var/www/bill4pe/backend
# Use the SAME host/port/extra args as the old "script args" in pm2-describe. Example for uvicorn on 127.0.0.1:8000:
pm2 start /var/www/bill4pe/backend/venv/bin/uvicorn --name bill4pe-api \
  --cwd /var/www/bill4pe/backend --interpreter /var/www/bill4pe/backend/venv/bin/python \
  -- server:app --host 127.0.0.1 --port 8000
systemctl reload nginx
pm2 save
```

**4c. Verify right away**

```bash
sleep 5
ls -l /proc/$(pm2 pid bill4pe-api)/cwd                       # -> /var/www/bill4pe/backend
pm2 logs bill4pe-api --lines 80 --nostream | grep -iE 'error|exception|traceback|seed' | tail -20
curl -fsS http://127.0.0.1:8000/api/health && echo
curl -fsS https://bill4pe.com/api/health && echo
curl -fsS https://bill4pe.com/api/version && echo
curl -fsS https://bill4pe.com/api/v2/version && echo
curl -fsS https://bill4pe.com/api/v2/auth/public-settings && echo
curl -sI https://bill4pe.com/ | head -1                        # HTTP/2 200
```

Then by hand, on a test account:

- Web: email login, phone OTP login, Super Admin login and dashboard.
- Wallet balance and transactions are unchanged; an old receipt or payment proof image still opens (on-disk files moved correctly); one new receipt upload reaches review.
- Android app (Play Store build, uses `/api/...`) and iOS app (uses `/api/v2/...`) log in and show the wallet.

If any of these fail, do Step 6 (rollback) and send the output.

## 5. Welcome bonus check (after PR #5 is merged and deployed)

PR #5 makes every screen use the Super Admin amount. After deploying it with "Future deploys" below:

1. Super Admin > Settings: set Welcome bonus ₹20 (and a Referral bonus), Save.
2. `curl -s https://bill4pe.com/api/v2/auth/public-settings` shows `"welcome_bonus":20.0`.
3. In a private browser window: Register page button says "Create account & get ₹20"; register a test account, wallet shows ₹20; Wallet, Profile, Home and Refer & earn show the admin amounts, no ₹50 anywhere.
4. Repeat with ₹40.

The Android and iOS apps contain their own copy of the screens, so they show the new amounts only after a new app build is released.

## 6. Rollback

Use this if Step 4 checks fail. Nothing in the database changed during the merge, so **do not restore the MongoDB dump** for a rollback: that would erase every payment, wallet entry and signup since the dump. The dump is only for real data damage.

```bash
TS=$(cat /root/bill4pe-merge-ts); B=/root/bill4pe-backup-$TS
pm2 delete bill4pe-api
# Recreate with the OLD values from $B/pm2-describe-bill4pe-api.txt, for example:
pm2 start /var/www/bill4pe-release-v3/backend/venv/bin/uvicorn --name bill4pe-api \
  --cwd /var/www/bill4pe-release-v3/backend --interpreter /var/www/bill4pe-release-v3/backend/venv/bin/python \
  -- server:app --host 127.0.0.1 --port 8000
cd /var/www/bill4pe/frontend && mv build "build.failed-$TS" && mv "build.before-merge-$TS" build
cp -a "$B/nginx-etc/." /etc/nginx/ && nginx -t && systemctl reload nginx
pm2 save
curl -fsS https://bill4pe.com/api/v2/version
```

`/var/www/bill4pe-release-v3` was never changed, so the old backend comes back exactly as before. New receipts uploaded to `/var/www/bill4pe/backend/private_uploads` during the failed window can be copied back with `rsync -a /var/www/bill4pe/backend/private_uploads/ /var/www/bill4pe-release-v3/backend/private_uploads/`.

## 7. Clean up (after 7 days without problems, with Rajeev's go-ahead)

```bash
TS=$(cat /root/bill4pe-merge-ts)
mkdir -p /root/bill4pe-archive && chmod 700 /root/bill4pe-archive
grep -rn 'bill4pe-release-v3' /etc/nginx /etc/systemd/system 2>/dev/null; crontab -l 2>/dev/null | grep -n release-v3   # must print nothing
mv /var/www/bill4pe-release-v3 "/root/bill4pe-archive/bill4pe-release-v3-$TS"
git -C /var/www/bill4pe worktree prune && git -C /var/www/bill4pe worktree list
mv /var/www/bill4pe/backend/venv.before-merge-$TS /var/www/bill4pe/frontend/build.before-merge-$TS /root/bill4pe-archive/ 2>/dev/null
ls /var/www                      # bill4pe  html  swansetu  yoga-live
```

Delete `/root/bill4pe-archive` and old backups only after another 30 days, once an off-server copy of the latest backup exists.

## Future deploys (one folder)

All runbooks that mention `/var/www/bill4pe-release-v3` (including `DEPLOY_RUNBOOK_SUPER_ADMIN_2026-12.md` in PR #3) now mean `/var/www/bill4pe`, and their "Path A, git fast-forward in place" applies.

```bash
cd /var/www/bill4pe
git status --short                       # must be empty
git rev-parse HEAD | tee -a ~/bill4pe-deploys.log      # rollback commit
git fetch origin && git merge --ff-only origin/main
cd backend && ./venv/bin/python -m pip install -r requirements.txt && ./venv/bin/python scripts/check_upgrade.py
cd ../frontend && npm ci --legacy-peer-deps && BUILD_PATH=build-next npm run build \
  && rm -rf build.prev && mv build build.prev && mv build-next build
pm2 restart bill4pe-api --update-env
curl -fsS https://bill4pe.com/api/v2/version
```

Rollback for a normal deploy: `git checkout <rollback commit>` in `/var/www/bill4pe`, `mv build build.bad && mv build.prev build` in `frontend`, then `pm2 restart bill4pe-api --update-env`.
