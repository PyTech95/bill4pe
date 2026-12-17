"""BILL4PE manual double-scan UPI flow (PAYMENT_FLOW_MODE=manual_upi_double_scan).

Merchant is paid DIRECTLY by the customer in their own UPI app — Bill4Pe never
collects the merchant amount and RazorpayX never pays it out. The only money in
Bill4Pe's path is the configurable service fee (default 1%), taken from the
wallet or via a Bill4Pe-owned Razorpay fee payment.

Backend is authoritative for: frozen merchant UPI, merchant amount, fee amount,
wallet balance, fee status and bill status. Every transition is an atomic,
idempotent claim so refresh / retries / duplicate webhooks can never double-charge
or produce a second receipt.
"""
import uuid

from core.config import compute_fee_breakdown, logger
from core.db import db
from core.security import now_iso, check_pw
from services import billing_service
from services.wallet_debits import debit_fee

try:
    from pymongo import ReturnDocument
    from pymongo.errors import DuplicateKeyError
    _AFTER = ReturnDocument.AFTER
except Exception:  # pragma: no cover
    _AFTER = True

    class DuplicateKeyError(Exception):
        pass


# States (spec §36)
S_SECOND_QR_REQUIRED = "second_qr_required"
S_AWAITING_MERCHANT_PAYMENT = "awaiting_merchant_payment"
S_MERCHANT_PAYMENT_CLAIMED = "merchant_payment_claimed"
S_PROOF_SUBMITTED = "proof_submitted"
S_FEE_DUE = "fee_due"
S_FEE_PENDING = "fee_pending"
S_FEE_PAID = "fee_paid"
S_GENERATION_FAILED = "generation_failed"
S_COMPLETED = "completed"


def normalize_upi(v: str) -> str:
    return (v or "").strip().lower()


async def ensure_indexes() -> None:
    await db.manual_transactions.create_index("id", unique=True)
    await db.manual_transactions.create_index([("user_id", 1), ("created_at", -1)])
    await db.wallet_ledger.create_index(
        [("transaction_id", 1), ("type", 1)], unique=True
    )
    await db.receipt_verifications.create_index("id", unique=True)
    # Uniqueness is enforced only for VERIFIED receipts — a rejected/misread
    # OCR attempt must never permanently lock out a legitimate payment.
    for legacy in ("extracted_utr_1", "extracted_transaction_id_1"):
        try:
            await db.receipt_verifications.drop_index(legacy)
        except Exception:
            pass
    await db.receipt_verifications.create_index(
        [("extracted_utr", 1)], unique=True, name="uniq_verified_utr",
        partialFilterExpression={"verification_status": "verified", "extracted_utr": {"$type": "string"}},
    )
    await db.receipt_verifications.create_index(
        [("extracted_transaction_id", 1)], unique=True, name="uniq_verified_txnid",
        partialFilterExpression={"verification_status": "verified", "extracted_transaction_id": {"$type": "string"}},
    )
    logger.info("[manual_flow] indexes ensured")


async def _fee_percent() -> str:
    from services import payment_service
    return await payment_service.get_fee_percent()


async def _fee_percent_for_user(user) -> str:
    """Return the Super-Admin-configured bill fee % for this user's type."""
    from services import payment_service
    kind = payment_service.bill_fee_kind_for_user(user)
    percents = await payment_service.get_bill_fee_percents()
    return str(percents[kind])


def _public(txn: dict) -> dict:
    return {
        "transaction_id": txn["id"],
        "state": txn.get("state"),
        "payee_name": txn.get("payee_name_snapshot"),
        "payee_upi": txn.get("payee_upi_snapshot"),
        "merchant_amount": round((txn.get("merchant_amount_paise") or 0) / 100, 2),
        "merchant_amount_paise": txn.get("merchant_amount_paise"),
        "first_qr_verified": txn.get("first_qr_verified", False),
        "second_qr_verified": txn.get("second_qr_verified", False),
        "payment_session_locked": txn.get("payment_session_locked", False),
        "merchant_payment_status": txn.get("merchant_payment_status"),
        "merchant_verification_status": txn.get("merchant_verification_status"),
        "processing_method": txn.get("processing_method"),
        "utr_full": _mask_utr(txn.get("utr_full")),
        "utr_last4": txn.get("utr_last4"),
        "proof_status": txn.get("proof_status"),
        "has_screenshot": bool(txn.get("proof_db_id") or txn.get("proof_file")),
        "platform_fee_percent": txn.get("platform_fee_percent_snapshot"),
        "platform_fee": round((txn.get("platform_fee_paise") or 0) / 100, 2),
        "platform_fee_paise": txn.get("platform_fee_paise"),
        "fee_status": txn.get("fee_status"),
        "fee_payment_method": txn.get("fee_payment_method"),
        "fee_payment_session_id": txn.get("fee_payment_session_id"),
        "bill_id": txn.get("bill_id"),
        "expense_id": txn.get("expense_id"),
        "bill_status": txn.get("bill_status"),
        "generation_retryable": txn.get("bill_status") == "generation_failed" or txn.get("state") == S_GENERATION_FAILED,
        "generation_error": txn.get("generation_error"),
        "verification": _public_verification(txn.get("verification")),
        "created_at": txn.get("created_at"),
    }


def _mask_utr(utr):
    if not utr:
        return None
    utr = str(utr)
    return ("X" * max(0, len(utr) - 4)) + utr[-4:] if len(utr) > 4 else utr


_VERIFICATION_PUBLIC_KEYS = (
    "payment_status", "extracted_amount", "currency", "extracted_utr",
    "extracted_transaction_id", "transaction_date", "transaction_time",
    "payee_name", "payee_upi", "payer_name", "payer_upi", "bank_name",
    "payment_provider", "amount_matched", "receiver_matched", "duplicate_check",
    "verification_status", "failure_reasons", "verified_at", "created_at",
    "processing_method",
)


def _public_verification(v):
    if not v:
        return None
    return {k: v.get(k) for k in _VERIFICATION_PUBLIC_KEYS}


