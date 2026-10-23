> Historical revision 2 record. Revision 3 supersedes its shared-client consent/download behavior and counts; read REVISION_3_CHANGES.md and DEPLOY_COMPATIBILITY.md.

# Revision 2 — changes and verification

23 October 2026. Use this source instead of the earlier delivery.

## Behavior changes

- iOS individual digital service fees use Apple consumable credits; merchant UPI payments remain separate. Existing approved organization access remains; corporate signup, plan checkout and recharge acquisition are unavailable in native iOS.
- Explicit account-bound Gemini consent gates every AI entry point. Declining permits manual expense entry and private, authorized human receipt review. Precise location is requested by an explicit action; optional OpenStreetMap lookup is separately disclosed.
- Real human review screens are available to the web platform administrator and the actual company administrator. Receipt access is tenant scoped. Decisions bind to the receipt the reviewer opened; replacing evidence requires reopening.
- Fee checkout, fee verification and bill generation require approved proof. A pending checkout binds and freezes its evidence. Wallet/Apple financial retries preserve duplicate-safety checks.
- Account deletion disables access first, clears personal uploads/OCR/drafts/consent/share links and retains only restricted financial/refund/replay data. Failed cleanup retries automatically; a settling sweep removes late personal-data writes.
- Invoice exports use authenticated PDF requests; public sharing uses an expiring, revocable invoice-only link. Login credentials no longer appear in PDF/report/CSV URLs.
- Visible Privacy/Terms/Support and pre-PIN account deletion; accurate policy and receipt-check wording.
- Live OTP is enforced in production; shared default admin credentials removed; local setup generates unique secrets. Minimal tested Python runtime dependencies and read-only release checks are included.
- Native privacy resource, permission strings, Files visibility and Share plugin configuration are prepared consistently in local and GitHub builds. Workflow verifies Xcode/iOS SDK and archive metadata.

## Verified in this environment

- 188 backend regression tests in 10 explicitly selected suites: passed. Includes StoreKit signed transaction fixtures, duplicate/refund protection, wallet integrity, iOS policy, consent, deletion, tenant review, production OTP, secure sharing and proof-bound fee checkout.
- iOS React frontend: 38 tests in 5 suites passed.
- Web React frontend: 23 tests in 3 suites passed.
- Both production React builds passed. The iOS build reports three pre-existing capacitor-razorpay missing-TypeScript-source-map warnings; the web build compiled cleanly.
- Native source/configuration checker passed. Python dependency consistency and local environment initializer checks passed.
- Additional offline native project/idempotency and manual-review component checks passed during the audit.

## Required on your infrastructure

These checks used isolated mocks and offline fixtures. They are not a live MongoDB deployment, live Gemini/SMS/Razorpay/Apple test, physical iPhone test or signed IPA.

Configure and deploy the actual backend/web environment first, configure your Apple agreements/prices/products/reviewer accounts, create a fresh macOS GitHub build and test it through TestFlight. Follow LOCAL_SETUP.md and APPLE_SETUP_GUIDE.md. No GitHub push, live deployment or Apple submission was performed here.

Approval remains Apple's decision. Full refunds/revocations are automatic; partial/advanced refunds and REFUND_REVERSED require monitored manual reconciliation as documented. Establish the actual operational retention/backup policy and keep privacy declarations accurate.

APPLE_CHANGE_MANIFEST.json lists file-level differences from the earlier source, with hashes for the final packaged files. Generated dependencies/builds/private configuration and historical internal reports are excluded from the ZIP.
