"""Create a local-only .env with unique secrets; never overwrite an existing file."""
from pathlib import Path
import secrets

root = Path(__file__).resolve().parents[1]
destination = root / ".env"
if destination.exists():
    print("Existing backend/.env preserved. Review its values before starting the server.")
else:
    content = {
        "APP_ENV": "development", "MONGO_URL": "mongodb://127.0.0.1:27017",
        "DB_NAME": "bill4pe_local", "JWT_SECRET": secrets.token_urlsafe(48),
        "CORS_ORIGINS": "http://localhost:3000,http://127.0.0.1:3000",
        "PAYMENT_FLOW_MODE": "manual_upi_double_scan", "OTP_MODE": "development",
        "LEGACY_API_COMPAT_ENABLED": "true", "ALLOW_MOCK_RECHARGE": "false", "GEMINI_API_KEY": "",
        "GEMINI_DATA_PROCESSING_APPROVED": "false", "APPLE_IAP_ENABLED": "false",
        "SUPER_ADMIN_EMAIL": "admin@bill4pe.local", "SUPER_ADMIN_PASSWORD": secrets.token_urlsafe(24),
        "SUPER_ADMIN_NAME": "Local Bill4Pe administrator",
        "ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP": "false",
    }
    destination.write_text("# Local development only. Never upload this file or reuse these settings on a live server.\n"
                           + "\n".join(f"{key}={value}" for key, value in content.items()) + "\n", encoding="utf-8")
    print("Created backend/.env with unique local secrets. Your local admin credentials are in that file.")
    print("Start local MongoDB before starting Uvicorn. AI and real payments remain off until configured.")
