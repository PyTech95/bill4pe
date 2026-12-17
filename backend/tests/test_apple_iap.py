"""Financial delivery invariants, using an atomic in-memory Mongo boundary.

Only Apple's cryptographic verifier boundary is mocked for valid transactions.
An additional negative test uses the real official verifier. No real MongoDB,
Apple account, signing key, network verification or paid purchase is used.
"""
import asyncio
from copy import deepcopy
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import uuid

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pymongo.errors import DuplicateKeyError
from appstoreserverlibrary.models.Environment import Environment
from appstoreserverlibrary.models.InAppOwnershipType import InAppOwnershipType
from appstoreserverlibrary.models.JWSTransactionDecodedPayload import JWSTransactionDecodedPayload
from appstoreserverlibrary.models.Type import Type
from appstoreserverlibrary.signed_data_verifier import SignedDataVerifier, VerificationException, VerificationStatus

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_iap_unit_tests")
os.environ.setdefault("JWT_SECRET", "unit-test-only-never-a-production-secret")
from services import apple_iap as iap  # noqa: E402


MISSING = object()


def nested(doc, path, default=MISSING):
    cur = doc
    for piece in path.split("."):
        if not isinstance(cur, dict) or piece not in cur:
            return default
        cur = cur[piece]
    return cur


def put(doc, path, value):
    cur = doc
    pieces = path.split(".")
    for piece in pieces[:-1]:
        cur = cur.setdefault(piece, {})
    cur[pieces[-1]] = deepcopy(value)


def matches(doc, query):
    for path, condition in query.items():
        value = nested(doc, path)
        if isinstance(condition, dict):
            if "$exists" in condition and (value is not MISSING) != condition["$exists"]:
                return False
            if "$ne" in condition and value == condition["$ne"]:
                return False
        elif value != condition:
            return False
    return True


def expression(value, doc):
    if isinstance(value, str) and value.startswith("$"):
        return nested(doc, value[1:], None)
    if not isinstance(value, dict):
        return value
    if "$ifNull" in value:
        left, fallback = value["$ifNull"]
        result = expression(left, doc)
        return expression(fallback, doc) if result is None else result
    if "$ne" in value:
        left, right = value["$ne"]
        return expression(left, doc) != expression(right, doc)
    if "$cond" in value:
        condition, yes, no = value["$cond"]
        return expression(yes if expression(condition, doc) else no, doc)
    if "$subtract" in value:
        left, right = value["$subtract"]
        return expression(left, doc) - expression(right, doc)
    return deepcopy(value)


class AtomicCollection:
    def __init__(self, docs=()):
        self.docs = [deepcopy(d) for d in docs]
        self.lock = asyncio.Lock()
        self.fail_next_update = False
        self.fail_index = False

    async def create_index(self, *args, **kwargs):
        if self.fail_index:
            raise RuntimeError("index unavailable")
        return "index"

    async def find_one(self, query, projection=None):
        async with self.lock:
            doc = next((d for d in self.docs if matches(d, query)), None)
            return deepcopy(doc)

    async def insert_one(self, doc):
        async with self.lock:
            if any(d.get("_id") == doc.get("_id") for d in self.docs):
                raise DuplicateKeyError("duplicate _id")
            self.docs.append(deepcopy(doc))

    def apply(self, doc, update, new=False):
        if isinstance(update, list):
            before = deepcopy(doc)
            for path, value in update[0]["$set"].items():
                put(doc, path, expression(value, before))
            return
        for path, value in update.get("$set", {}).items():
            put(doc, path, value)
        if new:
            for path, value in update.get("$setOnInsert", {}).items():
                put(doc, path, value)
        for path, value in update.get("$inc", {}).items():
            put(doc, path, nested(doc, path, 0) + value)

    async def update_one(self, query, update, upsert=False):
        async with self.lock:
            if self.fail_next_update:
                self.fail_next_update = False
                raise RuntimeError("simulated process failure after atomic balance write")
            doc = next((d for d in self.docs if matches(d, query)), None)
            if doc is None and upsert:
                doc = {k: v for k, v in query.items() if not isinstance(v, dict)}
                self.apply(doc, update, new=True)
                self.docs.append(doc)
            elif doc is not None:
                self.apply(doc, update)

    async def find_one_and_update(self, query, update, **kwargs):
        async with self.lock:
            doc = next((d for d in self.docs if matches(d, query)), None)
            if doc is None:
                return None
            self.apply(doc, update)
            return deepcopy(doc)


