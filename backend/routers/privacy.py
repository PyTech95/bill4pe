"""Authenticated privacy choices for optional Google AI and location lookups."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictBool

from core.security import get_current_user
from services.privacy_consent import CONSENT_VERSION, get_consent, save_consent

router = APIRouter(tags=["privacy"])


class ConsentChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = CONSENT_VERSION
    ai_allowed: StrictBool
    location_lookup_allowed: StrictBool

@router.get("/privacy/consent")
async def privacy_consent(user=Depends(get_current_user)):
    return await get_consent(user)


@router.put("/privacy/consent")
async def update_privacy_consent(body: ConsentChoice, user=Depends(get_current_user)):
    return await save_consent(user, **body.model_dump())
