"""iOS acquisition policy and explicitly approved organizational access.

The platform marker is routing policy, not device attestation. A signed session
retains it so omitting a later HTTP header cannot change an iOS checkout route.
"""
from datetime import datetime, timezone
import re

from core.db import db


def native_ios_request(request) -> bool:
    headers = request.headers
    return (headers.get("x-bill4pe-platform", "").lower() == "ios"
            or headers.get("origin", "").lower() == "capacitor://localhost")


def ios_session(user) -> bool:
    return user.get("_client_platform") == "ios"


def _future(value) -> bool:
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return when > datetime.now(timezone.utc)
    except (TypeError, ValueError):
        return False


async def ios_company_access(user) -> dict:
    if user.get("user_type") != "corporate":
        return {"allowed": True, "status": "individual"}
    company = await db.companies.find_one({"id": user.get("company_id")})
    status = str((company or {}).get("subscription_status") or "inactive")
    reason = "Organization access is not active. Contact your company administrator."
    allowed = bool(company and user.get("is_active", True)
                   and user.get("role") in ("admin", "employee")
                   and company.get("ios_access_enabled") is True
                   and company.get("is_active", True))
    if status == "trial":
        allowed = allowed and _future((company or {}).get("trial_ends_at"))
    else:
        allowed = allowed and status == "active"
    expires_at = (company or {}).get("ios_access_expires_at")
    if expires_at:
        allowed = allowed and _future(expires_at)
    return {"allowed": bool(allowed), "status": status,
            "reason": None if allowed else reason,
            "expires_at": expires_at,
            "plan": (company or {}).get("subscription_plan"),
            "employee_limit": (company or {}).get("employee_limit")}


def external_purchase_path(path: str) -> bool:
    from core.api_contract import normalize_api_path
    path = normalize_api_path(path)
    return path.rstrip("/") in {
        "/api/payments/create-order", "/api/payments/razorpay/order",
        "/api/payments/merchant/create-order", "/api/wallet/recharge",
        "/api/company/wallet/recharge",
    } or bool(re.fullmatch(r"/api/manual-pay/[^/]+/fee-(?:order|verify)/?", path))


def account_management_path(path: str) -> bool:
    from core.api_contract import normalize_api_path
    path = normalize_api_path(path)
    # An expired corporate membership must not prevent account deletion.
    return path.rstrip("/") in {"/api/auth/me", "/api/auth/change-password", "/api/privacy/consent"}
