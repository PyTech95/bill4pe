"""No optional third-party AI dispatch before current, account-bound permission."""
import os
import sys
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_privacy_tests")
os.environ.setdefault("JWT_SECRET", "privacy-consent-test-secret-not-for-production")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient
from PIL import Image

from core.security import get_current_user
from routers import ai, privacy
from services import manual_flow_service as manual
from services import privacy_consent as consent


@pytest_asyncio.fixture
async def database(monkeypatch):
    database = AsyncMongoMockClient().privacy_consent_tests
    monkeypatch.setattr(consent, "db", database)
    monkeypatch.setattr(manual, "db", database)
    from services import llm
    monkeypatch.setattr(llm, "has_gemini", lambda: True)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    await database.users.insert_one({"id": "person", "is_active": True})
    return database


def client(user=None):
    app = FastAPI()
    app.include_router(privacy.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: user or {"id": "person"}
    return TestClient(app)


@pytest.mark.asyncio
async def test_missing_or_old_disclosure_does_not_grant_permission(database):
    assert (await consent.get_consent({"id": "person"}))["ai_allowed"] is False
    await database.users.update_one({"id": "person"}, {"$set": {"privacy_consent": {
        "version": "2026-01-01", "ai_allowed": True, "location_lookup_allowed": True,
    }}})
    state = await consent.get_consent({"id": "person"})
    assert state == {"version": consent.CONSENT_VERSION, "ai_allowed": False,
                     "location_lookup_allowed": False, "updated_at": None, "ai_available": True}


@pytest.mark.asyncio
async def test_api_records_separate_choices_and_revocation(database):
    http = client()
    response = http.put("/api/privacy/consent", json={
        "version": consent.CONSENT_VERSION, "ai_allowed": True, "location_lookup_allowed": False,
    })
    assert response.status_code == 200
    assert response.json()["updated_at"]
    assert response.json()["ai_allowed"] is True
    assert response.json()["location_lookup_allowed"] is False
    cached_user = {"id": "person", "privacy_consent": response.json()}
    await consent.require_ai_consent(cached_user)
    response = http.put("/api/privacy/consent", json={
        "version": consent.CONSENT_VERSION, "ai_allowed": False, "location_lookup_allowed": True,
    })
    assert response.status_code == 200
    assert response.json()["location_lookup_allowed"] is True
    with pytest.raises(HTTPException) as failure:
        await consent.require_ai_consent(cached_user)
    assert failure.value.status_code == 403
    assert failure.value.detail["code"] == "AI_CONSENT_REQUIRED"


@pytest.mark.asyncio
async def test_choices_are_account_bound(database):
    await database.users.insert_one({"id": "another", "is_active": True})
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=True)
    assert (await consent.get_consent({"id": "another"}))["ai_allowed"] is False
    assert (await consent.get_consent({"id": "another"}))["location_lookup_allowed"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("patch", [
    {"ai_allowed": "true", "location_lookup_allowed": False},
    {"ai_allowed": True, "location_lookup_allowed": 1},
    {"ai_allowed": True, "location_lookup_allowed": False, "other_user": "another"},
])
async def test_api_refuses_ambiguous_or_client_selected_owner_choices(database, patch):
    assert client().put("/api/privacy/consent", json=patch).status_code == 422
    assert (await consent.get_consent({"id": "person"}))["ai_allowed"] is False


@pytest.mark.asyncio
async def test_outdated_disclosure_cannot_be_saved(database):
    response = client().put("/api/privacy/consent", json={
        "version": "2026-01-01", "ai_allowed": True, "location_lookup_allowed": True,
    })
    assert response.status_code == 409
    assert (await consent.get_consent({"id": "person"}))["ai_allowed"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("flags", [{"is_active": False}, {"is_deleted": True}, {"deletion_pending": True}])
async def test_inactive_or_deleted_account_cannot_grant_permission(database, flags):
    await database.users.update_one({"id": "person"}, {"$set": flags})
    with pytest.raises(HTTPException) as failure:
        await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=True)
    assert failure.value.status_code == 401


class NeverReadUpload:
    async def read(self):
        raise AssertionError("An unconsented upload must not be read or sent to Google")


@pytest.mark.asyncio
@pytest.mark.parametrize("feature", ["detect", "suggest", "scan", "extract", "voice-text", "voice"])
async def test_every_ai_entry_blocks_before_upload_read_or_provider_dispatch(database, monkeypatch, feature):
    provider = AsyncMock(side_effect=AssertionError("No Google/Gemini call is authorized"))
    for name in ("gemini_text", "gemini_vision", "gemini_transcribe"):
        monkeypatch.setattr(ai, name, provider)
    monkeypatch.setattr(ai, "has_gemini", lambda: True)
    upload, user = NeverReadUpload(), {"id": "person"}
    calls = {
        "detect": lambda: ai.detect_items(file=upload, user=user),
        "suggest": lambda: ai.suggest_items({"query": "private lunch"}, user=user),
        "scan": lambda: ai.scan_receipt(file=upload, user=user),
        "extract": lambda: ai.extract_utr(file=upload, user=user),
        "voice-text": lambda: ai.voice_expense_text({"transcript": "private notes"}, user=user),
        "voice": lambda: ai.voice_expense(file=upload, transcript_hint="", user=user),
    }
    with pytest.raises(HTTPException) as failure:
        await calls[feature]()
    assert failure.value.status_code == 403
    assert failure.value.detail["code"] == "AI_CONSENT_REQUIRED"
    assert provider.await_count == 0


@pytest.mark.asyncio
async def test_current_explicit_permission_allows_the_selected_provider_feature(database, monkeypatch):
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    monkeypatch.setattr(ai, "has_gemini", lambda: True)
    provider = AsyncMock(return_value='["Lunch"]')
    monkeypatch.setattr(ai, "gemini_text", provider)
    assert await ai.suggest_items({"query": "Lu"}, user={"id": "person"}) == {"suggestions": ["Lunch"]}
    provider.assert_awaited_once()


async def proof_transaction(database):
    await database.manual_transactions.insert_one({
        "id": "txn", "user_id": "person", "company_id": None,
        "merchant_payment_status": "user_confirmed", "merchant_amount_paise": 50000,
        "fee_status": "not_started", "bill_status": "pending", "state": "merchant_payment_claimed",
    })
    return {"id": "proof", "storage": "mongodb", "filename": "receipt.jpg",
            "content_type": "image/jpeg", "size_bytes": 5}


@pytest.mark.asyncio
@pytest.mark.parametrize("fresh_grant,use_ai", [(False, True), (True, False)])
async def test_manual_proof_remains_available_without_google_or_automatic_verification(database, monkeypatch, fresh_grant, use_ai):
    from services import receipt_verify
    await consent.save_consent({"id": "person"}, ai_allowed=fresh_grant, location_lookup_allowed=False)
    provider = AsyncMock(side_effect=AssertionError("Manual review cannot invoke Google"))
    monkeypatch.setattr(receipt_verify, "verify_receipt", provider)
    proof = await proof_transaction(database)
    result = await manual.submit_proof({"id": "person"}, "txn", image_bytes=b"image", mime="image/jpeg",
                                       proof_record=proof, use_ai=use_ai)
    assert result["merchant_verification_status"] == "review_required"
    assert result["processing_method"] == "manual_review"
    assert result["fee_status"] == "not_started"
    assert result["verification"]["duplicate_check"] == "not_checked"
    record = await database.receipt_verifications.find_one({"transaction_id": "txn"})
    assert record["verification_status"] == "review_required"
    assert "ocr_raw_data" not in record and "payer_upi" not in record
    assert provider.await_count == 0
    with pytest.raises(ValueError, match="not verified"):
        await manual.generate_receipt({"id": "person"}, "txn")


@pytest.mark.asyncio
async def test_withdrawn_permission_is_not_overridden_by_stale_user_or_upload_state(database, monkeypatch):
    from services import receipt_verify
    grant = await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    stale = {"id": "person", "privacy_consent": grant}
    await consent.save_consent({"id": "person"}, ai_allowed=False, location_lookup_allowed=False)
    provider = AsyncMock(side_effect=AssertionError("Withdrawn consent cannot dispatch Google"))
    monkeypatch.setattr(receipt_verify, "verify_receipt", provider)
    result = await manual.submit_proof(stale, "txn", image_bytes=b"image", mime="image/jpeg",
                                       proof_record=await proof_transaction(database))
    assert result["processing_method"] == "manual_review"
    assert provider.await_count == 0


@pytest.mark.asyncio
async def test_consented_proof_uses_existing_receipt_checks(database, monkeypatch):
    from services import receipt_verify
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    provider = AsyncMock(return_value={"verification_status": "verified", "extracted_utr": "123456789012"})
    monkeypatch.setattr(receipt_verify, "verify_receipt", provider)
    result = await manual.submit_proof({"id": "person"}, "txn", image_bytes=b"image", mime="image/jpeg",
                                       proof_record=await proof_transaction(database))
    assert result["merchant_verification_status"] == "verified"
    assert result["processing_method"] == "gemini"
    assert result["fee_status"] == "due"
    provider.assert_awaited_once()


@pytest.mark.asyncio
async def test_inactive_account_can_withdraw_choices(database):
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=True)
    await database.users.update_one({"id": "person"}, {"$set": {"is_active": False}})
    response = client().put("/api/privacy/consent", json={
        "ai_allowed": False, "location_lookup_allowed": False, "version": consent.CONSENT_VERSION,
    })
    assert response.status_code == 200
    stored = await database.users.find_one({"id": "person"})
    assert stored["privacy_consent"]["ai_allowed"] is False
    assert stored["privacy_consent"]["location_lookup_allowed"] is False


