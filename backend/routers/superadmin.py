"""Super Admin (platform owner) endpoints.

Routes are guarded by `is_super_admin` flag on the user document. The Super
Admin can view platform-wide KPIs, manage users, companies, and tweak
subscription plans / trial status.
"""
from typing import Optional
import math
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from core.db import db
from core.security import get_current_user, now_iso, PUBLIC_USER_PROJECTION


router = APIRouter(tags=["superadmin"], prefix="/superadmin")


async def require_super_admin(user=Depends(get_current_user)):
    if user.get("is_super_admin") is not True:
        raise HTTPException(403, "Super admin access required")
    return user


# ---------- Stats ----------

@router.get("/stats")
async def stats(_=Depends(require_super_admin)):
    users_total = await db.users.count_documents({"is_deleted": {"$ne": True}})
    users_individual = await db.users.count_documents({"user_type": {"$ne": "corporate"}, "is_deleted": {"$ne": True}})
    users_corporate = await db.users.count_documents({"user_type": "corporate", "is_deleted": {"$ne": True}})
    companies_total = await db.companies.count_documents({})
    expenses_total = await db.expenses.count_documents({})
    bills_total = await db.expenses.count_documents({"bill_generated": True})

    # Revenue = sum of bill_fee across expenses (1% fee charged on bill generation)
    revenue_agg = await db.expenses.aggregate([
        {"$match": {"bill_fee": {"$gt": 0}}},
        {"$group": {"_id": None, "total": {"$sum": "$bill_fee"}}},
    ]).to_list(1)
    platform_revenue = float(revenue_agg[0]["total"]) if revenue_agg else 0.0

    # Companies on trial vs active
    trial_count = await db.companies.count_documents({"subscription_status": "trial"})
    active_count = await db.companies.count_documents({"subscription_status": "active"})

    # Last 7 days new users
    from datetime import timedelta
    seven_days_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    new_users_7d = await db.users.count_documents({"created_at": {"$gte": seven_days_ago}, "is_deleted": {"$ne": True}})

    return {
        "users": {
            "total": users_total,
            "individual": users_individual,
            "corporate": users_corporate,
            "new_last_7d": new_users_7d,
        },
        "companies": {
            "total": companies_total,
            "trial": trial_count,
            "active": active_count,
        },
        "activity": {
            "expenses_total": expenses_total,
            "bills_total": bills_total,
        },
        "revenue": {
            "platform_fees_collected": round(platform_revenue, 2),
        },
    }


# ---------- Bill-generation fee % (per user type) ----------

class BillFeeUpdate(BaseModel):
    individual: Optional[float] = None
    corporate: Optional[float] = None


@router.get("/bill-fees")
async def get_bill_fees(_=Depends(require_super_admin)):
    from services import payment_service
    return await payment_service.get_bill_fee_percents()


