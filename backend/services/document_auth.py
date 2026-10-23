"""Narrow authentication adapter for installed legacy document-download clients.

New clients use Bearer authentication. A legacy query credential is accepted
only on the three original read-only document routes, never as general API
authentication. Signed modern/iOS sessions cannot downgrade to that adapter.
"""
import re

import jwt
from fastapi import HTTPException

from core.api_contract import legacy_api_compat_enabled, modern_request
from core.config import JWT_SECRET
from core.security import PUBLIC_USER_PROJECTION


_LEGACY_DOCUMENT = re.compile(r"/api/(?:bills/[^/]+/pdf|reports/[^/]+/pdf|expenses/export\.csv)/?\Z")


async def authenticate_document(*, request=None, token=None, creds=None, database, allow_inactive=False):
    query_present = token is not None
    header_token = getattr(creds, "credentials", None)
    if request is not None:
        if len(request.query_params.getlist("token")) > 1 or len(request.headers.getlist("authorization")) > 1:
            raise HTTPException(401, "Use one signed-in session for this download")
        if request.headers.get("authorization") and header_token is None:
            raise HTTPException(401, "Use Bearer authentication for this download")
    if query_present and header_token is not None and token != header_token:
        raise HTTPException(401, "Download credentials do not match")
    credential = token if query_present else header_token
    if not credential:
        raise HTTPException(401, "Not authenticated")
    try:
        payload = jwt.decode(credential, JWT_SECRET, algorithms=["HS256"], options={"require": ["uid", "exp"]})
        uid = payload["uid"]
        if not isinstance(uid, str) or not uid:
            raise ValueError("Invalid account")
    except (jwt.PyJWTError, ValueError, KeyError):
        raise HTTPException(401, "Invalid token") from None
    legacy_query = False
    if query_present:
        # Missing Request means an internal caller, never legacy authentication.
        if (not legacy_api_compat_enabled() or request is None or not _LEGACY_DOCUMENT.fullmatch(request.url.path)
                or modern_request(request, payload)):
            raise HTTPException(401, "Download with your signed-in session; create an invoice share link for recipients")
        legacy_query = True
    account = await database.users.find_one({"id": uid}, PUBLIC_USER_PROJECTION)
    if (not account or account.get("is_deleted") or account.get("deletion_pending")
            or account.get("deletion_status") in ("pending", "complete")):
        raise HTTPException(401, "Account is no longer available")
    if account.get("is_active", True) is False and not allow_inactive:
        raise HTTPException(403, "This account is inactive")
    return account, legacy_query


def document_headers(content_disposition, *, legacy_query=False):
    headers = {
        "Content-Disposition": content_disposition,
        "Cache-Control": "private, no-store, max-age=0",
        "Pragma": "no-cache",
        "Referrer-Policy": "no-referrer",
        # Do not sandbox native PDF rendering: these are already generated
        # PDF/CSV responses, never HTML or a place to execute user markup.
        "Content-Security-Policy": "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        "X-Content-Type-Options": "nosniff",
        "X-Robots-Tag": "noindex, nofollow, noarchive",
    }
    if legacy_query:
        headers["Deprecation"] = "true"
        headers["Link"] = '<https://bill4pe.com/privacy>; rel="deprecation"'
    return headers
