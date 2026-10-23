"""Idempotent account erasure with a durable, disabled financial tombstone.

Raw receipts, OCR, expense drafts and identity/authentication data are erased.
Only pseudonymous financial references and atomic replay/refund markers remain
for reconciliation. This is not a blanket promise to erase statutory records.
"""
from pathlib import Path
from datetime import datetime, timedelta, timezone
import logging
import os

from core.db import db
from core.security import now_iso

logger = logging.getLogger(__name__)
LEGACY_PROOF_DIR = Path(__file__).resolve().parent.parent / "private_uploads" / "payment_proofs"

_USER_KEEP = frozenset({
    "_id", "id", "created_at", "wallet_balance", "apple_app_account_token",
    "apple_iap_credits", "apple_iap_refunds", "apple_iap_refund_reversals",
    "apple_iap_sandbox_allowed", "wallet_fee_debits", "is_deleted", "is_active",
    "deletion_status", "deletion_requested_at", "deleted_at", "deletion_cleanup_at",
})
_FINANCIAL_KEEP = frozenset({
    "_id", "id", "user_id", "company_id", "transaction_id", "manual_transaction_id",
    "expense_id", "bill_expense_id", "bill_id", "ledger_id", "wallet_ledger_id",
    "operation_key", "type", "source", "purpose", "currency", "amount", "amount_paise",
    "merchant_amount_paise", "platform_fee_paise", "platform_fee_percent_snapshot",
    "customer_total_paise", "merchant_payout_amount_paise", "fee_percent", "fee_paise",
    "balance_before_paise", "balance_after_paise", "status", "payment_status", "fee_status",
    "fee_payment_method", "fee_payment_session_id", "bill_status", "settlement_status",
    "payout_status", "credited", "order_id", "payment_id", "razorpay_payment_id",
    "razorpay_order_id", "razorpay_fee_order_id", "razorpay_fee_payment_id",
    "razorpayx_payout_id", "razorpay_contact_id", "razorpay_fund_account_id",
    "payout_idempotency_key", "provider_transfer_id", "event", "provider", "dedupe_key",
    "event_type", "processed", "payout_id", "created_at", "updated_at", "paid_at",
    "captured_at", "credited_at", "received_at", "timestamp", "processed_at",
    "gateway_fee_paise", "gateway_tax_paise", "payout_fee_paise", "payout_tax_paise",
    "account_deleted", "personal_data_removed_at",
})
_APPLE_KEEP = _FINANCIAL_KEEP | frozenset({
    "environment", "product_id", "credits", "app_account_token", "purchase_date", "bundle_id",
    "revoked", "revoked_at", "revocation_source", "notification_id", "action",
    "notification_uuid", "revocation_percentage",
})


def _owned_or_legacy(uid, transaction_ids):
    # A corrupt cross-account reference must never erase another user's data.
    choices = [{"user_id": uid}]
    if transaction_ids:
        choices.append({"user_id": {"$exists": False}, "transaction_id": {"$in": transaction_ids}})
    return {"$or": choices}


async def _minimize(collection, query, keep, timestamp):
    async for doc in collection.find(query):
        unset = {key: "" for key in doc if key not in keep}
        update = {"$set": {"account_deleted": True, "personal_data_removed_at": timestamp}}
        if unset:
            update["$unset"] = unset
        # Never replace the entire document: a simultaneous signed financial
        # notification may update an allowed status/amount/replay field.
        await collection.update_one({"_id": doc["_id"]}, update)


async def _erase_legacy_file(database, uid, name):
    if not name or not isinstance(name, str):
        return
    basename = Path(name).name
    if not basename or basename in (".", ".."):
        return
    root = LEGACY_PROOF_DIR.resolve()
    candidate = root / basename
    aliases = list({name, basename})
    for collection, field in ((database.manual_transactions, "proof_file"),
                              (database.receipt_verifications, "receipt_file")):
        other = await collection.find_one({"user_id": {"$ne": uid}, field: {"$in": aliases}})
        if other:
            # A shared legacy file belongs to the other remaining record too.
            return
    # Never follow a symlink to delete data outside the private proof root.
    if candidate.is_symlink():
        candidate.unlink(missing_ok=True)
        return
    if candidate.resolve().parent != root:
        return
    candidate.unlink(missing_ok=True)


def _sandbox_eligible(user):
    ids = {p.strip() for p in os.getenv("APPLE_IAP_SANDBOX_USER_IDS", "").split(",") if p.strip()}
    emails = {p.strip().lower() for p in os.getenv("APPLE_IAP_SANDBOX_EMAILS", "").split(",") if p.strip()}
    return bool(user.get("apple_iap_sandbox_allowed") is True
                or str(user.get("id")) in ids or str(user.get("email", "")).lower() in emails)


