"""Replay old request shapes alongside v2, with shared identities and money."""
import asyncio
import os
from io import BytesIO
from unittest.mock import AsyncMock

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_contract_tests")
os.environ.setdefault("JWT_SECRET", "contract-tests-only-long-secret-not-production")

import jwt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient
from PIL import Image

from core import api_contract, ios_policy, security
from core.ratelimit import _rule_for
from routers import ai, auth, manual_pay, privacy, wallet
from services import manual_flow_service as manual
from services import billing_service, payment_proof_storage, privacy_consent, receipt_verify, wallet_debits


@pytest.fixture
def context(monkeypatch):
    database = AsyncMongoMockClient().contract_tests
    for module in (security, ios_policy, auth, wallet, manual_pay, manual,
                   billing_service, payment_proof_storage, privacy_consent, wallet_debits):
        monkeypatch.setattr(module, "db", database)
    from services import llm
    monkeypatch.setattr(llm, "has_gemini", lambda: True)
    monkeypatch.setattr(ai, "has_gemini", lambda: True)
    monkeypatch.setenv("LEGACY_API_COMPAT_ENABLED", "true")
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    app = FastAPI()
    for prefix in ("/api", "/api/v2"):
        for router in (auth.router, wallet.router, ai.router, manual_pay.router, privacy.router):
            app.include_router(router, prefix=prefix)

        async def checkout(user=Depends(security.get_current_user)):
            return {"ok": True, "user_id": user["id"]}

        app.add_api_route(prefix + "/payments/razorpay/order", checkout, methods=["POST"])
    return database, TestClient(app)


def session(uid="person", *, modern=False, ios=False):
    return {"Authorization": "Bearer " + security.make_token(uid, "ios" if ios else None,
                                                               2 if modern else None)}


@pytest.mark.asyncio
async def test_existing_login_and_modern_login_share_account_without_rotating_old_session(context):
    database, http = context
    await database.users.insert_one({"id": "person", "email": "person@example.com",
        "password": security.hash_pw("existing-password"), "user_type": "individual", "wallet_balance": 42})
    old_session = session()
    tokens = []
    for prefix in ("/api", "/api/v2"):
        response = http.post(prefix + "/auth/login", json={"email": "person@example.com", "password": "existing-password"})
        assert response.status_code == 200
        data = response.json()
        assert data["user"]["id"] == "person" and data["user"]["wallet_balance"] == 42
        tokens.append(jwt.decode(data["token"], security.JWT_SECRET, algorithms=["HS256"]))
    assert "api_contract" not in tokens[0] and tokens[1]["api_contract"] == 2
    assert http.get("/api/wallet", headers=old_session).json()["balance"] == 42
    assert await database.users.count_documents({}) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("path,headers,allowed", [
    ("/api/ai/suggest", {}, False), ("/api/v2/ai/suggest", {}, False),
    ("/api/ai/suggest", {"X-Bill4Pe-Platform": "ios"}, False),
])
async def test_no_ai_without_a_recorded_choice_on_any_route(context, monkeypatch, path, headers, allowed):
    database, http = context
    await database.users.insert_one({"id": "person", "user_type": "individual"})
    provider = AsyncMock(return_value='["Lunch"]')
    monkeypatch.setattr(ai, "gemini_text", provider)
    # Original endpoint name is /ai/suggest-items.
    path = path.replace("/ai/suggest", "/ai/suggest-items")
    response = http.post(path, headers={**session(), **headers}, json={"query": "Lu"})
    assert response.status_code == (200 if allowed else 403), response.text
    assert provider.await_count == int(allowed)
    assert "privacy_consent" not in await database.users.find_one({"id": "person"})


