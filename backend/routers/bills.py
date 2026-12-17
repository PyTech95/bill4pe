"""Bill PDF generation and download."""
import io
import base64
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials

from core.config import calc_bill_fee, JWT_SECRET
from core.db import db
from core.security import bearer, get_current_user, now_iso, check_pw
from services.pdf import build_pdf_bytes
from services.email import build_invoice_html, send_email, has_email
from services import payment_service
from services.wallet_debits import debit_fee, money_paise
from services import invoice_sharing
from services import wallet_pin_guard
from services.document_auth import authenticate_document, document_headers
from pydantic import BaseModel, EmailStr, Field
import os
import razorpay

router = APIRouter(tags=["bills"])

_RZP_ID = os.environ.get("RAZORPAY_KEY_ID")
_RZP_SECRET = os.environ.get("RAZORPAY_KEY_SECRET")
_RZP = razorpay.Client(auth=(_RZP_ID, _RZP_SECRET)) if (_RZP_ID and _RZP_SECRET) else None


class GenerateReq(BaseModel):
    razorpay_order_id: Optional[str] = None
    razorpay_payment_id: Optional[str] = None
    razorpay_signature: Optional[str] = None
    wallet_pin: Optional[str] = None


@router.post("/bills/{eid}/generate")
async def generate_bill(eid: str, body: Optional[GenerateReq] = None, user=Depends(get_current_user)):
    """Generate once with a frozen fee and a crash-safe wallet debit marker."""
    proof_fields = (
        body.razorpay_order_id if body else None,
        body.razorpay_payment_id if body else None,
        body.razorpay_signature if body else None,
    )
    if user.get("_client_platform") == "ios" and any(proof_fields):
        raise HTTPException(403, "Digital service credits on iOS must be purchased with Apple In-App Purchase.")
    if any(proof_fields) and not all(proof_fields):
        raise HTTPException(400, "Complete Razorpay payment proof is required")

    exp = await db.expenses.find_one({"id": eid, "user_id": user["id"]}, {"_id": 0})
    if not exp:
        raise HTTPException(404, "Expense not found")
    if exp.get("bill_generated"):
        return {"bill_id": exp.get("bill_id"), "message": "Already generated"}
    if user.get("role") == "employee" and exp.get("approval_status") != "approved":
        raise HTTPException(403, "Bill is awaiting admin approval")

    account = await db.users.find_one({"id": user["id"]})
    if not account:
        raise HTTPException(404, "User not found")
    company_id = account.get("company_id") if account.get("user_type") == "corporate" else None
    if exp.get("company_id") and exp["company_id"] != company_id:
        raise HTTPException(403, "This expense does not belong to your company")

    # Freeze the fee, wallet scope and bill number before charging. Concurrent
    # requests and later admin percentage changes all reuse the same snapshot.
    snapshot = exp.get("bill_fee_snapshot")
    if not snapshot:
        fee, fee_percent = await payment_service.bill_fee_for_user(account, exp.get("total"))
        candidate = {
            "fee_paise": money_paise(fee), "fee_percent": fee_percent,
            "company_id": company_id, "expense_total": str(exp.get("total") or 0),
            "bill_id": exp.get("bill_id") or f"B4P-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{eid[:6].upper()}",
            "created_at": now_iso(),
        }
        await db.expenses.update_one(
            {"id": eid, "user_id": user["id"], "bill_fee_snapshot": None},
            {"$set": {"bill_fee_snapshot": candidate}},
        )
        exp = await db.expenses.find_one({"id": eid, "user_id": user["id"]}, {"_id": 0})
        snapshot = (exp or {}).get("bill_fee_snapshot")
    if not snapshot:
        raise HTTPException(409, "Could not reserve the bill fee. Please retry.")
    if (snapshot.get("company_id") or None) != (company_id or None):
        raise HTTPException(403, "This bill's wallet scope has changed. Start a new bill.")
    if money_paise(snapshot.get("expense_total")) != money_paise(exp.get("total")):
        raise HTTPException(409, "The amount changed after the bill fee was reserved. Start a new bill.")
    fee = int(snapshot["fee_paise"]) / 100
    fee_percent = snapshot["fee_percent"]
    bill_id = snapshot["bill_id"]
    fee_paid_via = "wallet"

    # A prior request may have verified/bound the web payment and then crashed
    # before setting bill_generated. Recover it even if the browser lost proof.
    paid_order = await db.payment_orders.find_one({
        "user_id": user["id"], "purpose": "bill_fee", "bill_expense_id": eid, "status": "paid",
        "manual_transaction_id": None,
    })
    razorpay_ok = bool(paid_order and paid_order.get("payment_id"))
    if razorpay_ok:
        if money_paise(paid_order.get("amount")) != snapshot["fee_paise"]:
            raise HTTPException(409, "The recorded fee payment needs review before generation")
        fee_paid_via = "razorpay"
    if all(proof_fields):
        if not _RZP:
            raise HTTPException(503, "Razorpay not configured")
        try:
            _RZP.utility.verify_payment_signature({
                "razorpay_order_id": body.razorpay_order_id,
                "razorpay_payment_id": body.razorpay_payment_id,
                "razorpay_signature": body.razorpay_signature,
            })
        except Exception:
            raise HTTPException(400, "Fee payment verification failed")
        order_query = {"order_id": body.razorpay_order_id, "user_id": user["id"],
                       "purpose": "bill_fee", "manual_transaction_id": None}
        ord_doc = await db.payment_orders.find_one(order_query)
        if not ord_doc:
            raise HTTPException(404, "Fee payment order not found")
        if money_paise(ord_doc.get("amount")) != snapshot["fee_paise"]:
            raise HTTPException(400, "Fee payment amount does not match this bill")
        # Claim the order for this expense atomically, including simultaneous
        # requests for different bills. A read-then-unconditional-set is unsafe.
        claimed = await db.payment_orders.update_one(
            {**order_query, "$or": [{"bill_expense_id": None}, {"bill_expense_id": eid}]},
            {"$set": {"status": "paid", "payment_id": body.razorpay_payment_id,
                      "paid_at": now_iso(), "bill_expense_id": eid}},
        )
        if not claimed.matched_count:
            raise HTTPException(409, "This fee payment has already been used for another bill")
        razorpay_ok = True
        fee_paid_via = "razorpay"

    if razorpay_ok:
        wallet = await (db.companies if company_id else db.users).find_one({"id": company_id or user["id"]})
        if not wallet:
            raise HTTPException(404, "Company not found" if company_id else "User not found")
        new_bal = money_paise(wallet.get("wallet_balance")) / 100
    else:
        if not company_id and fee > 0:
            pin = ((body.wallet_pin if body else None) or "").strip()
            if len(pin) != 4 or not pin.isdigit():
                raise HTTPException(400, "Enter your 4-digit Wallet PIN")
            if not account.get("wallet_pin_hash"):
                raise HTTPException(400, "Wallet PIN is not set")
            try:
                await wallet_pin_guard.reserve_attempt(db, user["id"])
            except wallet_pin_guard.WalletPinLocked as locked:
                raise HTTPException(429, str(locked)) from None
            pin_ok = check_pw(pin, account["wallet_pin_hash"])
            await wallet_pin_guard.record_result(db, user["id"], pin_ok)
            if not pin_ok:
                raise HTTPException(403, "Incorrect Wallet PIN")
        try:
            result = await debit_fee(
                collection="companies" if company_id else "users",
                wallet_id=company_id or user["id"], company_id=company_id,
                operation_key=f"bill:{eid}", transaction_id=f"bill:{eid}",
                user_id=user["id"], fee_paise=int(snapshot["fee_paise"]),
                fee_percent=fee_percent, reason=f"Bill generation: {bill_id}", database=db,
            )
        except ValueError as error:
            raise HTTPException(403, str(error)) from None
        if result["status"] == "insufficient":
            prefix = "Company wallet has insufficient balance" if company_id else "Insufficient wallet balance"
            raise HTTPException(402, f"{prefix}. Need ₹{fee:.2f}, have ₹{result['wallet_balance']:.2f}")
        new_bal = result["wallet_balance"]
        fee = result["fee_paise"] / 100

    await db.expenses.update_one({"id": eid, "user_id": user["id"]}, {"$set": {
        "bill_generated": True, "bill_id": bill_id,
        "bill_fee": fee, "bill_fee_percent": fee_percent, "bill_fee_settled": True,
        "bill_generated_at": now_iso(), "bill_fee_paid_via": fee_paid_via,
    }})
    return {"bill_id": bill_id, "wallet_balance": new_bal, "fee": fee,
            "fee_percent": fee_percent, "fee_paid_via": fee_paid_via}


