"""Explicit screen OTP keeps old clients and installed iOS payloads compatible.

These routes use a fresh in-memory database and never load server startup hooks
or contact an OTP provider.
"""
import os

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_screen_otp_route_tests")
os.environ.setdefault("JWT_SECRET", "screen-otp-route-test-only-long-secret")

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

from core import ios_policy, security
from routers import auth
from services import app_settings, otp, referrals


@pytest.fixture
def context(monkeypatch):
    database = AsyncMongoMockClient().screen_otp_routes
    for module in (auth, security, ios_policy, app_settings, otp, referrals):
        monkeypatch.setattr(module, "db", database)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.setenv("OTP_ALLOW_DEMO_IN_PRODUCTION", "true")
    monkeypatch.setattr(app_settings, "DEFAULTS", {
        "otp_mode": "development", "otp_provider": "msg91", "otp_api_key": "",
        "otp_expiry_minutes": 5, "otp_resend_seconds": 60,
        "otp_max_requests": 5, "otp_lock_minutes": 15, "welcome_bonus": 50,
    })
    monkeypatch.setattr(otp, "MSG91_AUTH_KEY", "")
    monkeypatch.setattr(otp, "MSG91_OTP_TEMPLATE_ID", "")

    def provider_forbidden(*args, **kwargs):
        raise AssertionError("Screen OTP must not contact a live provider")

    monkeypatch.setattr(otp.httpx, "AsyncClient", provider_forbidden)
    app = FastAPI()
    app.include_router(auth.router, prefix="/api")
    app.include_router(auth.router, prefix="/api/v2")
    return database, TestClient(app)


@pytest.mark.asyncio
@pytest.mark.parametrize("request_prefix,verify_prefix,ios", [
    ("/api", "/api", False),
    ("/api/v2", "/api/v2", True),
    ("/api", "/api/v2", True),
    ("/api/v2", "/api", False),
])
async def test_screen_code_signs_in_same_existing_account_across_contracts(
    context, request_prefix, verify_prefix, ios
):
    database, http = context
    await database.users.insert_one({
        "id": "existing-person", "phone": "+919000000021",
        "email": "existing@example.com", "user_type": "individual",
        "wallet_balance": 137, "password": "private-password-hash",
    })
    old_token = security.make_token("existing-person")
    headers = {"X-Bill4Pe-Platform": "ios"} if ios else {}
    sent = http.post(request_prefix + "/auth/otp/request", headers=headers,
                     json={"phone": "9000000021"})
    assert sent.status_code == 200, sent.text
    data = sent.json()
    code = data["development_otp"]
    assert data["mode"] == "development"  # Existing Android/web contract.
    assert len(code) == 4 and code.isdigit()
    assert data["demo_hint"] == f"Demo OTP: {code}"  # Installed iOS display.
    assert data["otp_length"] == 4 and data["resend_seconds"] == 60

    verified = http.post(verify_prefix + "/auth/otp/verify", headers=headers,
                         json={"phone": "9000000021", "otp": code})
    assert verified.status_code == 200, verified.text
    session = verified.json()
    assert session["user"]["id"] == "existing-person"
    assert session["user"]["wallet_balance"] == 137
    assert "password" not in session["user"]
    claims = jwt.decode(session["token"], security.JWT_SECRET, algorithms=["HS256"])
    if verify_prefix == "/api/v2" or ios:
        assert claims["api_contract"] == 2
    else:
        assert "api_contract" not in claims
    assert claims.get("client_platform") == ("ios" if ios else None)

    # Existing sessions still resolve the same account without a new ledger entry.
    old_session = http.get("/api/auth/me", headers={"Authorization": "Bearer " + old_token})
    assert old_session.status_code == 200, old_session.text
    assert old_session.json()["id"] == "existing-person"
    assert await database.users.count_documents({}) == 1
    assert await database.wallet_txns.count_documents({}) == 0
    assert await database.wallet_ledger.count_documents({}) == 0
    assert http.post(verify_prefix + "/auth/otp/verify", headers=headers,
                     json={"phone": "9000000021", "otp": code}).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["/api", "/api/v2"])
async def test_existing_phone_only_signup_shape_keeps_one_account_and_welcome_credit(context, prefix):
    database, http = context
    # Original phone-only payload has neither an email nor modern-only fields.
    sent = http.post(prefix + "/auth/otp/request", json={"phone": "9000000022", "name": "Test User"})
    assert sent.status_code == 200, sent.text
    code = sent.json()["development_otp"]
    verified = http.post(prefix + "/auth/otp/verify", json={
        "phone": "9000000022", "name": "Test User", "otp": code,
    })
    assert verified.status_code == 200, verified.text
    assert verified.json()["user"]["wallet_balance"] == 50
    assert await database.users.count_documents({}) == 1
    assert await database.wallet_txns.count_documents({"reason": "Welcome bonus"}) == 1
    assert http.post(prefix + "/auth/otp/verify", json={
        "phone": "9000000022", "otp": code,
    }).status_code == 401
    assert await database.users.count_documents({}) == 1
    assert await database.wallet_txns.count_documents({}) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["/api", "/api/v2"])
async def test_production_route_does_not_expose_screen_code_without_operator_opt_in(context, monkeypatch, prefix):
    database, http = context
    monkeypatch.delenv("OTP_ALLOW_DEMO_IN_PRODUCTION")
    await database.users.insert_one({"id": "existing-person", "phone": "+919000000023"})
    response = http.post(prefix + "/auth/otp/request", json={"phone": "9000000023"})
    assert response.status_code == 503, response.text
    assert set(response.json()) == {"detail"}
    assert "configured" in response.json()["detail"]
    assert await database.development_otps.count_documents({}) == 0
