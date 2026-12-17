"""Verify StoreKit 2 purchases with Apple's official verifier, then credit once.

The product's configured service credits are not its App Store price. Prices are
always provided by StoreKit. A service credit is an internal INR fee unit and is
not withdrawable money. Never accept a credit amount or user id from the client.

Credit/refund markers and the balance live in the SAME MongoDB user document.
The conditional single-document writes therefore remain atomic on standalone
MongoDB as well as replica sets, including crashes before the audit write.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.db import db
from core.security import now_iso

logger = logging.getLogger(__name__)

DEFAULT_PRODUCTS = [
    {"product_id": "com.pytech.bill4pe.credits.100", "credits": 100, "label": "100 service credits"},
    {"product_id": "com.pytech.bill4pe.credits.250", "credits": 250, "label": "250 service credits"},
    {"product_id": "com.pytech.bill4pe.credits.500", "credits": 500, "label": "500 service credits"},
]
UNAVAILABLE = "Apple purchases are temporarily unavailable. Please try again later."
_settings = None
_verifiers = {}
_ready = False


class AppleIAPError(Exception):
    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


@dataclass(frozen=True)
class Settings:
    bundle_id: str
    app_apple_id: int
    products: tuple
    sandbox_user_ids: frozenset
    sandbox_emails: frozenset


def _enum_value(value):
    return getattr(value, "value", value)


def _csv(name):
    return frozenset(x.strip() for x in os.getenv(name, "").split(",") if x.strip())


def configured_enabled():
    return os.getenv("APPLE_IAP_ENABLED", "false").strip().lower() == "true"


def _load_settings():
    bundle_id = os.getenv("APPLE_IAP_BUNDLE_ID", "com.pytech.bill4pe").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,199}", bundle_id):
        raise ValueError("APPLE_IAP_BUNDLE_ID must be the app's bundle identifier")
    app_apple_id = int(os.getenv("APPLE_IAP_APPLE_ID", "6811051434"))
    if app_apple_id <= 0:
        raise ValueError("APPLE_IAP_APPLE_ID must be a positive App Store app id")
    products = json.loads(os.getenv("APPLE_IAP_PRODUCTS_JSON", json.dumps(DEFAULT_PRODUCTS)))
    if not isinstance(products, list) or not 1 <= len(products) <= 50:
        raise ValueError("APPLE_IAP_PRODUCTS_JSON must be a non-empty product list")
    clean = []
    seen = set()
    for item in products:
        if not isinstance(item, dict):
            raise ValueError("Invalid Apple product configuration")
        pid = item.get("product_id", "")
        credits = item.get("credits")
        if not isinstance(pid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,199}", pid) or pid in seen:
            raise ValueError("Apple product ids must be unique non-empty identifiers")
        if isinstance(credits, bool) or not isinstance(credits, int) or not 1 <= credits <= 100000:
            raise ValueError("Apple credits must be positive integer service units")
        label = item.get("label") or f"{credits} service credits"
        if not isinstance(label, str) or len(label) > 120:
            raise ValueError("Invalid Apple product label")
        clean.append({"product_id": pid, "credits": credits, "label": label})
        seen.add(pid)
    return Settings(
        bundle_id, app_apple_id, tuple(clean), _csv("APPLE_IAP_SANDBOX_USER_IDS"),
        frozenset(x.lower() for x in _csv("APPLE_IAP_SANDBOX_EMAILS")),
    )


def _load_root_certificates():
    paths = _csv("APPLE_IAP_ROOT_CERT_FILES")
    if not paths:
        raise ValueError("APPLE_IAP_ROOT_CERT_FILES must name the Apple PKI root certificate files")
    roots = []
    for path in paths:
        raw = Path(path).read_bytes()
        cert = x509.load_pem_x509_certificate(raw) if b"BEGIN CERTIFICATE" in raw else x509.load_der_x509_certificate(raw)
        if not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
            raise ValueError("An Apple trust root must be a CA certificate")
        roots.append(cert.public_bytes(Encoding.DER))
    return roots


async def initialize():
    """Initialize fail-closed; an unready catalog never advertises purchases."""
    global _settings, _verifiers, _ready
    _ready, _settings, _verifiers = False, None, {}
    if not configured_enabled():
        return
    settings = _load_settings()
    roots = _load_root_certificates()
    # Import is deliberately lazy so an unconfigured deployment can still start.
    from appstoreserverlibrary.models.Environment import Environment
    from appstoreserverlibrary.signed_data_verifier import SignedDataVerifier
    verifiers = {
        "Production": SignedDataVerifier(roots, True, Environment.PRODUCTION, settings.bundle_id, settings.app_apple_id),
    }
    if settings.sandbox_user_ids or settings.sandbox_emails:
        verifiers["Sandbox"] = SignedDataVerifier(roots, True, Environment.SANDBOX, settings.bundle_id, None)
    # Failure here leaves _ready=False; no credits can be granted without the
    # unique account-token index required by purchase/notification ownership.
    await db.users.create_index("apple_app_account_token", unique=True, sparse=True, name="apple_app_account_token_unique")
    await db.apple_iap_transactions.create_index([("user_id", 1), ("created_at", -1)], name="apple_iap_user_history")
    await db.apple_iap_notifications.create_index("created_at", name="apple_iap_notification_history")
    _settings, _verifiers, _ready = settings, verifiers, True
    logger.info("Apple IAP verifier initialized for bundle %s (production; sandbox restricted=%s)", settings.bundle_id, "Sandbox" in verifiers)


def _require_ready():
    if not _ready or not configured_enabled() or _settings is None:
        raise AppleIAPError(503, UNAVAILABLE)


def _sandbox_allowed(user):
    # A minimal deleted-account tombstone must still reconcile signed refunds
    # for purchases that were eligible for sandbox review before deletion.
    if user.get("is_deleted") and user.get("apple_iap_sandbox_allowed") is True:
        return True
    return bool(_settings and (
        str(user.get("id")) in _settings.sandbox_user_ids or
        str(user.get("email", "")).lower() in _settings.sandbox_emails
    ))


async def _account_token(user):
    if not user.get("id"):
        raise AppleIAPError(401, "Sign in to continue.")
    existing = await db.users.find_one({"id": user["id"]}, {"apple_app_account_token": 1})
    if existing is None:
        raise AppleIAPError(401, "Sign in to continue.")
    if existing.get("apple_app_account_token"):
        try:
            return str(uuid.UUID(existing["apple_app_account_token"]))
        except (ValueError, TypeError, AttributeError):
            raise AppleIAPError(503, UNAVAILABLE)
    bundle = _settings.bundle_id if _settings else os.getenv("APPLE_IAP_BUNDLE_ID", "com.pytech.bill4pe")
    token = str(uuid.uuid5(uuid.NAMESPACE_URL, f"bill4pe:apple:{bundle}:{user['id']}"))
    await db.users.update_one(
        {"id": user["id"], "apple_app_account_token": {"$exists": False}},
        {"$set": {"apple_app_account_token": token}},
    )
    fresh = await db.users.find_one({"id": user["id"]}, {"apple_app_account_token": 1})
    if not fresh or not fresh.get("apple_app_account_token"):
        raise AppleIAPError(503, UNAVAILABLE)
    return str(uuid.UUID(fresh["apple_app_account_token"]))


async def catalog(user):
    personal = user.get("user_type", "individual") == "individual" and not user.get("company_id")
    token = await _account_token(user)
    enabled = bool(personal and user.get("is_active", True) and _ready and configured_enabled())
    result = {
        "enabled": enabled, "app_account_token": token,
        "products": [dict(p) for p in _settings.products] if enabled else [],
        "credit_unit": "INR service credit", "balance": round(float(user.get("wallet_balance", 0)), 2),
        "credits_expire": False, "cash_withdrawable": False,
    }
    if not enabled:
        result["unavailable_reason"] = UNAVAILABLE if personal else "Your organization manages access to Bill4Pe."
    return result


async def _verified(signed_data, method, allowed_environments):
    """Never decode a JWS without Apple's certificate/signature verification."""
    _require_ready()
    from appstoreserverlibrary.signed_data_verifier import VerificationException, VerificationStatus
    transient = False
    for environment in allowed_environments:
        verifier = _verifiers.get(environment)
        if verifier is None:
            continue
        try:
            decoded = await asyncio.to_thread(getattr(verifier, method), signed_data)
            return decoded, environment
        except VerificationException as exc:
            logger.warning("APPLE_IAP_DEBUG environment=%s status=%s", environment, exc.status)
            transient = transient or exc.status == VerificationStatus.RETRYABLE_VERIFICATION_FAILURE
        except Exception:
            # Unexpected certificate/network/library failures must never grant
            # credits, and do not expose signed payloads or provider internals.
            logger.exception("Apple signed-data verification could not complete")
            transient = True
    if transient:
        raise AppleIAPError(503, "Apple purchase verification could not complete. Please retry; do not buy again.")
    raise AppleIAPError(422, "This Apple purchase could not be verified.")