@router.get("/bills/fee-info")
async def bill_fee_info(user=Depends(get_current_user)):
    """The Super-Admin-configured bill-generation fee for the current user type."""
    kind = payment_service.bill_fee_kind_for_user(user)
    percents = await payment_service.get_bill_fee_percents()
    return {"kind": kind, "percent": percents[kind]}


@router.get("/bills/{eid}/pdf")
async def get_bill_pdf(eid: str, token: Optional[str] = None, creds: HTTPAuthorizationCredentials = Depends(bearer), request: Request = None):
    # Previously generated owner invoices remain downloadable after access or
    # organization expiry. Deleted accounts are always denied by the adapter.
    user, legacy_query = await authenticate_document(request=request, token=token, creds=creds, database=db, allow_inactive=True)
    uid = user["id"]

    exp = await db.expenses.find_one({"id": eid, "user_id": uid}, {"_id": 0})
    if not exp:
        raise HTTPException(404, "Expense not found")
    if not exp.get("bill_generated") or not exp.get("bill_id"):
        raise HTTPException(402, "Generate your self invoice before downloading its PDF")
    pdf_bytes = build_pdf_bytes(exp, user)
    fname = re.sub(r"[^A-Za-z0-9_-]", "_", str(exp.get("bill_id") or "BILL4PE-invoice")) + ".pdf"
    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers=document_headers(f'inline; filename="{fname}"', legacy_query=legacy_query),
    )


