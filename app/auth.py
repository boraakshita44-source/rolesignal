"""Small, dependency-free accounts and cookie sessions for the web UI.

Users and session tokens live in ``data/users.json`` so a restart does not sign
people out. Passwords are PBKDF2-SHA256 with a per-user salt; the plaintext is
never stored or logged.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from .config import DATA_DIR

COOKIE_NAME = "rolesignal_session"
SESSION_TTL = 30 * 24 * 60 * 60
ITERATIONS = 120_000
MIN_PASSWORD = 10

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


class AuthError(Exception):
    """A user-facing failure with the HTTP status the API should return."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _hash(password: str, salt: str) -> str:
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), ITERATIONS
    )
    return digest.hex()


# A sign-in for an unknown email must cost the same as one for a known email:
# without this, the missing-user path skips the PBKDF2 hash entirely and the
# response-time difference leaks which emails have accounts. Hashing against a
# fixed dummy salt equalizes the two paths.
_DUMMY_SALT = "00" * 16
_DUMMY_HASH = _hash("role-signal-dummy-password", _DUMMY_SALT)


def _public(record: dict) -> dict:
    return {"name": record.get("name", ""), "email": record.get("email", "")}


class AccountStore:
    """Flat JSON store: ``{"users": {...}, "sessions": {...}}``."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(
            path or os.getenv("USERS_FILE") or (DATA_DIR / "users.json")
        )
        self._lock = threading.Lock()
        self._users: dict[str, dict] = {}
        self._sessions: dict[str, dict] = {}
        self._load()

    # ---------------------------------------------------------------- file io
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, dict):
            users = raw.get("users")
            sessions = raw.get("sessions")
            if isinstance(users, dict):
                self._users = users
            if isinstance(sessions, dict):
                self._sessions = sessions

    def _save(self) -> None:
        payload = {"users": self._users, "sessions": self._sessions}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            # An unwritable data dir must not take the whole app down; accounts
            # simply stay in memory for this process.
            pass

    def _prune(self) -> None:
        now = time.time()
        stale = [t for t, s in self._sessions.items() if s.get("expires", 0) < now]
        for token in stale:
            self._sessions.pop(token, None)

    # ------------------------------------------------------------------- api
    def signup(self, name: str, email: str, password: str) -> dict:
        email = email.strip().lower()
        name = " ".join(name.split())[:80]
        if not _EMAIL.match(email):
            raise AuthError("That email address does not look right.")
        if len(password) < MIN_PASSWORD:
            raise AuthError(f"Use at least {MIN_PASSWORD} characters for the password.")
        with self._lock:
            if email in self._users:
                raise AuthError("An account with this email already exists. Sign in instead.", 409)
            salt = secrets.token_hex(16)
            record = {
                "email": email,
                "name": name or email.split("@")[0].title(),
                "salt": salt,
                "hash": _hash(password, salt),
                "created": int(time.time()),
            }
            self._users[email] = record
            self._prune()
            self._save()
        return _public(record)

    def signin(self, email: str, password: str) -> dict:
        email = email.strip().lower()
        with self._lock:
            record = self._users.get(email)
            if not record:
                # Burn one hash anyway so an unknown email costs the same as a
                # wrong password, then report the failure without leaking which
                # one it was.
                _ = hmac.compare_digest(_hash(password, _DUMMY_SALT), _DUMMY_HASH)
                raise AuthError("No account found for that email.", 401)
            candidate = _hash(password, record["salt"])
            if not hmac.compare_digest(candidate, record["hash"]):
                raise AuthError("That password is not correct.", 401)
        return _public(record)

    def start_session(self, email: str) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._prune()
            self._sessions[token] = {
                "email": email,
                "expires": int(time.time()) + SESSION_TTL,
            }
            self._save()
        return token

    def user_for(self, token: str | None) -> dict | None:
        if not token:
            return None
        with self._lock:
            session = self._sessions.get(token)
            if not session:
                return None
            if session.get("expires", 0) < time.time():
                self._sessions.pop(token, None)
                self._save()
                return None
            record = self._users.get(session.get("email", ""))
        return _public(record) if record else None

    def end_session(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            if self._sessions.pop(token, None) is not None:
                self._save()


accounts = AccountStore()
