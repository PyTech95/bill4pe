"""Manual double-scan UPI payment flow (PAYMENT_FLOW_MODE=manual_upi_double_scan).

Merchant is paid directly by the customer; Bill4Pe only handles the service fee.
All money-critical state is computed server-side (spec §39). Secure, authenticated
proof upload with private storage (spec §41).
"""
import os
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from core.config import logger
from core.db import db
from core.security import get_current_user, now_iso
from services import manual_flow_service as mf

router = APIRouter(tags=["manual-pay"])

LEGACY_PROOF_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "private_uploads", "payment_proofs")
_ALLOWED_CT = {"image/jpeg", "image/jpg", "image/png", "image/webp"}
_ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".webp"}
_MAX_BYTES = 5 * 1024 * 1024


def _is_platform_admin(user) -> bool:
    # This flag is read from the authenticated user document, never a request
    # body or role label. Truthy strings and a self-assigned role are not enough.
    return user.get("is_super_admin") is True


async def _admin_transaction_scope(user) -> dict:
    if _is_platform_admin(user):
        return {}
    company_id = user.get("company_id")
    if (user.get("user_type") != "corporate" or user.get("role") != "admin"
            or not company_id or user.get("is_active", True) is False):
        raise HTTPException(403, "An active company administrator is required")
    company = await db.companies.find_one({
        "id": company_id, "admin_id": user["id"], "is_active": {"$ne": False},
    }, {"_id": 0, "id": 1})
    if not company:
        raise HTTPException(403, "Company administrator membership is not active")
    # A company signup grants access only to transactions already bound to
    # that company by the server, never personal or other-company records.
    return {"company_id": company_id}


class FirstScanReq(BaseModel):
    payee_upi: Optional[str] = None
    payee_name: Optional[str] = None
    merchant_amount: Optional[float] = None
    expense_draft: Optional[dict] = None


class SecondScanReq(BaseModel):
    payee_upi: str


class ConfirmReq(BaseModel):
    completed: bool


class FeeVerifyReq(BaseModel):
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str

class GenerateReceiptReq(BaseModel):
    wallet_pin: Optional[str] = None


@router.get("/manual-pay/config")
async def config(user=Depends(get_current_user)):
    return {
        "flow_mode": os.environ.get("PAYMENT_FLOW_MODE", "manual_upi_double_scan"),
        "platform_fee_percent": await mf._fee_percent_for_user(user),
    }


@router.post("/manual-pay/first-scan")
async def first_scan(body: FirstScanReq, user=Depends(get_current_user)):
    try:
        return await mf.first_scan(user, body.payee_upi, body.payee_name,
                                   body.merchant_amount, body.expense_draft)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/manual-pay/{tid}/second-scan")
async def second_scan(tid: str, body: SecondScanReq, user=Depends(get_current_user)):
    try:
        return await mf.second_scan(user, tid, body.payee_upi)
    except LookupError:
        raise HTTPException(404, "Transaction not found")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/manual-pay/{tid}/confirm")
async def confirm(tid: str, body: ConfirmReq, user=Depends(get_current_user)):
    try:
        return await mf.confirm_payment(user, tid, body.completed)
    except LookupError:
        raise HTTPException(404, "Transaction not found")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/manual-pay/{tid}/cancel")
async def cancel(tid: str, user=Depends(get_current_user)):
    try:
        return await mf.cancel(user, tid)
    except LookupError:
        raise HTTPException(404, "Transaction not found")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/manual-pay/{tid}/discard")
async def discard(tid: str, user=Depends(get_current_user)):
    """Discard the whole bill: cancel bill + payment attempt (audit record kept,
    never active again). Blocked for finalized/verified payments."""
    try:
        return await mf.discard(user, tid)
    except LookupError:
        raise HTTPException(404, "Transaction not found")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/manual-pay/{tid}/restart")
async def restart(tid: str, user=Depends(get_current_user)):
    """New payment attempt for the SAME bill — old attempt cancelled, receipt /
    OCR / UTR / verification state reset, bill amount and payee preserved."""
    try:
        return await mf.restart(user, tid)
    except LookupError:
        raise HTTPException(404, "Transaction not found")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/manual-pay/{tid}/proof")
