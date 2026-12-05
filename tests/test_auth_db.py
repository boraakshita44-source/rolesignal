"""Accounts must survive a restart: the database backend is what makes that true.

Each test opens a second store on the same file, which stands in for the
redeploy/restart that used to wipe ``data/users.json`` on the free host.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.auth as auth
from app.main import app


def dsn_for(tmp_path, name: str = "accounts.db") -> str:
    return f"sqlite:///{tmp_path.as_posix()}/{name}"


def test_sqlite_backend_keeps_accounts_and_sessions(tmp_path):
    dsn = dsn_for(tmp_path)
    first = auth.AccountStore.from_dsn(dsn)
    first.signup("Aarav Sharma", "aarav@example.com", "supersecret123")
    token = first.start_session("aarav@example.com")

    second = auth.AccountStore.from_dsn(dsn)
    assert second.storage == "sqlite"
    assert second.user_for(token)["email"] == "aarav@example.com"
    assert second.signin("aarav@example.com", "supersecret123")["name"] == "Aarav Sharma"

    with pytest.raises(auth.AuthError) as duplicate:
        second.signup("Aarav", "aarav@example.com", "supersecret123")
    assert duplicate.value.status == 409


def test_sqlite_backend_drops_signed_out_sessions(tmp_path):
    dsn = dsn_for(tmp_path)
    first = auth.AccountStore.from_dsn(dsn)
    first.signup("Aarav", "aarav@example.com", "supersecret123")
    token = first.start_session("aarav@example.com")
    first.end_session(token)

    assert auth.AccountStore.from_dsn(dsn).user_for(token) is None


def test_env_dsn_selects_the_database_backend(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("USERS_DB", dsn_for(tmp_path, "env.db"))

    store = auth.AccountStore()
    assert store.storage == "sqlite"
    store.signup("Aarav", "env@example.com", "supersecret123")
    assert auth.AccountStore.from_dsn(
        dsn_for(tmp_path, "env.db")
    ).signin("env@example.com", "supersecret123")


def test_file_backend_is_still_the_default(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("USERS_DB", raising=False)
    store = auth.AccountStore(tmp_path / "users.json")
    assert store.storage == "json"
    assert store.persistent is False


def test_signin_survives_a_restart_through_the_api(tmp_path, monkeypatch):
    dsn = dsn_for(tmp_path, "api.db")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("USERS_DB", raising=False)
    monkeypatch.setattr(auth, "accounts", auth.AccountStore.from_dsn(dsn))

    client = TestClient(app)
    created = client.post(
        "/api/auth/signup",
        json={"name": "Aarav", "email": "api@example.com", "password": "supersecret123"},
    )
    assert created.status_code == 200, created.text

    # The host restarts: process memory is gone, the database is not.
    monkeypatch.setattr(auth, "accounts", auth.AccountStore.from_dsn(dsn))
    fresh = TestClient(app)
    assert fresh.get("/api/auth/me").json()["user"] is None

    signed_in = fresh.post(
        "/api/auth/signin",
        json={"email": "API@example.com", "password": "supersecret123"},
    )
    assert signed_in.status_code == 200, signed_in.text
    assert fresh.get("/api/auth/me").json()["user"]["email"] == "api@example.com"


def test_meta_reports_where_accounts_are_stored(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("USERS_DB", raising=False)
    client = TestClient(app)

    monkeypatch.setattr(
        auth, "accounts", auth.AccountStore.from_dsn(dsn_for(tmp_path, "meta.db"))
    )
    sqlite = client.get("/api/meta").json()["storage"]
    assert sqlite == {"engine": "sqlite", "persistent": False}

    monkeypatch.setattr(
        auth, "accounts", auth.AccountStore(tmp_path / "meta-users.json")
    )
    assert client.get("/api/meta").json()["storage"] == {
        "engine": "json",
        "persistent": False,
    }
    # /api/health stays minimal: it is a liveness probe, not a status page.
    assert client.get("/api/health").json() == {"status": "ok"}
