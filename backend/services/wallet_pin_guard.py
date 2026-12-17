"""Attempt limiting for the 4-digit Wallet PIN.

A 4-digit PIN has only 10,000 values, so every place that checks it must count
failures. Each check first reserves an attempt with one atomic write, which
also refuses while the PIN is locked. Concurrent guesses therefore cannot slip
past the limit by racing a read-then-write counter.
"""
from datetime import datetime, timedelta, timezone

from pymongo import ReturnDocument

MAX_FAILED_ATTEMPTS = 5
LOCK_MINUTES = 15

ATTEMPTS_FIELD = "wallet_pin_failed_attempts"
LOCKED_UNTIL_FIELD = "wallet_pin_locked_until"


class WalletPinLocked(Exception):
    def __init__(self, minutes: int):
        self.minutes = max(1, int(minutes))
        super().__init__(
            f"Too many incorrect Wallet PIN attempts. Try again in {self.minutes} minute(s)."
        )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _minutes_left(locked_until) -> int:
    try:
        until = datetime.fromisoformat(str(locked_until))
    except ValueError:
        return LOCK_MINUTES
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    return int((until - _now()).total_seconds() // 60) + 1


async def reserve_attempt(database, user_id: str) -> None:
    """Count one attempt before the PIN is compared. Raises WalletPinLocked."""
    now = _now().isoformat()
    reserved = await database.users.find_one_and_update(
        {"id": user_id, "$or": [
            {LOCKED_UNTIL_FIELD: {"$exists": False}},
            {LOCKED_UNTIL_FIELD: None},
            {LOCKED_UNTIL_FIELD: {"$lte": now}},
        ]},
        {"$inc": {ATTEMPTS_FIELD: 1}, "$unset": {LOCKED_UNTIL_FIELD: ""}},
        return_document=ReturnDocument.AFTER,
    )
    if reserved is None:
        current = await database.users.find_one({"id": user_id}, {LOCKED_UNTIL_FIELD: 1})
        if current and current.get(LOCKED_UNTIL_FIELD):
            raise WalletPinLocked(_minutes_left(current[LOCKED_UNTIL_FIELD]))
        return  # Missing user: the caller reports that on its own.
    if int(reserved.get(ATTEMPTS_FIELD) or 0) > MAX_FAILED_ATTEMPTS:
        await _lock(database, user_id)
        raise WalletPinLocked(LOCK_MINUTES)


async def record_result(database, user_id: str, ok: bool) -> None:
    """Clear the counter after a correct PIN; lock after the last allowed failure."""
    if ok:
        await database.users.update_one(
            {"id": user_id}, {"$unset": {ATTEMPTS_FIELD: "", LOCKED_UNTIL_FIELD: ""}},
        )
        return
    current = await database.users.find_one({"id": user_id}, {ATTEMPTS_FIELD: 1})
    if current and int(current.get(ATTEMPTS_FIELD) or 0) >= MAX_FAILED_ATTEMPTS:
        await _lock(database, user_id)


async def _lock(database, user_id: str) -> None:
    until = (_now() + timedelta(minutes=LOCK_MINUTES)).isoformat()
    await database.users.update_one(
        {"id": user_id}, {"$set": {LOCKED_UNTIL_FIELD: until, ATTEMPTS_FIELD: 0}},
    )
