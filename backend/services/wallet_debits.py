"""Crash-safe bill-fee debits without requiring a MongoDB replica set.

The wallet document is the source of truth: its balance decrement and immutable
operation marker are a single conditional MongoDB write. Ledger/history rows are
repairable projections, never the claim that authorizes a second debit.
"""
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import uuid

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.db import db
from core.security import now_iso

LEDGER_TYPE = "bill4pe_service_fee"


def money_paise(value) -> int:
    amount = Decimal(str(value or 0)) * 100
    if not amount.is_finite():
        raise ValueError("Invalid wallet amount")
    return int(amount.to_integral_value(rounding=ROUND_HALF_UP))


def _identity(collection: str, wallet_id: str, operation_key: str) -> tuple[str, str]:
    identity = f"bill4pe-wallet-fee:{collection}:{wallet_id}:{operation_key}"
    return sha256(identity.encode()).hexdigest(), str(uuid.uuid5(uuid.NAMESPACE_URL, identity))


def _same_scope(record, user_id, company_id):
    return record.get("user_id") == user_id and (record.get("company_id") or None) == company_id


async def _repair_audit(database, marker):
    ledger = {
        "ledger_id": marker["ledger_id"], "transaction_id": marker["transaction_id"],
        "operation_key": marker["operation_key"], "type": LEDGER_TYPE,
        "amount_paise": -marker["fee_paise"], "user_id": marker["user_id"],
        "created_at": marker["created_at"],
    }
    if marker.get("company_id"):
        ledger["company_id"] = marker["company_id"]
    for field in ("balance_before_paise", "balance_after_paise", "fee_percent"):
        if field in marker:
            ledger[field] = marker[field]
    existing = await database.wallet_ledger.find_one({
        "transaction_id": marker["transaction_id"], "type": LEDGER_TYPE,
    })
    if existing and (not _same_scope(existing, marker["user_id"], marker.get("company_id"))
                     or int(existing.get("amount_paise", 0)) != -marker["fee_paise"]):
        raise ValueError("Conflicting wallet fee audit record")
    try:
        if not existing:
            await database.wallet_ledger.update_one(
                {"_id": f"wallet-fee:{marker['ledger_id']}"}, {"$setOnInsert": ledger}, upsert=True,
            )
    except DuplicateKeyError:
        # Historical rows have a random _id. Their unique transaction/type index
        # may win a migration/retry, but no balance mutation is rolled back.
        existing = await database.wallet_ledger.find_one({
            "transaction_id": marker["transaction_id"], "type": LEDGER_TYPE,
        })
        if (not existing or not _same_scope(existing, marker["user_id"], marker.get("company_id"))
                or int(existing.get("amount_paise", 0)) != -marker["fee_paise"]):
            raise
    history = {
        "id": marker["ledger_id"], "transaction_id": marker["transaction_id"],
        "operation_key": marker["operation_key"], "user_id": marker["user_id"],
        "type": "debit", "amount": marker["fee_paise"] / 100,
        "reason": marker["reason"], "created_at": marker["created_at"],
    }
    if marker.get("company_id"):
        history["company_id"] = marker["company_id"]
    # Older history rows lack transaction_id. Recognize their exact reason,
    # actor, wallet scope and amount during migration instead of duplicating them.
    historical = None
    if marker.get("legacy_audit"):
        historical = await database.wallet_txns.find_one({
            "user_id": marker["user_id"], "company_id": marker.get("company_id"),
            "type": "debit", "amount": history["amount"], "reason": history["reason"],
        })
    if not historical:
        await database.wallet_txns.update_one(
            {"_id": f"wallet-fee:{marker['ledger_id']}"}, {"$setOnInsert": history}, upsert=True,
        )