@pytest.mark.asyncio
async def test_production_provider_terms_gate_blocks_grant_and_dispatch(database, monkeypatch):
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("GEMINI_DATA_PROCESSING_APPROVED", raising=False)
    state = await consent.get_consent({"id": "person"})
    assert state["ai_allowed"] is True and state["ai_available"] is False
    provider = AsyncMock(side_effect=AssertionError("Unapproved production processor must not receive data"))
    monkeypatch.setattr(ai, "gemini_text", provider)
    with pytest.raises(HTTPException) as failure:
        await ai.suggest_items({"query": "private"}, user={"id": "person"})
    assert failure.value.status_code == 503
    assert provider.await_count == 0
    assert client().put("/api/privacy/consent", json={
        "ai_allowed": True, "location_lookup_allowed": False,
    }).status_code == 503
    # A user can still withdraw existing choices when processing is disabled.
    assert client().put("/api/privacy/consent", json={
        "ai_allowed": False, "location_lookup_allowed": False,
    }).status_code == 200


@pytest.mark.asyncio
async def test_confirmed_production_configuration_still_needs_user_permission(database, monkeypatch):
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("GEMINI_DATA_PROCESSING_APPROVED", "true")
    assert (await consent.get_consent({"id": "person"}))["ai_available"] is True
    with pytest.raises(HTTPException) as failure:
        await consent.require_ai_consent({"id": "person"})
    assert failure.value.status_code == 403
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    await consent.require_ai_consent({"id": "person"})


