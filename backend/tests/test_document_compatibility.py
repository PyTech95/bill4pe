"""Original installed document clients coexist with strict v2 and iOS sessions."""
from datetime import datetime, timedelta, timezone
import os

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_document_compat_tests")
os.environ.setdefault("JWT_SECRET", "document-compat-only-not-production-long-secret")

import jwt
import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

from core import security, ios_policy
from routers import bills, expenses, reports


@pytest_asyncio.fixture
async def context(monkeypatch):
    database = AsyncMongoMockClient().document_compat
    for module in (security, ios_policy, bills, expenses, reports):
        monkeypatch.setattr(module, "db", database)
    await database.users.insert_many([{"id": "owner", "user_type": "individual"}, {"id": "other"}])
    await database.expenses.insert_many([
        {"id": "invoice", "user_id": "owner", "bill_generated": True, "bill_id": "B4P-ONE",
         "category": "food", "total": 120, "created_at": datetime.now(timezone.utc).isoformat()},
        {"id": "older", "user_id": "owner", "bill_generated": True, "bill_id": "B4P-OLDER",
         "category": "travel", "total": 25, "created_at": "2020-01-01T00:00:00+00:00"},
        {"id": "private", "user_id": "other", "bill_generated": True, "bill_id": "B4P-PRIVATE", "total": 99},
        {"id": "unpaid", "user_id": "owner", "bill_generated": False},
    ])
    await database.reports.insert_one({"id": "report", "user_id": "owner", "expense_ids": ["invoice"]})
    monkeypatch.setattr(bills, "build_pdf_bytes", lambda expense, user: b"%PDF-" + expense["id"].encode())
    monkeypatch.setattr(reports, "build_report_pdf", lambda report, expenses, name: b"%PDF-report")
    app = FastAPI()
    for prefix in ("/api", "/api/v2"):
        for module in (bills, expenses, reports):
            app.include_router(module.router, prefix=prefix)
    @app.get("/api/private-profile")
    async def profile(user=Depends(security.get_current_user)):
        return {"id": user["id"]}
    return database, TestClient(app)


def token(uid="owner", **claims):
    return jwt.encode({"uid": uid, "exp": datetime.now(timezone.utc) + timedelta(minutes=30), **claims},
                      security.JWT_SECRET, algorithm="HS256")


def auth(value):
    return {"Authorization": "Bearer " + value}


PATHS = ("/bills/invoice/pdf", "/reports/report/pdf", "/expenses/export.csv")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
async def test_old_query_download_remains_owner_only_and_marks_migration(context, path):
    _, http = context
    credential = token()
    response = http.get("/api" + path, params={"token": credential})
    assert response.status_code == 200
    assert response.headers["deprecation"] == "true"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "no-store" in response.headers["cache-control"]
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert credential not in repr(dict(response.headers))
    assert credential.encode() not in response.content
    if "export.csv" not in path:
        assert http.get("/api" + path, params={"token": token("other")}).status_code == 404
    else:
        assert b"B4P-PRIVATE" not in response.content


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
async def test_v2_rejects_query_even_with_valid_matching_header_but_accepts_bearer(context, path):
    _, http = context
    credential = token()
    for headers in ({}, auth(credential)):
        assert http.get("/api/v2" + path, params={"token": credential}, headers=headers).status_code == 401
    response = http.get("/api/v2" + path, headers=auth(credential))
    assert response.status_code == 200
    assert "deprecation" not in response.headers


@pytest.mark.asyncio
@pytest.mark.parametrize("claims,extra_headers", [
    ({"client_platform": "ios"}, {}), ({"api_contract": 2}, {}), ({}, {"X-Bill4Pe-Platform": "ios"}),
    ({}, {"Origin": "capacitor://localhost"}),
])
async def test_modern_or_ios_session_cannot_downgrade_to_legacy_query(context, claims, extra_headers):
    _, http = context
    credential = token(**claims)
    for path in PATHS:
        assert http.get("/api" + path, params={"token": credential}, headers=extra_headers).status_code == 401


@pytest.mark.asyncio
async def test_legacy_mixed_duplicate_or_invalid_credentials_fail_without_redirect(context):
    _, http = context
    url = "/api/bills/invoice/pdf"
    credential = token()
    requests = [
        ({"token": credential}, auth(token("other"))),
        ([('token', credential), ('token', credential)], {}),
        ({"token": credential}, {"Authorization": "Basic invalid"}),
        ({"token": "invalid"}, {}),
        ({"token": token(exp=datetime.now(timezone.utc) - timedelta(seconds=1))}, {}),
        ({"token": jwt.encode({"uid": "owner"}, security.JWT_SECRET, algorithm="HS256")}, {}),
    ]
    for params, headers in requests:
        response = http.get(url, params=params, headers=headers, follow_redirects=False)
        assert response.status_code == 401
        assert "location" not in response.headers
    assert http.get(url, params={"token": credential}, headers=auth(credential)).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", [{"is_deleted": True}, {"deletion_pending": True},
                                      {"deletion_status": "pending"}, {"deletion_status": "complete"}])
async def test_unavailable_account_never_gets_legacy_or_modern_download(context, mutation):
    database, http = context
    await database.users.update_one({"id": "owner"}, {"$set": mutation})
    for prefix, kwargs in (("/api", {"params": {"token": token()}}),
                           ("/api/v2", {"headers": auth(token())})):
        for path in PATHS:
            assert http.get(prefix + path, **kwargs).status_code in (401, 403)


@pytest.mark.asyncio
async def test_unpaid_documents_remain_blocked_and_legacy_query_never_authenticates_other_api(context):
    _, http = context
    credential = token()
    assert http.get("/api/bills/unpaid/pdf", params={"token": credential}).status_code == 402
    assert http.get("/api/bills/private/pdf", params={"token": credential}).status_code == 404
    assert http.get("/api/private-profile", params={"token": credential}).status_code == 401
    assert http.get("/api/expenses/invoice", params={"token": credential}).status_code == 401


@pytest.mark.asyncio
async def test_original_csv_filters_still_apply_and_never_export_other_accounts(context):
    _, http = context
    response = http.get("/api/expenses/export.csv", params={"token": token(), "days": 7, "category": "food"})
    assert response.status_code == 200
    assert b"B4P-ONE" in response.content
    assert b"B4P-OLDER" not in response.content and b"B4P-PRIVATE" not in response.content


@pytest.mark.asyncio
async def test_inactive_owner_can_read_generated_historical_invoice_but_not_report_or_csv(context):
    database, http = context
    await database.users.update_one({"id": "owner"}, {"$set": {"is_active": False}})
    for prefix, kwargs in (("/api", {"params": {"token": token()}}),
                           ("/api/v2", {"headers": auth(token())})):
        assert http.get(prefix + "/bills/invoice/pdf", **kwargs).status_code == 200
        assert http.get(prefix + "/bills/unpaid/pdf", **kwargs).status_code == 402
        for path in ("/reports/report/pdf", "/expenses/export.csv"):
            assert http.get(prefix + path, **kwargs).status_code == 403


@pytest.mark.asyncio
async def test_operator_can_retire_legacy_adapter_without_disabling_bearer_downloads(context, monkeypatch):
    _, http = context
    monkeypatch.setenv("LEGACY_API_COMPAT_ENABLED", "false")
    for path in PATHS:
        assert http.get("/api" + path, params={"token": token()}).status_code == 401
        assert http.get("/api" + path, headers=auth(token())).status_code == 200
