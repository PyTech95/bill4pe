"""OTP delivery must never fall back to an exposed demo code in production."""
import importlib.util
import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "bill4pe_otp_policy_tests")
os.environ.setdefault("JWT_SECRET", "test-only-otp-policy-secret-not-for-production")

import pytest
from mongomock_motor import AsyncMongoMockClient

from services import app_settings, otp


@pytest.fixture
def database(monkeypatch):
    database = AsyncMongoMockClient().test_otp_production_policy
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("OTP_MODE", raising=False)
    monkeypatch.setattr(app_settings, "db", database)
    monkeypatch.setattr(otp, "db", database)
    monkeypatch.setattr(app_settings, "DEFAULTS", {
        "otp_mode": "production", "otp_provider": "msg91", "otp_api_key": "",
        "otp_expiry_minutes": 5, "otp_resend_seconds": 60,
        "otp_max_requests": 5, "otp_lock_minutes": 15, "welcome_bonus": 0,
    })
    monkeypatch.setattr(otp, "MSG91_AUTH_KEY", "")
    return database


def forbid_network(monkeypatch):
    def unavailable(*args, **kwargs):
        raise AssertionError("An unconfigured OTP service must not make a network call")
    monkeypatch.setattr(otp.httpx, "AsyncClient", unavailable)