@router.post("/bills/{eid}/share")
async def create_bill_share(eid: str, user=Depends(get_current_user)):
    return await invoice_sharing.create_share(eid, user["id"], database=db)


@router.post("/bills/{eid}/share/revoke")
async def revoke_bill_shares(eid: str, user=Depends(get_current_user)):
    return await invoice_sharing.revoke_shares(eid, user["id"], database=db)


@router.get("/bills/shared/{share_token}/pdf")
async def get_shared_bill_pdf(share_token: str):
    expense, owner = await invoice_sharing.resolve_share(share_token, database=db)
    pdf_bytes = build_pdf_bytes(expense, owner)
    filename = re.sub(r"[^A-Za-z0-9_-]", "_", str(expense.get("bill_id") or "BILL4PE-invoice")) + ".pdf"
    return StreamingResponse(io.BytesIO(pdf_bytes), media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="{filename}"',
        "Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow, noarchive",
    })


class EmailBillReq(BaseModel):
    recipient_email: EmailStr
    verify_url: Optional[str] = None  # Ignored; kept so older clients still validate.
    note: Optional[str] = Field(default=None, max_length=2000)


@router.post("/bills/{eid}/email")
async def email_bill(eid: str, body: EmailBillReq, user=Depends(get_current_user)):
    exp = await db.expenses.find_one({"id": eid, "user_id": user["id"]}, {"_id": 0})
    if not exp:
        raise HTTPException(404, "Expense not found")
    if not exp.get("bill_generated"):
        raise HTTPException(400, "Generate the official bill first, then email it")
    if not has_email(attachments=True):
        raise HTTPException(503, "Invoice email is not configured. Ask your administrator to set RESEND_API_KEY and a verified SENDER_EMAIL, or use Share/Download.")
    # The Verify button always points at Bill4Pe's own verification page (the
    # same URL as the PDF QR code). A client-supplied link would let anyone send
    # a Bill4Pe-branded email whose main button opens an arbitrary site.
    from urllib.parse import quote
    verify_url = f"https://www.bill4pe.com/verify/{quote(str(exp.get('bill_id')), safe='')}"
    html = build_invoice_html(exp, user, verify_url=verify_url, note=body.note)
    subject = f"Invoice {exp.get('bill_id')} — ₹{float(exp.get('total', 0)):.2f}"
    try:
        pdf_bytes = build_pdf_bytes(exp, user)
        filename = re.sub(r"[^a-zA-Z0-9_-]", "_", str(exp.get("bill_id") or "BILL4PE-bill")) + ".pdf"
        reply_to = user.get("email")
        if reply_to and reply_to.endswith("@phone.bill4pe.local"):
            reply_to = None
        email_id = await send_email(body.recipient_email, subject, html, reply_to=reply_to,
                                    attachments=[{"filename": filename, "content": base64.b64encode(pdf_bytes).decode("ascii")}])
    except Exception as e:
        logging.getLogger("bill4pe").warning("Invoice email provider failed (%s)", type(e).__name__)
        raise HTTPException(502, "Invoice email could not be sent. Please try again or contact your administrator.") from None
    await db.expenses.update_one(
        {"id": eid},
        {"$set": {"emailed_to": body.recipient_email, "emailed_at": now_iso()}},
    )
    return {"ok": True, "email_id": email_id, "recipient": body.recipient_email}