def _validated_transaction(decoded, environment, expected_token=None, allow_revoked=False):
    if decoded.bundleId != _settings.bundle_id or _enum_value(decoded.environment) != environment:
        raise AppleIAPError(422, "This purchase is for a different app or environment.")
    products = {p["product_id"]: p for p in _settings.products}
    if not isinstance(decoded.productId, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,199}", decoded.productId):
        raise AppleIAPError(422, "This purchase has no valid product identifier.")
    if decoded.productId not in products and not allow_revoked:
        raise AppleIAPError(422, "This Apple product is not available in Bill4Pe.")
    if _enum_value(decoded.type) != "Consumable" or _enum_value(decoded.inAppOwnershipType) != "PURCHASED":
        raise AppleIAPError(422, "This purchase is not an eligible service-credit purchase.")
    try:
        account_token = str(uuid.UUID(decoded.appAccountToken))
    except (ValueError, TypeError, AttributeError):
        raise AppleIAPError(422, "This purchase is missing its Bill4Pe account token.")
    if expected_token is not None and account_token != expected_token:
        raise AppleIAPError(403, "This purchase belongs to a different Bill4Pe account.")
    revoked = decoded.revocationDate is not None or decoded.revocationReason is not None
    if revoked and not allow_revoked:
        raise AppleIAPError(409, "This purchase has been refunded or revoked.")
    # Each app purchase buys one pack. Any unsupported quantity is refused
    # instead of silently crediting an inconsistent number of units.
    if decoded.quantity != 1:
        raise AppleIAPError(422, "This purchase has an unsupported quantity.")
    transaction_id = decoded.transactionId
    if not isinstance(transaction_id, str) or not 1 <= len(transaction_id) <= 128:
        raise AppleIAPError(422, "This purchase has no valid transaction identifier.")
    if not isinstance(decoded.purchaseDate, int) or decoded.purchaseDate <= 0:
        raise AppleIAPError(422, "This purchase has no valid purchase date.")
    key = hashlib.sha256(f"{_settings.bundle_id}|{environment}|{transaction_id}".encode()).hexdigest()
    return {
        "_id": key, "transaction_id": transaction_id, "environment": environment,
        # A refund for a retired product still reverses the amount frozen in its
        # ledger. If never delivered, a zero-credit revocation tombstone safely
        # prevents later delivery when an old product is reintroduced.
        "product_id": decoded.productId, "credits": products.get(decoded.productId, {}).get("credits", 0),
        "app_account_token": account_token, "purchase_date": decoded.purchaseDate,
        "created_at": now_iso(), "status": "pending", "revoked": revoked, "bundle_id": _settings.bundle_id,
    }


