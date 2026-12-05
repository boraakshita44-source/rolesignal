"""The activity log answers "who signed in when, and what did they do".

Sign-out is the interesting case: it deletes the ``auth_sessions`` row, so the
event has to be written *before* the session ends or it would be unrecoverable.
"""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

import app.auth as auth
import app.llm as llm
import app.main as main
from app.config import settings
from app.main import app

RESUME = """AARAV SHARMA
Senior Backend Engineer
Pune, India | aarav.sharma@example.com

SUMMARY
Backend engineer with 6 years of experience building Python services.

SKILLS
Python, FastAPI, PostgreSQL, Redis, Kafka, Docker, AWS, LangChain, RAG, git
"""


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "accounts", auth.AccountStore(tmp_path / "users.json"))
    main._attempts.clear()  # the rate-limit buckets are global
    return TestClient(app)


def signup(client: TestClient, email: str = "aarav@example.com") -> None:
    response = client.post(
        "/api/auth/signup",
        json={"name": "Aarav Sharma", "email": email, "password": "supersecret123"},
    )
    assert response.status_code == 200, response.text


def events(email: str | None = None) -> list[dict]:
    return [
        e
        for e in auth.accounts.recent_activity(100)
        if email is None or e["email"] == email
    ]


def test_signup_and_signin_are_recorded(client):
    signup(client)
    assert [e["kind"] for e in events("aarav@example.com")] == ["signup"]

    fresh = TestClient(app)  # separate cookie jar, same server
    response = fresh.post(
        "/api/auth/signin",
        json={"email": "Aarav@Example.com", "password": "supersecret123"},
    )
    assert response.status_code == 200, response.text

    recorded = events("aarav@example.com")
    assert [e["kind"] for e in recorded] == ["signin", "signup"]  # newest first
    assert recorded[0]["email"] == "aarav@example.com"  # stored lowercased
    assert recorded[0]["at"] > 0
    assert "ip " in recorded[0]["detail"]


def test_signout_is_recorded_before_the_session_row_is_deleted(client):
    signup(client)
    assert client.post("/api/auth/signout").status_code == 200

    assert [e["kind"] for e in events("aarav@example.com")] == ["signout", "signup"]
    # The sign-out still ends the session: the log is history, not a live token.
    assert client.get("/api/auth/me").json()["user"] is None


def test_guest_activity_is_recorded_without_an_account(client, monkeypatch):
    monkeypatch.setattr(llm, "enabled", lambda: False)
    response = client.post(
        "/api/resume", files={"file": ("resume.txt", RESUME, "text/plain")}
    )
    assert response.status_code == 200, response.text

    entry = auth.accounts.recent_activity(5)[0]
    assert entry["kind"] == "resume_upload"
    assert entry["email"] == ""
    assert "resume.txt" in entry["detail"]


def test_activity_survives_a_restart_through_the_database(tmp_path):
    dsn = f"sqlite:///{tmp_path.as_posix()}/activity.db"
    first = auth.AccountStore.from_dsn(dsn)
    first.log_activity("signin", "aarav@example.com", "ip 1.2.3.4")
    first.log_activity("jobs_search", "aarav@example.com", "AI engineer · Pune")

    # A new process on the same database, i.e. the redeploy that used to wipe
    # both the accounts and any history of them.
    second = auth.AccountStore.from_dsn(dsn)
    recorded = second.recent_activity(10)
    assert [e["kind"] for e in recorded] == ["jobs_search", "signin"]
    assert recorded[1]["detail"] == "ip 1.2.3.4"


def test_json_backend_writes_activity_to_the_file(tmp_path):
    auth.AccountStore(tmp_path / "users.json").log_activity(
        "signin", "aarav@example.com", "ip 1.2.3.4"
    )
    recorded = auth.AccountStore(tmp_path / "users.json").recent_activity(5)
    assert [(e["kind"], e["email"], e["detail"]) for e in recorded] == [
        ("signin", "aarav@example.com", "ip 1.2.3.4")
    ]


def test_admin_page_is_off_without_a_token(client, monkeypatch):
    monkeypatch.setattr(main, "settings", dataclasses.replace(settings, admin_token=""))
    response = client.get("/admin/activity")
    assert response.status_code == 403
    assert "ADMIN_TOKEN" in response.text


def test_admin_page_requires_the_exact_token(client, monkeypatch):
    monkeypatch.setattr(
        main, "settings", dataclasses.replace(settings, admin_token="s3cret-token")
    )
    signup(client)

    assert client.get("/admin/activity").status_code == 403
    assert client.get("/admin/activity", params={"token": "nope"}).status_code == 403

    page = client.get("/admin/activity", params={"token": "s3cret-token"})
    assert page.status_code == 200, page.text
    assert "aarav@example.com" in page.text
    assert "signup" in page.text
    assert page.headers["cache-control"] == "no-store"