async def debit_fee(*, collection: str, wallet_id: str, operation_key: str,
                    transaction_id: str, user_id: str, fee_paise: int,
                    reason: str, company_id: str | None = None,
                    fee_percent=None, database=None) -> dict:
    """Debit once, or return/repair the exact fee committed by an earlier call.

    Markers must not be removed while the corresponding bill can be retried.
    An absent ledger after a process crash never permits a repeat decrement.
    """
    if database is None:
        database = db
    if collection not in ("users", "companies") or not wallet_id or not operation_key:
        raise ValueError("Invalid wallet debit scope")
    if isinstance(fee_paise, bool) or int(fee_paise) != fee_paise or fee_paise < 0:
        raise ValueError("Invalid bill fee")
    fee_paise = int(fee_paise)
    if (collection == "companies") != bool(company_id) or (company_id and company_id != wallet_id):
        raise ValueError("Invalid company wallet scope")
    if collection == "users" and wallet_id != user_id:
        raise ValueError("Personal wallet belongs to another account")
    wallets = database[collection]
    digest, ledger_id = _identity(collection, wallet_id, operation_key)
    marker_path = f"wallet_fee_debits.{digest}"

    wallet = await wallets.find_one({"id": wallet_id})
    if not wallet:
        raise ValueError("Company not found" if company_id else "User not found")
    marker = (wallet.get("wallet_fee_debits") or {}).get(digest)
    status = "already"
    if marker and not _same_scope(marker, user_id, company_id):
        raise ValueError("Wallet debit belongs to another account")

    if not marker:
        # Preserve fees committed by the previous implementation. Their existing
        # ledger is a valid migration checkpoint; never debit those a second time.
        legacy = await database.wallet_ledger.find_one({
            "transaction_id": transaction_id, "type": LEDGER_TYPE,
        })
        if legacy and not _same_scope(legacy, user_id, company_id):
            raise ValueError("Wallet fee belongs to another account")
        marker = {
            "operation_key": operation_key, "transaction_id": transaction_id,
            "ledger_id": (legacy.get("ledger_id") or ledger_id) if legacy else ledger_id,
            "user_id": user_id, "company_id": company_id,
            "fee_paise": abs(int(legacy["amount_paise"])) if legacy else fee_paise,
            "reason": reason, "created_at": legacy.get("created_at", now_iso()) if legacy else now_iso(),
        }
        if fee_percent is not None:
            marker["fee_percent"] = fee_percent
        if legacy:
            marker["legacy_audit"] = True
            for key in ("balance_before_paise", "balance_after_paise"):
                if key in legacy:
                    marker[key] = legacy[key]
            await wallets.update_one(
                {"id": wallet_id, marker_path: {"$exists": False}}, {"$set": {marker_path: marker}},
            )
        else:
            query = {"id": wallet_id, marker_path: {"$exists": False}}
            if fee_paise:
                query["wallet_balance"] = {"$gte": fee_paise / 100}
            # Single-document atomicity is the financial correctness boundary.
            before = await wallets.find_one_and_update(
                query,
                {"$inc": {"wallet_balance": -fee_paise / 100}, "$set": {marker_path: marker}},
                return_document=ReturnDocument.BEFORE,
            )
            if before:
                status = "paid"
                marker["balance_before_paise"] = money_paise(before.get("wallet_balance"))
                marker["balance_after_paise"] = marker["balance_before_paise"] - fee_paise
                # Enrich auditing after the atomic debit. A crash before this
                # enrichment still leaves the immutable fee marker for recovery.
                await wallets.update_one({"id": wallet_id}, {"$set": {
                    f"{marker_path}.balance_before_paise": marker["balance_before_paise"],
                    f"{marker_path}.balance_after_paise": marker["balance_after_paise"],
                }})

        wallet = await wallets.find_one({"id": wallet_id}) or {}
        marker = (wallet.get("wallet_fee_debits") or {}).get(digest)
        if not marker:
            return {"status": "insufficient", "wallet_balance": money_paise(wallet.get("wallet_balance")) / 100,
                    "fee_paise": fee_paise}
        if not _same_scope(marker, user_id, company_id):
            raise ValueError("Wallet debit belongs to another account")

    await _repair_audit(database, marker)
    return {"status": status, "wallet_balance": money_paise(wallet.get("wallet_balance")) / 100,
            "fee_paise": marker["fee_paise"], "fee_percent": marker.get("fee_percent"),
            "ledger_id": marker["ledger_id"]}
