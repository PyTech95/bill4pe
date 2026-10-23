# Revision 3 — shared backend compatibility

23 October 2026. Supersedes revision2. Read DEPLOY_COMPATIBILITY.md before deployment.

| Files | Change |
| --- | --- |
| backend/core/api_contract.py | Explicit legacy/v2 routing and bounded path normalization. |
| backend/core/security.py, routers/auth.py, routers/company.py | Signed modern claims and request-local contract markers; existing tokens and identities preserved. |
| backend/server.py, core/ios_policy.py, core/ratelimit.py | Both URL aliases on one service/DB; iOS checkout/account policies and rate limits cover both. |
| backend/services/privacy_consent.py, services/manual_flow_service.py | Preserve original authenticated legacy AI behavior only without a stored choice; modern opt-in and global withdrawal remain enforced. No inferred consent. |
| backend/services/document_auth.py, routers/bills.py, reports.py, expenses.py | Narrow legacy GET document adapter; modern Bearer-only paths and all ownership/deletion/payment guards. |
| backend/core/logging_filters.py, routers/health.py | Uvicorn query redaction and separate modern provider readiness. |
| backend/scripts/check_upgrade.py | Read-only pre-deploy checks of existing runtime settings; no seeds/indexes/payments. |
| Both frontend src/lib/api.js, apiContract.js and tests | Updated clients use /api/v2; normalize host, host/api or host/api/v2 settings. |
| Both frontend src/pages/Privacy.jsx | Accurate distinction between updated controls and legacy clients; migration limitations disclosed. |
| Backend compatibility tests | Added old-request/v2 cross-version regressions, document/consent boundaries, upgrade and log checks. |
| Docs/config templates | Controlled deployment, preserve DB/JWT/provider keys, staging checks and financial-safe rollback. |

No second database/wallet/user copy. No price, plan or balance reset. No automatic password/JWT rotation. No forced installed Android update is required for the covered original contracts; genuine consent withdrawal, missing providers, invalid/unauthorized transactions and deployment differences remain explicit limits.

Confirmed:254 backend tests,51 iOS tests,36 web tests; both React production builds and native source checks passed. Real server/APK/iPhone/provider validation remains required. Exact final source hashes and differences from revision2 are in APPLE_CHANGE_MANIFEST.json. Original revision2 security/privacy/payment fixes remain unless explicitly adapted above for legacy contracts.