class BoundaryVerifier:
    def __init__(self, environment):
        self.environment = environment
        self.transactions = {}
        self.notifications = {}
        self.calls = 0

    def verify_and_decode_signed_transaction(self, signed):
        self.calls += 1
        transaction = self.transactions.get(signed)
        if transaction is None or transaction.environment != self.environment:
            raise VerificationException(VerificationStatus.INVALID_ENVIRONMENT)
        return transaction

    def verify_and_decode_notification(self, signed):
        notification = self.notifications.get(signed)
        if notification is None:
            raise VerificationException(VerificationStatus.VERIFICATION_FAILURE)
        return notification


@pytest.fixture
def state(monkeypatch):
    user = {"id": str(uuid.uuid4()), "user_type": "individual", "email": "customer@example.com", "wallet_balance": 7.5}
    other = {"id": str(uuid.uuid4()), "user_type": "individual", "email": "other@example.com", "wallet_balance": 0}
    db = SimpleNamespace(users=AtomicCollection([user, other]), apple_iap_transactions=AtomicCollection(),
        apple_iap_notifications=AtomicCollection(), wallet_txns=AtomicCollection())
    prod, sandbox = BoundaryVerifier(Environment.PRODUCTION), BoundaryVerifier(Environment.SANDBOX)
    settings = iap.Settings("com.pytech.bill4pe", 6811051434, tuple(deepcopy(iap.DEFAULT_PRODUCTS)), frozenset(), frozenset())
    monkeypatch.setattr(iap, "db", db)
    monkeypatch.setattr(iap, "_ready", True)
    monkeypatch.setattr(iap, "_settings", settings)
    monkeypatch.setattr(iap, "_verifiers", {"Production": prod, "Sandbox": sandbox})
    monkeypatch.setenv("APPLE_IAP_ENABLED", "true")
    return SimpleNamespace(user=user, other=other, db=db, prod=prod, sandbox=sandbox)


async def purchase(state, **overrides):
    token = await iap._account_token(state.user)
    values = dict(transactionId="2000001234567890", bundleId="com.pytech.bill4pe",
        productId="com.pytech.bill4pe.credits.100", purchaseDate=1700000000000, quantity=1,
        type=Type.CONSUMABLE, inAppOwnershipType=InAppOwnershipType.PURCHASED,
        appAccountToken=token, environment=Environment.PRODUCTION)
    values.update(overrides)
    transaction = JWSTransactionDecodedPayload(**values)
    signed = "mock-official-verifier-boundary-" + uuid.uuid4().hex
    verifier = state.sandbox if transaction.environment == Environment.SANDBOX else state.prod
    verifier.transactions[signed] = transaction
    return signed, transaction


async def refund(state, transaction):
    values = dict(transactionId=transaction.transactionId, bundleId=transaction.bundleId,
        productId=transaction.productId, purchaseDate=transaction.purchaseDate, quantity=1,
        type=Type.CONSUMABLE, inAppOwnershipType=InAppOwnershipType.PURCHASED,
        appAccountToken=transaction.appAccountToken, environment=transaction.environment, revocationDate=1700001000000)
    signed, revoked = await purchase(state, **values)
    payload = "mock-notification-" + uuid.uuid4().hex
    notification = SimpleNamespace(notificationType="REFUND", notificationUUID=str(uuid.uuid4()),
        data=SimpleNamespace(signedTransactionInfo=signed))
    state.prod.notifications[payload] = notification
    return payload


@pytest.mark.asyncio
async def test_catalog_persists_stable_account_token_and_no_hardcoded_price(state):
    first = await iap.catalog(state.user)
    second = await iap.catalog(state.user)
    assert uuid.UUID(first["app_account_token"])
    assert first["app_account_token"] == second["app_account_token"]
    assert first["enabled"] is True
    assert first["products"][0]["credits"] == 100
    assert all("price" not in p for p in first["products"])


@pytest.mark.asyncio
async def test_unready_or_disabled_catalog_never_enables_purchase(state, monkeypatch):
    monkeypatch.setattr(iap, "_ready", False)
    data = await iap.catalog(state.user)
    assert data["enabled"] is False and data["products"] == []
    with pytest.raises(iap.AppleIAPError) as exc:
        await iap.credit_transaction(state.user, "anything")
    assert exc.value.status_code == 503
    assert (await state.db.users.find_one({"id": state.user["id"]}))["wallet_balance"] == 7.5


