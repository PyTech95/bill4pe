"""Wallet fee integrity across concurrent requests and interrupted generation."""
import asyncio
import os
from types import SimpleNamespace

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_wallet_integrity_test")
os.environ.setdefault("JWT_SECRET", "wallet-integrity-test-secret-not-for-production")

import pytest
import jwt
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from mongomock_motor import AsyncMongoMockClient

from routers import bills
from services import manual_flow_service as manual
from services import wallet_debits


@pytest.fixture
def database():
    # Motor/mongomock return a fresh collection wrapper for each attribute
    # access; cache wrappers so crash injection affects the actual service call.
    class StableDatabase:
        def __init__(self):
            self.raw = AsyncMongoMockClient().wallet_integrity
            self.collections = {}

        def __getitem__(self, name):
            if name not in self.collections:
                self.collections[name] = self.raw[name]
            return self.collections[name]

        def __getattr__(self, name):
            return self[name]

    return StableDatabase()


async def debit(database, operation="manual:one", fee=1000, **overrides):
    args = dict(collection="users", wallet_id="user", operation_key=operation,
                transaction_id=operation, user_id="user", fee_paise=fee,
                reason=f"Bill Generation Charges ({operation})", database=database)
    args.update(overrides)
    return await wallet_debits.debit_fee(**args)


async def bound_web_fee(database, monkeypatch):
    """Use the real fee-order creation contract and real local HMAC checks."""
    from services import razorpay_service as provider
    user = {"id": "user", "user_type": "individual"}
    tid, order_id, payment_id = "manual-fee-one", "order_fee_one", "pay_fee_one"
    await database.manual_transactions.insert_one({
        "id": tid, "user_id": user["id"], "platform_fee_paise": 1000,
        "fee_status": "due", "state": "fee_due", "bill_status": "pending",
        "merchant_verification_status": "verified", "proof_status": "proof_submitted",
    })
    monkeypatch.setattr(manual, "db", database)
    monkeypatch.setattr(provider, "enabled", lambda: True)
    monkeypatch.setattr(provider, "create_order", lambda amount, **kwargs: {"id": order_id})
    monkeypatch.setattr(provider, "key_id", lambda: "unit-test-key")
    monkeypatch.setattr(provider, "KEY_SECRET", "unit-test-only-provider-secret")
    await manual.create_fee_order(user, tid)
    generated = []

    async def make_receipt(txn, owner):
        assert txn["fee_status"] == "paid"
        generated.append(txn["id"])
        await database.manual_transactions.update_one({"id": txn["id"]},
            {"$set": {"bill_id": "B4P-FEE-TEST", "bill_status": "generated", "state": "completed"}})
        return {"bill_id": "B4P-FEE-TEST"}

    monkeypatch.setattr(manual, "_make_receipt", make_receipt)
    return SimpleNamespace(user=user, tid=tid, order_id=order_id, payment_id=payment_id,
        signature=provider.compute_checkout_signature(order_id, payment_id), generated=generated, provider=provider)


@pytest.mark.asyncio
async def test_bound_web_fee_verifies_and_duplicate_callback_recovers_without_regeneration(database, monkeypatch):
    case = await bound_web_fee(database, monkeypatch)
    result = await manual.verify_fee_payment(case.user, case.tid, case.order_id, case.payment_id, case.signature)
    assert result["bill_id"] == "B4P-FEE-TEST"
    again = await manual.verify_fee_payment(case.user, case.tid, case.order_id, case.payment_id, case.signature)
    assert again["bill_id"] == result["bill_id"]
    assert case.generated == [case.tid]
    order = await database.payment_orders.find_one({"order_id": case.order_id})
    assert order["razorpay_payment_id"] == case.payment_id and order["payment_status"] == "captured"


@pytest.mark.asyncio
async def test_valid_provider_proof_cannot_pay_a_transaction_without_its_own_bound_fee_order(database, monkeypatch):
    case = await bound_web_fee(database, monkeypatch)
    await database.manual_transactions.update_one({"id": case.tid},
        {"$unset": {"razorpay_fee_order_id": "", "fee_payment_session_id": ""}})
    with pytest.raises(ValueError, match="does not match"):
        await manual.verify_fee_payment(case.user, case.tid, case.order_id, case.payment_id, case.signature)
    assert not case.generated
    assert (await database.manual_transactions.find_one({"id": case.tid}))["fee_status"] != "paid"