def test_missing_mode_defaults_to_live_delivery(monkeypatch):
    """Exercise a fresh module load, independent of process import-time settings."""
    monkeypatch.delenv("OTP_MODE", raising=False)
    spec = importlib.util.spec_from_file_location("otp_settings_default_under_test", app_settings.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.DEFAULTS["otp_mode"] == "production"


@pytest.mark.asyncio
@pytest.mark.parametrize("flag,value", [("APP_ENV", "production"), ("APP_ENV", "prod"),
                                        ("ENV", "production"), ("ENV", "prod")])
async def test_production_environment_overrides_database_demo_mode_and_provider(database, monkeypatch, flag, value):
    monkeypatch.setenv(flag, value)
    await database.app_settings.insert_one({"_id": "runtime", "otp_mode": "development",
                                           "otp_provider": "demo"})
    settings = await app_settings.get_runtime_settings()
    assert settings["otp_mode"] == "production"
    assert settings["otp_provider"] == "msg91"
    assert await otp.is_demo() is False


@pytest.mark.asyncio
async def test_either_production_flag_wins_over_other_development_flag(database, monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("ENV", "production")
    await database.app_settings.insert_one({"_id": "runtime", "otp_mode": "demo"})
    assert (await app_settings.get_runtime_settings())["otp_mode"] == "production"


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_mode", ["typo-production", "", None])
async def test_invalid_database_mode_disables_otp_instead_of_generating_demo_code(database, monkeypatch, bad_mode):
    await database.app_settings.insert_one({"_id": "runtime", "otp_mode": bad_mode})
    forbid_network(monkeypatch)
    assert (await app_settings.get_runtime_settings())["otp_mode"] == "disabled"
    with pytest.raises(RuntimeError):
        await otp.send_otp("9000000001")
    with pytest.raises(RuntimeError):
        await otp.verify_otp("9000000001", "1234")
    assert await database.development_otps.count_documents({}) == 0


@pytest.mark.asyncio
async def test_production_without_provider_key_fails_without_disclosing_or_accepting_demo_otp(database, monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    await database.app_settings.insert_one({"_id": "runtime", "otp_mode": "development", "otp_api_key": ""})
    await database.development_otps.insert_one({
        "phone": "9000000002", "otp_hash": otp._otp_hash("9000000002", "4567"),
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
    })
    forbid_network(monkeypatch)
    with pytest.raises(RuntimeError, match="configured"):
        await otp.send_otp("9000000002")
    with pytest.raises(RuntimeError, match="configured"):
        await otp.verify_otp("9000000002", "4567")
    assert await database.development_otps.count_documents({"phone": "9000000002"}) == 1


@pytest.mark.asyncio
async def test_explicit_local_development_mode_returns_single_use_demo_code(database, monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    await database.app_settings.insert_one({"_id": "runtime", "otp_mode": "development"})
    forbid_network(monkeypatch)
    sent = await otp.send_otp("9000000003")
    assert sent["mode"] == "development"
    code = sent["development_otp"]
    assert len(code) == 4 and code.isdigit()
    stored = await database.development_otps.find_one({"phone": "9000000003"})
    assert "otp" not in stored and stored["otp_hash"] != code
    assert await otp.verify_otp("9000000003", code) is True
    assert await otp.verify_otp("9000000003", code) is False


class ProviderResponse:
    status_code = 200

    def json(self):
        return {"type": "success", "message": "OTP verified successfully"}


@pytest.mark.asyncio
async def test_production_ignores_injected_demo_config_and_uses_live_provider_boundary(database, monkeypatch):
    """Defense in depth if an upstream runtime-settings caller returns stale data."""
    monkeypatch.setenv("APP_ENV", "production")

    async def stale_settings():
        return {**app_settings.DEFAULTS, "otp_mode": "development", "otp_provider": "demo",
                "otp_api_key": "synthetic-provider-key"}

    calls = []

    class ProviderClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, **kwargs):
            calls.append(("send", url))
            return ProviderResponse()

        async def get(self, url, **kwargs):
            calls.append(("verify", url))
            return ProviderResponse()

    monkeypatch.setattr(otp, "get_runtime_settings", stale_settings)
    monkeypatch.setattr(otp.httpx, "AsyncClient", ProviderClient)
    sent = await otp.send_otp("9000000004")
    assert sent["mode"] == "production"
    assert "development_otp" not in sent
    assert await otp.verify_otp("9000000004", "9876") is True
    assert [kind for kind, _ in calls] == ["send", "verify"]
    assert all(url.startswith("https://control.msg91.com/") for _, url in calls)
    assert await database.development_otps.count_documents({}) == 0


@pytest.mark.asyncio
async def test_otp_service_rejects_unknown_injected_mode_even_without_production_flag(database, monkeypatch):
    async def invalid_settings():
        return {**app_settings.DEFAULTS, "otp_mode": "unknown"}

    monkeypatch.setattr(otp, "get_runtime_settings", invalid_settings)
    forbid_network(monkeypatch)
    with pytest.raises(RuntimeError):
        await otp.send_otp("9000000005")
    with pytest.raises(RuntimeError):
        await otp.verify_otp("9000000005", "1111")
    assert await database.development_otps.count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("payload,status", [
    ({"type": "error", "message": "OTP not verified"}, 200),
    ({"type": "error", "message": "OTP verified success"}, 200),
    ({"type": "success", "message": "OTP not verified"}, 200),
    ({"type": "success", "message": "OTP expired"}, 200),
    ({"message": "OTP verified success"}, 200),
    ({"type": "success", "message": "OTP verified success"}, 500),
    ([], 200),
])
async def test_provider_error_or_malformed_body_cannot_authenticate_even_with_http_200(database, monkeypatch, payload, status):
    await database.app_settings.insert_one({"_id": "runtime", "otp_mode": "production", "otp_api_key": "synthetic-provider-key"})

    class Response:
        status_code = status

        def json(self):
            return payload

    class ProviderClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, *args, **kwargs):
            return Response()

    monkeypatch.setattr(otp.httpx, "AsyncClient", ProviderClient)
    assert await otp.verify_otp("9000000006", "1234") is False


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{}, [], {"type": "error", "message": "request rejected"}])
async def test_send_does_not_report_success_for_missing_or_error_provider_type(database, monkeypatch, payload):
    await database.app_settings.insert_one({"_id": "runtime", "otp_mode": "production", "otp_api_key": "synthetic-provider-key"})

    class Response:
        status_code = 200

        def json(self):
            return payload

    class ProviderClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, *args, **kwargs):
            return Response()

    monkeypatch.setattr(otp.httpx, "AsyncClient", ProviderClient)
    with pytest.raises(RuntimeError, match="could not be sent"):
        await otp.send_otp("9000000007")
    assert await database.development_otps.count_documents({}) == 0