async def erase_account(uid, *, database=None):
    """Disable first, erase idempotently, then remove identity and credentials.

    Failure leaves a durable pending request for maintenance/retry. It never
    reports complete while required deletion work has failed. Financial marker
    updates from Apple notifications are not overwritten.
    """
    database = database if database is not None else db
    user = await database.users.find_one({"id": uid})
    if user is None:
        return {"ok": True, "status": "complete", "retained_records": "minimal_financial_reconciliation"}
    timestamp = now_iso()
    await database.users.update_one({"id": uid}, {"$set": {
        "is_deleted": True, "is_active": False,
        "deletion_status": "complete" if user.get("deletion_status") == "complete" else "pending",
        "deletion_requested_at": user.get("deletion_requested_at") or timestamp,
        "apple_iap_sandbox_allowed": _sandbox_eligible(user),
    }})

    manual_ids, transaction_ids, order_ids, payment_ids, payout_ids, legacy_files = [], [], [], [], [], set()
    async for txn in database.manual_transactions.find({"user_id": uid}):
        if txn.get("id"):
            manual_ids.append(txn["id"])
        if txn.get("proof_file"):
            legacy_files.add(txn["proof_file"])
    transaction_ids.extend(manual_ids)
    async for txn in database.payment_orders.find({"user_id": uid}):
        if txn.get("id"):
            transaction_ids.append(txn["id"])
        if txn.get("order_id"):
            order_ids.append(txn["order_id"])
        if txn.get("razorpay_payment_id"):
            payment_ids.append(txn["razorpay_payment_id"])
        if txn.get("razorpayx_payout_id"):
            payout_ids.append(txn["razorpayx_payout_id"])
    proof_query = _owned_or_legacy(uid, manual_ids)
    async for rec in database.receipt_verifications.find(proof_query):
        if rec.get("receipt_file"):
            legacy_files.add(rec["receipt_file"])
    for filename in legacy_files:
        await _erase_legacy_file(database, uid, filename)

    # Personal content and access links have no reconciliation purpose.
    await database.invoice_shares.delete_many({"user_id": uid})
    await database.payment_proofs.delete_many(proof_query)
    await database.receipt_verifications.delete_many(proof_query)
    for name in ("expenses", "reports", "privacy_consents", "consent_events", "contact_messages"):
        await database[name].delete_many({"user_id": uid})
    phone = "".join(c for c in str(user.get("phone") or "") if c.isdigit())[-10:]
    if len(phone) == 10:
        for name in ("development_otps", "otp_rate_limits"):
            await database[name].delete_many({"phone": {"$in": [phone, "+91" + phone, "91" + phone]}})

    # Retain only pseudonymous financial references/amounts, not original
    # merchant/customer identity, free-form notes, OCR, GPS or expense drafts.
    for name in ("manual_transactions", "payment_orders", "wallet_txns", "wallet_ledger"):
        await _minimize(database[name], {"user_id": uid}, _FINANCIAL_KEEP, timestamp)
    for name in ("payment_audit", "payouts", "settlements"):
        query = _owned_or_legacy(uid, transaction_ids)
        await _minimize(database[name], query, _FINANCIAL_KEEP, timestamp)
    if order_ids or payment_ids or payout_ids:
        query = {"$or": [{"order_id": {"$in": order_ids}}, {"payment_id": {"$in": payment_ids}},
                         {"payout_id": {"$in": payout_ids}}]}
        await _minimize(database.webhook_events, query, _FINANCIAL_KEEP, timestamp)
    for name in ("apple_iap_transactions", "apple_iap_notifications"):
        await _minimize(database[name], {"user_id": uid}, _APPLE_KEEP, timestamp)

    # Referral monetary provenance stays, but no personal/marketing payload.
    referral_keep = _FINANCIAL_KEEP | frozenset({"referrer_id", "referee_id", "bonus_each"})
    await _minimize(database.referrals, {"$or": [{"referrer_id": uid}, {"referee_id": uid}]}, referral_keep, timestamp)

    # Do not remove other employees, their content, or the company's funds.
    # An ownerless company is suspended until a platform admin appoints an owner.
    await database.companies.update_many({"admin_id": uid}, {"$set": {
        "admin_id": None, "is_active": False, "ios_access_enabled": False,
        "requires_admin_reassignment": True, "admin_deleted_at": timestamp,
    }})
    fresh = await database.users.find_one({"id": uid})
    if fresh is not None:
        unset = {key: "" for key in fresh if key not in _USER_KEEP}
        update = {"$set": {"is_deleted": True, "is_active": False, "deletion_status": "complete",
                           "deleted_at": fresh.get("deleted_at") or timestamp, "deletion_cleanup_at": timestamp}}
        if unset:
            update["$unset"] = unset
        await database.users.update_one({"id": uid}, update)
    return {"ok": True, "status": "complete", "retained_records": "minimal_financial_reconciliation",
            "message": "Your account and personal content have been deleted. Minimal financial records remain for refunds, reconciliation and fraud prevention."}


async def resume_pending_deletions(*, database=None, limit=100):
    """Retry failures and sweep recently erased accounts for late in-flight writes.

    Requests authenticated before erasure may still be finishing when the first
    pass completes. For a 25-hour settling window, repeated content-only cleanup
    catches those writes. Complete accounts stay complete and financial atomic
    balance/replay state is never replaced or incremented by the sweep.
    """
    database = database if database is not None else db
    completed = failed = 0
    now = datetime.now(timezone.utc)
    settle_from = (now - timedelta(hours=25)).isoformat()
    sweep_before = (now - timedelta(minutes=4)).isoformat()
    query = {"is_deleted": True, "$or": [
        {"deletion_status": "pending"},
        {"deletion_status": "complete", "deleted_at": {"$gte": settle_from}, "$or": [
            {"deletion_cleanup_at": {"$lte": sweep_before}},
            {"deletion_cleanup_at": {"$exists": False}},
        ]},
    ]}
    cursor = database.users.find(query).sort("deletion_cleanup_at", 1).limit(limit)
    async for user in cursor:
        try:
            await erase_account(user["id"], database=database)
            completed += 1
        except Exception:
            failed += 1
            logger.exception("Account erasure retry remains pending")
    return {"completed": completed, "pending": failed}
