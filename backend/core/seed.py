"""Explicit admin bootstrap without shared or restart-reset credentials."""
import logging
import os
import uuid

from core.db import db
from core.security import hash_pw, now_iso

logger = logging.getLogger(__name__)


async def seed_super_admin():
    email = os.getenv("SUPER_ADMIN_EMAIL", "").strip().lower()
    password = os.getenv("SUPER_ADMIN_PASSWORD", "")
    if not email or not password:
        logger.warning("Platform admin bootstrap disabled: configure explicit admin credentials.")
        return None
    if len(password) < 12 or password.strip().lower() in {"bill4pe@2026", "changeme12345"}:
        raise ValueError("SUPER_ADMIN_PASSWORD must be a unique password of at least 12 characters")
    existing = await db.users.find_one({"email": email, "is_deleted": {"$ne": True}})
    if existing:
        patch = {"is_super_admin": True, "role": "superadmin", "is_active": True}
        if existing.get("is_super_admin") is not True or os.getenv("ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP", "").lower() == "true":
            patch["password"] = hash_pw(password)
        await db.users.update_one({"id": existing["id"], "is_deleted": {"$ne": True}}, {"$set": patch})
        return existing["id"]
    uid = str(uuid.uuid4())
    await db.users.insert_one({
        "id": uid, "email": email, "name": os.getenv("SUPER_ADMIN_NAME", "Bill4Pe administrator"),
        "password": hash_pw(password), "is_super_admin": True, "role": "superadmin",
        "user_type": "platform", "wallet_balance": 0.0, "is_active": True, "created_at": now_iso(),
    })
    return uid
