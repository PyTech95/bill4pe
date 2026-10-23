# Bill4Pe corrected release — local setup and deployment

23 October 2026 · Revision 3. Use these files instead of the earlier ZIP contents.

**Read DEPLOY_COMPATIBILITY.md before any production update. Preserve the existing DB, JWT secret and provider settings. Legacy /api and modern /api/v2 share one backend/ledger.**

## Files to use

- `Bill4Pe_Web_Backend_IAP_Update.zip` → existing web/backend repository. Extract `bill4pe-main` and use its contents at your repository root.
- `Bill4Pe_iOS_Apple_IAP_Update.zip` → existing iOS repository. Extract `bill4peios-main` and use its contents at that repository root.
- Do not put one project inside the other. Preserve existing Git history, server database and private `.env` files. Never commit actual `.env`, credentials, signing certificates or private keys.

## Windows local backend

Install Python **3.12**, Node **24 LTS** and a running MongoDB Community instance. MongoDB 4.2+ is required; use a currently supported MongoDB release for deployment. A real MongoDB connection is necessary for the application; the automated tests use isolated mocks.

Open PowerShell in the extracted web/backend project:

```powershell
cd C:\YOUR_PROJECT_FOLDER\bill4pe-main\backend
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts\init_local_env.py
```

The initializer creates `backend/.env` only if it does not exist. It generates unique JWT/admin secrets and uses database `bill4pe_local`. Open the file locally to read your generated local administrator credentials or change the Mongo URI. Do not paste its secrets into chat/GitHub.

Start MongoDB, then:

```powershell
.\.venv\Scripts\python.exe -m uvicorn server:app --host 127.0.0.1 --port 8000 --reload
```

Keep that terminal running. Open `http://127.0.0.1:8000/api/` to check the API. A successful API response is not a test of Apple purchases.

Local development explicitly permits demo OTP. Production forces live OTP even if database settings try to select demo mode. Local AI and real payments are off until their actual service keys are configured; manual expense entry and human receipt review remain usable.

## Windows local frontend

In a second PowerShell window:

```powershell
cd C:\YOUR_PROJECT_FOLDER\bill4pe-main\frontend
npm ci --legacy-peer-deps
```

Create `frontend/.env.local` containing:

```dotenv
REACT_APP_BACKEND_URL=http://127.0.0.1:8000
```

Then run:

```powershell
npm start
```

Open `http://localhost:3000`. Personal accounts use normal signup. The local platform admin logs in at `/superadmin/login` with the credentials generated in `backend/.env`. The **Receipts** tab provides actual human review for receipts submitted without AI.

You may run the iOS source React frontend in the same way for browser testing, using another port if necessary. The browser behaves as the web platform. **Apple product loading and purchase sheets only run inside the native iOS build**, so browser testing does not validate StoreKit.

## Local checks

```powershell
cd C:\YOUR_PROJECT_FOLDER\bill4pe-main\backend
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest tests/test_apple_iap.py tests/test_ios_policy.py tests/test_wallet_debit_integrity.py tests/test_invoice_sharing.py tests/test_privacy_consent.py tests/test_account_deletion.py tests/test_manual_pay_tenant_scope.py tests/test_otp_production_policy.py tests/test_release_security.py tests/test_fee_receipt_approval.py tests/test_api_contracts.py tests/test_legacy_privacy_contract.py tests/test_document_compatibility.py tests/test_upgrade_preflight.py tests/test_access_log_privacy.py
```

The listed suites use synthetic data. Older repository integration tests target running backends; do not run unspecified test suites against production.

In the iOS source folder:

```powershell
npm ci --legacy-peer-deps
npm run mobile:check:ios
npm test -- --watch=false --runInBand src/lib/apiContract.test.js src/lib/apiClient.test.js src/lib/appleIap.test.js src/lib/privacyConsent.test.js src/lib/invoiceDocuments.test.js src/pages/auth/Register.ios.test.jsx src/pages/app/PrivacyConsentFlows.test.jsx
npm run build
```

Windows cannot sign/archive an iOS IPA. Your macOS GitHub Action performs that step after you push the corrected iOS project.

## Production backend — before the iOS build

