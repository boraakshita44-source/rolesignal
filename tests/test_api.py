from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.llm as llm
from app.main import app

client = TestClient(app)

RESUME = """AARAV SHARMA
Senior Backend Engineer
Pune, India | aarav.sharma@example.com | +91 98765 43210

SUMMARY
Backend engineer with 6 years of experience building Python services and
retrieval-augmented search for fintech products.

EXPERIENCE
Senior Backend Engineer | Fintech Labs | 2021 - Present
- Led migration of 40 services to FastAPI and Docker on AWS.
- Built a document search service with LangChain, embeddings and a vector database.

SKILLS
Python, FastAPI, PostgreSQL, Redis, Kafka, Docker, AWS, LangChain, RAG, git
"""


def upload(monkeypatch) -> str:
    # Deterministic: force the offline parser so a configured LLM key never
    # makes the pipeline tests flaky or slow.
    monkeypatch.setattr(llm, "enabled", lambda: False)
    response = client.post(
        "/api/resume", files={"file": ("resume.txt", RESUME, "text/plain")}
    )
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


def test_health_is_minimal():
    body = client.get("/api/health").json()
    assert body == {"status": "ok"}


def test_meta_returns_capabilities():
    body = client.get("/api/meta").json()
    assert "model" in body and "apify" in body
    assert body["model"]["enabled"] in (True, False)
    assert body["apify"]["enabled"] in (True, False)


def test_resume_upload_parses_profile(monkeypatch):
    # Force the deterministic offline parser so the extracted fields are stable
    # regardless of whether a live LLM key is configured.
    monkeypatch.setattr(llm, "enabled", lambda: False)
    body = client.post(
        "/api/resume", files={"file": ("resume.txt", RESUME, "text/plain")}
    ).json()

    assert body["profile"]["email"] == "aarav.sharma@example.com"
    assert "python" in body["profile"]["skills"]
    assert body["parser"] == "heuristic"
    assert body["session_id"]


def test_rejects_unsupported_file_type():
    response = client.post(
        "/api/resume", files={"file": ("resume.exe", b"binary", "application/octet-stream")}
    )
    assert response.status_code == 415


def test_oversized_upload_is_rejected_without_buffering_the_whole_file(monkeypatch):
    import dataclasses

    from app import main
    from app.config import settings

    monkeypatch.setattr(main, "settings", dataclasses.replace(settings, max_upload_mb=1))
    oversize = b"x" * (2 * 1024 * 1024)  # 2 MB against a 1 MB limit
    response = client.post(
        "/api/resume", files={"file": ("big.txt", oversize, "text/plain")}
    )
    assert response.status_code == 413

    empty = client.post("/api/resume", files={"file": ("empty.txt", b"", "text/plain")})
    assert empty.status_code == 400


def test_search_then_insights_pipeline(monkeypatch):
    session_id = upload(monkeypatch)

    search = client.post(
        "/api/jobs",
        json={"session_id": session_id, "query": "AI engineer", "location": ""},
    )
    assert search.status_code == 200, search.text
    body = search.json()

    assert body["count"] > 0
    assert body["matches"]
    scores = [match["score"] for match in body["matches"]]
    assert scores == sorted(scores, reverse=True)
    assert body["reports"], "a source report should always be present"

    insights = client.post("/api/insights", json={"session_id": session_id}).json()
    assert insights["gap"]["target_role"]
    assert isinstance(insights["gap"]["gaps"], list)
    assert len(insights["roadmap"]["phases"]) >= 3
    assert insights["roadmap"]["generated_by"] in {"heuristic", "gpt-4o", "openai/gpt-oss-20b"}


def test_unknown_session_is_404():
    response = client.post("/api/jobs", json={"session_id": "does-not-exist", "query": "data"})
    assert response.status_code == 404
