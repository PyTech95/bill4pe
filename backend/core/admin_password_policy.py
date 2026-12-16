"""Platform-admin password policy shared by startup seeding and operator scripts.

Kept free of database/config imports so read-only preflight checks can use it.
Messages never include the candidate password.
"""

MIN_LENGTH = 12
PLACEHOLDER_PREFIXES = ("REPLACE", "CHANGE_ME", "CHANGEME", "EXAMPLE", "YOUR_")
KNOWN_WEAK = {
    "bill4pe@2026", "bill4pe@123", "bill4pe123456", "changeme12345", "admin@123456",
    "password1234", "password@123", "superadmin123", "superadmin@123", "123456789012",
    "qwerty123456", "administrator",
}


def is_placeholder(value: str | None) -> bool:
    text = str(value or "").strip()
    return not text or text.upper().startswith(PLACEHOLDER_PREFIXES)


def admin_password_problem(password: str | None, email: str | None = None) -> str | None:
    """Return a non-secret reason the password is unacceptable, or None."""
    password = password or ""
    lowered = password.strip().lower()
    if is_placeholder(password):
        return "SUPER_ADMIN_PASSWORD is missing or still the example placeholder"
    if len(password) < MIN_LENGTH:
        return f"SUPER_ADMIN_PASSWORD must be at least {MIN_LENGTH} characters"
    if lowered in KNOWN_WEAK or len(set(lowered)) < 4:
        return "SUPER_ADMIN_PASSWORD is a known or trivially guessable password"
    email = str(email or "").strip().lower()
    if email and lowered in {email, email.split("@")[0]}:
        return "SUPER_ADMIN_PASSWORD must not be the admin email"
    return None
