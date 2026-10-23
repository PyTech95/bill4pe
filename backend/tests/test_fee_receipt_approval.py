"""A paid Bill4Pe fee must never bypass merchant-receipt approval."""
import os
from unittest.mock import AsyncMock

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_fee_receipt_tests")
os.environ.setdefault("JWT_SECRET", "fee-receipt-approval-tests-only-not-production")

import pytest
from mongomock_motor import AsyncMongoMockClient

from services import billing_service
from services import manual_flow_service as manual
from services import razorpay_service as provider


@pytest.fixture
def database(monkeypatch):
    class StableDatabase:
        def __init__(self):
            self.raw = AsyncMongoMockClient().fee_receipt_approval_tests
            self.collections = {}

        def __getattr__(self, name):
            if name not in self.collections:
                self.collections[name] = self.raw[name]
            return self.collections[name]

    database = StableDatabase()
    monkeypatch.setattr(manual, "db", database)
    monkeypatch.setattr(provider, "enabled", lambda: True)
    monkeypatch.setattr(provider, "key_id", lambda: "test-only-key")
    monkeypatch.setattr(provider, "KEY_SECRET", "synthetic-provider-secret-only")
    return database


async def seed(database, **patch):
    user = {"id": "user", "user_type": "individual"}
    txn = {"id": "txn", "user_id": user["id"], "platform_fee_paise": 1000,
           "fee_status": "due", "state": "fee_due", "bill_status": "pending",
           "merchant_verification_status": "admin_reviewed", "proof_status": "proof_submitted",
           "proof_db_id": "approved-proof", "proof_file": None, "merchant_payment_status": "proof_submitted"}
    txn.update(patch)
    await database.manual_transactions.insert_one(txn)
    return user, txn


@pytest.mark.asyncio
@pytest.mark.parametrize("patch", [
    {"merchant_verification_status": "review_required"},
    {"merchant_verification_status": "rejected"},
    {"merchant_verification_status": None},
    {"proof_status": "not_started"},
])
async def test_unchecked_receipt_cannot_start_provider_checkout(database, monkeypatch, patch):
    user, _ = await seed(database, **patch)
    calls = []
    monkeypatch.setattr(provider, "create_order", lambda *args, **kwargs: calls.append(True))
    with pytest.raises(ValueError, match="receipt must be checked"):
        await manual.create_fee_order(user, "txn")
    assert calls == []
    assert await database.payment_orders.count_documents({}) == 0
    assert (await database.manual_transactions.find_one({"id": "txn"}))["fee_status"] == "due"


@pytest.mark.asyncio
async def test_valid_fee_signature_cannot_bypass_receipt_manual_review(database, monkeypatch):
    user, _ = await seed(database)
    monkeypatch.setattr(provider, "create_order", lambda *args, **kwargs: {"id": "order"})
    await manual.create_fee_order(user, "txn")
    await database.manual_transactions.update_one({"id": "txn"},
        {"$set": {"merchant_verification_status": "review_required"}})
    generate = AsyncMock(side_effect=AssertionError("Unreviewed receipts cannot produce invoices"))
    monkeypatch.setattr(manual, "_make_receipt", generate)
    signature = provider.compute_checkout_signature("order", "payment")
    with pytest.raises(ValueError, match="receipt must be checked"):
        await manual.verify_fee_payment(user, "txn", "order", "payment", signature)
    assert generate.await_count == 0
    assert (await database.payment_orders.find_one({"order_id": "order"}))["payment_status"] == "created"
    assert (await database.manual_transactions.find_one({"id": "txn"}))["fee_status"] == "pending"


@pytest.mark.asyncio
async def test_duplicate_checkout_reuses_same_approved_receipt_order(database, monkeypatch):
    user, _ = await seed(database)
    calls = []
    def create(*args, **kwargs):
        calls.append(True)
        return {"id": "order"}
    monkeypatch.setattr(provider, "create_order", create)
    first = await manual.create_fee_order(user, "txn")
    again = await manual.create_fee_order(user, "txn")
    assert first["razorpay_order_id"] == again["razorpay_order_id"] == "order"
    assert again["already_pending"] is True and len(calls) == 1