@pytest.mark.asyncio
@pytest.mark.parametrize("ios", [False, True])
async def test_signed_modern_sessions_stay_consent_gated_on_old_url(context, monkeypatch, ios):
    database, http = context
    await database.users.insert_one({"id": "person", "user_type": "individual"})
    provider = AsyncMock()
    monkeypatch.setattr(ai, "gemini_text", provider)
    response = http.post("/api/ai/suggest-items", headers=session(modern=True, ios=ios), json={"query": "Lu"})
    assert response.status_code == 403
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_web_withdrawal_stops_old_app_processing_without_invalidating_login(context, monkeypatch):
    database, http = context
    await database.users.insert_one({"id": "person", "user_type": "individual"})
    provider = AsyncMock(return_value='["Lunch"]')
    monkeypatch.setattr(ai, "gemini_text", provider)
    monkeypatch.setenv("GEMINI_DATA_PROCESSING_APPROVED", "true")
    assert http.post("/api/ai/suggest-items", headers=session(), json={"query": "Lu"}).status_code == 403
    grant = http.put("/api/v2/privacy/consent", headers=session(modern=True), json={
        "version": privacy_consent.CONSENT_VERSION, "ai_allowed": True, "location_lookup_allowed": False})
    assert grant.status_code == 200, grant.text
    assert http.post("/api/ai/suggest-items", headers=session(), json={"query": "Lu"}).status_code == 200
    choice = http.put("/api/v2/privacy/consent", headers=session(modern=True), json={
        "version": privacy_consent.CONSENT_VERSION, "ai_allowed": False, "location_lookup_allowed": False})
    assert choice.status_code == 200
    assert http.post("/api/ai/suggest-items", headers=session(), json={"query": "Lu"}).status_code == 403
    assert http.get("/api/wallet", headers=session()).status_code == 200
    assert provider.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["/api", "/api/v2"])
async def test_ios_checkout_block_uses_both_route_aliases_while_android_web_checkout_remains(context, prefix):
    database, http = context
    await database.users.insert_one({"id": "person", "user_type": "individual"})
    path = prefix + "/payments/razorpay/order"
    assert http.post(path, headers=session()).status_code == 200
    assert http.post(path, headers=session(ios=True)).status_code == 403


@pytest.mark.asyncio
async def test_old_receipt_upload_and_cross_version_wallet_retry_keep_one_bill_one_charge(context, monkeypatch):
    database, http = context
    await database.users.insert_one({"id": "person", "user_type": "individual", "wallet_balance": 50,
                                    "wallet_pin_hash": security.hash_pw("1234")})
    monkeypatch.setenv("GEMINI_DATA_PROCESSING_APPROVED", "true")
    await privacy_consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    async def fee_percent(user):
        return "1"
    monkeypatch.setattr(manual, "_fee_percent_for_user", fee_percent)
    provider = AsyncMock(return_value={"id": "verification", "verification_status": "verified",
        "payee_name": "Test Merchant", "payee_upi": "merchant@bank", "extracted_utr": "TEST123456789",
        "created_at": security.now_iso(), "verified_at": security.now_iso()})
    monkeypatch.setattr(receipt_verify, "verify_receipt", provider)
    first = http.post("/api/manual-pay/first-scan", headers=session(), json={"merchant_amount": 1000,
        "expense_draft": {"category": "food", "sub_category": "Meal", "items": [{"name": "Lunch", "quantity": 1, "unit_price": 1000}]}})
    assert first.status_code == 200, first.text
    tid = first.json()["transaction_id"]
    photo = BytesIO(); Image.new("RGB", (10, 10), "white").save(photo, format="PNG")
    # Exact old multipart shape: screenshot only, no consent or use_ai field.
    proof = http.post(f"/api/manual-pay/{tid}/proof", headers=session(),
        files={"screenshot": ("receipt.png", photo.getvalue(), "image/png")})
    assert proof.status_code == 200, proof.text
    assert proof.json()["merchant_verification_status"] == "verified"
    assert provider.await_count == 1
    first_bill = http.post(f"/api/manual-pay/{tid}/generate", headers=session(), json={"wallet_pin": "1234"})
    assert first_bill.status_code == 200, first_bill.text
    second_bill = http.post(f"/api/v2/manual-pay/{tid}/generate", headers=session(modern=True), json={"wallet_pin": "1234"})
    assert second_bill.status_code == 200, second_bill.text
    assert first_bill.json()["bill_id"] == second_bill.json()["bill_id"]
    assert (await database.users.find_one({"id": "person"}))["wallet_balance"] == 40
    assert await database.expenses.count_documents({"transaction_id": tid}) == 1
    assert await database.wallet_ledger.count_documents({"transaction_id": tid}) == 1


@pytest.mark.parametrize("path", ["/api/auth/login", "/api/auth/register", "/api/auth/otp/request", "/api/payments/create-order"])
def test_rate_limits_share_buckets_across_contracts(path):
    assert _rule_for(path) == _rule_for(path.replace("/api/", "/api/v2/", 1))


def test_path_normalization_is_prefix_bounded():
    assert api_contract.normalize_api_path("/api/v2/auth/me") == "/api/auth/me"
    assert api_contract.normalize_api_path("/api/v2-other/auth/me") == "/api/v2-other/auth/me"
