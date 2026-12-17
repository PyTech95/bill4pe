"""Runtime application settings managed by the Super Admin.

Secrets are never returned by the public settings endpoint. Environment values
remain the fallback so existing deployments keep working after this upgrade.
"""
import os

from core.db import db
from core.security import now_iso

def production_environment(env=None) -> bool:
    """Check deployment flags without changing the rest of the app's policy."""
    env = os.environ if env is None else env
    return any(env.get(name, "").strip().lower() in ("production", "prod")
               for name in ("APP_ENV", "ENV"))


def live_otp_required(env=None) -> bool:
    """Demo on a production server requires an explicit server-only opt-in.

    This flag permits the Admin's Demo/Live choice; it does not force Demo,
    and a missing SMS configuration must never trigger an automatic fallback.
    """
    env = os.environ if env is None else env
    return (production_environment(env)
            and env.get("OTP_ALLOW_DEMO_IN_PRODUCTION", "false").strip().lower() != "true")


def normalize_otp_mode(value) -> str:
    mode = str(value or "").strip().lower()
    if mode in ("production", "live", "prod"):
        return "production"
    if mode in ("development", "demo", "dev", "test"):
        return "development"
    # Unknown and corrupted settings must never expose a generated login code.
    return "disabled"


def effective_otp_mode(value, env=None) -> str:
    return "production" if live_otp_required(env) else normalize_otp_mode(value)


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
    "referral_bonus": float(os.environ.get("REFERRAL_BONUS", "50") or 50),
}


def bonus_amount(value, fallback=0.0) -> float:
    """Clean an admin-set rupee amount: never negative, rounded to paise."""
    try:
        amount = float(value)
    except (TypeError, ValueError):
        amount = float(fallback)
    if amount != amount or amount in (float("inf"), float("-inf")):
        amount = float(fallback)
    return round(max(0.0, amount), 2)


async def get_runtime_settings() -> dict:
    doc = await db.app_settings.find_one({"_id": "runtime"}, {"_id": 0}) or {}
    settings = {**DEFAULTS, **doc}
    # One cleaned value is used for crediting wallets and for every screen.
    settings["welcome_bonus"] = bonus_amount(settings.get("welcome_bonus"), DEFAULTS.get("welcome_bonus", 0))
    settings["referral_bonus"] = bonus_amount(settings.get("referral_bonus"), DEFAULTS.get("referral_bonus", 0))
    settings["otp_mode"] = effective_otp_mode(settings.get("otp_mode"))
    if production_environment() and settings["otp_mode"] == "production":
        settings["otp_provider"] = "msg91"
    return settings


async def update_runtime_settings(patch: dict) -> dict:
    clean = {k: v for k, v in patch.items() if v is not None and k in DEFAULTS}
    if live_otp_required():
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
        "referral_bonus": settings["referral_bonus"],
        "otp_api_key_configured": bool(settings.get("otp_api_key")),
    }


async def get_welcome_bonus() -> float:
    return (await get_runtime_settings())["welcome_bonus"]


async def get_referral_bonus() -> float:
    return (await get_runtime_settings())["referral_bonus"]
