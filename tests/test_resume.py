from __future__ import annotations

from app.resume import (
    detect_skills,
    estimate_years,
    heuristic_profile,
    load_resume,
    seniority_for,
)

RESUME_TEXT = """AARAV SHARMA
Senior Backend Engineer
Pune, India | aarav.sharma@example.com | +91 98765 43210

SUMMARY
Backend engineer with 6 years of experience building Python services and
retrieval-augmented search for fintech products.

EXPERIENCE
Senior Backend Engineer | Fintech Labs | 2021 - Present
- Led migration of 40 services to FastAPI and Docker on AWS.
- Built a document search service with LangChain, embeddings and a vector database.
Backend Engineer | Neighbourhood Tech | 2019 - 2021
- Built PostgreSQL-backed REST APIs in Python and Flask.

SKILLS
Python, FastAPI, PostgreSQL, Redis, Kafka, Docker, AWS, LangChain, RAG, git

EDUCATION
B.Tech in Computer Science, Pune Institute of Technology, 2019
"""


def test_heuristic_profile_extracts_core_fields():
    profile = heuristic_profile(RESUME_TEXT, "aarav_sharma.pdf")

    assert profile.email == "aarav.sharma@example.com"
    assert "python" in profile.skills
    assert "postgresql" in profile.skills
    assert "langchain" in profile.skills
    assert profile.years_experience == 6
    assert profile.seniority == "senior"
    assert profile.name.upper().startswith("AARAV")
    assert profile.location.lower() == "pune"


def test_estimate_years_prefers_explicit_experience():
    assert estimate_years("Software Engineer 2016 - 2020") == 4
    assert estimate_years("8 years of experience in backend systems") == 8
    assert estimate_years("no dates here") is None


def test_open_ended_role_runs_until_the_current_year():
    from datetime import datetime, timezone

    year = datetime.now(timezone.utc).year
    # "2022 - Present" must count up to today, not a hard-coded year.
    assert estimate_years(f"Software Engineer 2022 - Present") == year - 2022


FRESHER_TEXT = """RIYA SHARMA
Pune, India | riya.sharma@example.com | +91 90000 12345

OBJECTIVE
Entry-level software developer looking for a first full-time role.

EDUCATION
B.Tech in Computer Science, Pune Institute of Technology, 2021 - 2025

PROJECTS
- Built a Flask todo app backed by PostgreSQL.

SKILLS
Python, Flask, PostgreSQL, git, HTML, CSS
"""


def test_education_dates_are_not_work_experience():
    # A degree that ran from 2021 to 2025 is not four years of employment.
    assert estimate_years(FRESHER_TEXT) is None

    profile = heuristic_profile(FRESHER_TEXT, "riya_sharma.pdf")
    assert profile.years_experience is None
    assert profile.seniority == "intern"


def test_single_year_internship_is_entry_level():
    text = "EXPERIENCE\nSoftware Engineer Intern | Acme | Jun 2025 - Aug 2025"
    assert estimate_years(text) == 0
    assert seniority_for(0) == "intern"
    assert seniority_for(1) == "junior"


def test_detect_skills_respects_word_boundaries():
    skills = detect_skills("We use Go and Rust, not gossip or rustle.")
    assert "go" in skills
    assert "rust" in skills
    assert "gossip" not in skills


def test_pdf_text_extraction_round_trip(tmp_path):
    import fitz

    from app.config import settings

    path = tmp_path / "resume.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((56, 80), "PRIYA NAIR", fontsize=14)
    page.insert_text((56, 100), "priya.nair@example.com", fontsize=10)
    page.insert_text((56, 120), "Data Scientist with 4 years of experience.", fontsize=10)
    page.insert_text((56, 140), "Skills: Python, SQL, scikit-learn, statistics", fontsize=10)
    doc.save(str(path))
    doc.close()

    profile, parser, pages = load_resume(path)

    # With an LLM key configured the parser is the model id; without one it
    # degrades to the offline heuristic. Assert against whichever is active.
    assert pages == 1
    assert parser in {"heuristic", settings.openai_model}
    assert profile.email == "priya.nair@example.com"
    assert "python" in profile.skills
    assert profile.years_experience == 4
    assert profile.seniority == "mid"
