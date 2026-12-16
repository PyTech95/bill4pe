"""Receipts must reach Gemini only when it really can run, and every other
path must keep the uploaded receipt in pending review without false verdicts."""
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_receipt_review_tests")
os.environ.setdefault("JWT_SECRET", "receipt-review-test-secret-not-for-production")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
import pytest_asyncio
from mongomock_motor import AsyncMongoMockClient

from services import manual_flow_service as manual
from services import privacy_consent as consent
from services import receipt_verify

PROOF = {"id": "proof", "storage": "mongodb", "filename": "receipt.jpg",
         "content_type": "image/jpeg", "size_bytes": 5}


@pytest_asyncio.fixture
async def database(monkeypatch):
    database = AsyncMongoMockClient().receipt_review_tests
    monkeypatch.setattr(consent, "db", database)
    monkeypatch.setattr(manual, "db", database)
    monkeypatch.setattr(receipt_verify, "db", database)
    from services import llm
    monkeypatch.setattr(llm, "has_gemini", lambda: True)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    await database.users.insert_one({"id": "person", "is_active": True})
    await database.manual_transactions.insert_one({
        "id": "txn", "user_id": "person", "company_id": None,
        "merchant_payment_status": "awaiting_payment", "merchant_amount_paise": 50000,
        "fee_status": "not_started", "bill_status": "pending", "state": "awaiting_merchant_payment",
    })
    return database


async def submit(use_ai=True):
    return await manual.submit_proof({"id": "person"}, "txn", image_bytes=b"image",
                                     mime="image/jpeg", proof_record=PROOF, use_ai=use_ai)


def assert_pending_review(result):
    assert result["merchant_verification_status"] == "review_required"
    assert result["state"] == "proof_submitted"
    assert result["fee_status"] == "not_started"
    assert result["has_screenshot"] is True
    v = result["verification"]
    assert v["amount_matched"] is None
    assert v["duplicate_check"] == "not_checked"
    assert any("do not need to pay the merchant again" in r for r in v["failure_reasons"])


@pytest.mark.asyncio
async def test_consent_given_and_available_uses_gemini(database, monkeypatch):
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    provider = AsyncMock(return_value={"verification_status": "verified", "extracted_utr": "123456789012"})
    monkeypatch.setattr(receipt_verify, "verify_receipt", provider)
    result = await submit()
    assert result["processing_method"] == "gemini"
    assert result["merchant_verification_status"] == "verified"
    provider.assert_awaited_once()


@pytest.mark.asyncio
async def test_consent_declined_explains_privacy_setting(database, monkeypatch):
    await consent.save_consent({"id": "person"}, ai_allowed=False, location_lookup_allowed=False)
    monkeypatch.setattr(receipt_verify, "verify_receipt", AsyncMock(side_effect=AssertionError("no AI")))
    result = await submit()
    assert_pending_review(result)
    assert result["processing_method"] == "manual_review"
    assert "Privacy controls" in result["verification"]["failure_reasons"][0]


@pytest.mark.asyncio
async def test_manual_choice_with_consent_explains_choice(database, monkeypatch):
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    monkeypatch.setattr(receipt_verify, "verify_receipt", AsyncMock(side_effect=AssertionError("no AI")))
    result = await submit(use_ai=False)
    assert_pending_review(result)
    assert result["verification"]["failure_reasons"][0].startswith("Manual review was selected")


@pytest.mark.asyncio
async def test_production_without_processing_approval_says_unavailable(database, monkeypatch):
    # "Connected" used to mean only that a key existed. In production the
    # processing-approval flag also gates modern clients (web/Android /api/v2).
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("GEMINI_DATA_PROCESSING_APPROVED", raising=False)
    monkeypatch.setattr(receipt_verify, "verify_receipt", AsyncMock(side_effect=AssertionError("no AI")))
    result = await submit()
    assert_pending_review(result)
    assert "not available on the server" in result["verification"]["failure_reasons"][0]


@pytest.mark.asyncio
async def test_provider_error_keeps_receipt_in_pending_review(database, monkeypatch):
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    monkeypatch.setattr(receipt_verify, "verify_receipt", AsyncMock(side_effect=RuntimeError("quota")))
    result = await submit()
    assert_pending_review(result)
    assert result["processing_method"] == "manual_review"
    stored = await database.manual_transactions.find_one({"id": "txn"})
    assert stored["proof_db_id"] == "proof"
    assert stored["merchant_payment_status"] == "proof_submitted"
    with pytest.raises(ValueError, match="not verified"):
        await manual.generate_receipt({"id": "person"}, "txn")


@pytest.mark.asyncio
async def test_unreadable_ai_result_is_not_reported_as_mismatch_or_new(database, monkeypatch):
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    monkeypatch.setattr(receipt_verify, "extract_receipt", AsyncMock(return_value=({}, {})))
    result = await submit()
    assert result["processing_method"] == "gemini"
    assert_pending_review(result)


@pytest.mark.asyncio
async def test_readable_wrong_amount_is_still_rejected(database, monkeypatch):
    await consent.save_consent({"id": "person"}, ai_allowed=True, location_lookup_allowed=False)
    extracted = {"status": "success", "amount_paise": 40000, "utr": "123456789012"}
    monkeypatch.setattr(receipt_verify, "extract_receipt", AsyncMock(return_value=(extracted, {})))
    result = await submit()
    v = result["verification"]
    assert result["merchant_verification_status"] == "rejected"
    assert v["amount_matched"] is False
    assert v["duplicate_check"] == "new"
