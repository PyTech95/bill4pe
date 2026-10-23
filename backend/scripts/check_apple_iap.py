#!/usr/bin/env python3
"""Check deployed Apple IAP configuration without buying or granting credits.

Run with the backend virtualenv from any working directory. The existing
backend/.env is loaded without overriding exported service environment values.
Only required IAP indexes may be created, after a successful database ping.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import os
from pathlib import Path
import re
import sys

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def report(status, message):
    # Do not print exception text, connection strings, emails, tokens or secrets.
    print(f"[{status}] {message}")


def check_trust_roots(roots):
    """Configured roots must be the public Apple CA files shipped with this app."""
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding

    bundled = BACKEND_ROOT / "certs" / "apple"
    trusted = set()
    for filename in ("AppleRootCA-G2.cer", "AppleRootCA-G3.cer"):
        cert = x509.load_der_x509_certificate((bundled / filename).read_bytes())
        trusted.add(hashlib.sha256(cert.public_bytes(Encoding.DER)).digest())
    now = datetime.now(timezone.utc)
    for raw in roots:
        if hashlib.sha256(raw).digest() not in trusted:
            raise ValueError("Configured certificate does not match a bundled Apple trust root")
        cert = x509.load_der_x509_certificate(raw)
        if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
            raise ValueError("Apple trust certificate is outside its validity period")
    return len(set(hashlib.sha256(raw).digest() for raw in roots))


async def sandbox_status(database, settings, production_only):
    ids, emails = settings.sandbox_user_ids, settings.sandbox_emails
    report("INFO", f"Sandbox allowlist configured: {len(ids)} user ID entry/entries; {len(emails)} email entry/entries.")
    if not ids and not emails:
        status = "WARN" if production_only else "FAIL"
        report(status, "No Sandbox reviewer/test account is allowlisted. Configure APPLE_IAP_SANDBOX_USER_IDS or APPLE_IAP_SANDBOX_EMAILS before App Review/TestFlight.")
        return production_only
    choices = []
    if ids:
        choices.append({"id": {"$in": list(ids)}})
    if emails:
        choices.append({"email": {"$in": [re.compile(rf"^{re.escape(email)}$", re.IGNORECASE) for email in emails]}})
    accounts = await asyncio.wait_for(database.users.find(
        {"$or": choices},
        {"_id": 0, "id": 1, "email": 1, "user_type": 1, "company_id": 1, "is_active": 1},
    ).to_list(length=None), timeout=10)
    matched_ids = {str(account.get("id")) for account in accounts} & ids
    matched_emails = {str(account.get("email", "")).lower() for account in accounts} & emails
    eligible = [account for account in accounts
                if account.get("user_type", "individual") == "individual"
                and not account.get("company_id") and account.get("is_active", True)]
    report("INFO", f"Allowlist matches: {len(matched_ids)} ID entry/entries; {len(matched_emails)} email entry/entries; {len(accounts)} distinct account(s); {len(eligible)} active personal account(s).")
    if not eligible:
        report("WARN" if production_only else "FAIL", "No allowlisted active personal account can test credit purchases. Create/activate the intended reviewer account, then update its allowlist entry.")
        return production_only
    if len(matched_ids) != len(ids) or len(matched_emails) != len(emails):
        report("WARN", "Some allowlist entries do not match existing accounts. Confirm the App Review demo account is one of the eligible accounts.")
    report("OK", "Sandbox purchases are restricted to explicitly allowlisted eligible account(s).")
    return True


async def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--production-only", action="store_true",
                        help="Allow Production readiness without an eligible Sandbox reviewer/test account.")
    args = parser.parse_args(argv)
    os.chdir(BACKEND_ROOT)
    sys.path.insert(0, str(BACKEND_ROOT))
    try:
        from dotenv import load_dotenv
    except ImportError:
        report("FAIL", "Backend dependencies are missing. Activate the backend virtualenv and install backend/requirements.txt.")
        return 1
    load_dotenv(BACKEND_ROOT / ".env", override=False)
    if os.getenv("APPLE_IAP_ENABLED", "false").strip().lower() != "true":
        report("FAIL", "APPLE_IAP_ENABLED is not true. Complete the Apple product/certificate/account configuration, then enable IAP and rerun this check.")
        return 1
    missing = [key for key in ("MONGO_URL", "DB_NAME", "JWT_SECRET") if not os.getenv(key, "").strip()]
    if missing:
        report("FAIL", "Missing required backend environment setting(s): " + ", ".join(missing) + ". Load the intended backend/.env or service environment.")
        return 1
    client = None
    try:
        try:
            from services import apple_iap
            settings = apple_iap._load_settings()
        except Exception:
            report("FAIL", "Apple settings/dependencies could not load. Check APPLE_IAP_BUNDLE_ID, APPLE_IAP_APPLE_ID and APPLE_IAP_PRODUCTS_JSON; install backend/requirements.txt in this virtualenv.")
            return 1
        report("OK", f"Apple settings loaded; {len(settings.products)} distinct service-credit product(s).")
        try:
            roots = apple_iap._load_root_certificates()
            count = check_trust_roots(roots)
        except Exception:
            report("FAIL", "Apple root certificates are missing, unreadable, untrusted or expired. Set APPLE_IAP_ROOT_CERT_FILES to the absolute paths of backend/certs/apple/AppleRootCA-G2.cer and AppleRootCA-G3.cer from this release.")
            return 1
        report("OK", f"Trust roots checked: {count} bundled public Apple CA certificate(s).")
        try:
            from appstoreserverlibrary.models.Environment import Environment
            from appstoreserverlibrary.signed_data_verifier import SignedDataVerifier
            version = importlib.metadata.version("app-store-server-library")
            # Construct the same fail-closed verifier used by the service. No
            # invented JWS, purchase request or balance mutation is performed.
            SignedDataVerifier(roots, True, Environment.PRODUCTION, settings.bundle_id, settings.app_apple_id)
        except Exception:
            report("FAIL", "The official App Store Server Library could not initialize. Reinstall the pinned backend/requirements.txt dependencies and check the public Apple CA files.")
            return 1
        report("OK", f"Official App Store Server Library is installed ({version}); Production verifier initialized.")

        from core.db import client, db
        try:
            await asyncio.wait_for(client.admin.command("ping"), timeout=10)
            build_info = await asyncio.wait_for(client.admin.command("buildInfo"), timeout=10)
            version_array = build_info.get("versionArray") or []
            if len(version_array) >= 2:
                mongo_version = tuple(int(part) for part in version_array[:2])
            else:
                parts = re.match(r"^(\d+)\.(\d+)", str(build_info.get("version", "")))
                if not parts:
                    raise ValueError("Unrecognized MongoDB version")
                mongo_version = (int(parts.group(1)), int(parts.group(2)))
        except Exception:
            report("FAIL", "MongoDB connection/version check failed. Check MONGO_URL, DB_NAME, server availability and database-user permissions; no purchases or credits were changed.")
            return 1
        if mongo_version < (4, 2):
            report("FAIL", "MongoDB 4.2 or newer is required for the atomic Apple credit updates. Upgrade MongoDB before enabling purchases.")
            return 1
        report("OK", f"MongoDB ping succeeded; server {mongo_version[0]}.{mongo_version[1]} supports atomic update pipelines.")
        try:
            await asyncio.wait_for(apple_iap.initialize(), timeout=30)
            if not apple_iap._ready or "Production" not in apple_iap._verifiers:
                raise RuntimeError("Verifier is not ready")
        except Exception:
            report("FAIL", "Apple verifier/index initialization failed. Confirm index-creation permissions and resolve duplicate apple_app_account_token values before retrying; no purchases or credits were changed.")
            return 1
        report("OK", "Apple verifier and required IAP indexes are ready; no purchase, account-token or credit mutation was performed.")
        try:
            sandbox_ready = await sandbox_status(db, settings, args.production_only)
        except Exception:
            report("FAIL", "Sandbox allowlist account lookup failed. Check database read permissions and retry.")
            return 1
        if not sandbox_ready:
            return 1
        report("OK", "Backend readiness checks passed. Confirm matching App Store Connect products, review submission and a real sandbox-device purchase separately.")
        return 0
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        report("FAIL", "Readiness check cancelled.")
        raise SystemExit(130)
