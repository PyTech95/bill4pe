#!/usr/bin/env python3
"""Read-only preflight against the existing service configuration, before restart.

Never seeds users, migrates documents, initializes indexes, sends OTP, invokes
AI, changes balances or prints secrets. Run under the actual service environment.
"""
import asyncio
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def environment_problems(env):
    problems = []
    for name in ("MONGO_URL", "DB_NAME", "JWT_SECRET"):
        value = env.get(name, "").strip()
        if not value or value.upper().startswith(("REPLACE", "CHANGE_ME", "EXAMPLE")):
            problems.append(f"Existing {name} is missing or a placeholder; preserve the real service configuration.")
    production = any(env.get(name, "").strip().lower() in {"prod", "production"} for name in ("APP_ENV", "ENV"))
    if production and len(env.get("JWT_SECRET", "")) < 32:
        problems.append("The production JWT secret is too short for this release. Plan a deliberate rotation; it signs users out.")
    if env.get("LEGACY_API_COMPAT_ENABLED", "true").strip().lower() != "true":
        problems.append("Legacy compatibility is disabled; keep it enabled while installed old Android/web clients are supported.")
    if production and env.get("ALLOW_MOCK_RECHARGE", "false").strip().lower() == "true":
        problems.append("Production mock funding must be disabled; configure real company funding instead.")
    if env.get("ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP", "false").strip().lower() == "true":
        problems.append("An admin password rotation is scheduled. Disable it unless that change is part of this rollout.")
    return problems


async def inspect_database(database, env):
    """Return non-identifying findings without modifying any collection."""
    from services.app_settings import normalize_otp_mode, effective_otp_mode
    findings = []
    runtime = await database.app_settings.find_one({"_id": "runtime"}, {"_id": 0}) or {}
    production = any(env.get(name, "").strip().lower() in {"prod", "production"} for name in ("APP_ENV", "ENV"))
    configured_mode = runtime.get("otp_mode", env.get("OTP_MODE", "production"))
    mode = effective_otp_mode(configured_mode, env)
    if mode == "disabled":
        findings.append(("FAIL", "OTP mode is invalid. Choose Demo/development or Live/production explicitly."))
    if production and mode == "development":
        findings.append(("WARN", "Screen OTP is explicitly enabled by OTP_ALLOW_DEMO_IN_PRODUCTION. SMS credentials are not required for Demo; this does not verify phone ownership or certify App Review readiness."))
    if production and mode == "production":
        if normalize_otp_mode(configured_mode) != "production":
            findings.append(("FAIL", "Existing OTP settings are not live. Screen OTP requires explicit server opt-in; otherwise configure live OTP before switching services."))
        key = str(runtime.get("otp_api_key") or env.get("MSG91_AUTH_KEY", "")).strip()
        if not key or key.upper().startswith(("REPLACE", "CHANGE_ME", "EXAMPLE")):
            findings.append(("FAIL", "Real MSG91 credentials are missing. Verify live SMS before switching services."))
        template_id = str(env.get("MSG91_OTP_TEMPLATE_ID", "")).strip()
        if not template_id or template_id.upper().startswith(("REPLACE", "CHANGE_ME", "EXAMPLE")):
            findings.append(("FAIL", "MSG91 OTP template is missing. Set MSG91_OTP_TEMPLATE_ID and verify live SMS before switching services."))
    admin = await database.users.find_one({"is_super_admin": True, "is_deleted": {"$ne": True}, "is_active": {"$ne": False}}, {"id": 1})
    if not admin and env.get("SUPER_ADMIN_EMAIL") and len(env.get("SUPER_ADMIN_PASSWORD", "")) < 12:
        findings.append(("FAIL", "New platform-admin bootstrap needs a unique password of at least 12 characters."))
    if not admin and not (env.get("SUPER_ADMIN_EMAIL") and env.get("SUPER_ADMIN_PASSWORD")):
        findings.append(("FAIL", "No active platform admin or explicit bootstrap is configured for manual receipt review."))
    if await database.users.count_documents({"user_type": "corporate", "role": "admin", "company_id": {"$ne": None}, "is_deleted": {"$ne": True}}):
        findings.append(("INFO", "Corporate admins exist. Confirm company.admin_id membership in staging; tenant access checks remain enforced."))
    choices = await database.users.count_documents({"privacy_consent": {"$exists": True}, "is_deleted": {"$ne": True}})
    if choices:
        findings.append(("INFO", f"{choices} account(s) already have privacy-choice records. Declined, null, invalid or obsolete records intentionally block legacy AI fallback; do not erase these choices."))
    if env.get("GEMINI_API_KEY", "") and env.get("GEMINI_DATA_PROCESSING_APPROVED", "false").strip().lower() != "true":
        findings.append(("WARN", "Legacy AI keeps its existing provider contract. Modern/iOS AI remains unavailable until processor approval is configured; no user consent is inferred."))
    findings.append(("OK", "Existing account/ledger configuration was read without creating users, collections or indexes."))
    return findings


async def main():
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
    sys.path.insert(0, str(ROOT))
    problems = environment_problems(os.environ)
    for message in problems:
        print("[FAIL] " + message)
    if problems:
        return 1
    from motor.motor_asyncio import AsyncIOMotorClient
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=10000)
    try:
        await asyncio.wait_for(client.admin.command("ping"), timeout=10)
        print("[OK] Existing database is reachable; connection details are hidden.")
        results = await inspect_database(client[os.environ["DB_NAME"]], os.environ)
        for status, message in results:
            print(f"[{status}] {message}")
        if any(status == "FAIL" for status, _ in results):
            return 1
        print("[OK] Preflight passed. This does not certify live SMS/payment/AI/Apple delivery or a zero-downtime rollout.")
        print("[NEXT] Keep the same DB_NAME, MONGO_URL, JWT_SECRET and provider keys; test old Android requests in staging before cutover.")
        return 0
    except Exception:
        print("[FAIL] Database/dependency inspection failed. No exception text or secrets were printed; verify the service environment.")
        return 1
    finally:
        client.close()


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except ImportError:
        print("[FAIL] Install requirements in the new release virtual environment before this check.")
        raise SystemExit(1)
