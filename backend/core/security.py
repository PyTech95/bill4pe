"""Authentication helpers: JWT tokens, password hashing, current-user dependency."""
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from datetime import datetime, timezone, timedelta
import bcrypt
import jwt

from core.config import JWT_SECRET
from core.db import db


bearer = HTTPBearer(auto_error=False)
PUBLIC_USER_PROJECTION = {"_id": 0, "password": 0, "wallet_pin_hash": 0,
                          "apple_iap_credits": 0, "apple_iap_refunds": 0,
                          "apple_iap_refund_reversals": 0, "wallet_fee_debits": 0,
                          "apple_iap_sandbox_allowed": 0}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def hash_pw(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def check_pw(pw: str, hashed: str) -> bool:
    return bcrypt.checkpw(pw.encode(), hashed.encode())


def make_token(uid: str, client_platform: str | None = None, api_contract: int | None = None) -> str:
    payload = {"uid": uid, "exp": datetime.now(timezone.utc) + timedelta(days=30)}
    if client_platform == "ios":
        payload["client_platform"] = "ios"
    if api_contract == 2 or client_platform == "ios":
        payload["api_contract"] = 2
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def decode_uid(token: str) -> str:
    """Decode a JWT and return the user id. Raises 401 on failure."""
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        return payload["uid"]
    except jwt.PyJWTError:
        raise HTTPException(401, "Invalid token")


async def get_current_user(request: Request, creds: HTTPAuthorizationCredentials = Depends(bearer)):
    if not creds:
        raise HTTPException(401, "Not authenticated")
    from core.api_contract import modern_request, normalize_api_path, legacy_api_compat_enabled
    uid = decode_uid(creds.credentials)
    payload = jwt.decode(creds.credentials, JWT_SECRET, algorithms=["HS256"])
    # Never expose password/PIN hashes through dependency-injected user objects.
    user = await db.users.find_one(
        {"id": uid},
        PUBLIC_USER_PROJECTION,
    )
    if not user:
        raise HTTPException(401, "User not found")
    # These are request-local routing facts, never values trusted from a user
    # profile or a client body. No permission is inferred or written here.
    user.pop("_client_platform", None)
    user["_api_contract"] = ("v2" if modern_request(request, payload)
                             or not legacy_api_compat_enabled() else "legacy")
    if user.get("is_deleted"):
        if request.method == "DELETE" and normalize_api_path(request.url.path).rstrip("/") == "/api/auth/me":
            return user
        raise HTTPException(401, "This account has been deleted.")
    from core.ios_policy import (native_ios_request, ios_company_access,
                                 external_purchase_path, account_management_path)
    if native_ios_request(request) or payload.get("client_platform") == "ios":
        user["_client_platform"] = "ios"
        access = await ios_company_access(user)
        user["ios_organization_access"] = access
        if not access["allowed"] and not account_management_path(request.url.path):
            raise HTTPException(403, access["reason"])
        if request.method == "POST" and external_purchase_path(request.url.path):
            raise HTTPException(403, "Digital service credits on iOS must be purchased with Apple In-App Purchase.")
    if user.get("is_active", True) is False and not account_management_path(request.url.path):
        raise HTTPException(403, "This account is inactive.")
    return user
