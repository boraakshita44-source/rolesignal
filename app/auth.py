"""Small, dependency-free accounts and cookie sessions for the web UI.

Where the data lives is picked from the environment:

* ``DATABASE_URL`` or ``USERS_DB`` — ``postgresql://…`` or ``sqlite:///path`` —
  keeps accounts and session tokens in a real database, so they survive a
  restart, a redeploy or an idle shutdown on hosts whose disk is ephemeral
  (Render's free web services, Fly machines, …).
* With no DSN, ``USERS_FILE`` (default ``data/users.json``) is used as before,
  which is what local development and the tests use.

Passwords are PBKDF2-SHA256 with a per-user salt; the plaintext is never stored
or logged.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable

from .config import DATA_DIR

log = logging.getLogger(__name__)

COOKIE_NAME = "rolesignal_session"
SESSION_TTL = 30 * 24 * 60 * 60
ITERATIONS = 120_000
MIN_PASSWORD = 10

# Activity log: one row per user event. ``auth_sessions`` can only ever show the
# logins that are alive right now (a sign-out deletes the row) and resume/search
# work is not stored anywhere else, so "who signed in when, and what did they do"
# needs its own append-only table.
ACTIVITY_KINDS = (
    "signup",
    "signin",
    "signout",
    "resume_upload",
    "jobs_search",
    "insights",
)
ACTIVITY_RETENTION_DAYS = 90
JSON_ACTIVITY_LIMIT = 500
ACTIVITY_DETAIL_MAX = 200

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


# --------------------------------------------------------------------------- #
# Storage backends
# --------------------------------------------------------------------------- #


class _JsonBackend:
    """``data/users.json`` — fine locally, lost on an ephemeral host disk."""

    kind = "json"
    persistent = False

    def __init__(
        self, path: Path, snapshot: Callable[[], tuple[dict, dict, list]]
    ) -> None:
        self.path = Path(path)
        self._snapshot = snapshot

    def load(self) -> tuple[dict[str, dict], dict[str, dict], list[dict]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}, {}, []
        if not isinstance(raw, dict):
            return {}, {}, []
        users = raw.get("users")
        sessions = raw.get("sessions")
        activity = raw.get("activity")
        return (
            users if isinstance(users, dict) else {},
            sessions if isinstance(sessions, dict) else {},
            [e for e in activity if isinstance(e, dict)]
            if isinstance(activity, list)
            else [],
        )

    # Every mutation rewrites the small file, exactly as before.
    def save_user(self, record: dict) -> None:
        self._write()

    def save_session(self, token: str, data: dict) -> None:
        self._write()

    def delete_session(self, token: str) -> None:
        self._write()

    def delete_expired(self, now: float) -> None:
        self._write()

    def log_activity(self, entry: dict) -> None:
        # The list held by AccountStore is authoritative; persist it as-is.
        self._write()

    def recent_activity(self, limit: int) -> list[dict]:
        return list(reversed(self._snapshot()[2]))[:limit]

    def ready(self) -> bool:
        return True

    def _write(self) -> None:
        users, sessions, activity = self._snapshot()
        payload = {
            "users": users,
            "sessions": sessions,
            "activity": activity[-JSON_ACTIVITY_LIMIT:],
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            # An unwritable data dir must not take the whole app down; accounts
            # simply stay in memory for this process.
            pass


_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS accounts (
        email TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        salt TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        created BIGINT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS auth_sessions (
        token TEXT PRIMARY KEY,
        email TEXT NOT NULL,
        expires BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS auth_sessions_expires ON auth_sessions (expires)",
    # Append-only audit trail. No primary key: events are only ever read newest
    # first, and an autogenerated id would need a different DDL per dialect.
    """
    CREATE TABLE IF NOT EXISTS activity_log (
        at BIGINT NOT NULL,
        email TEXT NOT NULL,
        kind TEXT NOT NULL,
        detail TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS activity_log_at ON activity_log (at)",
)