@pytest.mark.asyncio
@pytest.mark.parametrize("patch", [
    {"user_id": "another-user"}, {"purpose": "wallet_recharge"},
    {"manual_transaction_id": "another-transaction"}, {"amount_paise": 999},
    {"amount": 9}, {"bill_expense_id": "another-bill"},
])
async def test_manual_fee_rejects_genuine_signature_with_wrong_server_order_binding_or_amount(database, monkeypatch, patch):
    case = await bound_web_fee(database, monkeypatch)
    await database.payment_orders.update_one({"order_id": case.order_id}, {"$set": patch})
    with pytest.raises(ValueError):
        await manual.verify_fee_payment(case.user, case.tid, case.order_id, case.payment_id, case.signature)
    assert not case.generated
    assert (await database.manual_transactions.find_one({"id": case.tid}))["fee_status"] != "paid"


@pytest.mark.asyncio
async def test_manual_fee_bad_signature_never_commits_paid_checkpoint(database, monkeypatch):
    case = await bound_web_fee(database, monkeypatch)
    with pytest.raises(ValueError, match="verification failed"):
        await manual.verify_fee_payment(case.user, case.tid, case.order_id, case.payment_id, "wrong-signature")
    assert not case.generated
    assert (await database.payment_orders.find_one({"order_id": case.order_id}))["payment_status"] == "created"


@pytest.mark.asyncio
async def test_manual_fee_order_cannot_be_reused_by_another_transaction(database, monkeypatch):
    case = await bound_web_fee(database, monkeypatch)
    another = {"id": "manual-fee-two", "user_id": case.user["id"], "platform_fee_paise": 1000,
        "fee_status": "due", "razorpay_fee_order_id": case.order_id, "fee_payment_session_id": "FEE-manual-fee-two"}
    await database.manual_transactions.insert_one(another)
    with pytest.raises(ValueError, match="not bound"):
        await manual.verify_fee_payment(case.user, another["id"], case.order_id, case.payment_id, case.signature)
    assert not case.generated


@pytest.mark.asyncio
async def test_manual_fee_crash_after_order_capture_recovers_same_payment_once(database, monkeypatch):
    case = await bound_web_fee(database, monkeypatch)
    update = database.manual_transactions.update_one
    failed = False

    async def interrupt(query, changes, **kwargs):
        nonlocal failed
        if not failed and changes.get("$set", {}).get("fee_status") == "paid":
            failed = True
            raise RuntimeError("simulated interruption after provider order claim")
        return await update(query, changes, **kwargs)

    monkeypatch.setattr(database.manual_transactions, "update_one", interrupt)
    with pytest.raises(RuntimeError):
        await manual.verify_fee_payment(case.user, case.tid, case.order_id, case.payment_id, case.signature)
    assert (await database.payment_orders.find_one({"order_id": case.order_id}))["payment_status"] == "captured"
    result = await manual.verify_fee_payment(case.user, case.tid, case.order_id, case.payment_id, case.signature)
    assert result["generated"] is True
    assert case.generated == [case.tid]


@pytest.mark.asyncio
async def test_manual_fee_already_paid_by_wallet_still_recovers_without_razorpay_order(database, monkeypatch):
    case = await bound_web_fee(database, monkeypatch)
    await database.manual_transactions.update_one({"id": case.tid},
        {"$set": {"fee_status": "paid", "fee_payment_method": "wallet"},
         "$unset": {"razorpay_fee_order_id": "", "fee_payment_session_id": ""}})
    result = await manual.verify_fee_payment(case.user, case.tid, "", "", "")
    assert result["generated"] is True and case.generated == [case.tid]


@pytest.mark.asyncio
async def test_manual_fee_failed_attempt_can_retry_but_captured_order_cannot_change_payment(database, monkeypatch):
    case = await bound_web_fee(database, monkeypatch)
    await database.payment_orders.update_one({"order_id": case.order_id}, {"$set": {
        "payment_status": "failed", "status": "failed", "razorpay_payment_id": "pay_failed_attempt"}})
    result = await manual.verify_fee_payment(case.user, case.tid, case.order_id, case.payment_id, case.signature)
    assert result["generated"] is True
    # The capture was durably committed; a different proof must not replace it.
    await database.manual_transactions.update_one({"id": case.tid},
        {"$set": {"fee_status": "pending"}, "$unset": {"bill_id": ""}})
    other_payment = "pay_different_attempt"
    signature = case.provider.compute_checkout_signature(case.order_id, other_payment)
    with pytest.raises(ValueError, match="different payment"):
        await manual.verify_fee_payment(case.user, case.tid, case.order_id, other_payment, signature)


