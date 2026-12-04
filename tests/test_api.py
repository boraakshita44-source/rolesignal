from __future__ import annotations

from fastapi.testclient import TestClient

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


def upload() -> str:
    response = client.post(
        "/api/resume", files={"file": ("resume.txt", RESUME, "text/plain")}
    )
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


def test_health_reports_capabilities():
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert "model" in body and "apify" in body


def test_resume_upload_parses_profile():
    body = client.post(
        "/api/resume", files={"file": ("resume.txt", RESUME, "text/plain")}
    ).json()

    assert body["profile"]["email"] == "aarav.sharma@example.com"
    assert "python" in body["profile"]["skills"]
    assert body["parser"] in {"gpt-4o", "heuristic"}
    assert body["session_id"]


def test_rejects_unsupported_file_type():
    response = client.post(
        "/api/resume", files={"file": ("resume.exe", b"binary", "application/octet-stream")}
    )
    assert response.status_code == 415


def test_search_then_insights_pipeline():
    session_id = upload()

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
    assert insights["roadmap"]["generated_by"] in {"heuristic", "gpt-4o"}


def test_unknown_session_is_404():
    response = client.post("/api/jobs", json={"session_id": "does-not-exist", "query": "data"})
    assert response.status_code == 404