class _SqlBackend:
    """PostgreSQL (``postgresql://``) or SQLite (``sqlite:///path``) backend.

    Both dialects share the same ``ON CONFLICT`` upsert, so only the DB-API
    module and the parameter style differ.
    """

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn.strip()
        self._lock = threading.Lock()
        self._conn = None
        if self.dsn.startswith("sqlite"):
            self.kind = "sqlite"
            self.persistent = False
            raw = self.dsn.split("://", 1)[1] if "://" in self.dsn else self.dsn
            # sqlite:///data/x.db -> data/x.db, sqlite:///C:/x.db -> C:/x.db
            self._path = raw[1:] if raw.startswith("/") else raw
            self._param = "?"
        else:
            self.kind = "postgres"
            self.persistent = True
            self._param = "%s"
        self._ensure_schema()

    # ------------------------------------------------------------ connection
    def _connect(self):
        if self.kind == "sqlite":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
            return sqlite3.connect(self._path, check_same_thread=False, timeout=10)
        import psycopg2  # imported lazily: local runs may not need it

        url = self.dsn.replace("postgres://", "postgresql://", 1)
        return psycopg2.connect(url, connect_timeout=10)

    def _run(self, sql: str, params: tuple = (), fetch: bool = False):
        with self._lock:
            last: Exception | None = None
            for _ in range(2):  # one retry: idle Postgres drops stale sockets
                try:
                    if self._conn is None:
                        self._conn = self._connect()
                    cur = self._conn.cursor()
                    cur.execute(sql, params)
                    rows = cur.fetchall() if fetch else None
                    cur.close()
                    if not fetch:
                        self._conn.commit()
                    return rows
                except Exception as exc:  # noqa: BLE001 - reconnect once, then raise
                    last = exc
                    try:
                        if self._conn is not None:
                            self._conn.close()
                    except Exception:  # noqa: BLE001
                        pass
                    self._conn = None
            raise last  # type: ignore[misc]

    def _ensure_schema(self) -> None:
        for statement in _SCHEMA:
            self._run(statement)

    # -------------------------------------------------------------- contract
    def load(self) -> tuple[dict[str, dict], dict[str, dict], list[dict]]:
        users: dict[str, dict] = {}
        for email, name, salt, password_hash, created in self._run(
            "SELECT email, name, salt, password_hash, created FROM accounts",
            fetch=True,
        ):
            users[email] = {
                "email": email,
                "name": name,
                "salt": salt,
                "hash": password_hash,
                "created": int(created),
            }
        sessions: dict[str, dict] = {}
        for token, email, expires in self._run(
            "SELECT token, email, expires FROM auth_sessions", fetch=True
        ):
            sessions[token] = {"email": email, "expires": int(expires)}
        return users, sessions, self.recent_activity(JSON_ACTIVITY_LIMIT)

    def save_user(self, record: dict) -> None:
        p = self._param
        self._run(
            f"INSERT INTO accounts (email, name, salt, password_hash, created) "
            f"VALUES ({p}, {p}, {p}, {p}, {p}) "
            f"ON CONFLICT (email) DO UPDATE SET name = EXCLUDED.name, "
            f"salt = EXCLUDED.salt, password_hash = EXCLUDED.password_hash, "
            f"created = EXCLUDED.created",
            (
                record["email"],
                record["name"],
                record["salt"],
                record["hash"],
                int(record["created"]),
            ),
        )

    def save_session(self, token: str, data: dict) -> None:
        p = self._param
        self._run(
            f"INSERT INTO auth_sessions (token, email, expires) "
            f"VALUES ({p}, {p}, {p}) "
            f"ON CONFLICT (token) DO UPDATE SET email = EXCLUDED.email, "
            f"expires = EXCLUDED.expires",
            (token, data["email"], int(data["expires"])),
        )

    def delete_session(self, token: str) -> None:
        self._run(f"DELETE FROM auth_sessions WHERE token = {self._param}", (token,))

    def delete_expired(self, now: float) -> None:
        self._run(
            f"DELETE FROM auth_sessions WHERE expires < {self._param}", (int(now),)
        )

    def log_activity(self, entry: dict) -> None:
        p = self._param
        self._run(
            f"INSERT INTO activity_log (at, email, kind, detail) "
            f"VALUES ({p}, {p}, {p}, {p})",
            (int(entry["at"]), entry["email"], entry["kind"], entry["detail"]),
        )
        # Bounded growth: the free database does not need a year of history.
        cutoff = int(time.time()) - ACTIVITY_RETENTION_DAYS * 86_400
        self._run(f"DELETE FROM activity_log WHERE at < {p}", (cutoff,))

    def recent_activity(self, limit: int) -> list[dict]:
        rows = self._run(
            "SELECT at, email, kind, detail FROM activity_log ORDER BY at DESC "
            f"LIMIT {self._param}",
            (int(limit),),
            fetch=True,
        )
        return [
            {"at": int(at), "email": email, "kind": kind, "detail": detail}
            for at, email, kind, detail in rows or []
        ]

    def ready(self) -> bool:
        try:
            self._run("SELECT 1", fetch=True)
            return True
        except Exception:  # noqa: BLE001 - health checks must never raise
            return False


