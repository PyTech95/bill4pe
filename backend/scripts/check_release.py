"""Read-only deployed-backend checks; does not send SMS, buy credits or invoke AI."""
import asyncio
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def placeholder(value):
    return not value or value.upper().startswith(("REPLACE", "CHANGE_ME", "EXAMPLE"))


async def main():
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
    production = any(os.getenv(k, "").strip().lower() in {"prod", "production"} for k in ("APP_ENV", "ENV"))
    problems = []
    for key in ("MONGO_URL", "DB_NAME", "JWT_SECRET"):
        if placeholder(os.getenv(key, "")):
            problems.append(f"Set a real {key} in the backend service environment.")
    if production and len(os.getenv("JWT_SECRET", "")) < 32:
        problems.append("Generate a unique production JWT_SECRET of at least 32 characters.")
    if os.getenv("ALLOW_MOCK_RECHARGE", "false").lower() == "true":
        problems.append("Disable ALLOW_MOCK_RECHARGE for this release.")
    if problems:
        for problem in problems:
            print("[FAIL] " + problem)
        return 1
    from core.db import client, db
    try:
        try:
            await asyncio.wait_for(client.admin.command("ping"), timeout=10)
        except Exception:
            print("[FAIL] Database connection failed; verify the existing service configuration.")
            return 1
        print("[OK] Database reachable; connection details were not printed.")
        from services.app_settings import get_runtime_settings
        settings = await get_runtime_settings()
        if production:
            if settings.get("otp_mode") != "production" or placeholder(str(settings.get("otp_api_key", ""))):
                problems.append("Configure a real MSG91 key and live OTP before offering phone login in production.")
            else:
                print("[OK] Live OTP configured. Send/verify a real test SMS separately.")
        else:
            print("[INFO] Development configuration; do not reuse it for App Review/production.")
        admin = await db.users.find_one({"is_super_admin": True, "is_deleted": {"$ne": True}, "is_active": {"$ne": False}}, {"id": 1})
        if not admin:
            problems.append("Create an explicit platform admin and confirm access to the Receipts review queue.")
        else:
            print("[OK] Active platform admin exists for human receipt review.")
        from services.privacy_consent import ai_available
        if ai_available():
            print("[OK] AI provider configured and processing gate open; verify account consent and a real request separately.")
        else:
            print("[WARN] AI is off. Manual entry/review works; configure Gemini and its processor-approval flag before advertising live AI features.")
        if production and os.getenv("APPLE_IAP_ENABLED", "false").lower() != "true":
            problems.append("Enable and configure Apple IAP before releasing the iOS paid-service flow.")
        for problem in problems:
            print("[FAIL] " + problem)
        if problems:
            return 1
        print("[OK] Backend checks passed. Run check_apple_iap.py and device/ASC checks separately.")
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except (KeyError, ValueError, ImportError):
        print("[FAIL] Backend dependencies or environment settings are incomplete. Install requirements and review .env.")
        raise SystemExit(1)
