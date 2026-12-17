"""Regression checks for export credentials, deleted sessions and admin bootstrap."""
import os
os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_release_security_tests")
os.environ.setdefault("JWT_SECRET", "release-security-test-only-long-signing-secret")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient
from core import security, seed
from routers import auth, expenses, reports


@pytest.fixture
def database(monkeypatch):
    database = AsyncMongoMockClient().release_security
    for module in (security, seed, auth, expenses, reports):
        monkeypatch.setattr(module, "db", database)
    monkeypatch.delenv("SUPER_ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("SUPER_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP", raising=False)
    return database


def http():
    app = FastAPI()
    for router in (auth.router, reports.router, expenses.router):
        app.include_router(router, prefix="/api")
        app.include_router(router, prefix="/api/v2")
    return TestClient(app)


@pytest.mark.asyncio
async def test_login_token_in_export_query_never_authenticates(database):
    await database.users.insert_one({"id": "owner", "user_type": "individual"})
    token = security.make_token("owner")
    client = http()
    for path in ("/api/v2/expenses/export.csv", "/api/v2/reports/example/pdf"):
        assert client.get(path, params={"token": token}).status_code == 401
    response = client.get("/api/expenses/export.csv", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert "text/csv" in response.headers["content-type"]


@pytest.mark.asyncio
async def test_reports_require_owner_and_bearer(database, monkeypatch):
    await database.users.insert_many([{"id": "owner"}, {"id": "other"}])
    await database.reports.insert_one({"id": "report", "user_id": "owner", "expense_ids": []})
    monkeypatch.setattr(reports, "build_report_pdf", lambda *args: b"%PDF-test")
    client = http()
    assert client.get("/api/reports/report/pdf", headers={"Authorization": "Bearer " + security.make_token("other")}).status_code == 404
    assert client.get("/api/reports/report/pdf", headers={"Authorization": "Bearer " + security.make_token("owner")}).status_code == 200


@pytest.mark.asyncio
async def test_deleted_tombstone_cannot_use_old_session_or_sign_in(database):
    await database.users.insert_one({"id": "deleted", "is_deleted": True, "is_active": False,
                                    "email": "gone@example.com", "password": security.hash_pw("testpassword")})
    client = http()
    headers = {"Authorization": "Bearer " + security.make_token("deleted")}
    assert client.get("/api/auth/me", headers=headers).status_code == 401
    assert client.get("/api/expenses/export.csv", headers=headers).status_code == 401
    assert client.post("/api/auth/login", json={"email": "gone@example.com", "password": "testpassword"}).status_code == 401


@pytest.mark.asyncio
async def test_no_default_admin_is_created(database):
    assert await seed.seed_super_admin() is None
    assert await database.users.count_documents({}) == 0


@pytest.mark.asyncio
async def test_configured_admin_password_survives_restart_and_only_explicitly_rotates(database, monkeypatch):
    monkeypatch.setenv("SUPER_ADMIN_EMAIL", "operator@example.com")
    monkeypatch.setenv("SUPER_ADMIN_PASSWORD", "new-unique-admin-password")
    previous = security.hash_pw("old-unique-admin-password")
    await database.users.insert_one({"id": "admin", "email": "operator@example.com", "password": previous, "is_super_admin": True})
    assert await seed.seed_super_admin() == "admin"
    assert (await database.users.find_one({"id": "admin"}))["password"] == previous
    monkeypatch.setenv("ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP", "true")
    await seed.seed_super_admin()
    assert security.check_pw("new-unique-admin-password", (await database.users.find_one({"id": "admin"}))["password"])


@pytest.mark.asyncio
async def test_fresh_configured_admin_and_weak_bootstrap_refused(database, monkeypatch):
    monkeypatch.setenv("SUPER_ADMIN_EMAIL", "operator@example.com")
    monkeypatch.setenv("SUPER_ADMIN_PASSWORD", "short")
    with pytest.raises(ValueError):
        await seed.seed_super_admin()
    assert await database.users.count_documents({}) == 0
    monkeypatch.setenv("SUPER_ADMIN_PASSWORD", "unique-operator-password-for-test")
    uid = await seed.seed_super_admin()
    account = await database.users.find_one({"id": uid})
    assert account["is_super_admin"] is True
    assert security.check_pw("unique-operator-password-for-test", account["password"])


@pytest.mark.asyncio
async def test_existing_admin_restart_ignores_old_weak_env_password(database, monkeypatch):
    """Regression: a legacy short password left in .env must not fail every restart."""
    monkeypatch.setenv("SUPER_ADMIN_EMAIL", "operator@example.com")
    monkeypatch.setenv("SUPER_ADMIN_PASSWORD", "Bill4Pe@2026")
    previous = security.hash_pw("old-unique-admin-password")
    await database.users.insert_one({"id": "admin", "email": "operator@example.com", "password": previous, "is_super_admin": True})
    assert await seed.seed_super_admin() == "admin"
    account = await database.users.find_one({"id": "admin"})
    assert account["password"] == previous and account["role"] == "superadmin"


@pytest.mark.asyncio
async def test_weak_rotation_or_promotion_is_refused_without_changing_password(database, monkeypatch):
    monkeypatch.setenv("SUPER_ADMIN_EMAIL", "operator@example.com")
    monkeypatch.setenv("SUPER_ADMIN_PASSWORD", "Bill4Pe@2026")
    previous = security.hash_pw("old-unique-admin-password")
    await database.users.insert_many([
        {"id": "admin", "email": "operator@example.com", "password": previous, "is_super_admin": True},
    ])
    monkeypatch.setenv("ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP", "true")
    with pytest.raises(ValueError) as error:
        await seed.seed_super_admin()
    assert "Bill4Pe@2026" not in str(error.value)
    assert (await database.users.find_one({"id": "admin"}))["password"] == previous
    monkeypatch.delenv("ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP")
    await database.users.insert_one({"id": "plain", "email": "member@example.com", "password": previous})
    monkeypatch.setenv("SUPER_ADMIN_EMAIL", "member@example.com")
    with pytest.raises(ValueError):
        await seed.seed_super_admin()
    assert (await database.users.find_one({"id": "plain"})).get("is_super_admin") is None


@pytest.mark.asyncio
async def test_example_placeholders_never_become_admin_credentials(database, monkeypatch):
    monkeypatch.setenv("SUPER_ADMIN_EMAIL", "REPLACE_WITH_PLATFORM_ADMIN_EMAIL")
    monkeypatch.setenv("SUPER_ADMIN_PASSWORD", "unique-operator-password-for-test")
    assert await seed.seed_super_admin() is None
    monkeypatch.setenv("SUPER_ADMIN_EMAIL", "operator@example.com")
    monkeypatch.setenv("SUPER_ADMIN_PASSWORD", "REPLACE_WITH_UNIQUE_12_PLUS_CHARACTER_PASSWORD")
    with pytest.raises(ValueError):
        await seed.seed_super_admin()
    assert await database.users.count_documents({}) == 0