# ---------------- 1) FIRST QR SCAN → freeze merchant + amount ----------------
async def first_scan(user, payee_upi, payee_name=None, merchant_amount=None, expense_draft=None):
    # Payee is NOT collected upfront anymore — it is captured from the uploaded
    # payment receipt OCR. An explicitly supplied UPI (legacy clients) is still
    # validated when present.
    upi = normalize_upi(payee_upi)
    if upi and ("@" not in upi or len(upi) < 3):
        raise ValueError("A valid merchant UPI/VPA is required (name@bank)")

    # Authoritative amount: prefer draft items, else supplied merchant_amount.
    if expense_draft and (expense_draft.get("items") or []):
        items = expense_draft["items"]
        merchant_amount = round(
            sum(float(i.get("quantity", 1) or 0) * float(i.get("unit_price", 0) or 0) for i in items), 2
        )
    if not merchant_amount or float(merchant_amount) <= 0:
        raise ValueError("Merchant/bill amount must be positive")

    # A request body may describe the bill, never which organization's money to
    # spend. Only the authenticated corporate membership supplies wallet scope.
    company_id = user.get("company_id") if user.get("user_type") == "corporate" else None
    if expense_draft is not None:
        expense_draft = dict(expense_draft)
        expense_draft["company_id"] = company_id

    merchant_amount_paise = int(round(float(merchant_amount) * 100))
    fee_percent = await _fee_percent_for_user(user)
    b = compute_fee_breakdown(merchant_amount_paise, fee_percent)
    # Razorpay does not accept sub-rupee checkout orders reliably. Keep the
    # Super-Admin-configured percentage, with ₹1 minimum for any non-zero rate.
    if float(fee_percent) > 0 and b["platform_fee_paise"] < 100:
        b["platform_fee_paise"] = 100
        b["customer_total_paise"] = merchant_amount_paise + 100

    # Never abandon a payment that has already been verified. If the browser
    # lost local state, recover the protected transaction instead of creating a
    # second payment/bill attempt.
    protected = await db.manual_transactions.find_one({
        "user_id": user["id"],
        "company_id": company_id,
        "merchant_verification_status": {"$in": ["verified", "admin_reviewed"]},
        "bill_id": None,
        "state": {"$ne": "cancelled"},
    }, sort=[("created_at", -1)])
    if protected:
        logger.info("[manual_flow] recovered verified txn=%s instead of starting another", protected.get("id"))
        return _public(protected)

    tid = f"B4P-{now_iso()[:4]}-{uuid.uuid4().hex[:8].upper()}"

    # Only ONE active UNVERIFIED payment attempt per user: supersede any lingering ones so
    # an abandoned/discarded bill can never resurface as the current payment.
    await db.manual_transactions.update_many(
        {
            "user_id": user["id"],
            "state": {"$in": [S_SECOND_QR_REQUIRED, S_AWAITING_MERCHANT_PAYMENT,
                              S_MERCHANT_PAYMENT_CLAIMED, S_PROOF_SUBMITTED,
                              S_FEE_DUE, S_FEE_PENDING]},
            "bill_id": None,
            "fee_status": {"$ne": "paid"},
            "merchant_verification_status": {"$nin": ["verified", "admin_reviewed"]},
        },
        {"$set": {"state": "cancelled", "merchant_payment_status": "cancelled",
                  "cancel_reason": "superseded_by_new_attempt",
                  "payment_session_locked": False, "updated_at": now_iso()}},
    )

    doc = {
        "id": tid,
        "user_id": user["id"],
        "company_id": company_id,
        "flow_mode": "manual_upi_double_scan",
        # SINGLE-SCAN flow: one scan locks the merchant and moves straight to
        # "awaiting merchant payment" (no confirm re-scan). The second-scan fields
        # are marked verified so downstream transitions remain valid.
        "state": S_AWAITING_MERCHANT_PAYMENT,
        # frozen merchant snapshot (immutable after this)
        "payee_name_snapshot": (payee_name or "").strip() or None,
        "payee_upi_snapshot": upi or None,
        "merchant_amount_paise": merchant_amount_paise,
        "first_qr_verified": True,
        "first_qr_payload_hash": None,
        "second_qr_verified": True,
        "second_qr_verified_at": now_iso(),
        "payment_session_locked": True,
        "merchant_payment_status": "awaiting_payment",
        "merchant_payment_claimed_at": None,
        "merchant_verification_status": "unverified",
        "utr_full": None,
        "utr_last4": None,
        "proof_storage": None,
        "proof_db_id": None,
        "proof_filename": None,
        "proof_mime": None,
        "proof_size_bytes": None,
        "proof_file": None,  # legacy filesystem reference only
        "proof_status": "none",
        "proof_uploaded_at": None,
        # fee snapshot (integer paise)
        "platform_fee_percent_snapshot": b["platform_fee_percent_snapshot"],
        "platform_fee_paise": b["platform_fee_paise"],
        "fee_status": "not_started",
        "fee_payment_method": None,
        "wallet_ledger_id": None,
        "fee_payment_session_id": None,
        "razorpay_fee_order_id": None,
        "razorpay_fee_payment_id": None,
        "expense_draft": expense_draft,
        "expense_id": None,
        "bill_id": None,
        "bill_status": "pending",
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }
    await db.manual_transactions.insert_one(doc)
    logger.info("[manual_flow] first_scan txn=%s upi=%s amt_paise=%s", tid, upi, merchant_amount_paise)
    return _public(doc)


# ---------------- 2) SECOND QR SCAN → must match frozen merchant ----------------
async def second_scan(user, tid, payee_upi):
    txn = await _owned(user, tid)
    scanned = normalize_upi(payee_upi)
    if not scanned or "@" not in scanned:
        raise ValueError("Not a valid UPI QR")
    frozen = normalize_upi(txn.get("payee_upi_snapshot"))
    if scanned != frozen:
        return {"match": False, "message": "QR does not match the merchant selected for this bill.",
                **_public(txn)}
    # idempotent lock
    updated = await db.manual_transactions.find_one_and_update(
        {"id": tid, "user_id": user["id"]},
        {"$set": {
            "second_qr_verified": True,
            "second_qr_verified_at": now_iso(),
            "payment_session_locked": True,
            "state": S_AWAITING_MERCHANT_PAYMENT,
            "updated_at": now_iso(),
        }},
        return_document=_AFTER,
    )
    return {"match": True, **_public(updated)}


