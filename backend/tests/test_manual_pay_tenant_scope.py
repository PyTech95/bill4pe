"""Exercise receipt access and human review through authenticated API requests."""
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_manual_scope_tests")
os.environ.setdefault("JWT_SECRET", "test-only-manual-scope-secret-not-for-production")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

from core import ios_policy, security
from routers import auth, manual_pay
from services import app_settings, payment_proof_storage, referrals


@pytest.fixture
def database(monkeypatch, tmp_path):
    database = AsyncMongoMockClient().test_manual_tenant_scope
    for module in (security, ios_policy, auth, manual_pay, app_settings, referrals, payment_proof_storage):
        monkeypatch.setattr(module, "db", database)
    monkeypatch.setattr(manual_pay, "LEGACY_PROOF_DIR", str(tmp_path))
    for suffix in ("a", "b"):
        (tmp_path / f"legacy-{suffix}.png").write_bytes(f"legacy receipt {suffix}".encode())
    return database


def client():
    app = FastAPI()
    app.include_router(auth.router, prefix="/api")
    app.include_router(manual_pay.router, prefix="/api")
    return TestClient(app)


def headers(uid, platform=None):
    return {"Authorization": "Bearer " + security.make_token(uid, platform)}


async def seed(database):
    for suffix in ("a", "b"):
        await database.companies.insert_one({
            "id": f"org-{suffix}", "admin_id": f"admin-{suffix}", "is_active": True,
            "subscription_status": "active", "ios_access_enabled": True,
            "ios_access_expires_at": (datetime.now(timezone.utc) + timedelta(days=3)).isoformat(),
        })
        await database.users.insert_many([
            {"id": f"admin-{suffix}", "user_type": "corporate", "role": "admin", "company_id": f"org-{suffix}"},
            {"id": f"employee-{suffix}", "user_type": "corporate", "role": "employee", "company_id": f"org-{suffix}"},
        ])
    await database.users.insert_many([
        {"id": "person", "user_type": "individual", "role": "individual"},
        {"id": "platform", "user_type": "individual", "is_super_admin": True},
    ])
    for tid, owner, company, legacy in [
        ("receipt-a", "employee-a", "org-a", False),
        ("receipt-b", "employee-b", "org-b", False),
        ("personal", "person", None, False),
        ("legacy-a", "employee-a", "org-a", True),
        ("legacy-b", "employee-b", "org-b", True),
    ]:
        await database.manual_transactions.insert_one({
            "id": tid, "user_id": owner, "company_id": company,
            "proof_db_id": None if legacy else f"proof-{tid}",
            "proof_file": f"{tid}.png" if legacy else None,
            "proof_status": "proof_submitted", "merchant_verification_status": "review_required",
            "fee_status": "not_started", "bill_status": "pending", "bill_id": None,
            "state": "proof_submitted", "utr_full": "SYNTHETIC123456789",
            "created_at": "2026-01-01T00:00:00Z",
        })
        if not legacy:
            await database.payment_proofs.insert_one({
                "id": f"proof-{tid}", "transaction_id": tid, "user_id": owner,
                "filename": f"{tid}.png", "content_type": "image/png", "data": f"receipt {tid}".encode(),
            })


@pytest.mark.asyncio
async def test_company_admin_lists_only_own_company_but_platform_admin_retains_global_scope(database):
    await seed(database)
    http = client()
    for suffix in ("a", "b"):
        response = http.get("/api/manual-pay/admin/transactions", headers=headers(f"admin-{suffix}"))
        assert response.status_code == 200
        rows = response.json()["transactions"]
        assert {row["id"] for row in rows} == {f"receipt-{suffix}", f"legacy-{suffix}"}
        assert all(row["utr_full"] != "SYNTHETIC123456789" for row in rows)
    global_rows = http.get("/api/manual-pay/admin/transactions", headers=headers("platform"))
    assert global_rows.status_code == 200
    assert len(global_rows.json()["transactions"]) == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("tid", ["receipt-a", "legacy-a"])
async def test_own_company_and_owner_can_download_receipt_from_both_storage_types(database, tid):
    await seed(database)
    http = client()
    for uid in ("admin-a", "employee-a", "platform"):
        response = http.get(f"/api/manual-pay/{tid}/proof-file", headers=headers(uid))
        assert response.status_code == 200
        assert response.content
        assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.asyncio
