from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.auth as auth
from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "accounts", auth.AccountStore(tmp_path / "users.json"))
    return TestClient(app)


def signup(client: TestClient, email: str = "aarav@example.com", password: str = "supersecret"):
    return client.post(
        "/api/auth/signup",
        json={"name": "Aarav Sharma", "email": email, "password": password},
    )


def test_signup_sets_a_session(client):
    response = signup(client)
    assert response.status_code == 200, response.text
    assert response.json()["user"] == {"name": "Aarav Sharma", "email": "aarav@example.com"}

    me = client.get("/api/auth/me").json()
    assert me["signed_in"] is True
    assert me["user"]["email"] == "aarav@example.com"


def test_signin_and_signout(client):
    signup(client)
    fresh = TestClient(app)  # separate cookie jar
    assert fresh.get("/api/auth/me").json()["user"] is None

    signin = fresh.post(
        "/api/auth/signin", json={"email": "Aarav@Example.com", "password": "supersecret"}
    )
    assert signin.status_code == 200
    assert fresh.get("/api/auth/me").json()["user"]["email"] == "aarav@example.com"

    assert fresh.post("/api/auth/signout").status_code == 200
    assert fresh.get("/api/auth/me").json()["user"] is None


def test_rejects_duplicate_email_and_bad_password(client):
    signup(client)

    duplicate = signup(TestClient(app))
    assert duplicate.status_code == 409

    wrong = TestClient(app).post(
        "/api/auth/signin", json={"email": "aarav@example.com", "password": "wrong-one"}
    )
    assert wrong.status_code == 401

    unknown = TestClient(app).post(
        "/api/auth/signin", json={"email": "nobody@example.com", "password": "supersecret"}
    )
    assert unknown.status_code == 401


def test_password_length_and_email_are_validated(client):
    short = client.post(
        "/api/auth/signup", json={"name": "A", "email": "a@example.com", "password": "short"}
    )
    assert short.status_code == 400

    bad_email = client.post(
        "/api/auth/signup", json={"name": "A", "email": "not-an-email", "password": "supersecret"}
    )
    assert bad_email.status_code == 400


def test_password_is_not_stored_in_plain_text(client):
    signup(client)
    stored = auth.accounts._users["aarav@example.com"]
    assert "password" not in stored
    assert stored["hash"] != "supersecret"
    assert len(stored["salt"]) == 32


def test_auth_pages_render(client):
    for path in ("/signin", "/signup"):
        response = client.get(path)
        assert response.status_code == 200
        assert "authForm" in response.text
