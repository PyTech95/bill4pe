"""Short-lived, read-only capabilities for one already-generated invoice.

Only a SHA-256 digest of the random capability is stored. It is deliberately
not a login JWT and cannot authenticate any other Bill4Pe API operation.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import re
import secrets

from fastapi import HTTPException

from core.db import db

SHARE_LIFETIME_SECONDS = 24 * 60 * 60
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")


def _available_owner(owner):
    return bool(owner and not owner.get("is_deleted")
                and owner.get("deletion_status") not in ("pending", "complete"))


def _digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


async def create_share(expense_id, user_id, database=None):
    database = database if database is not None else db
    expense = await database.expenses.find_one({"id": expense_id, "user_id": user_id})
    owner = await database.users.find_one({"id": user_id})
    if not expense or not _available_owner(owner):
        raise HTTPException(404, "Invoice not found")
    if not expense.get("bill_generated") or not expense.get("bill_id"):
        raise HTTPException(402, "Generate your self invoice before sharing it")
    # TTL cleanup is housekeeping; resolve_share independently enforces expiry.
    await database.invoice_shares.create_index("token_hash", unique=True, name="invoice_share_token_unique")
    await database.invoice_shares.create_index("expires_at", expireAfterSeconds=0, name="invoice_share_expiry")
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=SHARE_LIFETIME_SECONDS)
    token = secrets.token_urlsafe(32)
    token_hash = _digest(token)
    await database.invoice_shares.insert_one({
        "token_hash": token_hash, "user_id": user_id, "expense_id": expense_id,
        "created_at": now, "expires_at": expires_at, "revoked": False,
    })
    # Account deletion can run concurrently with an already-authenticated request.
    owner = await database.users.find_one({"id": user_id})
    if not _available_owner(owner):
        await database.invoice_shares.delete_one({"token_hash": token_hash})
        raise HTTPException(404, "Invoice not found")
    return {"path": f"/bills/shared/{token}/pdf", "expires_at": expires_at.isoformat(),
            "expires_in_seconds": SHARE_LIFETIME_SECONDS,
            "scope": "invoice_pdf_read_only"}


async def resolve_share(token, database=None):
    database = database if database is not None else db
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise HTTPException(404, "Invoice link is invalid or has expired")
    now = datetime.now(timezone.utc)
    record = await database.invoice_shares.find_one({
        "token_hash": _digest(token), "revoked": False, "expires_at": {"$gt": now},
    })
    if not record:
        raise HTTPException(404, "Invoice link is invalid or has expired")
    expense = await database.expenses.find_one({"id": record["expense_id"], "user_id": record["user_id"]})
    owner = await database.users.find_one({"id": record["user_id"]})
    if (not expense or not expense.get("bill_generated") or not expense.get("bill_id")
            or not _available_owner(owner)):
        raise HTTPException(404, "Invoice link is invalid or has expired")
    return expense, owner


async def revoke_shares(expense_id, user_id, database=None):
    database = database if database is not None else db
    expense = await database.expenses.find_one({"id": expense_id, "user_id": user_id})
    if not expense:
        raise HTTPException(404, "Invoice not found")
    result = await database.invoice_shares.update_many(
        {"user_id": user_id, "expense_id": expense_id, "revoked": False},
        {"$set": {"revoked": True}},
    )
    return {"revoked": result.modified_count}
