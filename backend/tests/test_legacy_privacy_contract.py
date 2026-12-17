"""Old app requests follow the same recorded-consent rule as every other client."""
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_legacy_privacy_tests")
os.environ.setdefault("JWT_SECRET", "legacy-privacy-test-secret-not-for-production")

import pytest
import pytest_asyncio
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

from routers import ai
from services import llm, manual_flow_service as manual, privacy_consent as consent


LEGACY = {"id": "person", "_api_contract": "legacy"}


@pytest_asyncio.fixture
async def database(monkeypatch):
    database = AsyncMongoMockClient().legacy_privacy_contract
    monkeypatch.setattr(consent, "db", database)
    monkeypatch.setattr(manual, "db", database)
    monkeypatch.setattr(llm, "has_gemini", lambda: True)
    monkeypatch.setattr(ai, "has_gemini", lambda: True)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("GEMINI_DATA_PROCESSING_APPROVED", raising=False)
    monkeypatch.delenv("LEGACY_API_COMPAT_ENABLED", raising=False)
    await database.users.insert_one({"id": "person", "is_active": True})
    return database


@pytest.mark.asyncio
async def test_legacy_request_without_a_choice_is_blocked_like_every_client(database, monkeypatch):
    """Since the 9 Dec 2026 production change, old app requests need a recorded grant too."""
    provider = AsyncMock(side_effect=AssertionError("Unconsented legacy data must not reach Gemini"))
    monkeypatch.setattr(ai, "gemini_text", provider)
    before = await database.users.find_one({"id": "person"})
    with pytest.raises(HTTPException) as failure:
        await ai.suggest_items({"query": "Lu"}, user=LEGACY)
    assert failure.value.status_code == 403
    assert failure.value.detail["code"] == "AI_CONSENT_REQUIRED"
    provider.assert_not_awaited()
    assert await database.users.find_one({"id": "person"}) == before
    assert (await consent.get_consent(LEGACY))["ai_allowed"] is False
    assert consent.ai_processing_available(LEGACY) is consent.ai_available()


@pytest.mark.asyncio
async def test_legacy_request_with_a_current_grant_reaches_gemini(database, monkeypatch):
    monkeypatch.setenv("GEMINI_DATA_PROCESSING_APPROVED", "true")
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    provider = AsyncMock(return_value='["Lunch"]')
    monkeypatch.setattr(ai, "gemini_text", provider)
    assert await ai.suggest_items({"query": "Lu"}, user=LEGACY) == {"suggestions": ["Lunch"]}
    provider.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [
    {"id": "person"},
    {"id": "person", "_api_contract": "modern"},
    {"id": "person", "_api_contract": "legacy", "_client_platform": "ios"},
])
async def test_missing_choice_stays_strict_for_modern_ios_and_direct_calls(database, monkeypatch, user):
    provider = AsyncMock(side_effect=AssertionError("Unconsented modern data must not reach Gemini"))
    monkeypatch.setattr(ai, "gemini_text", provider)
    with pytest.raises(HTTPException) as failure:
        await ai.suggest_items({"query": "private"}, user=user)
    assert failure.value.status_code == 403
    assert failure.value.detail["code"] == "AI_CONSENT_REQUIRED"
    provider.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("record", [
    None, {}, False, "invalid",
    {"version": consent.CONSENT_VERSION, "ai_allowed": False},
    {"version": "old-disclosure", "ai_allowed": True},
    {"version": consent.CONSENT_VERSION, "ai_allowed": "true"},
])
async def test_any_stored_record_prevents_legacy_missing_choice_fallback(database, record):
    await database.users.update_one({"id": "person"}, {"$set": {"privacy_consent": record}})
    assert await consent.ai_processing_allowed(LEGACY) is False
    with pytest.raises(HTTPException) as failure:
        await consent.require_ai_consent(LEGACY)
    assert failure.value.status_code == 403
    assert (await consent.get_consent(LEGACY))["ai_allowed"] is False


@pytest.mark.asyncio
async def test_genuine_current_grant_works_and_withdrawal_is_fresh_across_versions(database, monkeypatch):
    monkeypatch.setenv("GEMINI_DATA_PROCESSING_APPROVED", "true")
    grant = await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    cached_legacy = {**LEGACY, "privacy_consent": grant}
    await consent.require_ai_consent(cached_legacy)
    await consent.require_ai_consent({"id": "person", "_api_contract": "modern"})
    await consent.save_consent({"id": "person"}, ai_allowed=False, location_lookup_allowed=False)
    for user in (cached_legacy, {"id": "person", "_api_contract": "modern"}):
        with pytest.raises(HTTPException) as failure:
            await consent.require_ai_consent(user)
        assert failure.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("flags", [{"is_active": False}, {"is_deleted": True}, {"deletion_pending": True}])
async def test_account_disable_or_deletion_never_gets_legacy_processing(database, flags):
    await database.users.update_one({"id": "person"}, {"$set": flags})
    assert await consent.ai_processing_allowed(LEGACY) is False
    with pytest.raises(HTTPException) as failure:
        await consent.require_ai_consent(LEGACY)
    assert failure.value.status_code == 403