@router.put("/bill-fees")
async def update_bill_fees(body: BillFeeUpdate, _=Depends(require_super_admin)):
    from services import payment_service
    if body.individual is None and body.corporate is None:
        raise HTTPException(400, "Provide individual and/or corporate percent")
    try:
        updated = await payment_service.set_bill_fee_percents(
            individual=body.individual, corporate=body.corporate
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    return updated


# ---------- Runtime OTP / registration settings ----------

class RuntimeSettingsUpdate(BaseModel):
    otp_mode: Optional[str] = None
    otp_provider: Optional[str] = None
    otp_api_key: Optional[str] = None
    otp_expiry_minutes: Optional[int] = None
    otp_resend_seconds: Optional[int] = None
    otp_max_requests: Optional[int] = None
    otp_lock_minutes: Optional[int] = None
    welcome_bonus: Optional[float] = None
    referral_bonus: Optional[float] = None


@router.get("/runtime-settings")
async def get_runtime_settings_admin(_=Depends(require_super_admin)):
    from services.app_settings import get_runtime_settings, public_settings
    return public_settings(await get_runtime_settings())


@router.put("/runtime-settings")
async def update_runtime_settings_admin(body: RuntimeSettingsUpdate, _=Depends(require_super_admin)):
    from services.app_settings import update_runtime_settings, public_settings
    patch = body.model_dump(exclude_unset=True)
    if patch.get("otp_mode") not in (None, "development", "production"):
        raise HTTPException(400, "OTP mode must be development or production")
    for key, lo, hi in (
        ("otp_expiry_minutes", 1, 30), ("otp_resend_seconds", 10, 3600),
        ("otp_max_requests", 1, 20), ("otp_lock_minutes", 1, 1440),
    ):
        if key in patch and not lo <= int(patch[key]) <= hi:
            raise HTTPException(400, f"{key} must be between {lo} and {hi}")
    if "welcome_bonus" in patch and not 0 <= float(patch["welcome_bonus"]) <= 100000:
        raise HTTPException(400, "Welcome bonus must be between ₹0 and ₹1,00,000")
    if "referral_bonus" in patch and not 0 <= float(patch["referral_bonus"]) <= 100000:
        raise HTTPException(400, "Referral bonus must be between ₹0 and ₹1,00,000")
    # Blank secret fields mean "keep the currently saved value".
    for key in ("otp_api_key",):
        if key in patch and not str(patch[key] or "").strip():
            patch.pop(key)
    updated = await update_runtime_settings(patch)
    return public_settings(updated)


# ---------- Users ----------

@router.get("/users")
async def list_users(
    q: Optional[str] = None,
    user_type: Optional[str] = None,
    limit: int = 100,
    _=Depends(require_super_admin),
):
    query = {"is_deleted": {"$ne": True}}
    if q:
        query["$or"] = [
            {"email": {"$regex": q, "$options": "i"}},
            {"name": {"$regex": q, "$options": "i"}},
            {"phone": {"$regex": q, "$options": "i"}},
        ]
    if user_type in ("individual", "corporate"):
        if user_type == "corporate":
            query["user_type"] = "corporate"
        else:
            query["user_type"] = {"$ne": "corporate"}
    cursor = db.users.find(
        query, PUBLIC_USER_PROJECTION
    ).sort("created_at", -1).limit(int(limit))
    users = []
    async for u in cursor:
        users.append(u)
    return {"users": users}


class WalletAdjust(BaseModel):
    amount: float
    reason: Optional[str] = "Super admin adjustment"


@router.post("/users/{uid}/wallet/credit")
async def credit_user_wallet(uid: str, body: WalletAdjust, admin=Depends(require_super_admin)):
    target = await db.users.find_one({"id": uid})
    if not target:
        raise HTTPException(404, "User not found")
    if not math.isfinite(body.amount) or body.amount <= 0:
        raise HTTPException(400, "Amount must be positive")
    changed = await db.users.find_one_and_update({"id": uid}, {"$inc": {"wallet_balance": round(body.amount, 2)}}, return_document=True)
    new_bal = round(float(changed.get("wallet_balance", 0)), 2)
    import uuid as _uuid
    await db.wallet_txns.insert_one({
        "id": str(_uuid.uuid4()), "user_id": uid, "type": "credit",
        "amount": body.amount, "reason": body.reason or "Super admin credit",
        "created_at": now_iso(),
    })
    return {"balance": new_bal}


class ToggleActive(BaseModel):
    is_active: bool


@router.post("/users/{uid}/toggle-active")
async def toggle_user_active(uid: str, body: ToggleActive, _=Depends(require_super_admin)):
    target = await db.users.find_one({"id": uid})
    if not target:
        raise HTTPException(404, "User not found")
    if target.get("is_super_admin"):
        raise HTTPException(400, "Cannot disable a super admin")
    await db.users.update_one({"id": uid}, {"$set": {"is_active": body.is_active}})
    return {"ok": True, "is_active": body.is_active}


@router.delete("/users/{uid}")
async def delete_user(uid: str, _=Depends(require_super_admin)):
    target = await db.users.find_one({"id": uid})
    if not target:
        raise HTTPException(404, "User not found")
    if target.get("is_super_admin"):
        raise HTTPException(400, "Cannot delete a super admin")
    from services.account_deletion import erase_account
    try:
        return await erase_account(uid, database=db)
    except Exception:
        raise HTTPException(503, "The account is disabled. Deletion cleanup is pending and will be retried automatically.")


# ---------- Companies ----------

@router.get("/companies")
async def list_companies(_=Depends(require_super_admin)):
    cursor = db.companies.find({}, {"_id": 0, "wallet_fee_debits": 0}).sort("created_at", -1)
    companies = []
    async for c in cursor:
        emp_count = await db.users.count_documents({
            "company_id": c["id"], "role": {"$in": ["employee", "invited"]}, "is_deleted": {"$ne": True}
        })
        c["employee_count"] = emp_count
        companies.append(c)
    return {"companies": companies}


class CompanyPatch(BaseModel):
    subscription_plan: Optional[str] = None
    subscription_status: Optional[str] = None  # trial | active | suspended | cancelled
    employee_limit: Optional[int] = None
    trial_ends_at: Optional[str] = None  # ISO date
    ios_access_enabled: Optional[bool] = None
    ios_access_expires_at: Optional[str] = None


@router.put("/companies/{cid}")
async def update_company(cid: str, body: CompanyPatch, _=Depends(require_super_admin)):
    company = await db.companies.find_one({"id": cid})
    if not company:
        raise HTTPException(404, "Company not found")
    patch = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if patch.get("ios_access_enabled") is True:
        expiry = patch.get("ios_access_expires_at", company.get("ios_access_expires_at"))
        try:
            until = datetime.fromisoformat(str(expiry).replace("Z", "+00:00"))
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
            if until <= datetime.now(timezone.utc):
                raise ValueError("Expired")
        except (ValueError, TypeError):
            raise HTTPException(400, "Set a future iOS access expiry before approving an organization.")
    if patch:
        await db.companies.update_one({"id": cid}, {"$set": patch})
    fresh = await db.companies.find_one({"id": cid}, {"_id": 0, "wallet_fee_debits": 0})
    return fresh


class CompanyWalletCredit(BaseModel):
    amount: float
    reason: Optional[str] = "Super admin credit"


@router.post("/companies/{cid}/wallet/credit")
async def credit_company_wallet(cid: str, body: CompanyWalletCredit, admin=Depends(require_super_admin)):
    company = await db.companies.find_one({"id": cid})
    if not company:
        raise HTTPException(404, "Company not found")
    if not math.isfinite(body.amount) or body.amount <= 0:
        raise HTTPException(400, "Amount must be positive")
    changed = await db.companies.find_one_and_update({"id": cid}, {"$inc": {"wallet_balance": round(body.amount, 2)}}, return_document=True)
    new_bal = round(float(changed.get("wallet_balance", 0)), 2)
    import uuid as _uuid
    await db.wallet_txns.insert_one({
        "id": str(_uuid.uuid4()), "company_id": cid, "user_id": admin["id"],
        "type": "credit", "amount": body.amount,
        "reason": body.reason or "Super admin credit",
        "created_at": now_iso(),
    })
    return {"balance": new_bal}
