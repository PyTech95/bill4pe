# Bill4Pe web/backend — Revision 3

Read [DEPLOY_COMPATIBILITY.md](DEPLOY_COMPATIBILITY.md), then [LOCAL_SETUP.md](LOCAL_SETUP.md) and [APPLE_SETUP_GUIDE.md](APPLE_SETUP_GUIDE.md). Use this release instead of earlier ZIP contents.

Existing installed Android/cached web keeps `/api`. These updated frontends use `/api/v2`. The backend mounts both on one service with the same users, database, balances and ledgers. Signed iOS/modern sessions remain strict on the legacy alias. Existing JWT sessions survive when the real secret is preserved.

Legacy AI behavior is an explicit original processing contract only for accounts with no choice record; it is not newly recorded consent. Any actual decline/withdrawal applies across versions. New clients collect current explicit choices. Legacy document-query compatibility is narrow, owner-only and retains an old-client credential-exposure limitation; updated clients use Bearer/file/scoped links.

Keep `LEGACY_API_COMPAT_ENABLED=true` while supporting unchanged clients. Preserve actual `.env`, DB and provider configuration. Run `scripts/check_upgrade.py` before server cutover; no production deployment is performed by pushing an iOS GitHub build. Python3.12/Node24 are the verified setup; requirements and lockfiles are included. No built-in shared admin password is provided.

[APPLE_VERIFICATION.md](APPLE_VERIFICATION.md) contains exact test commands and remaining physical/native/provider checks. [REVISION_3_CHANGES.md](REVISION_3_CHANGES.md) and APPLE_CHANGE_MANIFEST.json identify changes.
