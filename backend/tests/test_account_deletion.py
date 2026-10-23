"""Real erasure boundaries against isolated MongoMock documents and temp files."""
import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_account_deletion_tests")
os.environ.setdefault("JWT_SECRET", "account-erasure-tests-only-not-production")

import pytest
from mongomock_motor import AsyncMongoMockClient

from services import account_deletion as deletion
from services import apple_iap


@pytest.fixture
def database():
    return AsyncMongoMockClient().account_deletion_tests


async def seed(database):
    user = {"id": "deleted-owner", "name": "Private Name", "email": "private@example.com",
            "phone": "+919876543210", "password": "sensitive-hash", "wallet_pin_hash": "pin-hash",
            "wallet_balance": 20, "is_active": True, "apple_app_account_token": "stable-account-token",
            "privacy_consent": {"ai_allowed": True}, "favourites": [{"merchant_name": "Personal Merchant"}],
            "apple_iap_credits": {"purchase-key": {"credits": 100, "credited_at": "2026-01-01"}},
            "wallet_fee_debits": {"fee-key": {"fee_paise": 1000, "transaction_id": "manual-one"}}}
    await database.users.insert_many([user, {"id": "other-owner", "name": "Other User", "is_active": True}])
    await database.manual_transactions.insert_many([
        {"id": "manual-one", "user_id": user["id"], "company_id": "company",
         "platform_fee_paise": 1000, "merchant_amount_paise": 100000,
         "payee_name": "Private Merchant", "payee_upi": "private@upi", "utr_full": "secret-reference",
         "expense_draft": {"notes": "Private notes", "lat": 28.1, "lng": 77.2}},
        {"id": "other-transaction", "user_id": "other-owner", "payee_name": "Keep Merchant"},
    ])
    await database.payment_proofs.insert_many([
        {"id": "proof-one", "user_id": user["id"], "transaction_id": "manual-one", "data": b"PRIVATE IMAGE"},
        {"id": "legacy-proof", "transaction_id": "manual-one", "data": b"LEGACY PRIVATE IMAGE"},
        {"id": "other-proof", "user_id": "other-owner", "transaction_id": "other-transaction", "data": b"KEEP"},
    ])
    await database.receipt_verifications.insert_many([
        {"transaction_id": "manual-one", "user_id": user["id"], "ocr_raw_data": "PRIVATE OCR", "payer_name": "Private Name"},
        {"transaction_id": "other-transaction", "user_id": "other-owner", "ocr_raw_data": "KEEP"},
    ])
    for name in ("expenses", "reports", "invoice_shares", "privacy_consents", "consent_events", "contact_messages"):
        await database[name].insert_one({"user_id": user["id"], "content": "private"})
        await database[name].insert_one({"user_id": "other-owner", "content": "keep"})
    await database.development_otps.insert_one({"phone": "9876543210", "otp_hash": "private-hash"})
    await database.otp_rate_limits.insert_one({"phone": "9876543210", "request_count": 1})
    await database.payment_orders.insert_one({"id": "order-internal", "order_id": "provider-order",
        "user_id": user["id"], "amount_paise": 1000, "razorpay_payment_id": "provider-payment",
        "expense_draft": {"notes": "Private", "payment": {"merchant_upi": "private@upi"}}, "email": user["email"]})
    await database.payment_audit.insert_one({"transaction_id": "order-internal", "event": "captured",
        "metadata": {"name": "Private Name", "upi": "private@upi"}})
    await database.wallet_ledger.insert_one({"transaction_id": "manual-one", "user_id": user["id"],
        "amount_paise": -1000, "type": "bill4pe_service_fee", "notes": "Private notes"})
    await database.wallet_txns.insert_one({"id": "history-one", "user_id": user["id"], "amount": 10,
        "reason": "Welcome bonus invited by Private Name"})
    await database.apple_iap_transactions.insert_one({"_id": "purchase-key", "user_id": user["id"],
        "transaction_id": "apple-transaction", "product_id": "credits.100", "credits": 100,
        "app_account_token": "stable-account-token", "status": "credited", "email": user["email"]})
    return user


