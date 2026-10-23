"""StoreKit 2 credit delivery and signed App Store Server Notifications V2."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core.security import get_current_user
from services import apple_iap

router = APIRouter(prefix="/apple-iap", tags=["apple-iap"])


class TransactionBody(BaseModel):
    signed_transaction_info: str = Field(min_length=20, max_length=32768)


class NotificationBody(BaseModel):
    signedPayload: str = Field(min_length=20, max_length=65536)


@router.get("/catalog")
async def catalog(user=Depends(get_current_user)):
    try:
        return await apple_iap.catalog(user)
    except apple_iap.AppleIAPError as exc:
        raise HTTPException(exc.status_code, exc.message)


@router.post("/transactions")
async def deliver_transaction(body: TransactionBody, user=Depends(get_current_user)):
    try:
        return await apple_iap.credit_transaction(user, body.signed_transaction_info)
    except apple_iap.AppleIAPError as exc:
        raise HTTPException(exc.status_code, exc.message)


@router.post("/notifications")
async def notifications(body: NotificationBody):
    # No session authentication: Apple authenticates by its signedPayload.
    # Both outer notification and inner transaction signatures are verified.
    try:
        return await apple_iap.process_notification(body.signedPayload)
    except apple_iap.AppleIAPError as exc:
        raise HTTPException(exc.status_code, exc.message)