@pytest.mark.asyncio
async def test_checkout_cannot_bind_receipt_that_changed_during_provider_order_creation(database, monkeypatch):
    user, _ = await seed(database)
    monkeypatch.setattr(provider, "create_order", lambda *args, **kwargs: {"id": "order"})
    update = database.manual_transactions.update_one
    async def change_proof(query, changes, **kwargs):
        if changes.get("$set", {}).get("fee_status") == "pending":
            await update({"id": "txn"}, {"$set": {
                "proof_db_id": "replacement-proof", "merchant_verification_status": "review_required",
            }})
        return await update(query, changes, **kwargs)
    monkeypatch.setattr(database.manual_transactions, "update_one", change_proof)
    with pytest.raises(ValueError, match="receipt or fee changed"):
        await manual.create_fee_order(user, "txn")
    txn = await database.manual_transactions.find_one({"id": "txn"})
    assert txn["merchant_verification_status"] == "review_required"
    assert txn["fee_status"] == "due" and not txn.get("razorpay_fee_order_id")
    assert (await database.payment_orders.find_one({"order_id": "order"}))["status"] == "cancelled"


@pytest.mark.asyncio
async def test_proof_upload_is_frozen_during_checkout(database):
    user, _ = await seed(database, fee_status="pending")
    with pytest.raises(ValueError, match="Proof is locked"):
        await manual.submit_proof(user, "txn", image_bytes=b"new receipt", mime="image/png",
                                  proof_record={"id": "replacement", "storage": "mongodb"}, use_ai=False)
    assert (await database.manual_transactions.find_one({"id": "txn"}))["proof_db_id"] == "approved-proof"
    assert await database.receipt_verifications.count_documents({}) == 0


@pytest.mark.asyncio
async def test_fee_order_cannot_be_verified_or_reused_for_a_different_receipt(database, monkeypatch):
    user, _ = await seed(database)
    monkeypatch.setattr(provider, "create_order", lambda *args, **kwargs: {"id": "order"})
    await manual.create_fee_order(user, "txn")
    await database.manual_transactions.update_one({"id": "txn"}, {"$set": {"proof_db_id": "replacement"}})
    signature = provider.compute_checkout_signature("order", "payment")
    with pytest.raises(ValueError, match="different receipt"):
        await manual.verify_fee_payment(user, "txn", "order", "payment", signature)
    with pytest.raises(ValueError, match="different receipt"):
        await manual.create_fee_order(user, "txn")


@pytest.mark.asyncio
async def test_direct_generation_cannot_turn_paid_fee_into_receipt_approval(database, monkeypatch):
    user, txn = await seed(database, fee_status="paid", merchant_verification_status="review_required")
    sequence = AsyncMock(side_effect=AssertionError("No invoice number should be allocated"))
    monkeypatch.setattr(billing_service, "next_bill_number", sequence)
    with pytest.raises(ValueError, match="receipt must be checked"):
        await manual._make_receipt(txn, user)
    assert sequence.await_count == 0
    assert await database.expenses.count_documents({}) == 0


@pytest.mark.asyncio
async def test_historical_completed_invoice_recovers_without_rechecking_removed_proof_fields(database):
    user, txn = await seed(database, fee_status="paid", merchant_verification_status=None, proof_status=None)
    await database.expenses.insert_one({"id": "expense", "user_id": user["id"],
                                       "transaction_id": "txn", "bill_id": "B4P-ALREADY"})
    recovered = await manual._make_receipt(txn, user)
    assert recovered["bill_id"] == "B4P-ALREADY" and recovered["existing"] is True
    assert await database.expenses.count_documents({}) == 1
