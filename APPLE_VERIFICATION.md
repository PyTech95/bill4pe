# Bill4Pe verification — Revision 3

23 October 2026. Source verification, not production deployment or Apple approval.

| Check | Confirmed result | Limits |
| --- | --- | --- |
| Backend release and compatibility tests | **254 passed, 15 suites** | Isolated synthetic MongoDB/provider boundaries and offline signed Apple fixtures; 65 upstream deprecation warnings. |
| iOS React tests | **51 passed, 7 suites** | APIbase/transport, auth/nativeheaders/consent, Apple bridge helpers, invoice sharing and signup/privacy flows. |
| Web React tests | **36 passed, 5 suites** | APIbase/transport/auth/consent, documents and privacy flows. |
| iOS React production build | **Passed with CI=true** | Three pre-existing capacitor-razorpay TypeScript source-map warnings; not a Swift archive. |
| Web React production build | **Passed with CI=true** | Clean compile. |
| Native source checker | **Passed** | Purpose strings, Files visibility, StoreKit/Share and privacy resources. Revision2 offline native preparation/idempotency checks remain applicable: native sources/dependencies did not change in v3. |
| Backend import/compilation/dependencies | **Passed** | Both API route sets imported; six lifecycle hooks registered once. No startup/realDB calls in import inspection. Python compilation and pip consistency passed. |

## What the new compatibility tests exercise

- Old login body/token and new v2 login refer to one existing user/balance; old signed sessions survive without secret rotation.
- Original screenshot-only multipart proof, valid verification, wallet PIN and real generation logic complete using mocked provider/persistence. Retrying the same transaction through v2 returns the same bill with one fee debit and ledger entry.
- `/api/v2`, signed modern claims and iOS sessions cannot downgrade consent or external-purchase restrictions by using `/api` or omitting a platform header. Rate-limit buckets are shared.
- Legacy processing only for authenticated non-iOS legacy routing with an entirely absent choice record; no consent write/grant. Recorded false/null/invalid/obsolete choices block fallback. Web withdrawal stops later legacy AI processing while ordinary account access remains usable.
- Exactly three legacy GET document routes accept old valid owner-only query credentials; v2/signed modern/iOS deny them. Expired, deleted, wrong-owner, duplicate/conflicting credentials and unpaid bills remain blocked. Query credentials do not authenticate arbitrary APIs.
- Read-only upgrade checks preserve configuration and identify demo OTP, weak JWT/bootstrap, disabled compatibility, missing live SMS/admin and existing choice records. Uvicorn log redaction drops query parameters without losing route/status diagnostics.
- Prior Apple exactly-once credit/refund, wallet debit, iOS corporate rules, receipt tenant ownership/review snapshots, account erasure, scoped sharing and approved-proof fee-generation tests remain passing.

## Commands

Backend, in its test virtualenv with requirements-dev installed:

```bash
python -m pytest tests/test_access_log_privacy.py tests/test_api_contracts.py tests/test_apple_iap.py tests/test_ios_policy.py tests/test_wallet_debit_integrity.py tests/test_invoice_sharing.py tests/test_account_deletion.py tests/test_privacy_consent.py tests/test_otp_production_policy.py tests/test_manual_pay_tenant_scope.py tests/test_release_security.py tests/test_fee_receipt_approval.py tests/test_legacy_privacy_contract.py tests/test_document_compatibility.py tests/test_upgrade_preflight.py
```

iOS source:

```bash
CI=true npm test -- --watch=false --runInBand src/lib/apiContract.test.js src/lib/apiClient.test.js src/lib/appleIap.test.js src/lib/privacyConsent.test.js src/lib/invoiceDocuments.test.js src/pages/auth/Register.ios.test.jsx src/pages/app/PrivacyConsentFlows.test.jsx
CI=true npm run build
npm run mobile:check:ios
```

Web frontend:

```bash
CI=true npm test -- --watch=false --runInBand src/lib/apiContract.test.js src/lib/apiClient.test.js src/lib/privacyConsent.test.js src/lib/billDocuments.test.js src/pages/app/PrivacyConsentFlows.test.jsx
CI=true npm run build
```

PowerShell users run the same npm commands with `$env:CI='true'` set separately. Do not run old unspecified integration suites against production.

## Remaining real-environment checks

Follow DEPLOY_COMPATIBILITY.md and LOCAL_SETUP.md. Confirm actual service environment, supported MongoDB/indexes, live SMS/payment/Google processing arrangements, current Play Store client request contract, proxy routing/query-log handling, real receipt approval and account operations in staging. A valid opt-out or unauthorized/invalid transaction is intentionally blocked, not made compatible by bypass.

No live VPS deployment, actual currently published APK test, macOS archive/Swift compile/signing, signed IPA, physical iPhone or live StoreKit purchase/refund was performed. Configure Apple agreements/products/prices/notifications/reviewer accounts and use a fresh macOS workflow + TestFlight before App Review. Partial/advanced refunds and REFUND_REVERSED still need documented manual reconciliation.

Legacy clients retain two disclosed migration limits: their old permission UX cannot change from a backend deploy, and their original query-token download URLs can expose full login credentials. Current iOS/web use explicit permission and Bearer/file/scoped-link sharing. New server redaction cannot revoke tokens already exposed elsewhere. This release does not establish legal/provider compliance automatically.
