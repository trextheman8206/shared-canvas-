from __future__ import annotations

import hashlib
import hmac
import math
import re
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_DAILY_CREDITS = 20_000
MAX_DAILY_CREDITS = 100_000_000
SESSION_SECONDS = 30 * 24 * 60 * 60
USERNAME_RULE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,31}")
MIN_PASSWORD = 8
MAX_PASSWORD = 128
BASE_DAILY_LIMIT = 2000  # reply tokens per user per day, until the host gives them more
CLAUDE_BASE_LIMIT = 1000  # tokens a day on the host's paid Claude key, until the host changes it or turns it off
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32, "maxmem": 64 * 1024 * 1024}


class AccountAccessError(ValueError):
    pass


@dataclass(frozen=True)
class Principal:
    role: str
    user_id: str = ""
    username: str = ""
    session_hash: str = ""


def estimate_tokens(text: str) -> int:
    """Conservative visible-text credit estimate; provider tokenizers are not interchangeable."""
    if not text:
        return 0
    return max(1, math.ceil(len(text.encode("utf-8")) / 4))


def _password_bytes(password: str) -> bytes:
    # Phone keyboards turn ' into a curly apostrophe; the same password must work on every device.
    return password.replace("\u2019", "'").replace("\u2018", "'").encode("utf-8")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(_password_bytes(password), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
        candidate = hashlib.scrypt(_password_bytes(password), salt=bytes.fromhex(salt), **_SCRYPT)
        return hmac.compare_digest(candidate, bytes.fromhex(digest))
    except ValueError:
        return False


# Checked for unknown usernames too, so a wrong name takes as long as a wrong password.
_NO_SUCH_USER = hash_password(secrets.token_urlsafe(16))


def _check_new_credentials(username: str, password: str) -> None:
    if not USERNAME_RULE.fullmatch(username):
        raise AccountAccessError("Usernames are 3-32 letters or numbers, and may also use _ . or -")
    _check_new_password(password)


def _check_new_password(password: str) -> None:
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise AccountAccessError(f"Passwords must be {MIN_PASSWORD}-{MAX_PASSWORD} characters")


class AccountStore:
    """Small local account/session store: one host, any number of users, host-managed quotas."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        with self._db() as db:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
            if columns and "username" not in columns:
                # Accounts from the earlier Google sign-in can't log in with a password; kept, not deleted.
                db.execute("DROP TABLE IF EXISTS sessions")
                db.execute("ALTER TABLE users RENAME TO users_google_old")
            db.execute("""CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                created_at REAL NOT NULL,
                last_seen REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                blocked_until REAL NOT NULL DEFAULT 0,
                daily_limit INTEGER NOT NULL DEFAULT 20000,
                used_tokens INTEGER NOT NULL DEFAULT 0,
                usage_day TEXT NOT NULL DEFAULT ''
            )""")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_host ON users(role) WHERE role='host'")
            db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                expires_at REAL NOT NULL,
                created_at REAL NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS sessions_user_id ON sessions(user_id)")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
            for column, kind in (("claude_enabled", "INTEGER NOT NULL DEFAULT 1"), ("claude_limit", f"INTEGER NOT NULL DEFAULT {CLAUDE_BASE_LIMIT}"),
                                 ("claude_used", "INTEGER NOT NULL DEFAULT 0"), ("claude_day", "TEXT NOT NULL DEFAULT ''")):
                if column not in columns:
                    db.execute(f"ALTER TABLE users ADD COLUMN {column} {kind}")
            if db.execute("PRAGMA user_version").fetchone()[0] < 1:
                # Once only: accounts still on the old default move to the base limit. Any limit the
                # host set by hand stays, and so does anything they raise it to afterwards.
                db.execute("UPDATE users SET daily_limit=?, used_tokens=0 WHERE daily_limit=20000 AND role='user'", (BASE_DAILY_LIMIT,))
                db.execute("PRAGMA user_version=1")
            if db.execute("PRAGMA user_version").fetchone()[0] < 2:
                # Once only: everyone still on the old starting amount gets the new one. Anything the host chose stays.
                db.execute("UPDATE users SET daily_limit=? WHERE daily_limit=500 AND role='user'", (BASE_DAILY_LIMIT,))
                db.execute("PRAGMA user_version=2")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        return db

    @contextmanager
    def _db(self):
        db = self._connect()
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _day() -> str:
        return datetime.now(timezone.utc).date().isoformat()

    @staticmethod
    def _hash_token(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @classmethod
    def hash_token(cls, token: str) -> str:
        return cls._hash_token(token)

    def create_account(self, username: str, password: str) -> dict[str, Any]:
        """A new sign-up. Always a user: the host account is only ever made on the laptop itself."""
        _check_new_credentials(username, password)
        return self._insert(username, password, "user")

    def _insert(self, username: str, password: str, role: str) -> dict[str, Any]:
        now, password_hash = time.time(), hash_password(password)
        try:
            with self.lock, self._db() as db:
                user_id = uuid.uuid4().hex
                db.execute("""INSERT INTO users(user_id, username, password_hash, role, created_at, last_seen, usage_day, daily_limit)
                    VALUES(?,?,?,?,?,?,?,?)""", (user_id, username, password_hash, role, now, now, self._day(), BASE_DAILY_LIMIT))
                return self._public_row(db.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone())
        except sqlite3.IntegrityError as exc:
            raise AccountAccessError("That username is taken") from exc

    def has_host(self) -> bool:
        with self.lock, self._db() as db:
            return db.execute("SELECT 1 FROM users WHERE role='host'").fetchone() is not None

    def host_username(self) -> str | None:
        with self.lock, self._db() as db:
            row = db.execute("SELECT username FROM users WHERE role='host'").fetchone()
            return row["username"] if row else None

    def set_host(self, username: str, password: str | None) -> dict[str, Any]:
        """Create the host, or change its name and/or password and sign it out everywhere. Laptop-side only.

        A password of None keeps the current one.
        """
        _check_new_credentials(username, password if password is not None else "x" * MIN_PASSWORD)
        with self.lock, self._db() as db:
            row = db.execute("SELECT user_id, password_hash FROM users WHERE role='host'").fetchone()
            if not row and password is None:
                raise AccountAccessError("The host account needs a password")
            if row:
                password_hash = hash_password(password) if password is not None else row["password_hash"]
                try:
                    db.execute("UPDATE users SET username=?, password_hash=? WHERE user_id=?",
                               (username, password_hash, row["user_id"]))
                except sqlite3.IntegrityError as exc:
                    raise AccountAccessError("That username is taken") from exc
                db.execute("DELETE FROM sessions WHERE user_id=?", (row["user_id"],))
                return self._public_row(db.execute("SELECT * FROM users WHERE user_id=?", (row["user_id"],)).fetchone())
        return self._insert(username, password, "host")

    def create_first_host(self, username: str, password: str) -> dict[str, Any]:
        """Make the host account from the laptop's own sign-in page. Only ever the first one: once a host exists,
        changing it stays with set_host_password.py."""
        _check_new_credentials(username, password)
        with self.lock:
            if self.has_host():
                raise AccountAccessError("This laptop already has a host account")
            return self._insert(username, password, "host")

    def authenticate(self, username: str, password: str) -> dict[str, Any]:
        with self.lock, self._db() as db:
            row = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not verify_password(password, row["password_hash"] if row else _NO_SUCH_USER) or not row:
            raise AccountAccessError("Wrong username or password")
        self._check_allowed(row, time.time())
        return self._public_row(row)

    def change_password(self, user_id: str, current: str, new: str, keep_session_hash: str = "") -> None:
        _check_new_password(new)
        with self.lock, self._db() as db:
            row = db.execute("SELECT password_hash FROM users WHERE user_id=?", (user_id,)).fetchone()
        if not row or not verify_password(current, row["password_hash"]):
            raise AccountAccessError("Your current password is wrong")
        with self.lock, self._db() as db:
            db.execute("UPDATE users SET password_hash=? WHERE user_id=?", (hash_password(new), user_id))
            db.execute("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (user_id, keep_session_hash))

    def create_session(self, user_id: str) -> tuple[str, str]:
        raw = secrets.token_urlsafe(36)
        digest, now = self._hash_token(raw), time.time()
        with self.lock, self._db() as db:
            db.execute("INSERT INTO sessions(token_hash,user_id,expires_at,created_at) VALUES(?,?,?,?)",
                       (digest, user_id, now + SESSION_SECONDS, now))
        return raw, digest

    @staticmethod
    def _check_allowed(row: sqlite3.Row, now: float) -> None:
        if row["status"] == "banned":
            raise AccountAccessError("This account has been banned by the host")
        if row["blocked_until"] > now:
            raise AccountAccessError("This account is temporarily timed out")

    def account_for_token(self, token: str) -> tuple[Principal, dict[str, Any]] | None:
        if not token or len(token) > 512:
            return None
        digest, now = self._hash_token(token), time.time()
        with self.lock, self._db() as db:
            row = db.execute("""SELECT u.*, s.token_hash, s.expires_at FROM sessions s
                JOIN users u ON u.user_id=s.user_id WHERE s.token_hash=?""", (digest,)).fetchone()
            if not row or row["expires_at"] <= now:
                if row:
                    db.execute("DELETE FROM sessions WHERE token_hash=?", (digest,))
                return None
            self._check_allowed(row, now)
            day = self._day()
            used = row["used_tokens"] if row["usage_day"] == day else 0
            if row["usage_day"] != day:
                db.execute("UPDATE users SET usage_day=?, used_tokens=0 WHERE user_id=?", (day, row["user_id"]))
            db.execute("UPDATE users SET last_seen=? WHERE user_id=?", (now, row["user_id"]))
            public = self._public_row(row)
            public["used_tokens"] = used
            public["remaining_tokens"] = max(0, public["daily_limit"] - used)
            return Principal(row["role"], row["user_id"], row["username"], digest), public

    def host_account(self) -> dict[str, Any] | None:
        with self.lock, self._db() as db:
            row = db.execute("SELECT user_id FROM users WHERE role='host'").fetchone()
        return self.get_user(row["user_id"]) if row else None

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        with self.lock, self._db() as db:
            row = db.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
            return self._public_row(row) if row else None

    def reserve_tokens(self, user_id: str, amount: int) -> dict[str, Any]:
        amount = max(0, min(int(amount), MAX_DAILY_CREDITS))
        now, day = time.time(), self._day()
        with self.lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
            if not row:
                raise AccountAccessError("User account no longer exists")
            self._check_allowed(row, now)
            used = row["used_tokens"] if row["usage_day"] == day else 0
            if used >= row["daily_limit"] or used + amount > row["daily_limit"]:
                raise AccountAccessError(f"You've used today's {row['daily_limit']:,} reply tokens. They come back "
                                         "tomorrow, or ask the host for more.")
            used += amount
            db.execute("UPDATE users SET usage_day=?, used_tokens=?, last_seen=? WHERE user_id=?",
                       (day, used, now, user_id))
            return {"used_tokens": used, "daily_limit": row["daily_limit"],
                    "remaining_tokens": max(0, row["daily_limit"] - used)}

    def claude_status(self, user_id: str) -> dict[str, Any]:
        with self.lock, self._db() as db:
            row = db.execute("SELECT claude_enabled,claude_limit,claude_used,claude_day FROM users WHERE user_id=?", (user_id,)).fetchone()
        if not row:
            return {"enabled": False, "limit": 0, "used": 0, "remaining": 0}
        used = row["claude_used"] if row["claude_day"] == self._day() else 0
        return {"enabled": bool(row["claude_enabled"]), "limit": row["claude_limit"], "used": used, "remaining": max(0, row["claude_limit"] - used)}

    def charge_claude(self, user_id: str, amount: int) -> None:
        status = self.claude_status(user_id)
        with self.lock, self._db() as db:
            db.execute("UPDATE users SET claude_day=?, claude_used=? WHERE user_id=?",
                       (self._day(), min(status["limit"], status["used"] + max(0, int(amount))), user_id))

    def charge_tokens(self, user_id: str, amount: int) -> dict[str, Any] | None:
        amount = max(0, min(int(amount), MAX_DAILY_CREDITS))
        day = self._day()
        with self.lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT daily_limit,used_tokens,usage_day FROM users WHERE user_id=?", (user_id,)).fetchone()
            if not row:
                return None
            used = row["used_tokens"] if row["usage_day"] == day else 0
            used = min(row["daily_limit"], used + amount)
            db.execute("UPDATE users SET usage_day=?,used_tokens=? WHERE user_id=?", (day, used, user_id))
            return {"used_tokens": used, "daily_limit": row["daily_limit"],
                    "remaining_tokens": max(0, row["daily_limit"] - used)}

    def refund_tokens(self, user_id: str, amount: int) -> dict[str, Any] | None:
        amount = max(0, min(int(amount), MAX_DAILY_CREDITS))
        day = self._day()
        with self.lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT daily_limit,used_tokens,usage_day FROM users WHERE user_id=?", (user_id,)).fetchone()
            if not row:
                return None
            used = row["used_tokens"] if row["usage_day"] == day else 0
            used = max(0, used - amount)
            db.execute("UPDATE users SET usage_day=?,used_tokens=? WHERE user_id=?", (day, used, user_id))
            return {"used_tokens": used, "daily_limit": row["daily_limit"],
                    "remaining_tokens": max(0, row["daily_limit"] - used)}

    def revoke_session(self, session_hash: str) -> None:
        if session_hash:
            with self.lock, self._db() as db:
                db.execute("DELETE FROM sessions WHERE token_hash=?", (session_hash,))

    def revoke_user_sessions(self, user_id: str) -> None:
        with self.lock, self._db() as db:
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))

    def list_users(self) -> list[dict[str, Any]]:
        now, day = time.time(), self._day()
        with self.lock, self._db() as db:
            rows = db.execute("SELECT * FROM users WHERE role='user' ORDER BY created_at DESC").fetchall()
            result = []
            for row in rows:
                item = self._public_row(row)
                if item["usage_day"] != day:
                    item["used_tokens"] = 0
                item["remaining_tokens"] = max(0, item["daily_limit"] - item["used_tokens"])
                if item["claude_day"] != self._day():
                    item["claude_used"] = 0
                if item["status"] == "active" and item["blocked_until"] > now:
                    item["status"] = "timed_out"
                result.append(item)
            return result

    def delete_user(self, user_id: str) -> bool:
        with self.lock, self._db() as db:
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            return db.execute("DELETE FROM users WHERE user_id=? AND role='user'", (user_id,)).rowcount > 0

    def moderate(self, user_id: str, action: str, amount: int | None = None) -> dict[str, Any]:
        now = time.time()
        with self.lock, self._db() as db:
            row = db.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
            if not row:
                raise KeyError(user_id)
            if row["role"] == "host":
                raise ValueError("The host account can't be moderated")
            if action == "quota":
                if amount is None or not 0 <= amount <= MAX_DAILY_CREDITS:
                    raise ValueError(f"daily_limit must be between 0 and {MAX_DAILY_CREDITS}")
                db.execute("UPDATE users SET daily_limit=? WHERE user_id=?", (amount, user_id))
            elif action in ("claude_on", "claude_off"):
                db.execute("UPDATE users SET claude_enabled=? WHERE user_id=?", (int(action == "claude_on"), user_id))
            elif action == "claude_limit":
                if amount is None or not 0 <= amount <= MAX_DAILY_CREDITS:
                    raise ValueError(f"The limit must be between 0 and {MAX_DAILY_CREDITS}")
                db.execute("UPDATE users SET claude_limit=? WHERE user_id=?", (amount, user_id))
            elif action == "timeout":
                if amount is None or not 60 <= amount <= 30 * 24 * 60 * 60:
                    raise ValueError("timeout_seconds must be between 60 and 2592000")
                db.execute("UPDATE users SET blocked_until=? WHERE user_id=?", (now + amount, user_id))
                db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            elif action in {"kick", "ban", "unban"}:
                if action == "ban":
                    db.execute("UPDATE users SET status='banned', blocked_until=0 WHERE user_id=?", (user_id,))
                elif action == "unban":
                    db.execute("UPDATE users SET status='active', blocked_until=0 WHERE user_id=?", (user_id,))
                db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            else:
                raise ValueError("action must be quota, timeout, kick, ban, or unban")
        return self.get_user(user_id) or {}

    @staticmethod
    def _public_row(row: sqlite3.Row | None) -> dict[str, Any]:
        if not row:
            return {}
        return {key: row[key] for key in ("user_id", "username", "role", "created_at", "last_seen",
                                          "status", "blocked_until", "daily_limit", "used_tokens", "usage_day",
                                          "claude_enabled", "claude_limit", "claude_used", "claude_day")}
