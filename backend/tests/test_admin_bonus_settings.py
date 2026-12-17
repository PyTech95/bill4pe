"""The Super Admin's welcome and referral bonus amounts are the only source of truth.

Whatever the admin saves (20, 40, 0 ...) must be what signup credits, what the
public settings endpoint returns for every app screen, and what the referral
endpoints report. Uses an in-memory database; no server startup hooks.
"""
import os

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_admin_bonus_tests")
os.environ.setdefault("JWT_SECRET", "admin-bonus-settings-test-only-long-secret")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

from core import ios_policy, security
from routers import auth, referrals as referrals_router, superadmin
from services import app_settings, otp, referrals


@pytest.fixture
def context(monkeypatch):
    database = AsyncMongoMockClient().admin_bonus_settings
    for module in (auth, security, ios_policy, app_settings, otp, referrals,
                   referrals_router, superadmin):
        monkeypatch.setattr(module, "db", database)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.setattr(app_settings, "DEFAULTS", {
        "otp_mode": "development", "otp_provider": "msg91", "otp_api_key": "",
        "otp_expiry_minutes": 5, "otp_resend_seconds": 60,
        "otp_max_requests": 5, "otp_lock_minutes": 15,
        "welcome_bonus": 50.0, "referral_bonus": 50.0,
    })
    monkeypatch.setattr(otp, "MSG91_AUTH_KEY", "")

    def provider_forbidden(*args, **kwargs):
        raise AssertionError("Tests must not contact a live OTP provider")

    monkeypatch.setattr(otp.httpx, "AsyncClient", provider_forbidden)
    app = FastAPI()
    for router in (auth.router, referrals_router.router, superadmin.router):
        app.include_router(router, prefix="/api")
    app.dependency_overrides[superadmin.require_super_admin] = lambda: {"id": "root"}
    return database, TestClient(app)


def admin_sets(http, **amounts):
    res = http.put("/api/superadmin/runtime-settings", json=amounts)
    assert res.status_code == 200, res.text
    return res.json()


def register(http, email, referrer_code=None):
    res = http.post("/api/auth/register", json={
        "email": email, "password": "secret123", "name": email.split("@")[0],
        "referrer_code": referrer_code,
    })
    assert res.status_code == 200, res.text
    return res.json()


async def credits(database, uid):
    return sorted(t["amount"] for t in await database.wallet_txns.find({"user_id": uid}).to_list(50))


def test_defaults_are_used_until_the_admin_saves_a_value(context):
    _, http = context
    res = http.get("/api/auth/public-settings")
    data = res.json()
    assert data["welcome_bonus"] == 50 and data["referral_bonus"] == 50
    assert res.headers["cache-control"] == "no-store"  # admin changes show at once


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", [20, 40, 0, 12.5])
async def test_email_signup_credits_exactly_the_admin_welcome_bonus(context, amount):
    database, http = context
    saved = admin_sets(http, welcome_bonus=amount)
    assert saved["welcome_bonus"] == amount
    assert http.get("/api/superadmin/runtime-settings").json()["welcome_bonus"] == amount
    assert http.get("/api/auth/public-settings").json()["welcome_bonus"] == amount

    user = register(http, f"person{int(amount * 10)}@example.com")["user"]
    assert user["wallet_balance"] == amount
    assert await credits(database, user["id"]) == [amount]


@pytest.mark.asyncio
async def test_phone_signup_credits_the_admin_welcome_bonus(context):
    database, http = context
    admin_sets(http, welcome_bonus=20)
    sent = http.post("/api/auth/otp/request", json={"phone": "9000000031"})
    assert sent.status_code == 200, sent.text
    code = sent.json()["development_otp"]
    res = http.post("/api/auth/otp/verify", json={
        "phone": "9000000031", "otp": code, "email": "phone31@example.com", "name": "Phone"})
    assert res.status_code == 200, res.text
    user = res.json()["user"]
    assert user["wallet_balance"] == 20
    assert await credits(database, user["id"]) == [20]


@pytest.mark.asyncio
async def test_changing_the_amount_applies_to_the_next_signup(context):
    _, http = context
    admin_sets(http, welcome_bonus=20)
    assert register(http, "first@example.com")["user"]["wallet_balance"] == 20
    admin_sets(http, welcome_bonus=40)
    assert http.get("/api/auth/public-settings").json()["welcome_bonus"] == 40
    assert register(http, "second@example.com")["user"]["wallet_balance"] == 40


@pytest.mark.asyncio
async def test_referral_uses_the_admin_referral_bonus_everywhere(context):
    database, http = context
    admin_sets(http, welcome_bonus=20, referral_bonus=30)
    assert http.get("/api/auth/public-settings").json()["referral_bonus"] == 30

    friend = register(http, "friend@example.com")["user"]
    code = (await database.users.find_one({"id": friend["id"]}))["referral_code"]
    assert http.get(f"/api/referrals/validate/{code}").json()["bonus"] == 30

    newcomer = register(http, "newcomer@example.com", referrer_code=code)["user"]
    assert newcomer["wallet_balance"] == 50  # 20 welcome + 30 referral
    assert await credits(database, newcomer["id"]) == [20, 30]
    assert await credits(database, friend["id"]) == [20, 30]

    token = security.make_token(friend["id"])
    mine = http.get("/api/referrals/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert mine["bonus_per_referral"] == 30
    assert mine["total_earnings"] == 30
    assert mine["referrals"][0]["bonus"] == 30


@pytest.mark.asyncio
async def test_old_referral_history_keeps_the_amount_actually_paid(context):
    database, http = context
    admin_sets(http, referral_bonus=50)
    friend = register(http, "history@example.com")["user"]
    code = (await database.users.find_one({"id": friend["id"]}))["referral_code"]
    register(http, "joined-early@example.com", referrer_code=code)
    admin_sets(http, referral_bonus=25)
    token = security.make_token(friend["id"])
    mine = http.get("/api/referrals/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert mine["bonus_per_referral"] == 25
    assert mine["referrals"][0]["bonus"] == 50


@pytest.mark.asyncio
async def test_zero_referral_bonus_records_the_referral_without_credits(context):
    database, http = context
    admin_sets(http, welcome_bonus=0, referral_bonus=0)
    friend = register(http, "zero-friend@example.com")["user"]
    code = (await database.users.find_one({"id": friend["id"]}))["referral_code"]
    newcomer = register(http, "zero-new@example.com", referrer_code=code)["user"]
    assert newcomer["wallet_balance"] == 0
    assert await database.referrals.count_documents({"referee_id": newcomer["id"]}) == 1
    assert await credits(database, friend["id"]) == [0]


@pytest.mark.parametrize("field", ["welcome_bonus", "referral_bonus"])
@pytest.mark.parametrize("amount", [-1, 100001])
def test_out_of_range_amounts_are_rejected(context, field, amount):
    _, http = context
    res = http.put("/api/superadmin/runtime-settings", json={field: amount})
    assert res.status_code == 400


@pytest.mark.asyncio
async def test_corrupted_saved_value_falls_back_to_default_not_a_crash(context):
    database, http = context
    await database.app_settings.insert_one({"_id": "runtime", "welcome_bonus": "abc",
                                           "referral_bonus": -5})
    data = http.get("/api/auth/public-settings").json()
    assert data["welcome_bonus"] == 50
    assert data["referral_bonus"] == 0