@pytest.mark.parametrize("tid", ["receipt-b", "legacy-b", "personal"])
async def test_company_admin_cannot_download_other_company_or_personal_receipts(database, tid):
    await seed(database)
    response = client().get(f"/api/manual-pay/{tid}/proof-file", headers=headers("admin-a"))
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_company_admin_reviews_only_own_company_and_manual_approval_advances_fee_state(database):
    await seed(database)
    http = client()
    response = http.post("/api/manual-pay/admin/receipt-a/review", json={"action": "reviewed"}, headers=headers("admin-a"))
    assert response.status_code == 200
    reviewed = await database.manual_transactions.find_one({"id": "receipt-a"})
    assert reviewed["merchant_verification_status"] == "admin_reviewed"
    assert reviewed["fee_status"] == "due" and reviewed["state"] == "fee_due"
    assert reviewed["reviewed_by"] == "admin-a"
    for tid in ("receipt-b", "personal"):
        denied = http.post(f"/api/manual-pay/admin/{tid}/review", json={"action": "rejected"}, headers=headers("admin-a"))
        assert denied.status_code == 404
        assert (await database.manual_transactions.find_one({"id": tid}))["merchant_verification_status"] == "review_required"
    assert http.post("/api/manual-pay/admin/personal/review", json={"action": "reviewed"}, headers=headers("platform")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_flag", [False, "true", 1])
async def test_role_name_and_truthy_non_boolean_platform_flags_do_not_grant_global_privileges(database, stored_flag):
    await seed(database)
    await database.users.insert_one({"id": "pretend-platform", "role": "superadmin", "is_super_admin": stored_flag})
    http = client()
    assert http.get("/api/manual-pay/admin/transactions", headers=headers("pretend-platform")).status_code == 403
    assert http.get("/api/manual-pay/receipt-b/proof-file", headers=headers("pretend-platform")).status_code == 403
    assert http.post("/api/manual-pay/admin/receipt-b/review", json={"action": "reviewed"}, headers=headers("pretend-platform")).status_code == 403


@pytest.mark.asyncio
async def test_company_admin_role_requires_current_company_owner_membership(database):
    await seed(database)
    await database.users.insert_one({"id": "impostor", "user_type": "corporate", "role": "admin", "company_id": "org-a"})
    http = client()
    for uid in ("impostor", "employee-a"):
        assert http.get("/api/manual-pay/admin/transactions", headers=headers(uid)).status_code == 403
        assert http.post("/api/manual-pay/admin/receipt-a/review", json={"action": "reviewed"}, headers=headers(uid)).status_code == 403
    assert http.get("/api/manual-pay/receipt-a/proof-file", headers=headers("impostor")).status_code == 403
    await database.companies.update_one({"id": "org-a"}, {"$set": {"admin_id": "another-admin"}})
    assert http.get("/api/manual-pay/admin/transactions", headers=headers("admin-a")).status_code == 403


@pytest.mark.asyncio
async def test_self_registered_company_admin_cannot_escalate_to_other_tenants_or_platform(database):
    await seed(database)
    http = client()
    signup = http.post("/api/auth/register", json={
        "name": "New company owner", "email": "new-owner@example.com", "password": "testpassword",
        "user_type": "corporate", "corporate_name": "Synthetic new org",
        "role": "superadmin", "is_super_admin": True, "company_id": "org-b",
    })
    assert signup.status_code == 200
    token_headers = {"Authorization": "Bearer " + signup.json()["token"]}
    signed_up = signup.json()["user"]
    assert signed_up["role"] == "admin" and signed_up.get("is_super_admin") is not True
    assert signed_up["company_id"] != "org-b"
    listed = http.get("/api/manual-pay/admin/transactions", headers=token_headers)
    assert listed.status_code == 200 and listed.json()["transactions"] == []
    for tid in ("receipt-b", "personal"):
        assert http.get(f"/api/manual-pay/{tid}/proof-file", headers=token_headers).status_code == 403
        assert http.post(f"/api/manual-pay/admin/{tid}/review", json={"action": "reviewed"}, headers=token_headers).status_code == 404


@pytest.mark.asyncio
async def test_inactive_membership_and_expired_ios_org_remain_blocked(database):
    await seed(database)
    http = client()
    await database.companies.update_one({"id": "org-a"}, {"$set": {"is_active": False}})
    assert http.get("/api/manual-pay/admin/transactions", headers=headers("admin-a")).status_code == 403
    await database.companies.update_one({"id": "org-a"}, {"$set": {"is_active": True, "ios_access_expires_at": "2000-01-01T00:00:00Z"}})
    assert http.get("/api/manual-pay/admin/transactions", headers=headers("admin-a", "ios")).status_code == 403
    await database.users.update_one({"id": "admin-a"}, {"$set": {"is_active": False}})
    assert http.get("/api/manual-pay/admin/transactions", headers=headers("admin-a")).status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"fee_status": "paid"}, {"fee_status": "pending"}, {"bill_status": "generated"},
    {"bill_status": "generating"}, {"bill_id": "issued-bill"}, {"state": "cancelled"},
])
async def test_review_cannot_reject_or_downgrade_finalized_or_processing_transactions(database, changes):
    await seed(database)
    await database.manual_transactions.update_one({"id": "receipt-a"}, {"$set": changes})
    response = client().post("/api/manual-pay/admin/receipt-a/review", json={"action": "rejected"}, headers=headers("admin-a"))
    assert response.status_code == 409
    unchanged = await database.manual_transactions.find_one({"id": "receipt-a"})
    assert unchanged["merchant_verification_status"] == "review_required"
    assert all(unchanged[key] == value for key, value in changes.items())