@pytest.mark.asyncio
async def test_missing_key_does_not_grant_or_dispatch_ai(database, monkeypatch):
    from services import llm
    monkeypatch.setattr(llm, "has_gemini", lambda: False)
    assert (await consent.get_consent({"id": "person"}))["ai_available"] is False
    with pytest.raises(HTTPException) as failure:
        await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    assert failure.value.status_code == 503


def receipt_png():
    output = BytesIO()
    Image.new("RGB", (8, 8), color="white").save(output, format="PNG")
    return output.getvalue()


def proof_client(database, monkeypatch):
    from routers import manual_pay
    from services import payment_proof_storage
    monkeypatch.setattr(manual_pay, "db", database)
    monkeypatch.setattr(payment_proof_storage, "db", database)
    app = FastAPI()
    app.include_router(manual_pay.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"id": "person"}
    return TestClient(app)


@pytest.mark.asyncio
async def test_explicit_multipart_decline_overrides_stored_grant_before_google(database, monkeypatch):
    from services import receipt_verify
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    await proof_transaction(database)
    provider = AsyncMock(side_effect=AssertionError("Explicit false must survive multipart parsing"))
    monkeypatch.setattr(receipt_verify, "verify_receipt", provider)
    response = proof_client(database, monkeypatch).post("/api/manual-pay/txn/proof",
        data={"use_ai": "false"}, files={"screenshot": ("receipt.png", receipt_png(), "image/png")})
    assert response.status_code == 200
    assert response.json()["processing_method"] == "manual_review"
    assert response.json()["merchant_verification_status"] == "review_required"
    assert provider.await_count == 0
    assert await database.payment_proofs.count_documents({"user_id": "person"}) == 1


@pytest.mark.asyncio
async def test_privacy_lookup_outage_preserves_503_and_cleans_unattached_upload(database, monkeypatch):
    await proof_transaction(database)
    failure = AsyncMock(side_effect=HTTPException(503, "Privacy preferences could not be checked. Please try again."))
    monkeypatch.setattr(consent, "get_consent", failure)
    response = proof_client(database, monkeypatch).post("/api/manual-pay/txn/proof",
        data={"use_ai": "false"}, files={"screenshot": ("receipt.png", receipt_png(), "image/png")})
    assert response.status_code == 503
    assert response.json()["detail"].startswith("Privacy preferences could not be checked")
    assert await database.payment_proofs.count_documents({}) == 0
    txn = await database.manual_transactions.find_one({"id": "txn"})
    assert txn.get("proof_db_id") is None
