# Authentication checks — corrected release, 23 October 2026

Use [LOCAL_SETUP.md](LOCAL_SETUP.md) for the actual environment and administrator setup. This playbook supersedes the old staging credentials and cookie/refresh examples.

## Accounts and session behavior

- `backend/scripts/init_local_env.py` generates a unique local administrator password only when it creates a missing local environment file. Read that file privately; do not commit or paste credentials into reports.
- Production requires an explicitly configured platform-admin email and strong unique password. There is no shared default password. Ordinary restarts preserve an existing password; LOCAL_SETUP.md describes explicit rotation.
- Platform-admin authorization uses the authenticated user's strict `is_super_admin` flag. A corporate `role: admin` is scoped to its company and does not grant platform access.
- `/api/auth/login` returns a `token` and `user`. This frontend sends the token in `Authorization: Bearer ...`; the earlier cookie/refresh-token instructions do not describe this code.

## Local smoke check

Use the isolated local database, start the backend/frontend, and sign in at `/superadmin/login` with the locally generated administrator credentials. Confirm that Receipts loads only the permitted queue. A normal personal or company login must not receive platform administration access.

To check the login and authenticated-user endpoint without placing a password in shell history, run the following in the backend development virtual environment. It prompts for credentials and prints only status/authorization flags:

```python
import getpass
import requests

api_url = "http://127.0.0.1:8000/api"
response = requests.post(
    f"{api_url}/auth/login",
    json={"email": input("Local test email: "), "password": getpass.getpass("Password: ")},
    timeout=15,
)
response.raise_for_status()
token = response.json()["token"]
me = requests.get(f"{api_url}/auth/me", headers={"Authorization": f"Bearer {token}"}, timeout=15)
me.raise_for_status()
print("Authenticated:", me.status_code, "Platform administrator:", me.json().get("is_super_admin") is True)
```

Keep tokens private. Do not print password hashes or borrow old staging credentials. Unauthenticated `/auth/me` must fail; invalid credentials must not produce a valid session. Account deletion must invalidate access. Use the isolated suites listed in README_APPLE_IAP.md for repeatable authorization and production-OTP regressions rather than probing production users.
