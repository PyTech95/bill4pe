# MSG91 delivery configuration fix — 23 October 2026

**Later clarification:** the operator currently needs existing screen OTP, with no MSG91 setup yet. The subsequent `OTP_SCREEN_COMPATIBILITY.md` patch adds an explicit server-only Demo opt-in while keeping production defaults live. The live-MSG91 requirements below apply when Admin Live mode is selected; they do not block explicitly enabled Demo mode.

The previous revision 3 backend omitted the MSG91 OTP template ID from its send request. This fix adds server-only `MSG91_OTP_TEMPLATE_ID`, requires it before consuming a production resend window, and supplies the provider key in the `authkey` header. The existing runtime admin key or `MSG91_AUTH_KEY` remains the key source. Verification remains key-only. Development mode and production protections retain their previous boundaries.

This fix does not activate the new backend. On the inspected VPS, `/api/health` returned 200 but `/api/v2/version` returned 404 locally and publicly because the old process was still running. Deploy the prepared dual-route backend after production configuration, backups and compatibility checks. Keep existing account/database/JWT/ledger configuration. See DEPLOY_COMPATIBILITY.md.

Validation after the fix: 42 focused OTP/preflight tests passed; all 15 documented isolated backend suites passed with **264 tests**. No frontend code or dependency changes were made. Actual SMS delivery and live Android/iOS behavior remain to be verified. Historical live-server integration tests were also discovered during a broader run, but that run failed because their required server URL, credentials and `/app/frontend/.env` were not available; they are not certified by the isolated test result.

Official request contract: https://docs.msg91.com/otp/sendotp