@pytest.mark.asyncio
async def test_human_review_requires_submitted_receipt(database):
    await seed(database)
    await database.manual_transactions.update_one({"id": "receipt-a"}, {"$set": {"proof_db_id": None, "proof_status": "none"}})
    assert client().post("/api/manual-pay/admin/receipt-a/review", json={"action": "reviewed"}, headers=headers("admin-a")).status_code == 400


@pytest.mark.asyncio
async def test_review_rechecks_financial_state_when_payment_finishes_after_lookup(database, monkeypatch):
    await seed(database)
    collection = database.manual_transactions
    original_update = collection.update_one

    async def finish_payment_before_review_write(query, update, *args, **kwargs):
        if "$set" in update and "reviewed_by" in update["$set"]:
            await original_update({"id": "receipt-a"}, {"$set": {"fee_status": "paid"}})
        return await original_update(query, update, *args, **kwargs)

    monkeypatch.setattr(collection, "update_one", finish_payment_before_review_write)
    # Motor/MongoMock creates a new wrapper for each attribute lookup. Pin the
    # router's collection so the interleaved payment reaches the actual write.
    monkeypatch.setattr(manual_pay, "db", SimpleNamespace(
        manual_transactions=collection, companies=database.companies,
    ))
    response = client().post("/api/manual-pay/admin/receipt-a/review", json={"action": "rejected"}, headers=headers("admin-a"))
    assert response.status_code == 409
    fresh = await database.manual_transactions.find_one({"id": "receipt-a"})
    assert fresh["fee_status"] == "paid" and fresh["merchant_verification_status"] == "review_required"


@pytest.mark.asyncio
@pytest.mark.parametrize("tid", ["receipt-a", "legacy-a"])
@pytest.mark.parametrize("action", ["reviewed", "rejected"])
async def test_review_rejects_receipt_replaced_after_operator_opened_it_before_post(database, tid, action):
    await seed(database)
    http = client()
    displayed = next(row for row in http.get(
        "/api/manual-pay/admin/transactions", headers=headers("admin-a")
    ).json()["transactions"] if row["id"] == tid)
    replacement = {"proof_db_id": "replacement-proof", "proof_file": None}
    await database.payment_proofs.insert_one({
        "id": "replacement-proof", "transaction_id": tid, "user_id": "employee-a",
        "filename": "replacement.png", "content_type": "image/png", "data": b"new receipt",
    })
    await database.manual_transactions.update_one({"id": tid}, {"$set": replacement})
    response = http.post(f"/api/manual-pay/admin/{tid}/review", headers=headers("admin-a"), json={
        "action": action, "expected_proof_db_id": displayed.get("proof_db_id"),
        "expected_proof_file": displayed.get("proof_file"),
    })
    assert response.status_code == 409
    assert "reload" in response.json()["detail"].lower()
    fresh = await database.manual_transactions.find_one({"id": tid})
    assert fresh["proof_db_id"] == "replacement-proof"
    assert fresh["merchant_verification_status"] == "review_required"
    assert fresh["fee_status"] == "not_started" and "reviewed_by" not in fresh


@pytest.mark.asyncio
@pytest.mark.parametrize("tid", ["receipt-a", "legacy-a"])
async def test_expected_displayed_receipt_is_rechecked_atomically_during_review_write(database, monkeypatch, tid):
    await seed(database)
    displayed = await database.manual_transactions.find_one({"id": tid})
    collection = database.manual_transactions
    original_update = collection.update_one

    async def replace_receipt_before_review_write(query, update, *args, **kwargs):
        if "$set" in update and "reviewed_by" in update["$set"]:
            await original_update({"id": tid}, {"$set": {
                "proof_db_id": "new-proof-during-review", "proof_file": None,
            }})
        return await original_update(query, update, *args, **kwargs)

    monkeypatch.setattr(collection, "update_one", replace_receipt_before_review_write)
    monkeypatch.setattr(manual_pay, "db", SimpleNamespace(
        manual_transactions=collection, companies=database.companies,
    ))
    response = client().post(f"/api/manual-pay/admin/{tid}/review", headers=headers("admin-a"), json={
        "action": "reviewed", "expected_proof_db_id": displayed.get("proof_db_id"),
        "expected_proof_file": displayed.get("proof_file"),
    })
    assert response.status_code == 409
    fresh = await database.manual_transactions.find_one({"id": tid})
    assert fresh["proof_db_id"] == "new-proof-during-review"
    assert fresh["merchant_verification_status"] == "review_required"
    assert fresh["fee_status"] == "not_started" and "reviewed_by" not in fresh


@pytest.mark.asyncio
@pytest.mark.parametrize("tid", ["receipt-a", "legacy-a"])
async def test_review_accepts_matching_displayed_receipt_identity_including_explicit_null(database, tid):
    await seed(database)
    displayed = await database.manual_transactions.find_one({"id": tid})
    response = client().post(f"/api/manual-pay/admin/{tid}/review", headers=headers("admin-a"), json={
        "action": "reviewed", "expected_proof_db_id": displayed.get("proof_db_id"),
        "expected_proof_file": displayed.get("proof_file"),
    })
    assert response.status_code == 200
    assert (await database.manual_transactions.find_one({"id": tid}))["merchant_verification_status"] == "admin_reviewed"
