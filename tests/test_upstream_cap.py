from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.jobs.registry as registry
import app.llm as llm
import app.upstream as upstream
from app.config import Settings
from app.jobs.base import Job, SourceReport
from app.matching import JobMatch
from app.config import settings
from app.main import app
from app.resume import ResumeProfile
from app.store import store


@pytest.fixture(autouse=True)
def _restore_budget():
    # Several tests deliberately exhaust the *global* UpstreamBudget; without a
    # teardown an exhausted cap leaks into whatever test module runs next and
    # turns its 200s into 503s (order-dependent failures).
    yield
    upstream.reset_for_tests(settings.upstream_daily_cap)


class _StubPublic:
    """In-memory feed so these tests never touch the network or bill Apify."""

    last_reports = [SourceReport(source="stub", status="ok", count=3)]

    def search(self, query: str, location: str, limit: int) -> list[Job]:
        return [
            Job(
                id=f"stub-{i}",
                title="Backend Engineer",
                company="StubCo",
                location=location or "Remote",
                remote=True,
                live=True,
                url="https://example.com/stub",
                url_kind="search",
                source="stub",
                skills=["python"],
                description="python backend role",
            )
            for i in range(3)
        ]


@pytest.fixture()
def client(monkeypatch):
    # No live Apify or public boards: a fresh scrape is simulated by the in-memory
    # feed, so nothing bills and nothing hits the network.
    monkeypatch.setattr(
        registry, "_providers", lambda: (None, _StubPublic(), registry.SampleSource())
    )
    registry._CACHE.clear()
    yield TestClient(app)
    registry._CACHE.clear()


def _new_session() -> "store.Session":
    profile = ResumeProfile(
        name="T", headline="Backend Engineer", location="Nowhere", skills=["python"]
    )
    return store.create(profile, "t.txt", "heuristic", 1)


def _exhaust():
    """A budget that is genuinely exhausted (cap of 1, already used)."""
    budget = upstream.reset_for_tests(1)
    assert budget.try_charge()
    assert budget.exhausted
    return budget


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
    upstream.reset_for_tests(100)
    assert client.post("/api/jobs", json=body).status_code == 200

    # Now exhaust the cap and repeat the identical query: it is a cache hit, so it
    # must keep working for free instead of 503-ing.
    _exhaust()
    response = client.post("/api/jobs", json=body)
    assert response.status_code == 200, response.text


def test_free_feeds_keep_working_when_apify_disabled(client, monkeypatch):
    # With Apify off the boards are keyless (free), so an exhausted cap must not
    # block the search - there is nothing billable to gate.
    _exhaust()
    monkeypatch.setattr(Settings, "apify_enabled", property(lambda self: False))

    session = _new_session()
    response = client.post(
        "/api/jobs",
        json={"session_id": session.id, "query": "free-board-role", "location": "Nowhere"},
    )
    assert response.status_code == 200, response.text


def test_llm_repeats_are_served_from_cache_without_charging():
    budget = upstream.reset_for_tests(1)  # only one paid call allowed today
    llm._LLM_CACHE.clear()

    original_post = llm._post
    llm._post = lambda payload, timeout=None: {"choices": [{"message": {"content": "ok"}}]}
    try:
        assert llm.chat("sys", "prompt-one") == "ok"
        assert budget.used() == 1
        # Identical prompt: a cache hit, so no further charge.
        assert llm.chat("sys", "prompt-one") == "ok"
        assert budget.used() == 1
        # A different prompt is not cached and the cap is now exhausted.
        with pytest.raises(upstream.UpstreamLimitReached):
            llm.chat("sys", "prompt-two")
    finally:
        llm._post = original_post
        upstream.reset_for_tests(999)


def test_insights_503s_when_llm_cap_exhausted(client, monkeypatch):
    _exhaust()
    monkeypatch.setattr(Settings, "apify_enabled", property(lambda self: False))
    monkeypatch.setattr(Settings, "llm_enabled", property(lambda self: True))
    llm._LLM_CACHE.clear()

    # A session that already has matches skips the (free) feed scrape and goes
    # straight to the model - which is the part the cap must stop.
    session = _new_session()
    session.matches = [
        JobMatch(job=Job(id="m1", title="Backend Engineer", company="StubCo"), score=80, fit="Strong")
    ]

    response = client.post(
        "/api/insights", json={"session_id": session.id, "target_role": "unique-role-cap"}
    )
    assert response.status_code == 503
    assert "Retry-After" in response.headers