@pytest.mark.asyncio
async def test_legacy_contract_can_be_retired_explicitly(database, monkeypatch):
    monkeypatch.setenv("LEGACY_API_COMPAT_ENABLED", "false")
    assert await consent.ai_processing_allowed(LEGACY) is False
    assert consent.ai_processing_available(LEGACY) is False
    with pytest.raises(HTTPException) as failure:
        await consent.require_ai_consent(LEGACY)
    assert failure.value.status_code == 403


@pytest.mark.asyncio
async def test_missing_provider_key_still_blocks_legacy_dispatch(database, monkeypatch):
    monkeypatch.setenv("GEMINI_DATA_PROCESSING_APPROVED", "true")
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    monkeypatch.setattr(llm, "has_gemini", lambda: False)
    with pytest.raises(HTTPException) as failure:
        await consent.require_ai_consent(LEGACY)
    assert failure.value.status_code == 503


@pytest.mark.asyncio
async def test_database_outage_cannot_enable_legacy_fallback(database, monkeypatch):
    monkeypatch.setattr(consent, "db", SimpleNamespace(users=SimpleNamespace(
        find_one=AsyncMock(side_effect=RuntimeError("offline")),
    )))
    with pytest.raises(HTTPException) as failure:
        await consent.ai_processing_allowed(LEGACY)
    assert failure.value.status_code == 503


async def proof_transaction(database):
    await database.manual_transactions.insert_one({
        "id": "txn", "user_id": "person", "company_id": None,
        "merchant_payment_status": "user_confirmed", "merchant_amount_paise": 50000,
        "fee_status": "not_started", "bill_status": "pending", "state": "merchant_payment_claimed",
    })
    return {"id": "proof", "storage": "mongodb", "filename": "receipt.jpg",
            "content_type": "image/jpeg", "size_bytes": 5}


@pytest.mark.asyncio
async def test_unchanged_legacy_receipt_payload_without_a_choice_goes_to_manual_review(database, monkeypatch):
    from services import receipt_verify
    provider = AsyncMock(side_effect=AssertionError("Unconsented legacy receipt must not reach Gemini"))
    monkeypatch.setattr(receipt_verify, "verify_receipt", provider)
    result = await manual.submit_proof(LEGACY, "txn", image_bytes=b"image", mime="image/jpeg",
                                       proof_record=await proof_transaction(database))
    assert result["processing_method"] == "manual_review"
    assert result["merchant_verification_status"] == "review_required"
    provider.assert_not_awaited()
    assert "privacy_consent" not in await database.users.find_one({"id": "person"})


@pytest.mark.asyncio
async def test_unchanged_legacy_receipt_payload_with_a_grant_reaches_existing_ocr_checks(database, monkeypatch):
    from services import receipt_verify
    monkeypatch.setenv("GEMINI_DATA_PROCESSING_APPROVED", "true")
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    provider = AsyncMock(return_value={"verification_status": "verified", "extracted_utr": "123456789012"})
    monkeypatch.setattr(receipt_verify, "verify_receipt", provider)
    result = await manual.submit_proof(LEGACY, "txn", image_bytes=b"image", mime="image/jpeg",
                                       proof_record=await proof_transaction(database))
    assert result["merchant_verification_status"] == "verified"
    assert result["processing_method"] == "gemini"
    assert result["fee_status"] == "due"
    provider.assert_awaited_once()


@pytest.mark.asyncio
async def test_legacy_explicit_manual_choice_never_dispatches_google(database, monkeypatch):
    from services import receipt_verify
    provider = AsyncMock(side_effect=AssertionError("Explicit manual choice overrides legacy behavior"))
    monkeypatch.setattr(receipt_verify, "verify_receipt", provider)
    result = await manual.submit_proof(LEGACY, "txn", image_bytes=b"image", mime="image/jpeg",
                                       proof_record=await proof_transaction(database), use_ai=False)
    assert result["processing_method"] == "manual_review"
    assert result["merchant_verification_status"] == "review_required"
    assert result["fee_status"] == "not_started"
    provider.assert_not_awaited()
    with pytest.raises(ValueError, match="not verified"):
        await manual.generate_receipt(LEGACY, "txn")


@pytest.mark.asyncio
async def test_recorded_withdrawal_keeps_legacy_receipt_in_real_manual_review(database, monkeypatch):
    from services import receipt_verify
    await database.users.update_one({"id": "person"}, {"$set": {"privacy_consent": {
        "version": consent.CONSENT_VERSION, "ai_allowed": False,
    }}})
    provider = AsyncMock(side_effect=AssertionError("Withdrawal applies to legacy receipt uploads"))
    monkeypatch.setattr(receipt_verify, "verify_receipt", provider)
    result = await manual.submit_proof(LEGACY, "txn", image_bytes=b"image", mime="image/jpeg",
                                       proof_record=await proof_transaction(database))
    assert result["processing_method"] == "manual_review"
    provider.assert_not_awaited()