def synchronize_initial_reads(collection, count, monkeypatch):
    """Force all contenders to read the old wallet before any can debit it."""
    find_one = collection.find_one
    barrier = asyncio.Barrier(count)
    initial_reads = 0

    async def read(*args, **kwargs):
        nonlocal initial_reads
        result = await find_one(*args, **kwargs)
        if initial_reads < count:
            initial_reads += 1
            await barrier.wait()
        return result

    monkeypatch.setattr(collection, "find_one", read)


@pytest.mark.asyncio
async def test_same_operation_concurrent_requests_debit_once(database, monkeypatch):
    await database.users.insert_one({"id": "user", "wallet_balance": 100})
    synchronize_initial_reads(database.users, 30, monkeypatch)
    results = await asyncio.gather(*(debit(database) for _ in range(30)))
    assert sum(r["status"] == "paid" for r in results) == 1
    assert (await database.users.find_one({"id": "user"}))["wallet_balance"] == 90
    assert await database.wallet_ledger.count_documents({}) == 1
    assert await database.wallet_txns.count_documents({}) == 1


@pytest.mark.asyncio
async def test_different_operations_cannot_overdraw_or_lose_debits(database, monkeypatch):
    await database.users.insert_one({"id": "user", "wallet_balance": 100})
    synchronize_initial_reads(database.users, 20, monkeypatch)
    results = await asyncio.gather(*(debit(database, f"bill:{i}") for i in range(20)))
    assert sum(r["status"] == "paid" for r in results) == 10
    assert sum(r["status"] == "insufficient" for r in results) == 10
    assert (await database.users.find_one({"id": "user"}))["wallet_balance"] == 0
    assert await database.wallet_ledger.count_documents({}) == 10


@pytest.mark.asyncio
async def test_crash_after_debit_before_ledger_retries_original_fee_and_repairs(database, monkeypatch):
    await database.users.insert_one({"id": "user", "wallet_balance": 100})
    repair = wallet_debits._repair_audit

    async def crash(*args):
        raise RuntimeError("simulated crash before audit")

    monkeypatch.setattr(wallet_debits, "_repair_audit", crash)
    with pytest.raises(RuntimeError):
        await debit(database)
    assert (await database.users.find_one({"id": "user"}))["wallet_balance"] == 90
    assert await database.wallet_ledger.count_documents({}) == 0
    monkeypatch.setattr(wallet_debits, "_repair_audit", repair)
    result = await debit(database, fee=9000)
    assert result["status"] == "already"
    assert result["fee_paise"] == 1000
    assert result["wallet_balance"] == 90
    assert await database.wallet_ledger.count_documents({}) == 1
    assert await database.wallet_txns.count_documents({}) == 1


@pytest.mark.asyncio
async def test_crash_immediately_after_atomic_marker_does_not_recharge(database, monkeypatch):
    await database.users.insert_one({"id": "user", "wallet_balance": 100})
    original = database.users.update_one

    async def fail_enrichment(query, change, *args, **kwargs):
        if any(key.endswith(".balance_before_paise") for key in change.get("$set", {})):
            raise RuntimeError("simulated termination immediately after atomic debit")
        return await original(query, change, *args, **kwargs)

    monkeypatch.setattr(database.users, "update_one", fail_enrichment)
    with pytest.raises(RuntimeError):
        await debit(database)
    monkeypatch.setattr(database.users, "update_one", original)
    result = await debit(database)
    assert result["status"] == "already"
    assert result["wallet_balance"] == 90
    ledger = await database.wallet_ledger.find_one({})
    assert ledger["amount_paise"] == -1000
    # Never invent a pre-debit balance after the process lost that optional snapshot.
    assert "balance_before_paise" not in ledger


