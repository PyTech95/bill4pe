#!/usr/bin/env python3
"""Set or rotate the platform-admin password without storing it in .env or Git.

Run on the server, under the service environment, from the backend directory:

    ./venv/bin/python scripts/set_admin_password.py                # existing admin
    ./venv/bin/python scripts/set_admin_password.py --create       # first admin

The password is read with a hidden prompt (or one line on stdin with --stdin),
checked against the same policy as startup seeding, hashed with bcrypt and
written only to the matching account. Nothing secret is printed. The email
defaults to SUPER_ADMIN_EMAIL; pass --email to choose another account.
"""
import argparse
import asyncio
import getpass
import os
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]


async def apply_admin_password(database, email: str, password: str, create: bool = False,
                               name: str = "Bill4Pe administrator") -> str:
    """Write the hashed password and super-admin flags; return a non-secret status."""
    from core.admin_password_policy import admin_password_problem, is_placeholder
    from core.security import hash_pw, now_iso
    email = (email or "").strip().lower()
    if is_placeholder(email) or "@" not in email:
        raise ValueError("A real admin email is required (SUPER_ADMIN_EMAIL or --email).")
    problem = admin_password_problem(password, email)
    if problem:
        raise ValueError(problem.replace("SUPER_ADMIN_PASSWORD", "The admin password") + ".")
    existing = await database.users.find_one({"email": email, "is_deleted": {"$ne": True}})
    if existing:
        await database.users.update_one(
            {"id": existing["id"], "is_deleted": {"$ne": True}},
            {"$set": {"password": hash_pw(password), "is_super_admin": True, "role": "superadmin",
                      "is_active": True, "password_changed_at": now_iso()}})
        return "updated"
    if not create:
        raise ValueError("No account uses that email. Re-run with --create to create the first platform admin.")
    await database.users.insert_one({
        "id": str(uuid.uuid4()), "email": email, "name": name, "password": hash_pw(password),
        "is_super_admin": True, "role": "superadmin", "user_type": "platform",
        "wallet_balance": 0.0, "is_active": True, "created_at": now_iso(),
    })
    return "created"


def read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("New admin password: ")
    if first != getpass.getpass("Repeat password: "):
        raise ValueError("The passwords did not match.")
    return first


async def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--email", help="Admin account email (default: SUPER_ADMIN_EMAIL)")
    parser.add_argument("--create", action="store_true", help="Create the admin if no account uses the email")
    parser.add_argument("--stdin", action="store_true", help="Read the password as one line from stdin")
    args = parser.parse_args(argv)

    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
    sys.path.insert(0, str(ROOT))
    email = args.email or os.environ.get("SUPER_ADMIN_EMAIL", "")
    try:
        password = read_password(args.stdin)
    except (ValueError, EOFError, KeyboardInterrupt) as exc:
        print(f"[FAIL] {exc or 'No password entered.'}")
        return 1
    from motor.motor_asyncio import AsyncIOMotorClient
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=10000)
    try:
        status = await apply_admin_password(client[os.environ["DB_NAME"]], email, password, args.create,
                                            os.environ.get("SUPER_ADMIN_NAME", "Bill4Pe administrator"))
    except ValueError as exc:
        print(f"[FAIL] {exc}")
        return 1
    except Exception:
        print("[FAIL] Database update failed. No secrets were printed; verify MONGO_URL/DB_NAME in the service environment.")
        return 1
    finally:
        client.close()
    print(f"[OK] Platform admin password {status}. Remove SUPER_ADMIN_PASSWORD from the service environment "
          "and keep ROTATE_SUPER_ADMIN_PASSWORD_ON_STARTUP=false.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
