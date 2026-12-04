"""Create the host account, or change its username and password. Run on the laptop only:

    backend\\.venv\\Scripts\\python control_mesh\\set_host_password.py

or double-click change_host_login.bat. It works while the server is running.
"""
from __future__ import annotations

import getpass
import sys
from pathlib import Path

CONTROL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(CONTROL_DIR))

from backend.accounts import AccountAccessError, AccountStore  # noqa: E402

ACCOUNTS_DB = CONTROL_DIR / "data" / "users.sqlite3"


def prompt_for_host(store: AccountStore) -> str | None:
    """Ask until the host account is set; returns its username. Ctrl+C leaves everything as it was."""
    current = store.host_username()
    print("Usernames are 3-32 letters or numbers, and may also use _ . or -. Passwords need at least 8 characters.", flush=True)
    try:
        while True:
            username = input(f"Host username (Enter keeps {current}): " if current else "Host username: ").strip() or (current or "")
            password = getpass.getpass("New password, hidden as you type (Enter keeps the current one): " if current
                                       else "Password, hidden as you type: ")
            if password and password != getpass.getpass("Type it again: "):
                print("Those didn't match. Try again.", flush=True)
                continue
            if username == current and not password:
                print("Nothing changed.", flush=True)
                return current
            if not password and not current:
                print("The host account needs a password.", flush=True)
                continue
            try:
                name = store.set_host(username, password or None)["username"]
                if password:  # anyone who stayed signed in on the laptop signs in again
                    (CONTROL_DIR.parent / "backend" / "data" / "people" / "laptop_sessions.json").unlink(missing_ok=True)
            except AccountAccessError as exc:
                print(exc, flush=True)
                continue
            print(f"Host sign-in is now {name}. Any device signed in as host needs to sign in again.", flush=True)
            return name
    except (KeyboardInterrupt, EOFError):
        print("\nNothing changed.", flush=True)
        return current


if __name__ == "__main__":
    prompt_for_host(AccountStore(ACCOUNTS_DB))
