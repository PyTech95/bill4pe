"""Regression tests for the December 2026 audit fixes (offline, mongomock)."""
import asyncio
import os
from types import SimpleNamespace

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_audit_test")
os.environ.setdefault("JWT_SECRET", "audit-test-secret-not-for-production-use-only")

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

from core import ratelimit
from core.models import ContactMsg, EmployeeUpdate
from routers import bills, company, contact, wallet
from services import manual_flow_service as manual
from services import wallet_pin_guard


@pytest.fixture
def database():
    return AsyncMongoMockClient().audit_hardening


# ---------- Wallet PIN attempt limit ----------

async def _pin_user(database, uid="user"):
    await database.users.insert_one({"id": uid, "user_type": "individual", "wallet_balance": 100,
                                     "wallet_pin_hash": "hash", "wallet_pin_set": True})


@pytest.mark.asyncio
async def test_wallet_pin_locks_after_five_wrong_guesses(database, monkeypatch):
    monkeypatch.setattr(wallet, "db", database)
    monkeypatch.setattr(wallet, "check_pw", lambda pin, hashed: pin == "1234")
    await _pin_user(database)
    user = {"id": "user"}
    for _ in range(wallet_pin_guard.MAX_FAILED_ATTEMPTS):
        with pytest.raises(HTTPException) as wrong:
            await wallet.wallet_pin_verify(wallet.WalletPinVerify(pin="0000"), user)
        assert wrong.value.status_code == 403
    # Even the correct PIN is refused while locked.
    with pytest.raises(HTTPException) as locked:
        await wallet.wallet_pin_verify(wallet.WalletPinVerify(pin="1234"), user)
    assert locked.value.status_code == 429


@pytest.mark.asyncio
async def test_correct_pin_resets_failed_count(database, monkeypatch):
    monkeypatch.setattr(wallet, "db", database)
    monkeypatch.setattr(wallet, "check_pw", lambda pin, hashed: pin == "1234")
    await _pin_user(database)
    user = {"id": "user"}
    for _ in range(wallet_pin_guard.MAX_FAILED_ATTEMPTS - 1):
        with pytest.raises(HTTPException):
            await wallet.wallet_pin_verify(wallet.WalletPinVerify(pin="0000"), user)
    assert (await wallet.wallet_pin_verify(wallet.WalletPinVerify(pin="1234"), user))["ok"]
    stored = await database.users.find_one({"id": "user"})
    assert wallet_pin_guard.ATTEMPTS_FIELD not in stored
    with pytest.raises(HTTPException) as wrong:
        await wallet.wallet_pin_verify(wallet.WalletPinVerify(pin="0000"), user)
    assert wrong.value.status_code == 403


@pytest.mark.asyncio
async def test_lock_expires(database, monkeypatch):
    monkeypatch.setattr(wallet, "db", database)
    monkeypatch.setattr(wallet, "check_pw", lambda pin, hashed: pin == "1234")
    await _pin_user(database)
    await database.users.update_one({"id": "user"}, {"$set": {
        wallet_pin_guard.LOCKED_UNTIL_FIELD: "2000-01-01T00:00:00+00:00"}})
    assert (await wallet.wallet_pin_verify(wallet.WalletPinVerify(pin="1234"), {"id": "user"}))["ok"]


@pytest.mark.asyncio
async def test_concurrent_guesses_cannot_exceed_limit(database, monkeypatch):
    monkeypatch.setattr(wallet, "db", database)
    monkeypatch.setattr(wallet, "check_pw", lambda pin, hashed: pin == "1234")
    await _pin_user(database)

    async def guess(pin):
        try:
            await wallet.wallet_pin_verify(wallet.WalletPinVerify(pin=pin), {"id": "user"})
            return 200
        except HTTPException as error:
            return error.status_code

    codes = await asyncio.gather(*(guess(f"{n:04d}") for n in range(30)))
    assert codes.count(403) <= wallet_pin_guard.MAX_FAILED_ATTEMPTS
    assert codes.count(429) >= 30 - wallet_pin_guard.MAX_FAILED_ATTEMPTS