# ---------------- Cancel payment session ----------------
_FINALIZED_MSG = "Payment is already verified and protected. Do not pay again or discard it; continue/retry bill generation."

async def cancel(user, tid):
    txn = await _owned(user, tid)
    if (txn.get("bill_status") == "generated" or txn.get("bill_id") or
            txn.get("fee_status") == "paid" or
            txn.get("merchant_verification_status") in ("verified", "admin_reviewed")):
        raise ValueError(_FINALIZED_MSG)
    await db.manual_transactions.update_one(
        {"id": tid, "user_id": user["id"]},
        {"$set": {"state": "cancelled", "merchant_payment_status": "cancelled",
                  "payment_session_locked": False, "updated_at": now_iso()}},
    )
    return {"cancelled": True}


# ---------------- Discard bill & start fresh / Restart payment attempt ----------------
async def discard(user, tid):
    """Discard the current bill AND its payment attempt. The record stays in the
    database for audit (state=cancelled) but never resurfaces in the active flow.
    Blocked once money is genuinely verified/finalized."""
    txn = await _owned(user, tid)
    if txn.get("fee_status") == "paid" or txn.get("bill_id") or txn.get("bill_status") == "generated":
        raise ValueError(_FINALIZED_MSG)
    if txn.get("merchant_verification_status") in ("verified", "admin_reviewed"):
        raise ValueError(_FINALIZED_MSG)
    await db.manual_transactions.update_one(
        {"id": tid, "user_id": user["id"]},
        {"$set": {"state": "cancelled", "merchant_payment_status": "cancelled",
                  "cancel_reason": "discarded_by_user",
                  "payment_session_locked": False, "updated_at": now_iso()}},
    )
    logger.info("[manual_flow] discarded txn=%s user=%s", tid, user["id"])
    return {"success": True, "transaction_id": tid, "state": "cancelled",
            "active_bill": None, "active_payment_attempt": None, "start_fresh": True}


async def restart(user, tid):
    """Start a NEW payment attempt for the SAME bill: cancel the old attempt and
    clone the frozen bill/payee data into a fresh attempt with an empty receipt
    state (no receipt, no OCR, no UTR, no verification)."""
    txn = await _owned(user, tid)
    if txn.get("state") == "cancelled":
        raise ValueError("This session is already cancelled — start a new payment from the bill")
    if txn.get("fee_status") == "paid" or txn.get("bill_id") or txn.get("bill_status") == "generated":
        raise ValueError(_FINALIZED_MSG)
    if txn.get("merchant_verification_status") in ("verified", "admin_reviewed"):
        raise ValueError("Payment already verified — cannot restart this attempt")
    await db.manual_transactions.update_one(
        {"id": tid, "user_id": user["id"]},
        {"$set": {"state": "cancelled", "merchant_payment_status": "cancelled",
                  "cancel_reason": "replaced_by_new_attempt",
                  "payment_session_locked": False, "updated_at": now_iso()}},
    )
    doc = {
        "id": f"B4P-{now_iso()[:4]}-{uuid.uuid4().hex[:8].upper()}",
        "user_id": user["id"],
        "company_id": txn.get("company_id"),
        "flow_mode": txn.get("flow_mode", "manual_upi_double_scan"),
        "state": S_AWAITING_MERCHANT_PAYMENT,
        "payee_name_snapshot": txn.get("payee_name_snapshot"),
        "payee_upi_snapshot": txn.get("payee_upi_snapshot"),
        "merchant_amount_paise": txn.get("merchant_amount_paise"),
        "first_qr_verified": True,
        "first_qr_payload_hash": None,
        "second_qr_verified": True,
        "second_qr_verified_at": now_iso(),
        "payment_session_locked": True,
        "merchant_payment_status": "awaiting_payment",
        "merchant_payment_claimed_at": None,
        "merchant_verification_status": "unverified",
        "utr_full": None,
        "utr_last4": None,
        "proof_storage": None,
        "proof_db_id": None,
        "proof_filename": None,
        "proof_mime": None,
        "proof_size_bytes": None,
        "proof_file": None,  # legacy filesystem reference only
        "proof_status": "none",
        "proof_uploaded_at": None,
        "platform_fee_percent_snapshot": txn.get("platform_fee_percent_snapshot"),
        "platform_fee_paise": txn.get("platform_fee_paise", 0),
        "fee_status": "not_started",
        "fee_payment_method": None,
        "wallet_ledger_id": None,
        "fee_payment_session_id": None,
        "razorpay_fee_order_id": None,
        "razorpay_fee_payment_id": None,
        "expense_draft": txn.get("expense_draft"),
        "expense_id": None,
        "bill_id": None,
        "bill_status": "pending",
        "replaces_attempt": tid,
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }
    await db.manual_transactions.insert_one(doc)
    logger.info("[manual_flow] restart txn=%s replaces=%s", doc["id"], tid)
    return _public(doc)


# ---------------- 3) Confirm "Did you pay?" ----------------
async def confirm_payment(user, tid, completed: bool):
    txn = await _owned(user, tid)
    if not txn.get("second_qr_verified"):
        raise ValueError("Second QR not verified yet")
    if not completed:
        # keep awaiting; do NOT charge fee or generate receipt (spec §11)
        await db.manual_transactions.update_one(
            {"id": tid, "user_id": user["id"], "merchant_payment_status": {"$ne": "user_confirmed"}},
            {"$set": {"merchant_payment_status": "awaiting_payment", "updated_at": now_iso()}},
        )
        fresh = await db.manual_transactions.find_one({"id": tid})
        return _public(fresh)
    updated = await db.manual_transactions.find_one_and_update(
        {"id": tid, "user_id": user["id"]},
        {"$set": {"merchant_payment_status": "user_confirmed",
                  "merchant_payment_claimed_at": now_iso(),
                  "state": S_MERCHANT_PAYMENT_CLAIMED, "updated_at": now_iso()}},
        return_document=_AFTER,
    )
    return _public(updated)


