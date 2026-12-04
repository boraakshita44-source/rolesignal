from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.jobs.base import Job
from app.matching import canon, job_level, job_min_years, rank_jobs, score_job
from app.resume import ResumeProfile

NOW = datetime.now(timezone.utc)

PROFILE = ResumeProfile(
    name="Aarav Sharma",
    location="Pune, India",
    headline="Senior Backend Engineer",
    years_experience=6,
    seniority="senior",
    skills=["python", "fastapi", "postgresql", "docker", "aws", "langchain", "rag", "redis"],
    titles=["backend engineer"],
)


def make_job(**overrides) -> Job:
    defaults = dict(
        id="j1",
        title="Senior Backend Engineer",
        company="Fintech Labs",
        location="Pune, India",
        skills=["python", "fastapi", "postgresql", "docker"],
        nice_to_have=["redis"],
        posted_at=NOW - timedelta(hours=2),
        live=True,
    )
    defaults.update(overrides)
    return Job(**defaults)


def test_alias_canonicalisation():
    assert canon("NodeJS") == "node.js"
    assert canon("Postgres") == "postgresql"
    assert canon("GenAI") == "llm"
    assert canon("  System  Design ") == "system design"


def test_matched_and_missing_skills():
    match = score_job(PROFILE, make_job(skills=["python", "fastapi", "kubernetes", "kafka"]))

    assert match.matched_skills == ["fastapi", "python"]
    assert match.missing_skills == ["kafka", "kubernetes"]
    assert match.extra_skills == ["redis"]
    assert 0 < match.score <= 100


def test_relevant_job_outscores_unrelated_one():
    relevant = score_job(PROFILE, make_job())
    unrelated = score_job(
        PROFILE,
        make_job(
            id="j2",
            title="Computer Vision Engineer",
            location="Hyderabad, India",
            skills=["opencv", "c++", "computer vision", "deep learning"],
            nice_to_have=["tensorflow"],
            posted_at=NOW - timedelta(days=20),
        ),
    )

    assert relevant.score > unrelated.score
    assert relevant.fit in {"Strong", "Good"}
    assert any("required skills matched" in reason for reason in relevant.reasons)


def test_ranking_is_descending_and_limited():
    jobs = [
        make_job(id="a"),
        make_job(id="b", title="Junior Python Developer", skills=["python", "sql"], seniority="junior"),
        make_job(id="c", title="Data Engineer", location="Remote - India", remote=True,
                 skills=["python", "spark", "airflow"]),
    ]
    matches = rank_jobs(PROFILE, jobs, limit=2)

    assert len(matches) == 2
    scores = [m.score for m in matches]
    assert scores == sorted(scores, reverse=True)
    assert all(0 <= score <= 100 for score in scores)


def test_remote_job_gets_location_credit():
    remote = score_job(PROFILE, make_job(location="Remote - India", remote=True))
    assert remote.breakdown["location"] >= 9
    assert any("Remote" in reason for reason in remote.reasons)


FRESHER = ResumeProfile(
    name="Riya Sharma",
    location="Pune, India",
    headline="Software Developer",
    years_experience=0,
    seniority="intern",
    skills=["python", "flask", "postgresql", "git"],
    titles=["software developer"],
)


def test_level_is_read_from_the_title_when_the_field_is_empty():
    assert job_level(make_job(title="Senior Software Engineer", seniority="")) == "senior"
    assert job_level(make_job(title="Software Engineer Intern", seniority="")) == "intern"
    assert job_level(make_job(title="Backend Engineer", seniority="")) == ""
    assert job_level(make_job(title="Backend Engineer", seniority="Mid-Senior level")) == "senior"


def test_fresher_only_sees_intern_and_junior_postings():
    jobs = [
        make_job(id="intern", title="Software Engineer Intern", seniority="intern",
                 skills=["python", "flask"]),
        make_job(id="junior", title="Junior Software Developer", seniority="junior",
                 skills=["python", "flask", "postgresql"]),
        make_job(id="senior", title="Senior Software Engineer", seniority="senior",
                 skills=["python", "flask", "postgresql"]),
        make_job(id="lead", title="Lead Software Engineer", seniority="lead"),
    ]

    matches = rank_jobs(FRESHER, jobs, limit=10, min_score=0.0)

    assert {match.job.id for match in matches} == {"intern", "junior"}


def test_fresher_never_sees_ads_asking_for_five_or_more_years():
    jobs = [
        make_job(
            id="years",
            title="Machine Learning Engineer",
            description="Requirements: 5-10 years of experience building ML systems.",
        ),
        make_job(
            id="entry",
            title="Software Developer",
            description="0-2 years of experience. Freshers welcome.",
        ),
    ]

    matches = rank_jobs(FRESHER, jobs, limit=10, min_score=0.0)

    assert {match.job.id for match in matches} == {"entry"}


def test_fresher_board_rejects_ads_that_never_name_a_level():
    # Citi/JPMorgan style: a plain "Software Engineer" title, no level word and
    # no year count anywhere in the body.
    job = make_job(
        id="vague",
        title="Software Engineer",
        description="Strong hands-on experience with Java, Spring and cloud.",
    )

    assert rank_jobs(FRESHER, [job], limit=10, min_score=0.0) == []


def test_years_far_down_a_long_ad_still_reach_the_fresher_filter():
    long_ad = "About us. " * 200 + "Requirements: 4-7 years of hands-on experience."
    job = make_job(title="Software Engineer", description=long_ad)

    assert job_min_years(job) == 4.0
    assert rank_jobs(FRESHER, [job], limit=10, min_score=0.0) == []


def test_stated_years_do_not_hide_postings_from_a_matching_candidate():
    job = make_job(title="Backend Engineer", description="5+ years of experience required.")

    matches = rank_jobs(PROFILE, [job], limit=5, min_score=0.0)

    assert [match.job.id for match in matches] == ["j1"]


def test_no_in_band_postings_never_fall_back_to_senior_ads():
    jobs = [make_job(id="senior", title="Senior Software Engineer", seniority="senior")]
    assert rank_jobs(FRESHER, jobs, limit=10, min_score=0.0) == []


def test_experienced_candidate_skips_intern_ads():
    jobs = [
        make_job(id="intern", title="Software Engineer Intern", seniority="intern"),
        make_job(id="senior", title="Senior Backend Engineer"),
        make_job(id="lead", title="Staff Backend Engineer", seniority="lead"),
    ]

    matches = rank_jobs(PROFILE, jobs, limit=10, min_score=0.0)

    assert "intern" not in {match.job.id for match in matches}
    assert {"senior", "lead"} <= {match.job.id for match in matches}