@pytest.mark.asyncio
async def test_bill_generation_pin_is_attempt_limited(database, monkeypatch):
    monkeypatch.setattr(bills, "db", database)
    monkeypatch.setattr(bills, "check_pw", lambda pin, hashed: pin == "1234")

    async def rate(user, total):
        return 10, 1

    monkeypatch.setattr(bills.payment_service, "bill_fee_for_user", rate)
    await _pin_user(database)
    await database.expenses.insert_one({"id": "expense", "user_id": "user", "total": 1000})
    user = {"id": "user", "user_type": "individual"}
    for _ in range(wallet_pin_guard.MAX_FAILED_ATTEMPTS):
        with pytest.raises(HTTPException) as wrong:
            await bills.generate_bill("expense", bills.GenerateReq(wallet_pin="0000"), user)
        assert wrong.value.status_code == 403
    with pytest.raises(HTTPException) as locked:
        await bills.generate_bill("expense", bills.GenerateReq(wallet_pin="1234"), user)
    assert locked.value.status_code == 429
    assert (await database.users.find_one({"id": "user"}))["wallet_balance"] == 100


@pytest.mark.asyncio
async def test_manual_flow_pin_is_attempt_limited(database, monkeypatch):
    monkeypatch.setattr(manual, "db", database)
    monkeypatch.setattr(manual, "check_pw", lambda pin, hashed: pin == "1234")
    await _pin_user(database)
    for _ in range(wallet_pin_guard.MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError, match="Incorrect Wallet PIN"):
            await manual._verify_wallet_pin("user", "0000")
    with pytest.raises(ValueError, match="Too many incorrect"):
        await manual._verify_wallet_pin("user", "1234")


# ---------- Rate-limit client address ----------

def _request(peer, headers=None):
    lowered = {k.lower(): v for k, v in (headers or {}).items()}
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers=lowered)


def test_direct_client_cannot_choose_its_rate_limit_bucket():
    request = _request("203.0.113.9", {"X-Forwarded-For": "10.6.6.6"})
    assert ratelimit.client_ip(request) == "203.0.113.9"


def test_behind_local_proxy_uses_the_address_the_proxy_appended():
    request = _request("127.0.0.1", {"X-Forwarded-For": "1.2.3.4, 198.51.100.7"})
    assert ratelimit.client_ip(request) == "198.51.100.7"


def test_behind_local_proxy_falls_back_to_real_ip_then_peer():
    assert ratelimit.client_ip(_request("127.0.0.1", {"X-Real-IP": "198.51.100.8"})) == "198.51.100.8"
    assert ratelimit.client_ip(_request("127.0.0.1")) == "127.0.0.1"


def test_contact_form_is_rate_limited():
    prefix, rule = ratelimit._rule_for("/api/v2/contact")
    assert prefix == "/api/contact" and rule


# ---------- Contact email escaping ----------

def test_contact_email_escapes_visitor_input():
    html = contact._build_html(ContactMsg(
        name='<a href="https://evil.example">Click</a>', email="visitor@example.com",
        phone="<b>9</b>", message="<script>x</script>"))
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert 'href="https://evil.example"' not in html
    assert "<b>9</b>" not in html


# ---------- Company admin cannot edit admin accounts ----------

@pytest.mark.asyncio
async def test_company_admin_cannot_deactivate_admin_account(database, monkeypatch):
    monkeypatch.setattr(company, "db", database)
    await database.companies.insert_one({"id": "co", "admin_id": "admin"})
    await database.users.insert_one({"id": "admin", "role": "admin", "company_id": "co", "is_active": True})
    await database.users.insert_one({"id": "emp", "role": "employee", "company_id": "co", "is_active": True})
    admin = {"id": "admin", "role": "admin", "company_id": "co"}
    with pytest.raises(HTTPException) as refused:
        await company.update_employee("admin", EmployeeUpdate(is_active=False), admin)
    assert refused.value.status_code == 404
    assert (await database.users.find_one({"id": "admin"}))["is_active"] is True
    updated = await company.update_employee("emp", EmployeeUpdate(is_active=False), admin)
    assert updated["is_active"] is False


# ---------- Wrong PIN / password must not sign the user out ----------

@pytest.mark.asyncio
async def test_wrong_current_password_is_not_a_session_error(database, monkeypatch):
    from routers import auth
    from core.models import PasswordChange
    monkeypatch.setattr(auth, "db", database)
    monkeypatch.setattr(auth, "check_pw", lambda pw, hashed: False)
    await database.users.insert_one({"id": "user", "password": "hash"})
    with pytest.raises(HTTPException) as wrong:
        await auth.change_password(PasswordChange(current_password="x", new_password="newpass1"), {"id": "user"})
    assert wrong.value.status_code == 403