# ---------------- 4) Submit proof (receipt screenshot, server-side OCR) ----------------
_REVIEW_SUFFIX = ("Your receipt is saved for authorized manual review; bank settlement has not "
                  "been verified. You do not need to pay the merchant again.")
AI_FAILED_REASON = "AI could not read this receipt right now. " + _REVIEW_SUFFIX


def _manual_review_reason(*, use_ai, consented, available) -> str:
    """Say truthfully why AI checks did not run for this receipt."""
    if not available:
        lead = "AI receipt checks are not available on the server right now. "
    elif not consented:
        lead = "AI sharing is off in Profile > Privacy controls. "
    elif use_ai is not True:
        lead = "Manual review was selected for this receipt. "
    else:  # pragma: no cover - defensive
        lead = "AI processing was not used. "
    return lead + _REVIEW_SUFFIX


def _manual_review_record(user, txn, *, proof_record=None, proof_file=None, reason="") -> dict:
    """Pending-review record: no extracted values, so no amount/duplicate verdict."""
    return {
        "id": str(uuid.uuid4()), "transaction_id": txn["id"], "user_id": user["id"],
        "bill_id": txn.get("bill_id"), "receipt_db_id": (proof_record or {}).get("id"),
        "receipt_storage": (proof_record or {}).get("storage") or ("filesystem" if proof_file else None),
        "receipt_filename": (proof_record or {}).get("filename"),
        "receipt_file": proof_file, "verification_status": "review_required",
        "processing_method": "manual_review", "currency": "INR",
        "bill_amount_paise": txn.get("merchant_amount_paise"),
        "payment_status": "unverified", "amount_matched": None,
        "receiver_matched": None, "duplicate_check": "not_checked",
        "failure_reasons": [reason] if reason else [],
        "created_at": now_iso(), "verified_at": None,
    }


async def submit_proof(
    user, tid, proof_file=None, image_bytes=None, mime=None, proof_record=None, use_ai=True
):
    """Attach and verify a payment proof.

    ``proof_record`` is the MongoDB proof metadata used by all new uploads.
    ``proof_file`` remains accepted only for backward compatibility with older
    internal callers/tests; new API traffic never writes a filesystem proof.
    """
    txn = await _owned(user, tid)
    # An active checkout also binds this receipt: replacing it while payment is
    # pending would detach captured money from the evidence actually reviewed.
    if txn.get("fee_status") in ("paid", "pending") or txn.get("bill_status") in ("generated", "generating"):
        raise ValueError("Proof is locked — fee payment or receipt generation is already in progress")
    if txn.get("merchant_payment_status") not in ("awaiting_payment", "user_confirmed", "proof_submitted", "partial_reference"):
        raise ValueError("This payment session cannot accept a receipt")
    if not image_bytes or not (proof_record or proof_file):
        raise ValueError("Upload a payment receipt screenshot")

    from services.privacy_consent import ai_processing_allowed, ai_processing_available
    # The explicit request choice can only narrow the effective API contract.
    # A stale legacy client cannot override a recorded withdrawal or the user's
    # manual-review choice; modern/iOS always requires current explicit consent.
    consented = await ai_processing_allowed(user)
    available = ai_processing_available(user)
    rec = None
    if use_ai is True and consented and available:
        from services import receipt_verify
        try:
            rec = await receipt_verify.verify_receipt(
                user=user, txn=txn, image_bytes=image_bytes, mime=mime,
                proof_record=proof_record, proof_file=proof_file,
            )
            rec["processing_method"] = "gemini"
        except Exception:  # noqa: BLE001
            # A provider/configuration failure must never discard the stored
            # receipt or ask the customer to pay the merchant again. Keep the
            # evidence and hand it to authorized review instead.
            logger.exception("[manual_flow] AI receipt check failed txn=%s; saving for manual review", tid)
            rec = None
            reason = AI_FAILED_REASON
    else:
        reason = _manual_review_reason(use_ai=use_ai, consented=consented, available=available)
    if rec is None:
        # Store evidence for authorized human review without dispatching any
        # (further) bytes, merchant details or references to Google/Gemini.
        rec = _manual_review_record(user, txn, proof_record=proof_record,
                                    proof_file=proof_file, reason=reason)
        await db.receipt_verifications.delete_many({"transaction_id": tid})
        await db.receipt_verifications.insert_one(rec)
    verified = rec["verification_status"] == "verified"
    utr = rec.get("extracted_utr")
    patch = {
        # UTR/reference is ALWAYS the OCR-extracted value — never client input.
        "utr_full": utr,
        "utr_last4": (utr[-4:] if utr else None),
        "proof_storage": (proof_record or {}).get("storage") or ("filesystem" if proof_file else None),
        "proof_db_id": (proof_record or {}).get("id"),
        "proof_filename": (proof_record or {}).get("filename"),
        "proof_mime": (proof_record or {}).get("content_type"),
        "proof_size_bytes": (proof_record or {}).get("size_bytes"),
        "proof_file": proof_file,  # always None for new MongoDB-backed uploads
        "proof_status": "proof_submitted",
        "proof_uploaded_at": now_iso(),
        "merchant_payment_status": "proof_submitted",
        "merchant_verification_status": rec["verification_status"],
        "processing_method": rec["processing_method"],
        "state": S_PROOF_SUBMITTED,
        "verification": rec,
        "updated_at": now_iso(),
    }
    # Payee is captured FROM THE RECEIPT (no manual entry): backfill the frozen
    # merchant snapshot so downstream bill generation stays unchanged.
    if not txn.get("payee_upi_snapshot") and rec.get("payee_upi"):
        patch["payee_upi_snapshot"] = rec["payee_upi"]
    if not txn.get("payee_name_snapshot") and rec.get("payee_name"):
        patch["payee_name_snapshot"] = rec["payee_name"]
    if verified:
        patch["fee_status"] = "due"
    else:
        patch["fee_status"] = "not_started"
    updated = await db.manual_transactions.find_one_and_update(
        {"id": tid, "user_id": user["id"], "fee_status": {"$nin": ["paid", "pending"]},
         "bill_status": {"$nin": ["generated", "generating"]}},
        {"$set": patch}, return_document=_AFTER,
    )
    if not updated:
        raise ValueError("Proof is locked — receipt generation has already started")
    return {**_public(updated), "verification": _public_verification(rec)}


