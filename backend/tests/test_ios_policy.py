"""iOS acquisition restrictions and organization eligibility at the API boundary."""
import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_ios_policy_tests")
os.environ.setdefault("JWT_SECRET", "test-only-ios-policy-secret-not-for-production")

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

from core import ios_policy, security
from routers import auth, wallet


@pytest.fixture
def database(monkeypatch):
    database = AsyncMongoMockClient().test_ios_policy
    for module in (ios_policy, security, auth, wallet):
        monkeypatch.setattr(module, "db", database)
    return database


def client():
    app = FastAPI()
    app.include_router(auth.router, prefix="/api")
    app.include_router(wallet.router, prefix="/api")

    @app.post("/api/payments/razorpay/order")
    async def order(user=Depends(security.get_current_user)):
        return {"ok": True}

    @app.post("/api/manual-pay/{tid}/fee-verify")
    async def fee_verify(tid: str, user=Depends(security.get_current_user)):
        return {"ok": True}
    return TestClient(app)


def headers(uid, platform=None):
    return {"Authorization": "Bearer " + security.make_token(uid, platform)}


@pytest.mark.asyncio
async def test_signed_ios_session_cannot_open_external_checkout_by_omitting_header(database):
    await database.users.insert_one({"id": "person", "user_type": "individual", "wallet_balance": 10})
    response = client().post("/api/payments/razorpay/order", headers=headers("person", "ios"))
    assert response.status_code == 403
    assert "Apple In-App Purchase" in response.json()["detail"]
    assert client().post("/api/payments/razorpay/order", headers=headers("person")).status_code == 200


@pytest.mark.asyncio
async def test_signed_ios_session_cannot_verify_external_digital_fee_by_omitting_header(database):
    await database.users.insert_one({"id": "person", "user_type": "individual", "wallet_balance": 10})
    response = client().post("/api/manual-pay/transaction-one/fee-verify", headers=headers("person", "ios"))
    assert response.status_code == 403
    assert "Apple In-App Purchase" in response.json()["detail"]
    assert client().post("/api/manual-pay/transaction-one/fee-verify", headers=headers("person")).status_code == 200


@pytest.mark.asyncio
async def test_ios_corporate_self_registration_is_rejected_before_creating_any_company(database):
    response = client().post("/api/auth/register", headers={"X-Bill4Pe-Platform": "ios"}, json={
        "name": "New company", "email": "owner@example.com", "password": "testpassword",
        "user_type": "corporate", "corporate_name": "Example Ltd",
    })
    assert response.status_code == 403
    assert await database.companies.count_documents({}) == 0
    assert await database.users.count_documents({}) == 0


@pytest.mark.asyncio
async def test_unapproved_company_cannot_use_ios_but_can_manage_or_delete_own_account(database):
    await database.users.insert_one({"id": "employee", "user_type": "corporate", "role": "employee", "company_id": "company"})
    await database.companies.insert_one({"id": "company", "subscription_status": "active", "wallet_balance": 40})
    http = client()
    auth_headers = headers("employee", "ios")
    assert http.get("/api/wallet", headers=auth_headers).status_code == 403
    profile = http.get("/api/auth/me", headers=auth_headers)
    assert profile.status_code == 200
    assert profile.json()["ios_organization_access"]["allowed"] is False
    assert http.delete("/api/auth/me", headers=auth_headers).status_code == 200


@pytest.mark.asyncio
async def test_approved_company_uses_company_balance_and_has_no_personal_recharge(database):
    await database.users.insert_one({"id": "employee", "user_type": "corporate", "role": "employee", "company_id": "company", "wallet_balance": 5})
    await database.companies.insert_one({"id": "company", "subscription_status": "active", "wallet_balance": 400,
                                       "ios_access_enabled": True, "ios_access_expires_at": (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()})
    await database.wallet_txns.insert_many([
        {"company_id": "company", "user_id": "employee", "amount": 1, "created_at": "2026-01-01"},
        {"company_id": "company", "user_id": "other", "amount": 2, "created_at": "2026-01-02"},
    ])
    http = client()
    data = http.get("/api/wallet", headers=headers("employee", "ios")).json()
    assert data["balance"] == 400
    assert data["wallet_scope"] == "company"
    assert len(data["transactions"]) == 1
    assert http.post("/api/payments/razorpay/order", headers=headers("employee", "ios")).status_code == 403
    # Other clients retain their existing wallet behavior.
    assert http.get("/api/wallet", headers=headers("employee")).json()["balance"] == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("status,expiry,enabled", [
    ("active", "2000-01-01T00:00:00Z", True),
    ("suspended", "2999-01-01T00:00:00Z", True),
    ("active", "2999-01-01T00:00:00Z", False),
    ("trial", "2999-01-01T00:00:00Z", True),
])
async def test_expired_suspended_unapproved_or_undated_trial_are_not_enterprise_access(database, status, expiry, enabled):
    user = {"id": "employee", "user_type": "corporate", "role": "employee", "company_id": "company"}
    await database.companies.insert_one({"id": "company", "subscription_status": status,
        "ios_access_enabled": enabled, "ios_access_expires_at": expiry})
    assert not (await ios_policy.ios_company_access(user))["allowed"]
