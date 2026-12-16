"""Operator password tool and shared admin password policy."""
import os
os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_admin_password_tool_tests")
os.environ.setdefault("JWT_SECRET", "admin-password-tool-test-only-long-signing-secret")

import pytest
from mongomock_motor import AsyncMongoMockClient
from core import security
from core.admin_password_policy import admin_password_problem
from scripts.set_admin_password import apply_admin_password


@pytest.mark.parametrize("password", [
    "", "short", "Bill4Pe@2026", "changeme12345", "aaaaaaaaaaaaaaaa",
    "REPLACE_WITH_UNIQUE_12_PLUS_CHARACTER_PASSWORD", "Operator@Example.com",
])
def test_policy_rejects_weak_placeholder_or_email_based_passwords(password):
    problem = admin_password_problem(password, "operator@example.com")
    assert problem and (not password or password not in problem)


def test_policy_accepts_unique_long_password():
    assert admin_password_problem("tidy-Harbor-73-quilt", "operator@example.com") is None


@pytest.mark.asyncio
async def test_tool_rotates_existing_admin_and_refuses_weak_or_unknown_accounts():
    database = AsyncMongoMockClient().admin_tool
    await database.users.insert_one({"id": "admin", "email": "operator@example.com",
                                     "password": security.hash_pw("old-unique-admin-password"), "is_super_admin": True})
    with pytest.raises(ValueError):
        await apply_admin_password(database, "operator@example.com", "short")
    assert security.check_pw("old-unique-admin-password", (await database.users.find_one({"id": "admin"}))["password"])
    assert await apply_admin_password(database, "Operator@Example.com", "tidy-Harbor-73-quilt") == "updated"
    assert security.check_pw("tidy-Harbor-73-quilt", (await database.users.find_one({"id": "admin"}))["password"])
    with pytest.raises(ValueError):
        await apply_admin_password(database, "nobody@example.com", "tidy-Harbor-73-quilt")
    assert await database.users.count_documents({}) == 1


@pytest.mark.asyncio
async def test_tool_creates_first_admin_only_when_asked():
    database = AsyncMongoMockClient().admin_tool_create
    assert await apply_admin_password(database, "operator@example.com", "tidy-Harbor-73-quilt", create=True) == "created"
    account = await database.users.find_one({"email": "operator@example.com"})
    assert account["is_super_admin"] is True and account["role"] == "superadmin"
    assert account["password"] != "tidy-Harbor-73-quilt"
