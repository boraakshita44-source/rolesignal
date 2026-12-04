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


def _make_docx(path, document_xml: str) -> None:
    import zipfile

    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", document_xml)


def _make_zip_without_document_xml(path: Path) -> None:
    import zipfile

    # A valid zip, but with no word/document.xml member - the case that must
    # surface as a clean 422, not a KeyError 500.
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("some_other.xml", "<unrelated-root/>")


def test_docx_round_trip_extracts_paragraphs(tmp_path):
    from app.resume import extract_text

    xml = (
        '<?xml version="1.0"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        '<w:p><w:r><w:t>Aarav Sharma</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Python and PostgreSQL</w:t></w:r></w:p>'
        "</w:body></w:document>"
    )
    path = tmp_path / "resume.docx"
    _make_docx(path, xml)

    text, pages = extract_text(path)
    assert pages == 1
    assert "Aarav Sharma" in text
    assert "Python and PostgreSQL" in text


def test_malformed_docx_fails_cleanly(tmp_path):
    from app.resume import extract_text

    # A .docx that is really a plain-text file: not a zip, so it must surface as
    # a ValueError (the API turns this into a 422), not a BadZipFile 500.
    path = tmp_path / "broken.docx"
    path.write_text("this is not a zip archive", encoding="utf-8")
    try:
        extract_text(path)
        raise AssertionError("expected a ValueError for a non-zip .docx")
    except ValueError:
        pass


def test_docx_missing_document_xml_fails_cleanly(tmp_path):
    from app.resume import extract_text

    path = tmp_path / "empty.docx"
    _make_zip_without_document_xml(path)
    try:
        extract_text(path)
        raise AssertionError("expected a ValueError for a docx without document.xml")
    except ValueError:
        pass


def test_corrupt_pdf_fails_cleanly(tmp_path):
    # A .pdf that is not a real PDF must surface as ValueError (API -> 422),
    # not a fitz/pypdf library exception (which would be a 500).
    from app.resume import extract_text

    path = tmp_path / "corrupt.pdf"
    path.write_text("%PDF-1.4 not actually a real pdf", encoding="utf-8")
    try:
        extract_text(path)
        raise AssertionError("expected a ValueError for a corrupt PDF")
    except ValueError:
        pass
