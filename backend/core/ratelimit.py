"""Basic in-memory rate limiting for sensitive routes (auth + payments).

Sliding-window counter keyed by client IP + route bucket. This is deliberately
lightweight (single-instance, in-process) — enough to blunt brute-force logins
and welcome-bonus registration abuse. For multi-instance production, swap the
store for Redis.
"""
import ipaddress
import time
from collections import defaultdict, deque

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

# bucket_prefix -> (max_requests, window_seconds)
RULES = {
    "/api/auth/login": (10, 60),
    "/api/auth/register": (5, 60),
    "/api/auth/otp": (10, 60),
    "/api/payments": (30, 60),
    "/api/contact": (5, 60),
}

_hits: dict = defaultdict(deque)


def _rule_for(path: str):
    from core.api_contract import normalize_api_path
    path = normalize_api_path(path)
    for prefix, rule in RULES.items():
        if path.startswith(prefix):
            return prefix, rule
    return None, None


_PROXY_NETWORKS = tuple(ipaddress.ip_network(net) for net in (
    "127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
))


def _is_trusted_proxy(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(ip in net for net in _PROXY_NETWORKS)


def client_ip(request) -> str:
    """The address that actually connected, or the one our own proxy saw.

    X-Forwarded-For is written by the client first and by each proxy after it,
    so its first entry is whatever the caller chose. Only when the direct peer
    is our own reverse proxy (loopback/private, e.g. nginx on the VPS) do we
    use the entry that proxy appended: the last one, or X-Real-IP.
    """
    peer = request.client.host if request.client else ""
    if peer and not _is_trusted_proxy(peer):
        return peer
    forwarded = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
    if forwarded:
        return forwarded[-1]
    real_ip = request.headers.get("x-real-ip", "").strip()
    return real_ip or peer or "unknown"


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        path = request.url.path
        prefix, rule = _rule_for(path)
        if rule is None:
            return await call_next(request)

        max_req, window = rule
        key = f"{client_ip(request)}:{prefix}"
        now = time.time()
        q = _hits[key]
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= max_req:
            retry = int(window - (now - q[0])) + 1
            return JSONResponse(
                {"detail": "Too many requests. Please slow down and try again shortly."},
                status_code=429,
                headers={"Retry-After": str(retry)},
            )
        q.append(now)
        return await call_next(request)