async def _claim_transaction(record, user):
    record = {**record, "user_id": user["id"]}
    existing = await db.apple_iap_transactions.find_one({"_id": record["_id"]})
    if existing is None:
        if not record["revoked"] and record["credits"] <= 0:
            raise AppleIAPError(422, "This Apple product is not available in Bill4Pe.")
        try:
            await db.apple_iap_transactions.insert_one(record)
            return record
        except DuplicateKeyError:
            existing = await db.apple_iap_transactions.find_one({"_id": record["_id"]})
    if (not existing or existing.get("user_id") != user["id"] or
            existing.get("app_account_token") != record["app_account_token"] or
            existing.get("product_id") != record["product_id"]):
        raise AppleIAPError(409, "This Apple transaction is already associated with another account or product.")
    # Retain the original credit amount if a product mapping is edited later.
    return existing


async def _audit_once(collection, key, document):
    try:
        await collection.update_one({"_id": key}, {"$setOnInsert": document}, upsert=True)
    except DuplicateKeyError:
        # Concurrent retries may race the insert half of an upsert. Financial
        # state was already committed atomically; the identical audit key wins.
        return


async def _require_full_refund(decoded, record, event_id, kind):
    if getattr(decoded, "revocationPercentage", None) not in (None, 100000):
        logger.error("Apple IAP partial refund requires reconciliation: transaction %s", record["transaction_id"])
        await _audit_once(db.apple_iap_notifications, event_id,
            {"created_at": now_iso(), "type": kind, "transaction_id": record["transaction_id"],
                "environment": record["environment"], "action": "requires_reconciliation",
                "revocation_percentage": decoded.revocationPercentage},
        )
        raise AppleIAPError(503, "Partial Apple refund requires reconciliation.")