1. Prepare and validate the updated web/backend in a separate staging/release checkout as described in DEPLOY_COMPATIBILITY.md. Back up the database and existing service environment first; cut over only after compatibility/preflight checks.
2. Install the corrected `backend/requirements.txt` using the virtual environment actually used by the backend service. The file now lists tested runtime dependencies instead of an unrelated development package dump.
3. Preserve the actual existing environment. Add only necessary values from `backend/.env.production.example` and the Apple settings; do not replace working DB/JWT/provider settings with example values. Set **APP_ENV=production**, keep mock funding off and use a unique JWT secret of at least 32 characters. Rotating the JWT secret signs existing sessions out.
4. Configure real MSG91 service credentials and test phone login. Production will not expose/accept demo OTPs. The database may contain legacy runtime settings; the production guard overrides development OTP mode.
5. Configure an explicit platform-admin email and a strong unique password. There is no built-in default administrator password. Existing admin passwords survive normal restarts. If rotating an older/default password, set `ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP=true` for one controlled restart, then set it back to false.
6. For AI, use an appropriate **billing-enabled Google Gemini project/API processing arrangement**. Google's unpaid API terms prohibit submission of sensitive/confidential/personal information. After confirming the arrangement and settings, set the actual key and `GEMINI_DATA_PROCESSING_APPROVED=true`. This flag is operator confirmation, not an automated billing check. User consent is still required separately. If AI stays off, do not advertise unavailable AI features as working.
7. Restart the existing backend service and deploy the rebuilt web frontend. Do not create a duplicate Uvicorn process. The exact service name must come from your existing VPS configuration; it cannot be inferred from this ZIP.
8. On the server, with its prepared release virtualenv and actual service environment, run:

```bash
cd /var/www/bill4pe/backend
./venv/bin/python scripts/check_upgrade.py
./venv/bin/python scripts/check_release.py
./venv/bin/python scripts/check_apple_iap.py
```

Adjust the checkout/virtualenv paths to the actual installation. Checks are read-only except for required IAP index initialization. They do not send SMS, invoke Gemini, perform Apple purchases or certify external accounts.

9. Confirm the web platform admin can open **Receipts**, fetch a private receipt and complete a legitimate review. Company admins can review only their own organization's receipts. A reviewer must open the evidence and confirm the checks before approval; replaced evidence requires reopening.
10. Confirm privacy/support contacts are monitored and define the real backup/financial-retention schedule for your operation. Personal-data deletion is immediate on successful cleanup; failed requests are disabled, retried every five minutes and swept for late writes during the settling window. Minimized financial/refund/replay records remain for their necessary purposes; do not manually purge them as if they were ordinary uploads.

## What the new build does

- Apple consumable credits pay individual digital bill-generation charges; actual merchant payment is separate.
- Existing approved organizations sign in; iOS does not register/sell new corporate plans or recharge company balances.
- In the updated clients, explicit account-bound Google Gemini permission is obtained before AI image/audio/text/receipt processing. Legacy processing compatibility and global withdrawal behavior are explained in DEPLOY_COMPATIBILITY.md. Decline keeps manual entry/review available. Automatic suggestions stay off without consent.
- Location is requested through an explicit action; optional OpenStreetMap coordinate sharing has its own disclosure/choice. Manual route entry works without location.
- Privacy/Terms/Support are visible at login and in Profile. Account deletion is reachable before PIN setup.
- Receipt images/OCR/profile data are cleaned up on deletion; restricted financial tombstones preserve refund and replay integrity.
- Shared invoices use actual PDF files or revocable **24-hour invoice-only links**. Updated clients do not send login JWTs in bill/report/export URLs; the narrowly supported old-client URL format retains its disclosed migration risk.
- iOS build preparation includes privacy manifest, permission strings, Files visibility, native Share support and Xcode/SDK/archive checks.

## App Store Connect and the final phone test

Follow `APPLE_SETUP_GUIDE.md` for exact product IDs, agreements, pricing, V2 notification URLs, review credentials, fresh submission draft and release steps.

Before submitting, test on TestFlight: purchase/cancel/pending recovery, duplicate-safe crediting and PIN spending, legitimate receipt checks, the declined-AI → authorized human review → generation path, PDF save/share, link revoke/expiry, organization access, permission denial and deletion before/after PIN setup. Use dedicated Bill4Pe sandbox/review accounts; never production users for sandbox credit grants.

The code cannot fill your actual App Store agreements, bank/tax details, product prices, privacy answers or reviewer passwords. A local React build is not a signed IPA or proof of live Apple purchase delivery. The macOS workflow and real device tests remain required before resubmission.

## Verification for this delivery

254 backend regressions, 51 iOS React tests and 36 web React tests passed. Both React production builds passed; the iOS build has three existing capacitor-razorpay source-map warnings. Native configuration checking and dependency checks passed. Real iPhone/StoreKit, signed macOS IPA, live database/provider credentials and App Store settings still require your infrastructure. See REVISION_3_CHANGES.md and APPLE_VERIFICATION.md in either project for details.