# ---------------- 5) Wallet PIN + atomic, idempotent fee debit ----------------
async def _verify_wallet_pin(user_id: str, pin: str | None) -> None:
    """Require the user's 4-digit Wallet PIN before any bill-fee wallet debit.

    Verification happens before balance mutation so a missing/wrong PIN can never
    deduct money or generate a bill. The hash is never returned to the client.
    """
    pin = (pin or "").strip()
    if len(pin) != 4 or not pin.isdigit():
        raise ValueError("Enter your 4-digit Wallet PIN")
    u = await db.users.find_one({"id": user_id})
    if not u or not u.get("wallet_pin_hash"):
        raise ValueError("Wallet PIN is not set")
    from services import wallet_pin_guard
    try:
        await wallet_pin_guard.reserve_attempt(db, user_id)
    except wallet_pin_guard.WalletPinLocked as locked:
        raise ValueError(str(locked)) from None
    ok = check_pw(pin, u["wallet_pin_hash"])
    await wallet_pin_guard.record_result(db, user_id, ok)
    if not ok:
        raise ValueError("Incorrect Wallet PIN")


async def _validated_wallet_company(txn, user=None):
    uid = txn["user_id"]
    if user is not None and user.get("id") != uid:
        raise ValueError("Transaction belongs to another user")
    account = await db.users.find_one({"id": uid})
    if not account:
        raise ValueError("User not found")
    company_id = account.get("company_id") if account.get("user_type") == "corporate" else None
    if (txn.get("company_id") or None) != (company_id or None):
        raise ValueError("This transaction's company wallet is not authorized for your account. Start a new bill.")
    return company_id


def _require_approved_proof(txn):
    """Paying Bill4Pe's fee never approves an unchecked merchant receipt."""
    if (txn.get("proof_status") not in ("proof_submitted", "partial_reference")
            or txn.get("merchant_verification_status") not in ("verified", "admin_reviewed")):
        raise ValueError("Payment receipt must be checked or reviewed before paying the generation fee")


async def _debit_wallet_fee(txn, user=None) -> str:
    """Atomically commit balance + operation marker; repair audits on retries."""
    cid = await _validated_wallet_company(txn, user)
    result = await debit_fee(
        collection="companies" if cid else "users", wallet_id=cid or txn["user_id"],
        operation_key=f"manual:{txn['id']}", transaction_id=txn["id"],
        user_id=txn["user_id"], company_id=cid,
        fee_paise=int(txn.get("platform_fee_paise") or 0),
        fee_percent=txn.get("platform_fee_percent_snapshot"),
        reason=f"Bill Generation Charges ({txn['id']})", database=db,
    )
    if result["status"] != "insufficient":
        await db.manual_transactions.update_one({"id": txn["id"], "user_id": txn["user_id"]}, {"$set": {
            "wallet_ledger_id": result["ledger_id"],
            "platform_fee_paise": result["fee_paise"],
        }})
    return result["status"]


# ---------------- 6) Generate receipt (wallet-first) ----------------
async def generate_receipt(user, tid, wallet_pin: str | None = None):
    """Wallet-first: debit fee from wallet if sufficient, then generate exactly
    one receipt. If wallet is short, return needs_fee so the client shows the
    Bill4Pe Fee QR / Add-money options."""
    txn = await _owned(user, tid)
    if txn.get("bill_status") == "generated" and txn.get("bill_id"):
        return {"generated": True, **_public(txn)}
    if txn.get("proof_status") not in ("proof_submitted", "partial_reference"):
        raise ValueError("Submit payment proof before generating the receipt")
    if txn.get("merchant_verification_status") not in ("verified", "admin_reviewed"):
        raise ValueError("Payment is not verified yet — upload a clear receipt that matches the bill amount and payee")

    await _validated_wallet_company(txn, user)

    if txn.get("fee_status") != "paid":
        # Personal-wallet payments require the user's 4-digit Wallet PIN.
        # Corporate bills debit the central company wallet and therefore do not
        # ask an employee for a personal Wallet PIN.
        if int(txn.get("platform_fee_paise") or 0) > 0 and not txn.get("company_id"):
            await _verify_wallet_pin(user["id"], wallet_pin)
        res = await _debit_wallet_fee(txn, user)
        if res in ("paid", "already"):
            await db.manual_transactions.update_one(
                {"id": tid}, {"$set": {"fee_status": "paid", "fee_payment_method": "wallet",
                                       "state": S_FEE_PAID, "updated_at": now_iso()}},
            )
        else:
            fee = round((txn.get("platform_fee_paise") or 0) / 100, 2)
            if txn.get("company_id"):
                wallet_doc = await db.companies.find_one({"id": txn.get("company_id")}) or {}
                wallet_scope = "company"
            else:
                wallet_doc = await db.users.find_one({"id": user["id"]}) or {}
                wallet_scope = "personal"
            return {
                "generated": False, "needs_fee": True,
                "fee": fee, "fee_paise": txn.get("platform_fee_paise"),
                "wallet_scope": wallet_scope,
                "wallet_balance": round(float(wallet_doc.get("wallet_balance", 0.0)), 2),
                **_public(await db.manual_transactions.find_one({"id": tid})),
            }

    bill = await _make_receipt(await db.manual_transactions.find_one({"id": tid}), user)
    fresh = await db.manual_transactions.find_one({"id": tid})
    return {"generated": True, "bill_id": bill.get("bill_id"), **_public(fresh)}