@pytest.mark.asyncio
async def test_erasure_removes_photos_ocr_personal_data_and_share_links_but_preserves_financial_provenance(database):
    user = await seed(database)
    result = await deletion.erase_account(user["id"], database=database)
    assert result["status"] == "complete"
    tombstone = await database.users.find_one({"id": user["id"]})
    assert tombstone["is_deleted"] is True and tombstone["is_active"] is False
    assert tombstone["apple_app_account_token"] == "stable-account-token"
    assert tombstone["apple_iap_credits"]["purchase-key"]["credits"] == 100
    assert tombstone["wallet_fee_debits"]["fee-key"]["fee_paise"] == 1000
    assert not any(key in tombstone for key in ("name", "email", "phone", "password", "wallet_pin_hash", "privacy_consent", "favourites"))
    assert await database.payment_proofs.count_documents({"transaction_id": "manual-one"}) == 0
    assert await database.receipt_verifications.count_documents({"transaction_id": "manual-one"}) == 0
    for name in ("expenses", "reports", "invoice_shares", "privacy_consents", "consent_events", "contact_messages"):
        assert await database[name].count_documents({"user_id": user["id"]}) == 0
        assert await database[name].count_documents({"user_id": "other-owner"}) == 1
    assert await database.development_otps.count_documents({}) == 0
    assert await database.otp_rate_limits.count_documents({}) == 0
    manual = await database.manual_transactions.find_one({"id": "manual-one"})
    assert manual["platform_fee_paise"] == 1000 and manual["account_deleted"] is True
    assert not any(k in manual for k in ("payee_name", "payee_upi", "utr_full", "expense_draft"))
    order = await database.payment_orders.find_one({"id": "order-internal"})
    assert order["order_id"] == "provider-order" and order["amount_paise"] == 1000
    assert "expense_draft" not in order and "email" not in order
    assert "metadata" not in await database.payment_audit.find_one({"transaction_id": "order-internal"})
    assert "reason" not in await database.wallet_txns.find_one({"id": "history-one"})
    assert "email" not in await database.apple_iap_transactions.find_one({"_id": "purchase-key"})
    assert (await database.payment_proofs.find_one({"id": "other-proof"}))["data"] == b"KEEP"
    assert (await database.manual_transactions.find_one({"id": "other-transaction"}))["payee_name"] == "Keep Merchant"


@pytest.mark.asyncio
async def test_pending_request_is_disabled_and_maintenance_recovers_after_cleanup_failure(database, monkeypatch):
    user = await seed(database)
    await database.manual_transactions.update_one({"id": "manual-one"}, {"$set": {"proof_file": "one.jpg"}})
    real = deletion._erase_legacy_file
    async def fail(*args, **kwargs):
        raise OSError("synthetic storage interruption")
    monkeypatch.setattr(deletion, "_erase_legacy_file", fail)
    with pytest.raises(OSError):
        await deletion.erase_account(user["id"], database=database)
    pending = await database.users.find_one({"id": user["id"]})
    assert pending["is_deleted"] is True and pending["is_active"] is False
    assert pending["deletion_status"] == "pending"
    monkeypatch.setattr(deletion, "_erase_legacy_file", real)
    assert await deletion.resume_pending_deletions(database=database) == {"completed": 1, "pending": 0}
    assert (await database.users.find_one({"id": user["id"]}))["deletion_status"] == "complete"


@pytest.mark.asyncio
async def test_repeat_erasure_keeps_same_tombstone_and_cannot_remove_another_account(database):
    user = await seed(database)
    await deletion.erase_account(user["id"], database=database)
    first = await database.users.find_one({"id": user["id"]})
    await deletion.erase_account(user["id"], database=database)
    second = await database.users.find_one({"id": user["id"]})
    assert second["deleted_at"] == first["deleted_at"]
    assert second["wallet_balance"] == first["wallet_balance"]
    assert second["apple_iap_credits"] == first["apple_iap_credits"]
    assert await database.users.count_documents({"id": "other-owner", "is_active": True}) == 1


@pytest.mark.asyncio
async def test_late_apple_revocation_still_uses_deleted_financial_tombstone_once(database, monkeypatch):
    user = await seed(database)
    monkeypatch.setenv("APPLE_IAP_SANDBOX_EMAILS", user["email"])
    await deletion.erase_account(user["id"], database=database)
    tombstone = await database.users.find_one({"id": user["id"]})
    assert tombstone["apple_iap_sandbox_allowed"] is True and "email" not in tombstone
    monkeypatch.setattr(apple_iap, "db", database)
    record = {"_id": "purchase-key", "credits": 100, "transaction_id": "apple-transaction"}
    changed, applied = await apple_iap._apply_revocation(tombstone, record, "refund-after-erasure")
    assert applied is True and changed["wallet_balance"] == -80
    again, applied = await apple_iap._apply_revocation(tombstone, record, "refund-again")
    assert applied is False and again["wallet_balance"] == -80
    assert "name" not in again and "email" not in again