@pytest.mark.asyncio
async def test_credit_once_under_concurrent_delivery_and_retry(state):
    signed, _ = await purchase(state)
    results = await asyncio.gather(*(iap.credit_transaction(state.user, signed) for _ in range(25)))
    assert sum(r["credited"] for r in results) == 1
    assert all(r["balance"] == 107.5 for r in results)
    assert len(state.db.wallet_txns.docs) == 1
    assert len(state.db.apple_iap_transactions.docs) == 1


@pytest.mark.asyncio
async def test_retry_after_crash_between_balance_and_audit_never_double_credits(state):
    signed, _ = await purchase(state)
    state.db.apple_iap_transactions.fail_next_update = True
    with pytest.raises(RuntimeError):
        await iap.credit_transaction(state.user, signed)
    retry = await iap.credit_transaction(state.user, signed)
    assert retry["balance"] == 107.5 and retry["credited"] is False
    assert len(state.db.wallet_txns.docs) == 1


@pytest.mark.asyncio
async def test_wrong_account_cannot_claim_valid_signed_purchase(state):
    signed, _ = await purchase(state)
    with pytest.raises(iap.AppleIAPError) as exc:
        await iap.credit_transaction(state.other, signed)
    assert exc.value.status_code == 403
    assert state.db.apple_iap_transactions.docs == []
    assert (await state.db.users.find_one({"id": state.other["id"]}))["wallet_balance"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"bundleId": "com.another.app"}, {"productId": "unknown.product"},
    {"appAccountToken": None}, {"type": Type.NON_CONSUMABLE},
    {"inAppOwnershipType": InAppOwnershipType.FAMILY_SHARED}, {"quantity": 2},
    {"transactionId": None}, {"purchaseDate": None},
])
async def test_rejects_wrong_app_product_type_owner_quantity_and_revocation(state, overrides):
    signed, _ = await purchase(state, **overrides)
    with pytest.raises(iap.AppleIAPError):
        await iap.credit_transaction(state.user, signed)
    assert state.db.apple_iap_transactions.docs == []
    assert (await state.db.users.find_one({"id": state.user["id"]}))["wallet_balance"] == 7.5


@pytest.mark.asyncio
async def test_sandbox_refused_for_normal_customer_and_allowed_only_explicit_user(state, monkeypatch):
    signed, _ = await purchase(state, environment=Environment.SANDBOX)
    with pytest.raises(iap.AppleIAPError):
        await iap.credit_transaction(state.user, signed)
    assert state.sandbox.calls == 0
    old = iap._settings
    monkeypatch.setattr(iap, "_settings", iap.Settings(old.bundle_id, old.app_apple_id, old.products,
        frozenset([state.user["id"]]), frozenset()))
    result = await iap.credit_transaction(state.user, signed)
    assert result["credited"] is True and result["balance"] == 107.5


@pytest.mark.asyncio
async def test_corporate_or_inactive_users_cannot_buy_personal_credits(state):
    signed, _ = await purchase(state)
    for patch in [{"user_type": "corporate", "company_id": "company"}, {"is_active": False}]:
        with pytest.raises(iap.AppleIAPError) as exc:
            await iap.credit_transaction({**state.user, **patch}, signed)
        assert exc.value.status_code == 403
    assert state.db.apple_iap_transactions.docs == []


@pytest.mark.asyncio
async def test_same_transaction_keeps_original_credits_after_product_config_change(state, monkeypatch):
    signed, _ = await purchase(state)
    await iap.credit_transaction(state.user, signed)
    old = iap._settings
    products = ({"product_id": "com.pytech.bill4pe.credits.100", "credits": 999, "label": "Changed pack"},)
    monkeypatch.setattr(iap, "_settings", iap.Settings(old.bundle_id, old.app_apple_id, products, frozenset(), frozenset()))
    retry = await iap.credit_transaction(state.user, signed)
    assert retry["credits"] == 100 and retry["balance"] == 107.5 and retry["credited"] is False