async def submit_proof(
    tid: str,
    screenshot: UploadFile = File(...),
    use_ai: bool = Form(True),
    user=Depends(get_current_user),
):
    """Receipt-first proof: the screenshot is the ONLY accepted evidence.
    No client-typed UTR/reference is accepted — values come from server-side OCR."""
    ext = os.path.splitext(screenshot.filename or "")[1].lower()
    if screenshot.content_type not in _ALLOWED_CT or ext not in _ALLOWED_EXT:
        raise HTTPException(400, "Only JPG, PNG or WEBP screenshots are allowed")
    data = await screenshot.read()
    if not data:
        raise HTTPException(400, "Empty file")
    if len(data) > _MAX_BYTES:
        raise HTTPException(400, "Screenshot must be under 5 MB")
    from services import receipt_verify, payment_proof_storage
    try:
        norm, mime = receipt_verify.prepare_image(data)
    except ValueError as e:
        raise HTTPException(400, str(e))

    # Store the ORIGINAL customer receipt inside MongoDB before verification.
    # No new payment proof is written to backend/private_uploads or any other
    # application folder, so future code deployments cannot delete it.
    try:
        stored = await payment_proof_storage.store_payment_proof(
            data=data,
            filename=screenshot.filename,
            content_type=screenshot.content_type or mime,
            transaction_id=tid,
            user_id=user["id"],
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, "Unable to store payment receipt securely") from e

    try:
        return await mf.submit_proof(
            user, tid, image_bytes=norm, mime=mime, proof_record=stored, use_ai=use_ai
        )
    except HTTPException:
        # A fail-closed privacy/database check can reject processing after the
        # upload is stored. Remove its unattached blob while preserving the
        # original error even if cleanup is temporarily unavailable.
        try:
            await payment_proof_storage.delete_payment_proof(stored["id"])
        except Exception:  # noqa: BLE001
            logger.warning("Unable to clean up unattached receipt after rejected processing")
        raise
    except LookupError:
        # Do not leave an unattached MongoDB blob when the transaction is invalid.
        await payment_proof_storage.delete_payment_proof(stored["id"])
        raise HTTPException(404, "Transaction not found")
    except ValueError as e:
        await payment_proof_storage.delete_payment_proof(stored["id"])
        raise HTTPException(400, str(e))


@router.get("/manual-pay/{tid}/proof-file")
async def proof_file(tid: str, user=Depends(get_current_user)):
    txn = await db.manual_transactions.find_one({"id": tid})
    if not txn:
        raise HTTPException(404, "Transaction not found")
    if txn.get("user_id") != user["id"] and not _is_platform_admin(user):
        scope = await _admin_transaction_scope(user)
        if txn.get("company_id") != scope["company_id"]:
            raise HTTPException(403, "Not authorized")
    # New receipts live in MongoDB.  Legacy filesystem fallback is retained only
    # so old bills remain viewable until the one-time migration has run.
    proof_db_id = txn.get("proof_db_id")
    if proof_db_id:
        from services import payment_proof_storage
        proof = await payment_proof_storage.get_payment_proof(
            proof_db_id, transaction_id=tid
        )
        if not proof:
            raise HTTPException(404, "Payment receipt is missing from database")
        headers = {
            "Content-Disposition": f'inline; filename="{proof["filename"]}"',
            "Cache-Control": "private, no-store",
        }
        return Response(
            content=proof["data"],
            media_type=proof["content_type"],
            headers=headers,
        )

    # Backward-compatible read of pre-migration receipts only.
    name = txn.get("proof_file")
    if not name:
        raise HTTPException(404, "No screenshot on file")
    from pathlib import Path
    path = Path(LEGACY_PROOF_DIR) / Path(name).name
    if not path.exists():
        raise HTTPException(404, "Legacy receipt file missing; run the MongoDB proof migration")
    return FileResponse(str(path), headers={"Cache-Control": "private, no-store"})


@router.post("/manual-pay/{tid}/generate")
async def generate(tid: str, body: Optional[GenerateReceiptReq] = None, user=Depends(get_current_user)):
    try:
        return await mf.generate_receipt(user, tid, wallet_pin=(body.wallet_pin if body else None))
    except LookupError:
        raise HTTPException(404, "Transaction not found")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/manual-pay/{tid}/fee-order")