async def _make_receipt(txn, user) -> dict:
    """Create exactly one expense/bill for a verified, fee-paid transaction.

    Recovery guarantee: if payment/fee is already safe but PDF/bill generation
    fails, the transaction becomes retryable instead of asking the customer to
    discard or pay again. If an expense was inserted before a crash, the next
    retry repairs the transaction from that existing expense.
    """
    import asyncio
    from datetime import datetime, timezone

    tid = txn["id"]

    # Crash-recovery checkpoint: expense may already exist even if the manual
    # transaction update was interrupted. Reuse it; NEVER create a second bill.
    existing = await db.expenses.find_one({"transaction_id": tid}, {"_id": 0})
    if existing and existing.get("bill_id"):
        await db.manual_transactions.update_one({"id": tid}, {"$set": {
            "expense_id": existing.get("id"),
            "bill_id": existing.get("bill_id"),
            "bill_status": "generated",
            "state": S_COMPLETED,
            "generation_error": None,
            "updated_at": now_iso(),
        }})
        return {"bill_id": existing.get("bill_id"), "expense_id": existing.get("id"), "existing": True}

    current = await db.manual_transactions.find_one({"id": tid}) or txn
    _require_approved_proof(current)
    if current.get("fee_status") != "paid":
        raise ValueError("Pay the bill-generation fee before creating the receipt")
    # A prior worker may still be generating. Give it a short chance to finish.
    if current.get("bill_status") == "generating":
        for _ in range(16):
            await asyncio.sleep(0.25)
            fresh = await db.manual_transactions.find_one({"id": tid}) or {}
            if fresh.get("bill_id"):
                return {"bill_id": fresh["bill_id"], "expense_id": fresh.get("expense_id"), "existing": True}
            existing = await db.expenses.find_one({"transaction_id": tid}, {"_id": 0})
            if existing and existing.get("bill_id"):
                await db.manual_transactions.update_one({"id": tid}, {"$set": {
                    "expense_id": existing.get("id"), "bill_id": existing.get("bill_id"),
                    "bill_status": "generated", "state": S_COMPLETED,
                    "generation_error": None, "updated_at": now_iso(),
                }})
                return {"bill_id": existing.get("bill_id"), "expense_id": existing.get("id"), "existing": True}

        # Reclaim only a stale generation lease. A live worker is never raced.
        started = current.get("generation_started_at")
        stale = False
        if started:
            try:
                dt = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                stale = (datetime.now(timezone.utc) - dt).total_seconds() > 90
            except Exception:
                stale = True
        else:
            stale = True
        if stale:
            await db.manual_transactions.update_one(
                {"id": tid, "bill_status": "generating"},
                {"$set": {"bill_status": "generation_failed", "state": S_GENERATION_FAILED,
                           "generation_error": "Previous bill generation was interrupted. Safe to retry.",
                           "updated_at": now_iso()}},
            )
        else:
            raise ValueError("Payment is verified and safe. Bill generation is still processing; wait a moment and tap Retry. Do not pay again.")

    # Atomic generation claim. Retries are allowed only from pending/failed.
    claim = await db.manual_transactions.find_one_and_update(
        {"id": tid, "bill_status": {"$in": ["pending", "generation_failed"]}, "fee_status": "paid",
         "proof_status": {"$in": ["proof_submitted", "partial_reference"]},
         "merchant_verification_status": {"$in": ["verified", "admin_reviewed"]},
         "state": {"$ne": "cancelled"}},
        {"$set": {"bill_status": "generating", "state": S_FEE_PAID,
                  "generation_started_at": now_iso(), "generation_error": None, "updated_at": now_iso()}},
        return_document=_AFTER,
    )
    if not claim:
        fresh = await db.manual_transactions.find_one({"id": tid}) or {}
        if fresh.get("bill_id"):
            return {"bill_id": fresh["bill_id"], "expense_id": fresh.get("expense_id"), "existing": True}
        raise ValueError("Payment is verified and safe. Bill generation could not start yet; tap Retry. Do not pay again.")

    txn = claim
    try:
        draft = txn.get("expense_draft") or {}
        items = draft.get("items") or [{
            "name": txn.get("payee_name_snapshot") or "Merchant payment",
            "quantity": 1,
            "unit_price": round((txn.get("merchant_amount_paise") or 0) / 100, 2),
        }]
        total = round((txn.get("merchant_amount_paise") or 0) / 100, 2)
        fee = round((txn.get("platform_fee_paise") or 0) / 100, 2)
        eid = str(uuid.uuid4())
        bill_id = await billing_service.next_bill_number()

        snapshot = {
            "document_title": "BILL4PE DIGITAL SELF INVOICE",
            "merchant_name": txn.get("payee_name_snapshot"),
            "merchant_upi": txn.get("payee_upi_snapshot"),
            "merchant_payment_status_label": "Receipt checked by Bill4Pe; bank settlement not verified",
            "customer_name": user.get("name"),
            "customer_email": user.get("email"),
            "items": [{
                "name": i.get("name"),
                "quantity": float(i.get("quantity", 1) or 1),
                "unit_price": float(i.get("unit_price", 0) or 0),
                "amount": round(float(i.get("quantity", 1) or 1) * float(i.get("unit_price", 0) or 0), 2),
            } for i in items],
            "subtotal": total, "total": total, "currency": "INR",
            "model": "manual_upi_double_scan",
            "utr": _mask_utr(txn.get("utr_full")) or txn.get("utr_last4"),
            "bill4pe_service_fee": fee,
            "bill_generation_charge_percent": float(txn.get("platform_fee_percent_snapshot") or 0),
            "fee_payment_method": txn.get("fee_payment_method"),
            "fee_status": "paid", "frozen_at": now_iso(),
        }
        geo = draft.get("prefill_geo") or {}
        latitude = geo.get("lat") if isinstance(geo, dict) else None
        longitude = geo.get("lng") if isinstance(geo, dict) else None

        expense = {
            "id": eid, "user_id": txn["user_id"], "company_id": txn.get("company_id"),
            "category": draft.get("category", "other"), "sub_category": draft.get("sub_category"),
            "items": snapshot["items"],
            "payment": {
                "merchant_name": txn.get("payee_name_snapshot"), "merchant_upi": txn.get("payee_upi_snapshot"),
                "transaction_id": tid, "amount": total, "payment_method": "UPI (direct to merchant)",
                "payment_status": "verified", "latitude": latitude, "longitude": longitude,
            },
            "total": total, "notes": draft.get("notes"), "approval_status": "approved",
            "bill_generated": True, "bill_id": bill_id, "bill_number": bill_id,
            "bill_fee": fee, "bill_fee_percent": float(txn.get("platform_fee_percent_snapshot") or 0),
            "bill_fee_settled": True, "bill_status": "generated", "bill_snapshot": snapshot,
            "bill_generated_at": now_iso(), "source": "manual_upi_double_scan",
            "transaction_id": tid, "created_at": now_iso(),
        }

        # Recheck before insert in case a recovery/parallel request completed.
        existing = await db.expenses.find_one({"transaction_id": tid}, {"_id": 0})
        if existing and existing.get("bill_id"):
            await db.manual_transactions.update_one({"id": tid}, {"$set": {
                "expense_id": existing.get("id"), "bill_id": existing.get("bill_id"),
                "bill_status": "generated", "state": S_COMPLETED, "generation_error": None,
                "updated_at": now_iso(),
            }})
            return {"bill_id": existing.get("bill_id"), "expense_id": existing.get("id"), "existing": True}

        await db.expenses.insert_one(expense)
        await db.manual_transactions.update_one({"id": tid}, {"$set": {
            "expense_id": eid, "bill_id": bill_id, "bill_status": "generated",
            "state": S_COMPLETED, "generation_error": None, "generation_completed_at": now_iso(),
            "updated_at": now_iso(),
        }})
        logger.info("[manual_flow] receipt %s (expense %s) for txn %s", bill_id, eid, tid)
        return {"bill_id": bill_id, "expense_id": eid, "existing": False}
    except ValueError:
        # Preserve an intentional retryable flow message but release our lease.
        await db.manual_transactions.update_one({"id": tid, "bill_status": "generating"}, {"$set": {
            "bill_status": "generation_failed", "state": S_GENERATION_FAILED,
            "generation_error": "Bill generation did not complete. Safe to retry.", "updated_at": now_iso(),
        }})
        raise
    except Exception as exc:
        logger.exception("[manual_flow] bill generation failed txn=%s", tid)
        # Payment and fee remain VERIFIED/PAID. Only generation is retryable.
        await db.manual_transactions.update_one({"id": tid, "bill_status": "generating"}, {"$set": {
            "bill_status": "generation_failed", "state": S_GENERATION_FAILED,
            "generation_error": "Bill generation did not complete. Safe to retry.", "updated_at": now_iso(),
        }})
        raise ValueError("Payment is verified and safe. Bill generation did not complete. Tap Retry — do not pay again.") from exc