@pytest.mark.asyncio
async def test_full_refund_reverses_once_and_original_purchase_cannot_recredit(state):
    signed, transaction = await purchase(state)
    await iap.credit_transaction(state.user, signed)
    payload = await refund(state, transaction)
    results = await asyncio.gather(*(iap.process_notification(payload) for _ in range(20)))
    assert sum(r["changed"] for r in results) == 1
    assert (await state.db.users.find_one({"id": state.user["id"]}))["wallet_balance"] == 7.5
    ack = await iap.credit_transaction(state.user, signed)
    assert ack["status"] == "revoked" and ack["acknowledged"] is True
    assert ack["credits"] == 0 and ack["credited"] is False
    assert len(state.db.wallet_txns.docs) == 2


@pytest.mark.asyncio
async def test_refund_before_delivery_prevents_credit(state):
    signed, transaction = await purchase(state)
    payload = await refund(state, transaction)
    await iap.process_notification(payload)
    ack = await iap.credit_transaction(state.user, signed)
    assert ack["status"] == "revoked" and ack["acknowledged"] is True
    assert (await state.db.users.find_one({"id": state.user["id"]}))["wallet_balance"] == 7.5
    assert len(state.db.wallet_txns.docs) == 0


@pytest.mark.asyncio
async def test_refund_racing_delivery_leaves_original_balance(state):
    signed, transaction = await purchase(state)
    payload = await refund(state, transaction)
    results = await asyncio.gather(iap.credit_transaction(state.user, signed),
        iap.process_notification(payload), return_exceptions=True)
    assert not any(isinstance(x, Exception) and not isinstance(x, iap.AppleIAPError) for x in results)
    assert (await state.db.users.find_one({"id": state.user["id"]}))["wallet_balance"] == 7.5


@pytest.mark.asyncio
async def test_real_official_verifier_rejects_fabricated_signed_transaction(state, monkeypatch):
    real = SignedDataVerifier([], True, Environment.PRODUCTION, "com.pytech.bill4pe", 6811051434)
    monkeypatch.setattr(iap, "_verifiers", {"Production": real})
    with pytest.raises(iap.AppleIAPError):
        await iap.credit_transaction(state.user, "eyJhbGciOiJFUzI1NiJ9.e30.Zm9yZ2Vk")
    assert state.db.apple_iap_transactions.docs == []


@pytest.mark.asyncio
async def test_index_failure_keeps_catalog_disabled(state, monkeypatch):
    settings = iap._settings
    monkeypatch.setattr(iap, "_load_settings", lambda: settings)
    monkeypatch.setattr(iap, "_load_root_certificates", lambda: [])
    state.db.users.fail_index = True
    with pytest.raises(RuntimeError):
        await iap.initialize()
    assert (await iap.catalog(state.user))["enabled"] is False


@pytest.mark.parametrize("products", ["[]", '[{"product_id":"x", "credits":true}]', '[{"product_id":"x", "credits":-1}]'])
def test_invalid_product_configuration_refused(monkeypatch, products):
    monkeypatch.setenv("APPLE_IAP_PRODUCTS_JSON", products)
    with pytest.raises(ValueError):
        iap._load_settings()


@pytest.mark.asyncio
async def test_http_contract_requires_login_and_does_not_trust_client_credit_amount(state):
    from routers.apple_iap import router
    from core.security import get_current_user
    app = FastAPI()
    app.include_router(router, prefix="/api")
    signed, _ = await purchase(state)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        unauthorized = await client.get("/api/apple-iap/catalog")
        assert unauthorized.status_code == 401
        app.dependency_overrides[get_current_user] = lambda: state.user
        catalog = await client.get("/api/apple-iap/catalog")
        assert catalog.json()["enabled"] is True
        response = await client.post("/api/apple-iap/transactions", json={
            "signed_transaction_info": signed, "credits": 1000000, "user_id": state.other["id"],
        })
        assert response.status_code == 200
        assert response.json()["credits"] == 100
        assert response.json()["balance"] == 107.5


@pytest.mark.asyncio
async def test_refund_of_spent_pack_records_debt_without_external_charge(state):
    signed, transaction = await purchase(state)
    await iap.credit_transaction(state.user, signed)
    await state.db.users.update_one({"id": state.user["id"]}, {"$inc": {"wallet_balance": -100}})
    payload = await refund(state, transaction)
    await iap.process_notification(payload)
    assert (await state.db.users.find_one({"id": state.user["id"]}))["wallet_balance"] == -92.5


