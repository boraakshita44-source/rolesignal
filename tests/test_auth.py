from __future__ import annotations

import hashlib
import secrets

import pytest
from fastapi.testclient import TestClient

import app.auth as auth
from app.main import app
from app.resume import ResumeProfile
from app.store import store
from app.config import Settings
from app.jobs.base import SourceReport


class _StubPublic:
    last_reports = [SourceReport(source="stub", status="ok", count=3)]

    def search(self, query: str, location: str, limit: int):
        return []


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr("app.jobs.registry._providers", lambda: (None, _StubPublic(), auth.SampleSource()))
    import app.jobs.registry as registry
    registry._CACHE.clear()
    yield TestClient(app)
    registry._CACHE.clear()


def _new_session() -> auth.Session:
    profile = auth.ResumeProfile(
        name="T", headline="Backend Engineer", location="Nowhere", skills=["python"]
    )
    return auth.store.create(profile, "t.txt", "heuristic", 1)


def _exhaust():
    upstream = __import__("app.upstream", fromlist=["UpstreamBudget"]).UpstreamBudget(999)
    assert upstream.try_charge()
    assert upstream.exhausted
    return upstream


def test_fresh_expensive_search_503s_when_cap_exhausted(client, monkeypatch):
    _exhaust()
    monkeypatch.setattr(Settings, "apify_enabled", property(lambda self: True))

    session = _new_session()
    response = client.post(
        "/api/jobs",
        json={"session_id": session.id, "query": "brand-new-uncached-role", "location": "Nowhere"},
    )
    assert response.status_code == 503
    assert int(response.headers["Retry-After"]) > 0


def test_cache_hit_stays_free_at_the_cap(client, monkeypatch):
    monkeypatch.setattr(Settings, "apify_enabled", property(lambda self: True))
    session = _new_session()
    body = {"session_id": session.id, "query": "role-for-cache", "location": "Nowhere"}

    # First, with budget to spend: a normal 200 that populates the feed cache.
    _exhaust()
    assert client.post("/api/jobs", json=body).status_code == 200

    # Now exhaust the cap and repeat the identical query: it is a cache hit, so it
    # must keep working for free instead of 503-ing.
    _exhaust()
    response = client.post("/api/jobs", json=body)
    assert response.status_code == 200, response.text


def test_free_feeds_keep_working_when_apify_disabled(client, monkeypatch):
    _exhaust()
    monkeypatch.setattr(Settings, "apify_enabled", property(lambda self: False))

    session = _new_session()
    response = client.post(
        "/api/jobs",
        json={"session_id": session.id, "query": "free-board-role", "location": "Nowhere"},
    )
    assert response.status_code == 200, response.text


def test_llm_repeats_are_served_from_cache_without_charging():
    upstream = __import__("app.upstream", fromlist=["UpstreamBudget"]).UpstreamBudget(1)
    import app.llm as llm
    llm._LLM_CACHE.clear()

    original_post = llm._post
    llm._post = lambda payload, timeout=None: {"choices": [{"message": {"content": "ok"}}]}
    try:
        assert llm.chat("sys", "prompt-one") == "ok"
        assert upstream.used() == 1
        # Identical prompt: cache hit, so no further charge.
        assert llm.chat("sys", "prompt-one") == "ok"
        assert upstream.used() == 1
        # A different prompt is not cached and the cap is now exhausted.
        with pytest.raises(__import__("app.upstream").UpstreamLimitReached):
            llm.chat("sys", "prompt-two")
    finally:
        llm._post = original_post
        # Reset to default cap from settings
        from app.config import settings
        upstream = __import__("app.upstream", fromlist=["UpstreamBudget"]).UpstreamBudget(settings.upstream_daily_cap)


def test_signin_accepts_legacy_9_char_password(monkeypatch):
    # When MIN_PASSWORD was raised from 8 to 10, existing users with 9-char
    # passwords should still be able to log in (hash comparison only).
    _exhaust()
    monkeypatch.setattr(Settings, "apify_enabled", property(lambda self: True))

    import hashlib, secrets

    email = "legacy@example.com"
    password = "short9"  # exactly 9 characters
    salt = secrets.token_hex(16)
    expected_hash = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), 120_000
    ).hex()

    # Inject the user directly into the store, bypassing signup.
    from app.store import store
    store._users[email] = {
        "email": email,
        "name": "Legacy User",
        "salt": salt,
        "hash": expected_hash,
        "created": 1_700_000_000,
    }

    # Now attempt sign-in with the 9-char password; it should succeed.
    from fastapi.testclient import TestClient
    client = TestClient(app)
    response = client.post("/api/auth/signin", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    assert response.json()["user"]["email"] == email

    # Also verify that a wrong password still returns 401.
    r2 = client.post("/api/auth/signin", json={"email": email, "password": "wrong"})
    assert r2.status_code == 401

    # And that a new signup with 9 chars is rejected.
    r3 = client.post("/api/auth/signup", json={"name": "Legacy", "email": "new@example.com", "password": password})
    assert r3.status_code == 400  # too short per MIN_PASSWORD=10

    # Clean up the injected user.
    store._users.pop(email, None)