async def _apply_revocation(user, record, event_id):
    """The common atomic path for a signed JWS or a signed V2 refund event."""
    key = record["_id"]
    credit_path, refund_path = f"apple_iap_credits.{key}", f"apple_iap_refunds.{key}"
    credited = {"$ne": [{"$ifNull": [f"${credit_path}", None]}, None]}
    changed = await db.users.find_one_and_update(
        {"id": user["id"], refund_path: {"$exists": False}},
        [{"$set": {
            "wallet_balance": {"$subtract": [{"$ifNull": ["$wallet_balance", 0]}, {"$cond": [credited, record["credits"], 0]}]},
            refund_path: {"credits": record["credits"], "revoked_at": now_iso(), "notification_id": event_id},
        }}],
        return_document=ReturnDocument.AFTER,
    )
    fresh = changed or await db.users.find_one({"id": user["id"]})
    if not fresh or key not in fresh.get("apple_iap_refunds", {}):
        raise AppleIAPError(503, "Apple revocation could not be recorded. Please retry.")
    await db.apple_iap_transactions.update_one(
        {"_id": key}, {"$set": {"status": "revoked", "revoked": True, "revoked_at": now_iso(), "revocation_source": event_id}},
    )
    if key in fresh.get("apple_iap_credits", {}):
        await _audit_once(db.wallet_txns, f"apple_iap_refund:{key}",
            {"id": f"apple_iap_refund:{key}", "user_id": user["id"],
                "type": "debit", "amount": record["credits"], "reason": "Apple refund — service credits reversed",
                "source": "apple_iap", "transaction_id": record["transaction_id"], "created_at": now_iso()},
        )
    return fresh, changed is not None


async def _revocation_ack(user, record):
    fresh, _ = await _apply_revocation(user, record, f"storekit:{record['_id']}")
    return {"status": "revoked", "acknowledged": True, "credited": False,
        "transaction_id": record["transaction_id"], "credits": 0,
        "balance": round(float(fresh.get("wallet_balance", 0)), 2)}


async def credit_transaction(user, signed_transaction_info):
    _require_ready()
    if user.get("user_type", "individual") != "individual" or user.get("company_id"):
        raise AppleIAPError(403, "Your organization manages access to Bill4Pe.")
    if user.get("is_active", True) is False:
        raise AppleIAPError(403, "This account is inactive.")
    token = await _account_token(user)
    environments = ["Production"] + (["Sandbox"] if _sandbox_allowed(user) else [])
    decoded, environment = await _verified(signed_transaction_info, "verify_and_decode_signed_transaction", environments)
    record = _validated_transaction(decoded, environment, token, allow_revoked=True)
    is_revoked = record["revoked"]
    if is_revoked:
        await _require_full_refund(decoded, record, f"storekit:{record['_id']}", "STOREKIT_REVOCATION")
    record = await _claim_transaction(record, user)
    if is_revoked or record.get("status") == "revoked":
        return await _revocation_ack(user, record)
    key = record["_id"]
    credit_path, refund_path = f"apple_iap_credits.{key}", f"apple_iap_refunds.{key}"
    marker = {"credits": record["credits"], "product_id": record["product_id"], "credited_at": now_iso()}
    # The replay marker AND money change are one conditional atomic write.
    credited_user = await db.users.find_one_and_update(
        {"id": user["id"], credit_path: {"$exists": False}, refund_path: {"$exists": False}},
        {"$inc": {"wallet_balance": record["credits"]}, "$set": {credit_path: marker}},
        return_document=ReturnDocument.AFTER,
    )
    fresh = credited_user or await db.users.find_one({"id": user["id"]})
    if not fresh:
        raise AppleIAPError(401, "This Bill4Pe account is no longer available.")
    if key in fresh.get("apple_iap_refunds", {}):
        return await _revocation_ack(user, record)
    if key not in fresh.get("apple_iap_credits", {}):
        raise AppleIAPError(503, "Your purchase is verified but credits are pending. Please retry; do not buy again.")
    await db.apple_iap_transactions.update_one(
        {"_id": key, "status": {"$ne": "revoked"}},
        {"$set": {"status": "credited", "credited_at": fresh["apple_iap_credits"][key]["credited_at"]}},
    )
    await _audit_once(db.wallet_txns, f"apple_iap_credit:{key}",
        {"id": f"apple_iap_credit:{key}", "user_id": user["id"],
            "type": "credit", "amount": record["credits"], "reason": "Apple purchase — service credits",
            "source": "apple_iap", "transaction_id": record["transaction_id"],
            "created_at": fresh["apple_iap_credits"][key]["credited_at"]},
    )
    return {
        "balance": round(float(fresh.get("wallet_balance", 0)), 2),
        "transaction_id": record["transaction_id"], "credits": record["credits"],
        "credited": credited_user is not None,
    }