async def fee_order(tid: str, user=Depends(get_current_user)):
    try:
        return await mf.create_fee_order(user, tid)
    except LookupError:
        raise HTTPException(404, "Transaction not found")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/manual-pay/{tid}/fee-verify")
async def fee_verify(tid: str, body: FeeVerifyReq, user=Depends(get_current_user)):
    try:
        return await mf.verify_fee_payment(user, tid, body.razorpay_order_id,
                                           body.razorpay_payment_id, body.razorpay_signature)
    except LookupError:
        raise HTTPException(404, "Transaction not found")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/manual-pay/history")
async def history(user=Depends(get_current_user)):
    return {"transactions": await mf.history(user)}


@router.get("/manual-pay/{tid}")
async def status(tid: str, user=Depends(get_current_user)):
    res = await mf.get_status(user, tid)
    if not res:
        raise HTTPException(404, "Transaction not found")
    return res


# ---------------- Admin ----------------
@router.get("/manual-pay/admin/transactions")
async def admin_list(user=Depends(get_current_user)):
    scope = await _admin_transaction_scope(user)
    rows = await db.manual_transactions.find(scope, {"_id": 0}).sort("created_at", -1).to_list(500)
    for r in rows:
        if r.get("utr_full"):
            r["utr_full"] = mf._mask_utr(r["utr_full"])
    return {"transactions": rows}


class ReviewReq(BaseModel):
    action: str  # "reviewed" | "rejected"
    expected_proof_db_id: Optional[str] = None
    expected_proof_file: Optional[str] = None


@router.post("/manual-pay/admin/{tid}/review")
async def admin_review(tid: str, body: ReviewReq, user=Depends(get_current_user)):
    scope = await _admin_transaction_scope(user)
    if body.action not in ("reviewed", "rejected"):
        raise HTTPException(400, "Invalid action")
    query = {"id": tid, **scope}
    txn = await db.manual_transactions.find_one(query)
    if not txn:
        raise HTTPException(404, "Transaction not found")
    # New review clients submit the identity of the receipt actually displayed
    # to the operator. Explicit nulls are meaningful for the other storage type;
    # older clients that send only action remain compatible.
    expected_proof = {
        field.removeprefix("expected_"): getattr(body, field)
        for field in ("expected_proof_db_id", "expected_proof_file")
        if field in body.model_fields_set
    }
    if any(txn.get(field) != expected for field, expected in expected_proof.items()):
        raise HTTPException(409, "Receipt changed; reload it before reviewing")
    if (not (txn.get("proof_db_id") or txn.get("proof_file"))
            or txn.get("proof_status") not in ("proof_submitted", "partial_reference")):
        raise HTTPException(400, "A payment receipt must be submitted before review")
    if (txn.get("fee_status") in ("paid", "pending") or txn.get("bill_id")
            or txn.get("bill_status") in ("generated", "generating")
            or txn.get("state") in ("cancelled", mf.S_COMPLETED)):
        raise HTTPException(409, "A finalized or processing transaction cannot be reviewed")
    status_val = "admin_reviewed" if body.action == "reviewed" else "rejected"
    patch = {
        "merchant_verification_status": status_val, "reviewed_by": user["id"],
        "reviewed_at": now_iso(), "updated_at": now_iso(),
        "fee_status": "due" if body.action == "reviewed" else "not_started",
        "state": mf.S_FEE_DUE if body.action == "reviewed" else mf.S_PROOF_SUBMITTED,
    }
    # Recheck the receipt and financial state in the write, so a concurrent
    # upload/payment/generation cannot be overwritten by a stale review.
    res = await db.manual_transactions.update_one(
        {**query, "fee_status": {"$nin": ["paid", "pending"]},
         "bill_status": {"$nin": ["generated", "generating"]},
         "bill_id": {"$in": [None, ""]}, "state": {"$nin": ["cancelled", mf.S_COMPLETED]},
         "merchant_verification_status": txn.get("merchant_verification_status"),
         "proof_db_id": txn.get("proof_db_id"), "proof_file": txn.get("proof_file"),
         "proof_status": txn.get("proof_status"), **expected_proof},
        {"$set": patch},
    )
    if not res.matched_count:
        raise HTTPException(409, "Transaction changed during review; refresh before trying again")
    return {"ok": True, "merchant_verification_status": status_val}
