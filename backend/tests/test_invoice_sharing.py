"""Invoice capabilities must never expose or replace the owner's login session."""
from datetime import datetime, timedelta, timezone
import hashlib
import os

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "invoice_sharing_tests")
os.environ.setdefault("JWT_SECRET", "invoice-sharing-tests-only-not-a-production-secret")

import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

from core import security, ios_policy
from routers import bills
from services import invoice_sharing


@pytest_asyncio.fixture
async def context(monkeypatch):
    database = AsyncMongoMockClient().invoice_share_tests
    for module in (bills, security, ios_policy):
        monkeypatch.setattr(module, "db", database)
    await database.users.insert_many([{"id": "owner", "user_type": "individual"},
                                      {"id": "another", "user_type": "individual"}])
    await database.expenses.insert_many([
        {"id": "invoice-one", "user_id": "owner", "bill_generated": True, "bill_id": "B4P-ONE"},
        {"id": "invoice-two", "user_id": "owner", "bill_generated": True, "bill_id": "B4P-TWO"},
        {"id": "unpaid", "user_id": "owner", "bill_generated": False},
    ])
    monkeypatch.setattr(bills, "build_pdf_bytes", lambda exp, user: b"%PDF-" + exp["id"].encode())
    app = FastAPI()
    app.include_router(bills.router, prefix="/api")

    @app.get("/api/private-profile")
    async def profile(user=Depends(security.get_current_user)):
        return {"id": user["id"]}

    client = TestClient(app)
    return database, client


def session(uid="owner"):
    return {"Authorization": "Bearer " + security.make_token(uid)}


def token_from(data):
    return data["path"].split("/")[-2]


@pytest.mark.asyncio
async def test_scoped_share_delivers_only_one_generated_pdf_and_stores_only_digest(context):
    database, http = context
    response = http.post("/api/bills/invoice-one/share", headers=session())
    assert response.status_code == 200
    data = response.json()
    capability = token_from(data)
    assert len(capability) == 43 and "." not in capability
    assert data["scope"] == "invoice_pdf_read_only" and data["expires_in_seconds"] == 86400
    record = await database.invoice_shares.find_one({})
    assert record["token_hash"] == hashlib.sha256(capability.encode()).hexdigest()
    assert capability not in repr(record)
    pdf = http.get("/api" + data["path"])
    assert pdf.status_code == 200 and pdf.content == b"%PDF-invoice-one"
    assert "no-store" in pdf.headers["cache-control"]
    assert pdf.headers["referrer-policy"] == "no-referrer"
    assert "noindex" in pdf.headers["x-robots-tag"]


@pytest.mark.asyncio
async def test_random_or_login_jwt_cannot_be_used_as_invoice_capability(context):
    _, http = context
    assert http.get("/api/bills/shared/" + "x" * 43 + "/pdf").status_code == 404
    assert http.get("/api/bills/shared/" + security.make_token("owner") + "/pdf").status_code == 404


@pytest.mark.asyncio
async def test_capability_cannot_authenticate_profile_or_owner_pdf(context):
    _, http = context
    data = http.post("/api/bills/invoice-one/share", headers=session()).json()
    headers = {"Authorization": "Bearer " + token_from(data)}
    assert http.get("/api/private-profile", headers=headers).status_code == 401
    assert http.get("/api/bills/invoice-two/pdf", headers=headers).status_code == 401


@pytest.mark.asyncio
async def test_share_requires_owner_authentication_and_paid_generated_invoice(context):
    database, http = context
    assert http.post("/api/bills/invoice-one/share").status_code == 401
    assert http.post("/api/bills/invoice-one/share", headers=session("another")).status_code == 404
    assert http.post("/api/bills/unpaid/share", headers=session()).status_code == 402
    assert await database.invoice_shares.count_documents({}) == 0


@pytest.mark.asyncio
async def test_expiry_is_enforced_even_before_mongo_ttl_cleanup(context):
    database, http = context
    data = http.post("/api/bills/invoice-one/share", headers=session()).json()
    await database.invoice_shares.drop_index("invoice_share_expiry")
    await database.invoice_shares.update_many({}, {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)}})
    assert await database.invoice_shares.count_documents({}) == 1
    assert http.get("/api" + data["path"]).status_code == 404


@pytest.mark.asyncio
async def test_owner_can_revoke_only_their_invoice_links(context):
    _, http = context
    first = http.post("/api/bills/invoice-one/share", headers=session()).json()
    second = http.post("/api/bills/invoice-two/share", headers=session()).json()
    assert http.post("/api/bills/invoice-one/share/revoke", headers=session("another")).status_code == 404
    assert http.post("/api/bills/invoice-one/share/revoke", headers=session()).json()["revoked"] == 1
    assert http.get("/api" + first["path"]).status_code == 404
    assert http.get("/api" + second["path"]).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["deleted_user", "tombstone", "pending", "deleted_expense", "unpaid_expense"])
async def test_existing_link_is_denied_when_account_or_invoice_is_deleted_or_unavailable(context, mutation):
    database, http = context
    data = http.post("/api/bills/invoice-one/share", headers=session()).json()
    if mutation == "deleted_user":
        await database.users.delete_one({"id": "owner"})
    elif mutation == "tombstone":
        await database.users.update_one({"id": "owner"}, {"$set": {"is_deleted": True}})
    elif mutation == "pending":
        await database.users.update_one({"id": "owner"}, {"$set": {"deletion_status": "pending"}})
    elif mutation == "deleted_expense":
        await database.expenses.delete_one({"id": "invoice-one"})
    else:
        await database.expenses.update_one({"id": "invoice-one"}, {"$set": {"bill_generated": False}})
    assert http.get("/api" + data["path"]).status_code == 404


@pytest.mark.asyncio
async def test_account_deletion_during_share_creation_leaves_no_usable_link(context, monkeypatch):
    database, _ = context
    original = database.users.find_one
    reads = 0

    async def account_read(*args, **kwargs):
        nonlocal reads
        reads += 1
        value = await original(*args, **kwargs)
        return {**value, "deletion_status": "pending"} if reads > 1 else value

    # Use a stable wrapped collection, because mongomock produces a fresh
    # wrapper for every .users lookup.
    class StableDatabase:
        users = type("Users", (), {"find_one": staticmethod(account_read)})()
        expenses = database.expenses
        invoice_shares = database.invoice_shares

    from fastapi import HTTPException
    with pytest.raises(HTTPException) as failure:
        await invoice_sharing.create_share("invoice-one", "owner", database=StableDatabase())
    assert failure.value.status_code == 404
    assert await database.invoice_shares.count_documents({}) == 0


@pytest.mark.asyncio
async def test_owner_download_requires_bearer_header_and_never_accepts_query_login_token(context):
    _, http = context
    token = security.make_token("owner", api_contract=2)
    assert http.get("/api/bills/invoice-one/pdf?token=" + token).status_code == 401
    assert http.get("/api/bills/invoice-one/pdf?token=" + token, headers=session()).status_code == 401
    assert http.get("/api/bills/invoice-one/pdf", headers=session()).content == b"%PDF-invoice-one"