# ---------------- Bill4Pe fee via Razorpay (server-verified) ----------------
async def create_fee_order(user, tid):
    from services import razorpay_service
    txn = await _owned(user, tid)
    if txn.get("fee_status") == "paid":
        return {"already_paid": True, **_public(txn)}
    _require_approved_proof(txn)
    if not razorpay_service.enabled():
        raise ValueError("Razorpay not configured — top up the wallet instead")
    fee_paise = int(txn.get("platform_fee_paise") or 0)
    if fee_paise <= 0:
        raise ValueError("No fee due")
    fee_paise = max(100, fee_paise)
    session_id = f"FEE-{tid}"
    # Duplicate taps reuse the existing bound checkout; they must not create two
    # independently payable orders for the same approved receipt.
    if txn.get("fee_status") == "pending" and txn.get("razorpay_fee_order_id"):
        prior = await db.payment_orders.find_one({
            "order_id": txn["razorpay_fee_order_id"], "user_id": user["id"],
            "purpose": "bill_fee", "manual_transaction_id": tid,
        })
        if prior and prior.get("amount_paise") == fee_paise:
            if any("manual_" + key in prior and prior["manual_" + key] != txn.get(key)
                   for key in ("proof_db_id", "proof_file")):
                raise ValueError("The pending fee order belongs to a different receipt. Contact support before paying.")
            return {"fee_payment_session_id": session_id,
                    "razorpay_order_id": prior["order_id"], "amount_paise": fee_paise,
                    "amount": round(fee_paise / 100, 2), "razorpay_key_id": razorpay_service.key_id(),
                    "currency": "INR", "already_pending": True}
    proof_snapshot = {key: txn.get(key) for key in ("proof_db_id", "proof_file", "proof_status", "merchant_verification_status")}
    order = razorpay_service.create_order(
        fee_paise, receipt=f"fee_{tid[:20]}",
        notes={"transaction_id": tid, "purpose": "bill_fee", "fee_session": session_id, "user_id": user["id"]},
    )
    # Record in payment_orders for reconciliation + on the manual txn.
    await db.payment_orders.update_one(
        {"order_id": order["id"]},
        {"$setOnInsert": {
            "id": str(uuid.uuid4()), "order_id": order["id"], "user_id": user["id"],
            "purpose": "bill_fee", "amount": round(fee_paise / 100, 2), "amount_paise": fee_paise,
            "payment_status": "created", "status": "created",
            "manual_transaction_id": tid, "created_at": now_iso(),
            "manual_proof_db_id": txn.get("proof_db_id"), "manual_proof_file": txn.get("proof_file"),
        }}, upsert=True,
    )
    claimed = await db.manual_transactions.update_one({
        "id": tid, "user_id": user["id"], "fee_status": txn.get("fee_status"),
        "bill_status": {"$nin": ["generated", "generating"]}, "state": {"$ne": "cancelled"},
        **proof_snapshot,
    }, {"$set": {
        "razorpay_fee_order_id": order["id"], "fee_payment_session_id": session_id,
        "fee_status": "pending", "state": S_FEE_PENDING, "updated_at": now_iso(),
    }})
    if not claimed.matched_count:
        # Creating an unpaid provider order does not charge the user. Do not
        # expose it as checkout when its approved proof changed in the meantime.
        await db.payment_orders.update_one({"order_id": order["id"]}, {"$set": {
            "status": "cancelled", "payment_status": "cancelled", "updated_at": now_iso(),
        }})
        raise ValueError("The receipt or fee changed. Refresh before starting checkout.")
    return {
        "fee_payment_session_id": session_id,
        "razorpay_order_id": order["id"],
        "amount_paise": fee_paise,
        "amount": round(fee_paise / 100, 2),
        "razorpay_key_id": razorpay_service.key_id(),
        "currency": "INR",
    }