@pytest.mark.asyncio
async def test_legacy_ledger_is_a_migration_checkpoint_without_new_charge(database):
    await database.users.insert_one({"id": "user", "wallet_balance": 90})
    await database.wallet_ledger.create_index([("transaction_id", 1), ("type", 1)], unique=True)
    await database.wallet_ledger.insert_one({
        "ledger_id": "historical", "transaction_id": "manual:one", "type": "bill4pe_service_fee",
        "user_id": "user", "amount_paise": -1000, "created_at": "historical-time",
    })
    result = await debit(database, fee=9900)
    assert result["status"] == "already"
    assert result["fee_paise"] == 1000
    assert result["wallet_balance"] == 90
    assert result["ledger_id"] == "historical"
    assert await database.wallet_ledger.count_documents({}) == 1


@pytest.mark.asyncio
async def test_company_and_personal_wallets_remain_separate(database):
    await database.users.insert_one({"id": "user", "wallet_balance": 50})
    await database.companies.insert_one({"id": "company", "wallet_balance": 100})
    result = await debit(database, collection="companies", wallet_id="company", company_id="company")
    assert result["wallet_balance"] == 90
    assert (await database.users.find_one({"id": "user"}))["wallet_balance"] == 50
    assert (await database.wallet_ledger.find_one({}))["company_id"] == "company"


@pytest.mark.asyncio
async def test_first_scan_ignores_untrusted_draft_company(database, monkeypatch):
    monkeypatch.setattr(manual, "db", database)

    async def rate(user):
        return "1"

    monkeypatch.setattr(manual, "_fee_percent_for_user", rate)
    user = {"id": "individual", "user_type": "individual"}
    result = await manual.first_scan(user, None, merchant_amount=1000,
                                     expense_draft={"company_id": "victim"})
    saved = await database.manual_transactions.find_one({"id": result["transaction_id"]})
    assert saved["company_id"] is None
    assert saved["expense_draft"]["company_id"] is None
    company_user = {"id": "member", "user_type": "corporate", "company_id": "own"}
    result = await manual.first_scan(company_user, None, merchant_amount=1000,
                                     expense_draft={"company_id": "victim"})
    assert (await database.manual_transactions.find_one({"id": result["transaction_id"]}))["company_id"] == "own"


@pytest.mark.asyncio
async def test_forged_existing_transaction_cannot_debit_another_company(database, monkeypatch):
    monkeypatch.setattr(manual, "db", database)
    await database.users.insert_one({"id": "user", "user_type": "corporate", "company_id": "own"})
    await database.companies.insert_many([
        {"id": "own", "wallet_balance": 100}, {"id": "victim", "wallet_balance": 500},
    ])
    forged = {"id": "forged", "user_id": "user", "company_id": "victim", "platform_fee_paise": 1000}
    with pytest.raises(ValueError, match="not authorized"):
        await manual._debit_wallet_fee(forged, {"id": "user"})
    assert (await database.companies.find_one({"id": "victim"}))["wallet_balance"] == 500
    assert await database.wallet_ledger.count_documents({}) == 0


@pytest.mark.asyncio
async def test_wrong_pin_never_debits_manual_generation(database, monkeypatch):
    monkeypatch.setattr(manual, "db", database)
    monkeypatch.setattr(manual, "check_pw", lambda pin, hashed: pin == "1234")
    await database.users.insert_one({"id": "user", "user_type": "individual", "wallet_balance": 100,
                                    "wallet_pin_hash": "test-hash"})
    await database.manual_transactions.insert_one({
        "id": "txn", "user_id": "user", "company_id": None, "platform_fee_paise": 1000,
        "proof_status": "proof_submitted", "merchant_verification_status": "verified", "fee_status": "due",
    })
    with pytest.raises(ValueError, match="Incorrect Wallet PIN"):
        await manual.generate_receipt({"id": "user"}, "txn", wallet_pin="9999")
    assert (await database.users.find_one({"id": "user"}))["wallet_balance"] == 100
    assert await database.wallet_ledger.count_documents({}) == 0


async def setup_legacy(database, monkeypatch):
    monkeypatch.setattr(bills, "db", database)
    monkeypatch.setattr(bills, "check_pw", lambda pin, hashed: pin == "1234")

    async def rate(user, total):
        return 10, 1

    monkeypatch.setattr(bills.payment_service, "bill_fee_for_user", rate)
    user = {"id": "user", "user_type": "individual"}
    await database.users.insert_one({**user, "wallet_balance": 100, "wallet_pin_hash": "test-hash"})
    await database.expenses.insert_one({"id": "expense", "user_id": "user", "total": 1000})
    return user