# --------------------------------------------------------------------------- #
# Account store
# --------------------------------------------------------------------------- #


class AccountStore:
    """Accounts and cookie sessions, persisted through a backend."""

    def __init__(self, path: Path | str | None = None, backend=None) -> None:
        self._lock = threading.Lock()
        self._users: dict[str, dict] = {}
        self._sessions: dict[str, dict] = {}
        self._activity: list[dict] = []
        self.backend = backend if backend is not None else self._env_backend(path)
        users, sessions, activity = self.backend.load()
        # Updated in place: the JSON backend keeps a live view of these dicts.
        self._users.update(users)
        self._sessions.update(sessions)
        self._activity.extend(activity)

    @classmethod
    def from_dsn(cls, dsn: str) -> "AccountStore":
        return cls(backend=_SqlBackend(dsn))

    def _env_backend(self, path: Path | str | None):
        dsn = (os.getenv("DATABASE_URL") or os.getenv("USERS_DB") or "").strip()
        if dsn:
            try:
                return _SqlBackend(dsn)
            except Exception as exc:  # noqa: BLE001 - a dead DB must not stop the app
                log.warning(
                    "Accounts database unreachable (%s); falling back to the local "
                    "file store, so accounts will not survive a restart.",
                    exc,
                )
        return _JsonBackend(
            Path(path or os.getenv("USERS_FILE") or (DATA_DIR / "users.json")),
            lambda: (self._users, self._sessions, self._activity),
        )

    # ---------------------------------------------------------------- helpers
    @property
    def storage(self) -> str:
        return self.backend.kind

    @property
    def persistent(self) -> bool:
        return bool(getattr(self.backend, "persistent", False)) and self.backend.ready()

    def _prune(self) -> None:
        now = time.time()
        stale = [t for t, s in self._sessions.items() if s.get("expires", 0) < now]
        for token in stale:
            self._sessions.pop(token, None)
        if stale:
            try:
                self.backend.delete_expired(now)
            except Exception as exc:  # noqa: BLE001
                log.warning("Could not prune expired sessions: %s", exc)

    def _queue(self, action, *args) -> None:
        """Write-through: the in-memory copy stays authoritative for this process."""
        try:
            action(*args)
        except Exception as exc:  # noqa: BLE001 - reads must keep working
            log.warning("Could not persist account data: %s", exc)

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
            self._queue(self.backend.save_user, record)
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
        data = {"email": email, "expires": int(time.time()) + SESSION_TTL}
        with self._lock:
            self._prune()
            self._sessions[token] = data
            self._queue(self.backend.save_session, token, data)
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
                self._queue(self.backend.delete_session, token)
                return None
            record = self._users.get(session.get("email", ""))
        return _public(record) if record else None

    def end_session(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            if self._sessions.pop(token, None) is not None:
                self._queue(self.backend.delete_session, token)

    # ---------------------------------------------------------- activity log
    def log_activity(self, kind: str, email: str = "", detail: str = "") -> None:
        """Record one event. Never raises: an audit trail must not break a login."""
        entry = {
            "at": int(time.time()),
            "email": (email or "").strip().lower()[:180],
            "kind": (kind or "")[:40],
            "detail": " ".join((detail or "").split())[:ACTIVITY_DETAIL_MAX],
        }
        with self._lock:
            self._activity.append(entry)
            if len(self._activity) > JSON_ACTIVITY_LIMIT:
                del self._activity[:-JSON_ACTIVITY_LIMIT]
        try:
            self.backend.log_activity(entry)
        except Exception as exc:  # noqa: BLE001 - reads must keep working
            log.warning("Could not record activity: %s", exc)

    def recent_activity(self, limit: int = 200) -> list[dict]:
        """Newest events first. Falls back to this process's memory on a DB error."""
        limit = max(1, min(int(limit), 1000))
        try:
            return self.backend.recent_activity(limit)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not read the activity log: %s", exc)
        return list(reversed(self._activity))[:limit]


accounts = AccountStore()
