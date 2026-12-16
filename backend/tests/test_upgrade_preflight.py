"""Upgrade checks must identify breaking configuration without mutating it."""
import copy
import os

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "upgrade-preflight-tests")
os.environ.setdefault("JWT_SECRET", "upgrade-preflight-test-only-long-secret")

import pytest
from mongomock_motor import AsyncMongoMockClient
from scripts.check_upgrade import environment_problems, inspect_database


def valid_env():
    return {"MONGO_URL": "mongodb://127.0.0.1:27017", "DB_NAME": "existing_database",
            "JWT_SECRET": "existing-unique-long-signing-key-for-test", "APP_ENV": "production",
            "OTP_MODE": "production", "MSG91_AUTH_KEY": "test-only-provider-key",
            "MSG91_OTP_TEMPLATE_ID": "test-only-otp-template"}


def test_existing_env_survives_inspection_and_legacy_support_defaults_on():
    env = valid_env(); before = copy.deepcopy(env)
    assert environment_problems(env) == []
    assert env == before and "LEGACY_API_COMPAT_ENABLED" not in env


@pytest.mark.parametrize("patch", [
    {"DB_NAME": "REPLACE_DATABASE"}, {"JWT_SECRET": "short"},
    {"LEGACY_API_COMPAT_ENABLED": "false"}, {"ALLOW_MOCK_RECHARGE": "true"},
    {"ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP": "true"},
])
def test_preflight_stops_before_incompatible_or_surprising_cutover(patch):
    env = {**valid_env(), **patch}
    assert environment_problems(env)


@pytest.mark.asyncio
async def test_preflight_uses_existing_runtime_sms_key_without_printing_or_overwriting_it():
    database = AsyncMongoMockClient().upgrade_preflight
    await database.users.insert_one({"id": "operator", "is_super_admin": True})
    await database.app_settings.insert_one({"_id": "runtime", "otp_mode": "production", "otp_api_key": "runtime-private-key"})
    env = valid_env(); env.pop("MSG91_AUTH_KEY")
    before = await database.app_settings.find_one({"_id": "runtime"})
    findings = await inspect_database(database, env)
    assert not any(status == "FAIL" for status, _ in findings)
    assert "runtime-private-key" not in repr(findings)
    assert await database.app_settings.find_one({"_id": "runtime"}) == before
    assert set(await database.list_collection_names()) == {"users", "app_settings"}


@pytest.mark.asyncio
async def test_production_demo_mode_blocks_upgrade_without_turning_demo_back_on():
    database = AsyncMongoMockClient().upgrade_preflight
    await database.users.insert_one({"id": "operator", "is_super_admin": True})
    await database.app_settings.insert_one({"_id": "runtime", "otp_mode": "development"})
    findings = await inspect_database(database, valid_env())
    assert any(status == "FAIL" and "OTP" in message for status, message in findings)
    assert (await database.app_settings.find_one({"_id": "runtime"}))["otp_mode"] == "development"


@pytest.mark.asyncio
@pytest.mark.parametrize("template_id", [None, "", "REPLACE_WITH_MSG91_OTP_TEMPLATE_ID", "CHANGE_ME", "EXAMPLE_TEMPLATE"])
async def test_preflight_requires_real_send_template_without_mutating_existing_settings(template_id):
    database = AsyncMongoMockClient().upgrade_preflight
    await database.users.insert_one({"id": "operator", "is_super_admin": True})
    await database.app_settings.insert_one({"_id": "runtime", "otp_mode": "production"})
    before = await database.app_settings.find_one({"_id": "runtime"})
    env = valid_env()
    if template_id is None:
        env.pop("MSG91_OTP_TEMPLATE_ID")
    else:
        env["MSG91_OTP_TEMPLATE_ID"] = template_id
    findings = await inspect_database(database, env)
    assert any(status == "FAIL" and "MSG91_OTP_TEMPLATE_ID" in message for status, message in findings)
    assert await database.app_settings.find_one({"_id": "runtime"}) == before
    assert set(await database.list_collection_names()) == {"users", "app_settings"}