@pytest.mark.asyncio
async def test_legacy_generation_retry_after_charge_preserves_balance_and_fee(database, monkeypatch):
    user = await setup_legacy(database, monkeypatch)
    original = database.expenses.update_one

    async def fail_generation(query, change, *args, **kwargs):
        if change.get("$set", {}).get("bill_generated"):
            raise RuntimeError("simulated failure after charging, before generated marker")
        return await original(query, change, *args, **kwargs)

    monkeypatch.setattr(database.expenses, "update_one", fail_generation)
    with pytest.raises(RuntimeError):
        await bills.generate_bill("expense", bills.GenerateReq(wallet_pin="1234"), user)
    assert (await database.users.find_one({"id": "user"}))["wallet_balance"] == 90
    monkeypatch.setattr(database.expenses, "update_one", original)

    async def new_rate(user, total):
        return 20, 2

    monkeypatch.setattr(bills.payment_service, "bill_fee_for_user", new_rate)
    result = await bills.generate_bill("expense", bills.GenerateReq(wallet_pin="1234"), user)
    assert result["fee"] == 10
    assert result["fee_percent"] == 1
    assert (await database.users.find_one({"id": "user"}))["wallet_balance"] == 90
    assert await database.wallet_ledger.count_documents({}) == 1
    assert await database.wallet_txns.count_documents({}) == 1


@pytest.mark.asyncio
async def test_legacy_concurrent_generation_debits_only_once(database, monkeypatch):
    user = await setup_legacy(database, monkeypatch)
    results = await asyncio.gather(*(
        bills.generate_bill("expense", bills.GenerateReq(wallet_pin="1234"), user) for _ in range(20)
    ))
    assert len({result["bill_id"] for result in results}) == 1
    assert (await database.users.find_one({"id": "user"}))["wallet_balance"] == 90
    assert await database.wallet_ledger.count_documents({}) == 1


@pytest.mark.asyncio
async def test_ios_cannot_submit_razorpay_proof_to_legacy_generate(database, monkeypatch):
    user = await setup_legacy(database, monkeypatch)
    user["_client_platform"] = "ios"
    with pytest.raises(HTTPException) as caught:
        await bills.generate_bill("expense", bills.GenerateReq(razorpay_order_id="order"), user)
    assert caught.value.status_code == 403
    assert (await database.users.find_one({"id": "user"}))["wallet_balance"] == 100


@pytest.mark.asyncio
async def test_existing_web_razorpay_payment_is_kept_and_cannot_pay_two_bills(database, monkeypatch):
    user = await setup_legacy(database, monkeypatch)
    monkeypatch.setattr(bills, "_RZP", SimpleNamespace(utility=SimpleNamespace(verify_payment_signature=lambda data: None)))
    await database.payment_orders.insert_one({"order_id": "order", "user_id": "user", "purpose": "bill_fee", "amount": 10})
    proof = bills.GenerateReq(razorpay_order_id="order", razorpay_payment_id="payment", razorpay_signature="signature")
    result = await bills.generate_bill("expense", proof, user)
    assert result["fee_paid_via"] == "razorpay"
    assert (await database.users.find_one({"id": "user"}))["wallet_balance"] == 100
    await database.expenses.insert_one({"id": "second", "user_id": "user", "total": 1000})
    with pytest.raises(HTTPException) as caught:
        await bills.generate_bill("second", proof, user)
    assert caught.value.status_code == 409
    assert await database.wallet_ledger.count_documents({}) == 0


