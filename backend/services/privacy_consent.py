"""Account-bound, versioned permission for optional third-party processing.

Reading the current database value on every provider entry prevents a cached
login response or another device's stale state from overriding withdrawal.
System camera/microphone/location permission is a separate authorization.

The authenticated legacy API contract preserves the already-installed client's
processing behavior only for accounts with no privacy-choice record at all.
That compatibility path is not recorded consent and does not alter the truthful
public preferences response. Any recorded choice is authoritative across API
versions; new iOS/modern sessions always require the current explicit choice.
"""
import os

from fastapi import HTTPException

from core.db import db
from core.security import now_iso

CONSENT_VERSION = "2026-10-23"
AI_CONSENT_MESSAGE = (
    "Allow Google Gemini processing in Privacy controls before using this AI feature. "
    "You can decline and enter expenses manually."
)
AI_UNAVAILABLE_MESSAGE = "AI processing is temporarily unavailable. Use manual expense entry or receipt review."


def processing_approved():
    """Production requires an operator's processor-terms/billing confirmation.

    This flag is not automatic verification of Google's billing or legal terms.
    Local development may use synthetic test data without that production flag.
    """
    production = any(os.getenv(name, "").strip().lower() in {"production", "prod"}
                     for name in ("APP_ENV", "ENV"))
    return not production or os.getenv("GEMINI_DATA_PROCESSING_APPROVED", "false").strip().lower() == "true"


def ai_available():
    from services.llm import has_gemini
    return bool(processing_approved() and has_gemini())


def _legacy_processing_contract(user):
    """Trust only the internal marker supplied by authenticated API routing.

    Missing markers, direct service calls and iOS sessions stay strict. This
    switch retires the old contract; it never grants or writes user permission.
    """
    return bool(
        user.get("_api_contract") == "legacy"
        and user.get("_client_platform") != "ios"
        and os.getenv("LEGACY_API_COMPAT_ENABLED", "true").strip().lower() == "true"
    )


def ai_processing_available(user):
    """Effective provider availability, separate from the public consent state.

    Legacy requests retain the installed client's existing provider setup.
    Modern/iOS processing requires the additional operator approval gate. The
    operator must maintain a suitable Google processing arrangement for both;
    this compatibility branch does not certify billing or legal compliance.
    """
    if _legacy_processing_contract(user):
        from services.llm import has_gemini
        return bool(has_gemini())
    return ai_available()


def _public_state(account):
    stored = (account or {}).get("privacy_consent") or {}
    if not isinstance(stored, dict):
        stored = {}
    current = stored.get("version") == CONSENT_VERSION
    return {
        "version": CONSENT_VERSION,
        "ai_allowed": bool(current and stored.get("ai_allowed") is True),
        "location_lookup_allowed": bool(current and stored.get("location_lookup_allowed") is True),
        "updated_at": stored.get("updated_at") if current else None,
        "ai_available": ai_available(),
    }


async def get_consent(user):
    """Return only current permissions; a missing/old disclosure is a decline."""
    try:
        account = await db.users.find_one(
            {"id": user.get("id")},
            {"privacy_consent": 1, "is_active": 1, "is_deleted": 1, "deletion_pending": 1},
        )
    except Exception as exc:
        raise HTTPException(503, "Privacy preferences could not be checked. Please try again.") from exc
    if not account or account.get("is_active", True) is False or account.get("is_deleted") or account.get("deletion_pending"):
        return _public_state(None)
    return _public_state(account)


async def save_consent(user, *, ai_allowed, location_lookup_allowed, version=CONSENT_VERSION):
    if version != CONSENT_VERSION:
        raise HTTPException(409, "Privacy information has changed. Refresh it before making a choice.")
    # Pydantic validates the public route. Keep the service boundary strict too.
    if type(ai_allowed) is not bool or type(location_lookup_allowed) is not bool:
        raise HTTPException(422, "Privacy choices must be true or false.")
    if ai_allowed and not ai_available():
        raise HTTPException(503, AI_UNAVAILABLE_MESSAGE)
    state = {"version": CONSENT_VERSION, "ai_allowed": ai_allowed,
             "location_lookup_allowed": location_lookup_allowed, "updated_at": now_iso()}
    try:
        query = {"id": user.get("id"), "is_deleted": {"$ne": True}, "deletion_pending": {"$ne": True}}
        # Inactive users may withdraw both choices, but may not grant processing.
        if ai_allowed or location_lookup_allowed:
            query["is_active"] = {"$ne": False}
        result = await db.users.update_one(
            query,
            {"$set": {"privacy_consent": state}},
        )
    except Exception as exc:
        raise HTTPException(503, "Privacy preferences could not be saved. Please try again.") from exc
    if not result.matched_count:
        raise HTTPException(401, "Sign in to update your privacy preferences.")
    return {**state, "ai_available": ai_available()}


async def require_ai_consent(user):
    if not await ai_processing_allowed(user):
        raise HTTPException(403, {"code": "AI_CONSENT_REQUIRED", "message": AI_CONSENT_MESSAGE})
    if not ai_processing_available(user):
        raise HTTPException(503, AI_UNAVAILABLE_MESSAGE)


async def ai_processing_allowed(user):
    """Evaluate dispatch policy without inferring or writing a consent grant.

    A real decline/withdrawal, an obsolete disclosure and even an invalid stored
    record disable legacy fallback. Re-read the account so stale login objects
    cannot erase a choice made on another device or by the updated web client.
    """
    if _legacy_processing_contract(user):
        try:
            account = await db.users.find_one(
                {"id": user.get("id")},
                {"privacy_consent": 1, "is_active": 1, "is_deleted": 1, "deletion_pending": 1},
            )
        except Exception as exc:
            raise HTTPException(503, "Privacy preferences could not be checked. Please try again.") from exc
        if not account or account.get("is_active", True) is False or account.get("is_deleted") or account.get("deletion_pending"):
            return False
        if "privacy_consent" not in account:
            return True
        # A malformed legacy record is never evidence of permission.
        stored = account.get("privacy_consent")
        return bool(isinstance(stored, dict) and stored.get("version") == CONSENT_VERSION
                    and stored.get("ai_allowed") is True)
    return (await get_consent(user))["ai_allowed"]