async def process_notification(signed_payload):
    """Handle full REFUND/REVOKE notifications without trusting unsigned input.

    A refund can arrive before delivery, during delivery, or more than once.
    The atomic pipeline creates a revocation tombstone and only subtracts a
    previously credited pack once. A spent pack may leave negative service
    credit; this never initiates an external charge.
    """
    _require_ready()
    environments = ["Production"] + (["Sandbox"] if "Sandbox" in _verifiers else [])
    notification, environment = await _verified(signed_payload, "verify_and_decode_notification", environments)
    kind = _enum_value(notification.notificationType)
    event_id = notification.notificationUUID
    if not isinstance(event_id, str) or not 1 <= len(event_id) <= 128:
        raise AppleIAPError(422, "Invalid Apple notification identifier.")
    data = notification.data
    if kind == "TEST":
        return {"received": True, "action": "test"}
    if kind not in ("REFUND", "REVOKE", "REFUND_REVERSED"):
        # No other notification grants credits. Delivery is bound to a signed-in
        # user's transaction endpoint, not a client-provided notification body.
        return {"received": True, "action": "ignored"}
    if data is None or not data.signedTransactionInfo:
        raise AppleIAPError(422, "Apple refund notification is missing its transaction.")
    decoded, _ = await _verified(data.signedTransactionInfo, "verify_and_decode_signed_transaction", [environment])
    record = _validated_transaction(decoded, environment, allow_revoked=True)
    if kind != "REFUND_REVERSED" and not record["revoked"]:
        raise AppleIAPError(422, "Apple refund notification has no revocation information.")
    user = await db.users.find_one({"apple_app_account_token": record["app_account_token"]})
    if user is None:
        # Deleting an account never recreates a wallet through a notification.
        await _audit_once(db.apple_iap_notifications, event_id,
            {"created_at": now_iso(), "type": kind,
                "transaction_id": record["transaction_id"], "action": "account_missing"},
        )
        return {"received": True, "action": "account_missing"}
    if environment == "Sandbox" and not _sandbox_allowed(user):
        raise AppleIAPError(403, "Sandbox purchases are restricted to approved test accounts.")
    if kind == "REFUND_REVERSED":
        # A refund reversal needs ordered reconciliation with prior refunds and
        # any spent balance. Never silently ignore the money or blindly recredit
        # repeated/out-of-order events. Preserve it and request operator retry.
        await _audit_once(db.apple_iap_notifications, event_id,
            {"created_at": now_iso(), "type": kind, "transaction_id": record["transaction_id"],
                "environment": environment, "user_id": user["id"], "action": "requires_reconciliation"},
        )
        logger.error("Apple IAP REFUND_REVERSED requires reconciliation: transaction %s", record["transaction_id"])
        raise AppleIAPError(503, "Apple refund reversal requires reconciliation.")
    await _require_full_refund(decoded, record, event_id, kind)
    record = await _claim_transaction(record, user)
    _, changed = await _apply_revocation(user, record, event_id)
    await _audit_once(db.apple_iap_notifications, event_id,
        {"created_at": now_iso(), "type": kind,
            "transaction_id": record["transaction_id"], "action": "revoked"},
    )
    return {"received": True, "action": "revoked", "changed": changed}