@pytest.mark.asyncio
async def test_company_admin_erasure_disables_ownerless_company_but_preserves_other_employees_and_company_balance(database):
    user = await seed(database)
    await database.users.update_one({"id": user["id"]}, {"$set": {"company_id": "company", "role": "admin"}})
    await database.users.update_one({"id": "other-owner"}, {"$set": {"company_id": "company", "role": "employee"}})
    await database.companies.insert_one({"id": "company", "admin_id": user["id"], "wallet_balance": 900,
                                        "is_active": True, "ios_access_enabled": True})
    await deletion.erase_account(user["id"], database=database)
    company = await database.companies.find_one({"id": "company"})
    assert company["wallet_balance"] == 900 and company["admin_id"] is None
    assert company["is_active"] is False and company["ios_access_enabled"] is False
    assert company["requires_admin_reassignment"] is True
    assert (await database.users.find_one({"id": "other-owner"}))["company_id"] == "company"
    assert await database.expenses.count_documents({"user_id": "other-owner"}) == 1


@pytest.mark.asyncio
async def test_legacy_file_cleanup_is_contained_and_preserves_files_still_referenced_by_other_users(database, monkeypatch, tmp_path):
    root = tmp_path / "proofs"
    root.mkdir()
    own = root / "own.jpg"; own.write_bytes(b"erase")
    shared = root / "shared.jpg"; shared.write_bytes(b"keep")
    outside = tmp_path / "outside.jpg"; outside.write_bytes(b"outside")
    monkeypatch.setattr(deletion, "LEGACY_PROOF_DIR", root)
    await database.users.insert_one({"id": "owner", "wallet_balance": 0})
    await database.manual_transactions.insert_many([
        {"id": "one", "user_id": "owner", "proof_file": "own.jpg"},
        {"id": "two", "user_id": "owner", "proof_file": "shared.jpg"},
        {"id": "three", "user_id": "other-owner", "proof_file": "shared.jpg"},
        {"id": "four", "user_id": "owner", "proof_file": "../../outside.jpg"},
    ])
    await deletion.erase_account("owner", database=database)
    assert not own.exists()
    assert shared.read_bytes() == b"keep" and outside.read_bytes() == b"outside"


@pytest.mark.asyncio
async def test_settling_sweep_removes_late_inflight_content_without_resetting_completion_or_financial_markers(database):
    user = await seed(database)
    await deletion.erase_account(user["id"], database=database)
    tombstone = await database.users.find_one({"id": user["id"]})
    # Simulate a proof/OCR request that authenticated before deletion and only
    # finishes writing after the first synchronous erasure pass.
    await database.payment_proofs.insert_one({"user_id": user["id"], "transaction_id": "late", "data": b"LATE PRIVATE IMAGE"})
    await database.receipt_verifications.insert_one({"user_id": user["id"], "transaction_id": "late", "ocr_raw_data": "LATE PRIVATE OCR"})
    await database.users.update_one({"id": user["id"]}, {"$set": {
        "deletion_cleanup_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
    }})
    result = await deletion.resume_pending_deletions(database=database)
    assert result == {"completed": 1, "pending": 0}
    fresh = await database.users.find_one({"id": user["id"]})
    assert fresh["deletion_status"] == "complete" and fresh["deleted_at"] == tombstone["deleted_at"]
    assert fresh["wallet_balance"] == tombstone["wallet_balance"]
    assert fresh["apple_iap_credits"] == tombstone["apple_iap_credits"]
    assert await database.payment_proofs.count_documents({"user_id": user["id"]}) == 0
    assert await database.receipt_verifications.count_documents({"user_id": user["id"]}) == 0
    # No tight loop: a just-swept tombstone waits for the next interval.
    assert await deletion.resume_pending_deletions(database=database) == {"completed": 0, "pending": 0}


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["company", "superadmin"])
async def test_administrative_delete_routes_use_the_same_erasure_service(database, monkeypatch, route):
    from routers import company, superadmin
    user = await seed(database)
    if route == "company":
        monkeypatch.setattr(company, "db", database)
        await database.users.update_one({"id": user["id"]}, {"$set": {"company_id": "company", "role": "employee"}})
        await database.companies.insert_one({"id": "company", "admin_id": "company-admin", "wallet_balance": 900})
        result = await company.remove_employee(user["id"], user={"id": "company-admin", "role": "admin", "company_id": "company"})
        assert (await database.companies.find_one({"id": "company"}))["admin_id"] == "company-admin"
    else:
        monkeypatch.setattr(superadmin, "db", database)
        result = await superadmin.delete_user(user["id"], _={"id": "platform-admin", "is_super_admin": True})
    assert result["status"] == "complete"
    tombstone = await database.users.find_one({"id": user["id"]})
    assert tombstone["is_deleted"] is True and tombstone["apple_iap_credits"]
    assert "email" not in tombstone and "password" not in tombstone
    assert await database.payment_proofs.count_documents({"transaction_id": "manual-one"}) == 0
