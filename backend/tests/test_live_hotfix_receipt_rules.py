"""Receipt status and UPI receiver rules that ran on production from 9 Dec 2026."""
import os

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_live_hotfix_tests")
os.environ.setdefault("JWT_SECRET", "test-only-live-hotfix-secret-not-for-production")

import pytest

from services.receipt_verify import _classify_status, upi_match


@pytest.mark.parametrize("raw,expected", [
    ("Payment Successful", "success"), ("Completed", "success"), ("Paid", "success"),
    ("Unsuccessful", "failed"), ("Payment unpaid", "failed"), ("Not completed", "failed"),
    ("Transaction failed", "failed"), ("Refunded", "failed"), ("Reversed", "failed"),
    ("Pending", "pending"), ("In progress", "pending"), ("Awaiting bank", "pending"),
    ("Sent, not confirmed", "unknown"), ("Unverified", "unknown"), ("", "unknown"), (None, "unknown"),
    ("Payment wasn’t successful", "failed"),
])
def test_status_words(raw, expected):
    assert _classify_status(raw) == expected


@pytest.mark.parametrize("expected,got,result", [
    ("shop@okaxis", "shop@okaxis", True),
    ("shop@okaxis", "shop@ybl", False),
    ("shop@okaxis", "other@okaxis", False),
    ("rajshop@okaxis", "xxxxshop@okaxis", True),
    ("rajshop@okaxis", "****shop@okaxis", True),
    ("xxxxshop@okaxis", "****shop@okaxis", None),
    ("xxxxabc@okaxis", "****xyz@okaxis", False),
    ("shop@okaxis", "shop", None),
    ("maxshop@okaxis", "max@okaxis", False),
])
def test_upi_receiver(expected, got, result):
    assert upi_match(expected, got) is result
