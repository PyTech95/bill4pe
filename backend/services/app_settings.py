"""Runtime application settings managed by the Super Admin.

Secrets are never returned by the public settings endpoint. Environment values
remain the fallback so existing deployments keep working after this upgrade.
"""
import os

from core.db import db
from core.security import now_iso

def production_environment() -> bool:
    """Either deployment flag can require live OTP; DB settings cannot undo it."""
    return any(os.environ.get(name, "").strip().lower() in ("production", "prod")
               for name in ("APP_ENV", "ENV"))


def normalize_otp_mode(value) -> str:
    mode = str(value or "").strip().lower()
    if mode in ("production", "live", "prod"):
        return "production"
    if mode in ("development", "demo", "dev", "test"):
        return "development"
    # Unknown and corrupted settings must never expose a generated login code.
    return "disabled"


_env_otp_mode = normalize_otp_mode(os.environ.get("OTP_MODE", "production"))

DEFAULTS = {
    "otp_mode": _env_otp_mode,
    "otp_provider": os.environ.get("OTP_PROVIDER", "msg91").strip().lower(),
    "otp_api_key": os.environ.get("MSG91_AUTH_KEY", "").strip(),
    "otp_expiry_minutes": int(os.environ.get("OTP_EXPIRY_MINUTES", "5") or 5),
    "otp_resend_seconds": int(os.environ.get("OTP_RESEND_SECONDS", "60") or 60),
    "otp_max_requests": int(os.environ.get("OTP_MAX_REQUESTS", "5") or 5),
    "otp_lock_minutes": int(os.environ.get("OTP_LOCK_MINUTES", "15") or 15),
    "welcome_bonus": float(os.environ.get("WELCOME_BONUS", "50") or 50),
}


async def get_runtime_settings() -> dict:
    doc = await db.app_settings.find_one({"_id": "runtime"}, {"_id": 0}) or {}
    settings = {**DEFAULTS, **doc}
    settings["otp_mode"] = normalize_otp_mode(settings.get("otp_mode"))
    if production_environment():
        settings["otp_mode"] = "production"
        settings["otp_provider"] = "msg91"
    return settings


async def update_runtime_settings(patch: dict) -> dict:
    clean = {k: v for k, v in patch.items() if v is not None and k in DEFAULTS}
    if production_environment():
        clean["otp_mode"] = "production"
        clean["otp_provider"] = "msg91"
    clean["updated_at"] = now_iso()
    await db.app_settings.update_one({"_id": "runtime"}, {"$set": clean}, upsert=True)
    return await get_runtime_settings()


def public_settings(settings: dict) -> dict:
    return {
        "otp_mode": settings["otp_mode"],
        "otp_provider": settings["otp_provider"],
        "otp_expiry_minutes": settings["otp_expiry_minutes"],
        "otp_resend_seconds": settings["otp_resend_seconds"],
        "otp_max_requests": settings["otp_max_requests"],
        "otp_lock_minutes": settings["otp_lock_minutes"],
        "welcome_bonus": settings["welcome_bonus"],
        "otp_api_key_configured": bool(settings.get("otp_api_key")),
    }