@pytest.mark.asyncio
async def test_partial_refund_is_not_silently_treated_as_full_refund(state):
    signed, transaction = await purchase(state)
    await iap.credit_transaction(state.user, signed)
    payload = await refund(state, transaction)
    nested_signed = state.prod.notifications[payload].data.signedTransactionInfo
    state.prod.transactions[nested_signed].revocationPercentage = 50000
    with pytest.raises(iap.AppleIAPError) as exc:
        await iap.process_notification(payload)
    assert exc.value.status_code == 503
    assert state.db.apple_iap_notifications.docs[0]["action"] == "requires_reconciliation"
    assert (await state.db.users.find_one({"id": state.user["id"]}))["wallet_balance"] == 107.5


@pytest.mark.asyncio
async def test_signed_storekit_revocation_commits_reversal_before_terminal_ack(state):
    signed, transaction = await purchase(state)
    await iap.credit_transaction(state.user, signed)
    revoked_signed, _ = await purchase(state, revocationDate=1700000010000)
    ack = await iap.credit_transaction(state.user, revoked_signed)
    assert ack == {"status": "revoked", "acknowledged": True, "credited": False,
        "transaction_id": transaction.transactionId, "credits": 0, "balance": 7.5}
    retry = await iap.credit_transaction(state.user, revoked_signed)
    assert retry == ack
    assert state.db.apple_iap_transactions.docs[0]["status"] == "revoked"
    assert len(state.db.wallet_txns.docs) == 2


@pytest.mark.asyncio
async def test_wrong_account_revoked_jws_never_receives_terminal_ack(state):
    signed, _ = await purchase(state, revocationDate=1700000010000)
    with pytest.raises(iap.AppleIAPError) as exc:
        await iap.credit_transaction(state.other, signed)
    assert exc.value.status_code == 403
    assert state.db.apple_iap_transactions.docs == []


@pytest.mark.asyncio
async def test_failure_recording_revocation_never_returns_acknowledgement(state):
    signed, _ = await purchase(state, revocationDate=1700000010000)
    state.db.apple_iap_transactions.fail_next_update = True
    with pytest.raises(RuntimeError):
        await iap.credit_transaction(state.user, signed)
    ack = await iap.credit_transaction(state.user, signed)
    assert ack["status"] == "revoked" and ack["acknowledged"] is True
    assert ack["balance"] == 7.5


@pytest.mark.asyncio
async def test_refund_reversed_event_requires_audited_reconciliation_instead_of_ignore(state):
    signed, transaction = await purchase(state)
    await iap.credit_transaction(state.user, signed)
    payload = await refund(state, transaction)
    await iap.process_notification(payload)
    reversed_payload = "mock-refund-reversed-" + uuid.uuid4().hex
    state.prod.notifications[reversed_payload] = SimpleNamespace(
        notificationType="REFUND_REVERSED", notificationUUID=str(uuid.uuid4()),
        data=SimpleNamespace(signedTransactionInfo=signed),
    )
    with pytest.raises(iap.AppleIAPError) as exc:
        await iap.process_notification(reversed_payload)
    assert exc.value.status_code == 503
    assert any(event["type"] == "REFUND_REVERSED" and event["action"] == "requires_reconciliation"
        for event in state.db.apple_iap_notifications.docs)
    assert (await state.db.users.find_one({"id": state.user["id"]}))["wallet_balance"] == 7.5


@pytest.mark.asyncio
async def test_account_switch_replay_is_refused_then_owner_is_credited_exactly_once(state):
    """StoreKit can replay account A's unfinished consumable while B is signed in.

    B must be refused without a claim; A then receives exactly one +100 credit,
    and every later retry (including B again) changes nothing.
    """
    signed, _ = await purchase(state)
    with pytest.raises(iap.AppleIAPError) as exc:
        await iap.credit_transaction(state.other, signed)
    assert exc.value.status_code == 403
    assert state.db.apple_iap_transactions.docs == []
    first = await iap.credit_transaction(state.user, signed)
    assert first["credited"] is True and first["credits"] == 100 and first["balance"] == 107.5
    retry = await iap.credit_transaction(state.user, signed)
    assert retry["credited"] is False and retry["balance"] == 107.5
    with pytest.raises(iap.AppleIAPError) as again:
        await iap.credit_transaction(state.other, signed)
    assert again.value.status_code == 403
    assert len(state.db.apple_iap_transactions.docs) == 1
    assert [d["amount"] for d in state.db.wallet_txns.docs] == [100]
    assert (await state.db.users.find_one({"id": state.other["id"]}))["wallet_balance"] == 0
