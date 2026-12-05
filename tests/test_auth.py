from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.auth as auth
from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "accounts", auth.AccountStore(tmp_path / "users.json"))
    return TestClient(app)


def signup(client: TestClient, email: str = "aarav@example.com", password: str = "supersecret123"):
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
        "/api/auth/signin", json={"email": "Aarav@Example.com", "password": "supersecret123"}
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
        "/api/auth/signin", json={"email": "nobody@example.com", "password": "supersecret123"}
    )
    assert unknown.status_code == 401


def test_password_length_and_email_are_validated(client):
    short = client.post(
        "/api/auth/signup", json={"name": "A", "email": "a@example.com", "password": "short"}
    )
    assert short.status_code == 400

    bad_email = client.post(
        "/api/auth/signup", json={"name": "A", "email": "not-an-email", "password": "supersecret123"}
    )
    assert bad_email.status_code == 400


def test_password_is_not_stored_in_plain_text(client):
    signup(client)
    stored = auth.accounts._users["aarav@example.com"]
    assert "password" not in stored
    assert stored["hash"] != "supersecret123"
    assert len(stored["salt"]) == 32


def test_auth_pages_render(client):
    for path in ("/signin", "/signup"):
        response = client.get(path)
        assert response.status_code == 200
        assert "authForm" in response.text


def test_signin_is_rate_limited(client, monkeypatch):
    import app.main as main

    limit = 5
    monkeypatch.setitem(main._RATE_LIMIT, "/api/auth/signin", (limit, 60.0))
    main._attempts.clear()  # the bucket is global; start clean for this test
    responses = [
        client.post(
            "/api/auth/signin", json={"email": "x@example.com", "password": "guess"}
        )
        for _ in range(limit + 1)
    ]
    assert all(r.status_code in (200, 400, 401, 409) for r in responses[:limit])
    assert responses[limit].status_code == 429
    assert "Retry-After" in responses[limit].headers


def test_legacy_9_char_password_still_signs_in(client):
    # Before MIN_PASSWORD was raised from 8 to 10, users with 9-char passwords
    # were created. Sign-in only compares hashes (it never re-validates length),
    # so those accounts must keep working; only new signups face the minimum.
    import hashlib
    import secrets

    email = "legacy@example.com"
    password = "short9"  # exactly 9 characters
    salt = secrets.token_hex(16)
    auth.accounts._users[email] = {
        "email": email,
        "name": "Legacy",
        "salt": salt,
        "hash": hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt), auth.ITERATIONS
        ).hex(),
        "created": 1_700_000_000,
    }

    response = client.post("/api/auth/signin", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    assert response.json()["user"]["email"] == email

    # A wrong password still fails, and a fresh 9-char signup is rejected.
    wrong = client.post("/api/auth/signin", json={"email": email, "password": "wrongone"})
    assert wrong.status_code == 401
    too_short = client.post(
        "/api/auth/signup",
        json={"name": "New", "email": "new@example.com", "password": password},
    )
    assert too_short.status_code == 400


def test_expensive_endpoints_are_rate_limited(client, monkeypatch):
    import app.main as main

    # The jobs/insights budgets (20 / 10 min) must not block normal use but do
    # cap a fast anonymous loop that would burn paid scrape + LLM credits.
    monkeypatch.setitem(main._RATE_LIMIT, "/api/jobs", (3, 600.0))
    main._attempts.clear()
    responses = [
        client.post("/api/jobs", json={"session_id": "x", "query": f"role {i}"})
        for i in range(4)
    ]
    assert responses[0].status_code in (404, 200)
    assert responses[0].status_code == 404  # unknown session, not throttled yet
    assert responses[3].status_code == 429
