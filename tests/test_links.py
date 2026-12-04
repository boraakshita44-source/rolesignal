from __future__ import annotations

import json
from urllib.parse import urlsplit

from app.config import DATA_DIR
from app.jobs.links import is_http_url, linkedin_url, naukri_url, search_url
from app.jobs.sample import SampleSource


def test_linkedin_link_is_a_live_search_with_encoded_keywords():
    url = linkedin_url("Full Stack Developer (React + Python)", "Bengaluru, India")
    parts = urlsplit(url)

    assert parts.scheme == "https" and parts.netloc == "www.linkedin.com"
    assert parts.path == "/jobs/search/"
    assert "keywords=Full+Stack+Developer+%28React+%2B+Python%29" in parts.query
    assert "location=Bengaluru" in parts.query


def test_remote_location_is_not_used_as_a_city_filter():
    assert "location=" not in linkedin_url("Frontend Engineer", "Remote - India")
    assert naukri_url("Frontend Engineer", "Remote - India").endswith("/frontend-engineer-jobs")


def test_naukri_link_is_a_listing_page_not_a_fake_posting_slug():
    assert naukri_url("Machine Learning Engineer", "Bengaluru, India") == (
        "https://www.naukri.com/machine-learning-engineer-jobs-in-bengaluru"
    )


def test_search_url_picks_the_platform():
    assert "naukri.com" in search_url("naukri", "Data Scientist", "Pune, India")
    assert "linkedin.com" in search_url("linkedin", "Data Scientist", "Pune, India")


def test_is_http_url_rejects_junk():
    assert is_http_url("https://www.linkedin.com/jobs/view/123/")
    assert not is_http_url("")
    assert not is_http_url("/jobs/view/123")
    assert not is_http_url("linkedin.com/jobs/view/123")
    assert not is_http_url(None)


def test_feed_rows_carry_no_invented_posting_urls():
    rows = json.loads((DATA_DIR / "jobs.json").read_text(encoding="utf-8"))
    assert rows
    assert all("url" not in row for row in rows), "demo rows must not store fabricated links"


def test_every_feed_job_resolves_to_a_platform_search_page():
    jobs = SampleSource().search("", "", limit=100)
    assert len(jobs) >= 30

    for job in jobs:
        assert is_http_url(job.url), job.url
        assert job.url_kind == "search"
        host = urlsplit(job.url).netloc
        expected = "naukri.com" if job.source == "naukri" else "linkedin.com"
        assert expected in host, (job.source, job.url)