@pytest.mark.asyncio
async def test_weak_new_admin_bootstrap_is_reported_without_creating_an_account():
    database = AsyncMongoMockClient().upgrade_preflight
    findings = await inspect_database(database, {**valid_env(), "SUPER_ADMIN_EMAIL": "operator@example.com", "SUPER_ADMIN_PASSWORD": "short"})
    assert any(status == "FAIL" and "bootstrap" in message for status, message in findings)
    assert await database.users.count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["runtime", "environment"])
async def test_explicit_demo_upgrade_needs_no_sms_and_never_mutates_settings(source):
    database = AsyncMongoMockClient().upgrade_preflight
    await database.users.insert_one({"id": "operator", "is_super_admin": True})
    env = valid_env()
    env.pop("MSG91_AUTH_KEY")
    env.pop("MSG91_OTP_TEMPLATE_ID")
    env["OTP_ALLOW_DEMO_IN_PRODUCTION"] = "true"
    env["OTP_MODE"] = "development"
    if source == "runtime":
        await database.app_settings.insert_one({"_id": "runtime", "otp_mode": "demo"})
    before = await database.app_settings.find_one({"_id": "runtime"})
    collections = set(await database.list_collection_names())
    findings = await inspect_database(database, env)
    assert not any(status == "FAIL" for status, _ in findings)
    assert any(status == "WARN" and "Screen OTP" in message for status, message in findings)
    assert await database.app_settings.find_one({"_id": "runtime"}) == before
    assert set(await database.list_collection_names()) == collections


@pytest.mark.asyncio
async def test_demo_permission_does_not_skip_live_credentials_or_allow_corrupt_mode():
    database = AsyncMongoMockClient().upgrade_preflight
    await database.users.insert_one({"id": "operator", "is_super_admin": True})
    env = valid_env()
    env["OTP_ALLOW_DEMO_IN_PRODUCTION"] = "true"
    env.pop("MSG91_AUTH_KEY")
    env.pop("MSG91_OTP_TEMPLATE_ID")
    live_findings = await inspect_database(database, env)
    assert any(status == "FAIL" and "MSG91 credentials" in message for status, message in live_findings)
    assert any(status == "FAIL" and "MSG91_OTP_TEMPLATE_ID" in message for status, message in live_findings)
    env["OTP_MODE"] = "invalid"
    findings = await inspect_database(database, env)
    assert any(status == "FAIL" and "OTP mode is invalid" in message for status, message in findings)


@pytest.mark.asyncio
async def test_existing_admin_with_legacy_env_password_passes_and_suggests_removal():
    database = AsyncMongoMockClient().upgrade_preflight_admin
    await database.users.insert_one({"id": "operator", "email": "operator@example.com", "is_super_admin": True})
    findings = await inspect_database(database, {**valid_env(), "SUPER_ADMIN_EMAIL": "operator@example.com", "SUPER_ADMIN_PASSWORD": "Bill4Pe@2026"})
    assert not any(status == "FAIL" for status, _ in findings)
    assert any(status == "INFO" and "SUPER_ADMIN_PASSWORD" in message for status, message in findings)
    assert "Bill4Pe@2026" not in repr(findings)


@pytest.mark.asyncio
async def test_placeholder_bootstrap_password_is_reported():
    database = AsyncMongoMockClient().upgrade_preflight_placeholder
    findings = await inspect_database(database, {**valid_env(), "SUPER_ADMIN_EMAIL": "operator@example.com",
                                                 "SUPER_ADMIN_PASSWORD": "REPLACE_WITH_UNIQUE_12_PLUS_CHARACTER_PASSWORD"})
    assert any(status == "FAIL" and "bootstrap" in message for status, message in findings)
    assert await database.users.count_documents({}) == 0


@pytest.mark.asyncio
async def test_non_production_demo_otp_is_flagged():
    database = AsyncMongoMockClient().upgrade_preflight_nonprod
    await database.users.insert_one({"id": "operator", "is_super_admin": True})
    env = {**valid_env(), "APP_ENV": "development", "OTP_MODE": "development"}
    findings = await inspect_database(database, env)
    assert any(status == "WARN" and "APP_ENV" in message for status, message in findings)
