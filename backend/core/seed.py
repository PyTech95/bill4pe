"""Explicit admin bootstrap without shared or restart-reset credentials.

SUPER_ADMIN_PASSWORD is only read when it will actually be written: creating
the first platform admin, promoting an existing account, or an explicit
ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP=true restart. Once the admin exists the
password can (and should) be removed from the service environment; use
scripts/set_admin_password.py for later changes.
"""
import logging
import os
import uuid

from core.admin_password_policy import admin_password_problem, is_placeholder
from core.db import db
from core.security import hash_pw, now_iso

logger = logging.getLogger(__name__)


def _rotation_requested() -> bool:
    return os.getenv("ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP", "").strip().lower() == "true"


def _validated_password(email: str) -> str:
    password = os.getenv("SUPER_ADMIN_PASSWORD", "")
    problem = admin_password_problem(password, email)
    if problem:
        raise ValueError(problem + ". Set a unique value in the service environment "
                         "(never in Git) or run scripts/set_admin_password.py.")
    return password


async def seed_super_admin():
    email = os.getenv("SUPER_ADMIN_EMAIL", "").strip().lower()
    if is_placeholder(email):
        logger.warning("Platform admin bootstrap disabled: configure an explicit SUPER_ADMIN_EMAIL.")
        return None
    existing = await db.users.find_one({"email": email, "is_deleted": {"$ne": True}})
    if existing and existing.get("is_super_admin") is True and not _rotation_requested():
        patch = {"role": "superadmin", "is_active": True}
        await db.users.update_one({"id": existing["id"], "is_deleted": {"$ne": True}}, {"$set": patch})
        if os.getenv("SUPER_ADMIN_PASSWORD"):
            logger.info("Platform admin exists; SUPER_ADMIN_PASSWORD is unused and can be removed from the service environment.")
        return existing["id"]
    if not os.getenv("SUPER_ADMIN_PASSWORD"):
        logger.warning("Platform admin bootstrap disabled: configure explicit admin credentials.")
        return None
    password = _validated_password(email)
    if existing:
        patch = {"is_super_admin": True, "role": "superadmin", "is_active": True, "password": hash_pw(password)}
        await db.users.update_one({"id": existing["id"], "is_deleted": {"$ne": True}}, {"$set": patch})
        return existing["id"]
    uid = str(uuid.uuid4())
    await db.users.insert_one({
        "id": uid, "email": email, "name": os.getenv("SUPER_ADMIN_NAME", "Bill4Pe administrator"),
        "password": hash_pw(password), "is_super_admin": True, "role": "superadmin",
        "user_type": "platform", "wallet_balance": 0.0, "is_active": True, "created_at": now_iso(),
    })
    return uid
