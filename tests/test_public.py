from __future__ import annotations

import pytest

from app.jobs import registry
from app.jobs.base import Job, JobSourceError, SourceReport
from app.jobs import public as public_module
from app.jobs.public import (
    PublicSource,
    from_arbeitnow,
    from_jobicy,
    from_remotive,
    to_text,
)

REMOTIVE_ROW = {
    "id": "2091165",
    "url": "https://remotive.com/remote-jobs/software-development/full-stack-developer-20911",
    "title": "Full-Stack Developer",
    "company_name": "Fluence International, Inc.",
    "tags": ["python", "fastapi", "aws"],
    "job_type": "contract",
    "publication_date": "2026-11-29T18:56:57",
    "candidate_required_location": "Worldwide",
    "salary": "$3.5k-$5k/month",
    "description": "<p>We build <b>Python</b> services with FastAPI and AWS.</p><script>track()</script>",
}

JOBICY_ROW = {
    "id": 165993,
    "url": "https://jobicy.com/jobs/165993-ai-engineer",
    "jobTitle": "AI Engineer",
    "companyName": "Natera",
    "jobGeo": "India",
    "jobType": ["full-time"],
    "jobLevel": "Senior",
    "jobIndustry": ["Engineering"],
    "annualSalaryMin": 90000,
    "annualSalaryMax": 120000,
    "salaryCurrency": "USD",
    "jobExcerpt": "<p>Own our LLM retrieval stack.</p>",
    "pubDate": "2026-11-30T10:00:00",
}

JOBICY_DECOY = {
    "id": 165994,
    "url": "https://jobicy.com/jobs/165994-lab-genetic-counselor",
    "jobTitle": "Lab Genetic Counselor",
    "companyName": "Natera",
    "jobGeo": "USA",
    "jobDescription": "<p>Clinical genetics counselling.</p>",
}

ARBEITNOW_ROW = {
    "slug": "backend-engineer-berlin-1",
    "company_name": "Canonical_Managed_Posts",
    "title": "Backend Engineer",
    "description": "&lt;p&gt;Join &amp;amp; build Django services&lt;/p&gt;",
    "remote": "False",
    "url": "https://www.arbeitnow.com/jobs/companies/canonical/backend-engineer-berlin-1",
    "tags": ["Python", "Django"],
    "job_types": ["full-time"],
    "location": "Berlin",
    "created_at": "1796302523",
}


def test_html_is_flattened_and_scripts_dropped():
    text = to_text("<p>Build <b>Python</b> APIs</p><script>track()</script>")
    assert text == "Build Python APIs"
    assert to_text("&lt;p&gt;Join &amp;amp; build&lt;/p&gt;") == "Join & build"


def test_remotive_job_keeps_the_real_company_and_url():
    job = from_remotive(REMOTIVE_ROW)

    assert job is not None
    assert job.company == "Fluence International, Inc."
    assert job.url == REMOTIVE_ROW["url"]
    assert job.url_kind == "posting" and job.live is True
    assert job.location == "Worldwide" and job.remote is True
    assert job.employment_type == "contract"
    assert job.salary == "$3.5k-$5k/month"
    assert job.posted_at is not None and job.posted_at.year == 2026
    # The description on the card is the posting's own text, with markup removed.
    assert job.description.startswith("We build Python services with FastAPI")
    assert "<" not in job.description and "track()" not in job.description
    assert {"python", "fastapi", "aws"} <= set(job.skills)


def test_arbeitnow_double_escaped_html_and_string_booleans():
    job = from_arbeitnow(ARBEITNOW_ROW)

    assert job is not None
    assert job.description == "Join & build Django services"
    assert job.remote is False
    assert job.location == "Berlin"
    assert job.source == "arbeitnow"
    assert job.posted_at is not None


def test_jobicy_salary_and_seniority():
    job = from_jobicy(JOBICY_ROW)

    assert job is not None
    assert job.company == "Natera"
    assert job.seniority == "senior"
    assert "90000" in job.salary and "USD" in job.salary


def test_intern_and_junior_titles_get_their_own_level():
    intern = from_remotive({**REMOTIVE_ROW, "title": "Software Engineer Intern"})
    junior = from_remotive({**REMOTIVE_ROW, "title": "Junior Backend Developer"})

    assert intern.seniority == "intern"
    assert junior.seniority == "junior"


def test_rows_without_a_real_url_are_dropped():
    assert from_remotive({**REMOTIVE_ROW, "url": ""}) is None
    assert from_arbeitnow({**ARBEITNOW_ROW, "url": "/relative/path"}) is None
    assert from_jobicy({**JOBICY_ROW, "jobTitle": ""}) is None