@pytest.mark.asyncio
async def test_valid_manual_fee_payment_cannot_be_reused_for_legacy_bill(database, monkeypatch):
    import hashlib
    import hmac

    user = await setup_legacy(database, monkeypatch)
    secret = "wallet-integrity-razorpay-test-secret"
    gateway = bills.razorpay.Client(auth=("wallet-integrity-test-key", secret))
    monkeypatch.setattr(bills, "_RZP", gateway)
    signature = hmac.new(secret.encode(), b"manual-order|manual-payment", hashlib.sha256).hexdigest()
    proof = bills.GenerateReq(razorpay_order_id="manual-order", razorpay_payment_id="manual-payment",
                              razorpay_signature=signature)
    # Use the real SDK's offline HMAC verification, so rejection is about order
    # ownership/flow, not a deliberately invalid payment signature.
    gateway.utility.verify_payment_signature({
        "razorpay_order_id": proof.razorpay_order_id,
        "razorpay_payment_id": proof.razorpay_payment_id,
        "razorpay_signature": proof.razorpay_signature,
    })
    await database.payment_orders.insert_one({
        "order_id": "manual-order", "payment_id": "manual-payment", "user_id": "user",
        "purpose": "bill_fee", "amount": 10, "status": "paid",
        "manual_transaction_id": "manual-transaction",
        # Even a historical/incorrect legacy binding must not make the manual
        # payment eligible through the paid-order crash recovery query.
        "bill_expense_id": "expense",
    })
    with pytest.raises(HTTPException) as caught:
        await bills.generate_bill("expense", proof, user)
    assert caught.value.status_code == 404
    expense = await database.expenses.find_one({"id": "expense"})
    assert not expense.get("bill_generated")
    assert not expense.get("bill_id")
    assert (await database.users.find_one({"id": "user"}))["wallet_balance"] == 100
    assert await database.wallet_ledger.count_documents({}) == 0
    assert await database.wallet_txns.count_documents({}) == 0


@pytest.mark.asyncio
async def test_recover_verified_web_payment_without_charging_wallet_after_crash(database, monkeypatch):
    user = await setup_legacy(database, monkeypatch)
    monkeypatch.setattr(bills, "_RZP", SimpleNamespace(utility=SimpleNamespace(verify_payment_signature=lambda data: None)))
    await database.payment_orders.insert_one({"order_id": "order", "user_id": "user", "purpose": "bill_fee", "amount": 10})
    update = database.expenses.update_one

    async def crash(query, change, *args, **kwargs):
        if change.get("$set", {}).get("bill_generated"):
            raise RuntimeError("simulated crash after verifying payment")
        return await update(query, change, *args, **kwargs)

    monkeypatch.setattr(database.expenses, "update_one", crash)
    proof = bills.GenerateReq(razorpay_order_id="order", razorpay_payment_id="payment", razorpay_signature="signature")
    with pytest.raises(RuntimeError):
        await bills.generate_bill("expense", proof, user)
    monkeypatch.setattr(database.expenses, "update_one", update)
    result = await bills.generate_bill("expense", None, user)
    assert result["fee_paid_via"] == "razorpay"
    assert (await database.users.find_one({"id": "user"}))["wallet_balance"] == 100
    assert await database.wallet_ledger.count_documents({}) == 0


@pytest.mark.asyncio
async def test_pdf_endpoint_cannot_bypass_generation_fee(database, monkeypatch):
    monkeypatch.setattr(bills, "db", database)
    await database.users.insert_one({"id": "user"})
    await database.expenses.insert_one({"id": "unpaid", "user_id": "user", "total": 1000})
    token = jwt.encode({"uid": "user", "exp": 4102444800}, bills.JWT_SECRET, algorithm="HS256")

    def must_not_render(*args):
        raise AssertionError("An unpaid expense must not render an official PDF")

    monkeypatch.setattr(bills, "build_pdf_bytes", must_not_render)
    with pytest.raises(HTTPException) as caught:
        await bills.get_bill_pdf("unpaid", creds=HTTPAuthorizationCredentials(scheme="Bearer", credentials=token))
    assert caught.value.status_code == 402


@pytest.mark.asyncio
async def test_generated_historical_pdf_remains_readable_after_org_expiry(database, monkeypatch):
    monkeypatch.setattr(bills, "db", database)
    await database.users.insert_one({"id": "user", "user_type": "corporate", "company_id": "expired",
                                    "is_active": False})
    await database.companies.insert_one({"id": "expired", "subscription_status": "expired"})
    await database.expenses.insert_one({"id": "paid", "user_id": "user", "bill_generated": True,
                                       "bill_id": "B4P-PAID", "bill_fee_settled": True})
    token = jwt.encode({"uid": "user", "client_platform": "ios", "exp": 4102444800}, bills.JWT_SECRET, algorithm="HS256")
    monkeypatch.setattr(bills, "build_pdf_bytes", lambda *args: b"%PDF-historical")
    response = await bills.get_bill_pdf("paid", creds=HTTPAuthorizationCredentials(scheme="Bearer", credentials=token))
    assert response.status_code == 200
    assert response.media_type == "application/pdf"
