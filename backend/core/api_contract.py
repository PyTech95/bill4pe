"""Explicit API contract selection; platform headers are not device attestation.

Installed Android clients keep their original /api request shape. New clients
use /api/v2 and receive a signed contract claim. That claim and iOS sessions
remain modern even if a later request omits the header or uses a legacy URL.
"""
import os


def legacy_api_compat_enabled() -> bool:
    return os.getenv("LEGACY_API_COMPAT_ENABLED", "true").strip().lower() == "true"


def normalize_api_path(path: str) -> str:
    if path == "/api/v2" or path.startswith("/api/v2/"):
        return "/api" + path[len("/api/v2"):]
    return path


def modern_request(request, payload=None) -> bool:
    from core.ios_policy import native_ios_request
    payload = payload or {}
    path = request.url.path
    return bool(path == "/api/v2" or path.startswith("/api/v2/")
                or native_ios_request(request)
                or payload.get("client_platform") == "ios"
                or payload.get("api_contract") in (2, "v2"))