async def verify_fee_payment(user, tid, order_id, payment_id, signature):
    from services import razorpay_service
    from services.wallet_debits import money_paise
    txn = await _owned(user, tid)
    if txn.get("fee_status") == "paid":
        if txn.get("bill_id"):
            return {"generated": True, **_public(txn)}
        # Checkout callback may be repeated after an interrupted generation. The
        # fee is already safe/paid, so retry ONLY bill creation and never charge again.
        _require_approved_proof(txn)
        bill = await _make_receipt(txn, user)
        fresh = await db.manual_transactions.find_one({"id": tid})
        return {"generated": bool(bill.get("bill_id")), "bill_id": bill.get("bill_id"), **_public(fresh)}
    # A checkout signature proves the provider signed an order/payment pair; it
    # does NOT prove that this user's bill owns the payment. Only accept an order
    # previously created and bound by create_fee_order for this exact transaction.
    if (not txn.get("razorpay_fee_order_id") or txn["razorpay_fee_order_id"] != order_id
            or txn.get("fee_payment_session_id") != f"FEE-{tid}"):
        raise ValueError("Fee order does not match this transaction")
    expected_paise = int(txn.get("platform_fee_paise") or 0)
    if expected_paise <= 0:
        raise ValueError("No fee is due for this transaction")
    expected_paise = max(100, expected_paise)
    order_query = {"order_id": order_id, "user_id": user["id"], "purpose": "bill_fee",
                   "manual_transaction_id": tid, "bill_expense_id": None}
    order = await db.payment_orders.find_one(order_query)
    if not order:
        raise ValueError("Fee payment order is not bound to this user's transaction")
    _require_approved_proof(txn)
    for key in ("proof_db_id", "proof_file"):
        bound = "manual_" + key
        if bound in order and order[bound] != txn.get(key):
            raise ValueError("Fee payment order belongs to a different receipt")
    if (order.get("amount_paise") != expected_paise
            or money_paise(order.get("amount")) != expected_paise):
        raise ValueError("Fee payment amount does not match this transaction")
    if ((order.get("payment_status") == "captured" or order.get("status") == "paid")
            and order.get("razorpay_payment_id") not in (None, payment_id)):
        raise ValueError("Fee order has already been settled with a different payment")
    if not razorpay_service.verify_checkout_signature(order_id, payment_id, signature):
        raise ValueError("Fee payment verification failed")
    # Claim the already-bound provider order first. This is retry-safe if the
    # process exits before the manual transaction's paid checkpoint is written.
    claim = await db.payment_orders.update_one(
        {**order_query, "amount_paise": expected_paise, "$or": [
            {"razorpay_payment_id": None}, {"razorpay_payment_id": payment_id},
            {"payment_status": {"$ne": "captured"}, "status": {"$ne": "paid"}},
        ]},
        {"$set": {"payment_status": "captured", "status": "paid",
                  "razorpay_payment_id": payment_id, "paid_at": now_iso()}},
    )
    if not claim.matched_count:
        raise ValueError("Fee payment is already settled or its transaction binding changed")
    marked = await db.manual_transactions.update_one(
        {"id": tid, "user_id": user["id"], "razorpay_fee_order_id": order_id,
         "fee_payment_session_id": f"FEE-{tid}", "fee_status": {"$ne": "paid"},
         "proof_db_id": txn.get("proof_db_id"), "proof_file": txn.get("proof_file"),
         "proof_status": {"$in": ["proof_submitted", "partial_reference"]},
         "merchant_verification_status": {"$in": ["verified", "admin_reviewed"]}}, {"$set": {
        "fee_status": "paid", "fee_payment_method": "razorpay",
        "razorpay_fee_payment_id": payment_id, "state": S_FEE_PAID, "updated_at": now_iso(),
    }},
    )
    fresh = await _owned(user, tid)
    if not marked.matched_count and fresh.get("fee_status") != "paid":
        raise ValueError("The fee order changed. Your payment is recorded; retry with the original transaction.")
    bill = await _make_receipt(fresh, user)
    fresh = await db.manual_transactions.find_one({"id": tid})
    return {"generated": True, "bill_id": bill.get("bill_id"), **_public(fresh)}


# ---------------- Recovery / status ----------------
async def get_status(user, tid):
    txn = await db.manual_transactions.find_one({"id": tid})
    if not txn or txn.get("user_id") != user["id"]:
        return None
    # Cancelled/discarded/superseded attempts are audit-only — never ACTIVE.
    if txn.get("state") == "cancelled":
        return None
    # Self-heal the rare crash window where the expense/bill was inserted but
    # the payment transaction did not receive its bill_id yet.
    if not txn.get("bill_id"):
        existing = await db.expenses.find_one({"transaction_id": tid}, {"_id": 0, "id": 1, "bill_id": 1})
        if existing and existing.get("bill_id"):
            await db.manual_transactions.update_one({"id": tid}, {"$set": {
                "expense_id": existing.get("id"), "bill_id": existing.get("bill_id"),
                "bill_status": "generated", "state": S_COMPLETED, "generation_error": None,
                "updated_at": now_iso(),
            }})
            txn = await db.manual_transactions.find_one({"id": tid})
    return _public(txn)


async def history(user):
    rows = await db.manual_transactions.find(
        {"user_id": user["id"]}, {"_id": 0}
    ).sort("created_at", -1).to_list(100)
    return [_public(r) for r in rows]


async def _owned(user, tid) -> dict:
    txn = await db.manual_transactions.find_one({"id": tid})
    if not txn or txn.get("user_id") != user["id"]:
        raise LookupError("Transaction not found")
    return txn