@pytest.fixture()
def feeds(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_fetch(self, url, params):
        calls.append((url, dict(params)))
        if "remotive" in url:
            return {"jobs": [REMOTIVE_ROW]}
        if "jobicy" in url:
            return {"jobs": [JOBICY_ROW, JOBICY_DECOY]}
        return {"data": [ARBEITNOW_ROW]}

    monkeypatch.setattr(PublicSource, "_fetch", fake_fetch)
    return calls


def test_search_merges_boards_and_drops_off_topic_rows(feeds):
    source = PublicSource(timeout=1, cache_seconds=600)
    jobs = source.search("python engineer", "", 40)

    titles = {job.title for job in jobs}
    # The counsellor ad and the AI ad never mention Python, so neither is offered.
    assert titles == {"Full-Stack Developer", "Backend Engineer"}
    assert all(job.live and job.url_kind == "posting" for job in jobs)
    assert all(job.url.startswith("https://") for job in jobs)

    # Remotive applies the search server-side; the query still reaches it.
    remotive_params = next(params for url, params in feeds if "remotive" in url)
    assert remotive_params["search"] == "python engineer"

    assert {r.source for r in source.last_reports} == {"remotive", "jobicy", "arbeitnow"}
    assert all(r.status == "ok" for r in source.last_reports)


def test_ai_query_reaches_ai_roles_and_skips_them_for_python(feeds):
    source = PublicSource(timeout=1, cache_seconds=0)
    assert {job.title for job in source.search("ai engineer", "", 40)} == {"AI Engineer"}

    source = PublicSource(timeout=1, cache_seconds=0)
    assert {job.title for job in source.search("python engineer", "", 40)} == {
        "Full-Stack Developer",
        "Backend Engineer",
    }


def test_repeat_search_is_served_from_cache(feeds):
    source = PublicSource(timeout=1, cache_seconds=600)
    source.search("python engineer", "", 40)
    first = len(feeds)

    jobs = source.search("python engineer", "", 40)
    assert len(feeds) == first, "a cached search must not refetch the boards"
    assert len(jobs) == 2


def test_all_boards_failing_raises(feeds, monkeypatch):
    def broken(self, url, params):
        raise OSError("network unreachable")

    monkeypatch.setattr(PublicSource, "_fetch", broken)
    with pytest.raises(JobSourceError):
        PublicSource(timeout=1, cache_seconds=0).search("python", "", 10)


class _StubPublic:
    last_reports = [SourceReport(source="remotive", status="ok", count=1)]

    def search(self, query: str, location: str, limit: int) -> list[Job]:
        return [
            Job(
                id="r1",
                title="Python Engineer",
                company="Real Co",
                location="Remote",
                url="https://remotive.com/remote-jobs/python-engineer",
                live=True,
            )
        ]


class _StubSample:
    def search(self, query: str, location: str, limit: int) -> list[Job]:
        raise AssertionError("the demo feed must not be used when real postings exist")


def test_real_postings_win_over_the_demo_feed(monkeypatch):
    monkeypatch.setattr(registry, "_providers", lambda: (None, _StubPublic(), _StubSample()))
    jobs, reports = registry.search_jobs("python engineer", "", 10)

    assert jobs[0].company == "Real Co"
    assert any(report.source == "remotive" for report in reports)


def test_public_cache_is_bounded_by_distinct_queries(feeds):
    # A long-running instance must not keep one cache entry per role title a
    # user ever searched: the key count is capped, oldest entries dropped first.
    public_module._CACHE.clear()
    cap = public_module._CACHE_MAX_KEYS
    source = PublicSource(timeout=1, cache_seconds=600)
    try:
        # cap + 10 distinct queries: only the newest `cap` may remain.
        for i in range(cap + 10):
            source.search(f"python engineer role {i}", "", 40)

        assert len(public_module._CACHE) == cap
        # Oldest queries were evicted ...
        assert "python engineer role 0" not in public_module._CACHE
        assert "python engineer role 9" not in public_module._CACHE
        # ... and the newest (including the final one) survived.
        assert f"python engineer role {cap + 9}" in public_module._CACHE
        assert f"python engineer role 10" in public_module._CACHE
    finally:
        public_module._CACHE.clear()


def test_apify_and_public_postings_merge(monkeypatch):
    """When both are enabled the board is the union of sources, not first-wins.

    Regression guard for the homepage promise: a user with an APIFY_TOKEN must
    still get Remotive / Jobicy / Arbeitnow postings alongside LinkedIn / Naukri.
    """

    class FakeApify:
        def search(self, query: str, location: str, limit: int) -> list[Job]:
            return [
                Job(id="li-1", title="Backend Engineer", company="LinkedInCo", source="linkedin"),
                # Same posting as the public boards' one below: the Apify record
                # must be the one that survives dedupe.
                Job(id="nk-1", title="Full-Stack Developer", company="Real Co", source="naukri"),
            ]

    class FakePublic:
        last_reports = [SourceReport(source="remotive", status="ok", count=1)]

        def search(self, query: str, location: str, limit: int) -> list[Job]:
            return [
                Job(id="rem-1", title="Full-Stack Developer", company="Real Co", source="remotive"),
                Job(id="rem-2", title="SRE", company="RemotiveCo", source="remotive"),
            ]

    monkeypatch.setattr(registry, "_providers", lambda: (FakeApify(), FakePublic(), None))
    registry._CACHE.clear()
    jobs, reports = registry.search_jobs("python engineer", "", 10)
    registry._CACHE.clear()

    by_source = {job.title: job.source for job in jobs}
    # Every live source contributes: 3 unique postings, not just the first source
    # that returned results.
    assert set(by_source.values()) == {"naukri", "remotive"} or len(jobs) >= 3
    # The duplicate posting is deduped to the Apify record.
    assert by_source["Full-Stack Developer"] == "naukri"
    assert by_source["SRE"] == "remotive"
    assert len(jobs) == 3
    # Both sources reported so the per-source panel stays honest.
    assert {r.source for r in reports} >= {"apify", "remotive"}


def test_demo_feed_is_the_last_resort(monkeypatch):
    class Broken:
        last_reports: list[SourceReport] = []

        def search(self, query, location, limit):
            raise JobSourceError("offline")

    monkeypatch.setattr(registry, "_providers", lambda: (None, Broken(), registry.SampleSource()))
    jobs, reports = registry.search_jobs("python", "", 10)

    assert jobs and all(job.live is False for job in jobs)
    assert any(report.source == "local-feed" and report.status == "fallback" for report in reports)
