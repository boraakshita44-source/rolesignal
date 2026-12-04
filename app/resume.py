"""Resume text extraction (PyMuPDF) and structured parsing (LLM + heuristic fallback)."""

from __future__ import annotations

import logging
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree

from pydantic import BaseModel, Field

from . import llm
from .config import settings

log = logging.getLogger(__name__)

TEXT_SUFFIXES = {".txt", ".md", ".text"}
SUPPORTED_SUFFIXES = TEXT_SUFFIXES | {".pdf", ".docx"}


class Role(BaseModel):
    title: str = ""
    company: str = ""
    period: str = ""
    highlights: list[str] = Field(default_factory=list)


class Education(BaseModel):
    degree: str = ""
    institution: str = ""
    year: str = ""


class ResumeProfile(BaseModel):
    name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    headline: str = ""
    summary: str = ""
    years_experience: float | None = None
    seniority: str = ""
    skills: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    roles: list[Role] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    titles: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Text extraction
# --------------------------------------------------------------------------- #


def extract_text(path: Path | str) -> tuple[str, int]:
    """Return (text, page_count) for a supported resume file."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(
            f"Unsupported file type '{suffix or 'none'}'. Upload a PDF, DOCX, TXT or MD file."
        )

    if suffix in TEXT_SUFFIXES:
        return path.read_text(encoding="utf-8", errors="replace"), 1

    if suffix == ".docx":
        return _docx_text(path), 1

    return _pdf_text(path)


def _pdf_text(path: Path) -> tuple[str, int]:
    # A corrupt or unopenable PDF must read as a 422, not a 500: the parser
    # errors here are library-specific (fitz.FileDataError, pypdf.PdfReadError)
    # and are not ValueError, so normalize them before returning to the caller.
    try:
        import fitz  # PyMuPDF

        with fitz.open(str(path)) as doc:
            pages = [page.get_text("text") for page in doc]
            return "\n".join(pages), doc.page_count
    except ImportError:  # pragma: no cover - pypdf fallback keeps the app usable
        from pypdf import PdfReader

        try:
            reader = PdfReader(str(path))
            pages = [page.extract_text() or "" for page in reader.pages]
            return "\n".join(pages), len(reader.pages)
        except Exception as exc:
            raise ValueError("This PDF could not be read (corrupt or password-protected).") from exc
    except Exception as exc:  # fitz.FileDataError et al. -> clean 422
        raise ValueError("This PDF could not be read (corrupt or password-protected).") from exc


# DOCX is a zip of XML. Two untrusted-input hazards: a .docx that is not a real
# zip (renamed file, corrupt) must fail as a clean 422, and the document.xml
# entry must not be fully inflated - a small .docx can carry hundreds of MB of
# zip-bomb XML and OOM the instance. Five MB of document XML is a few thousand
# pages, far beyond any resume.
_DOCX_XML_LIMIT = 5 * 1024 * 1024


def _docx_text(path: Path) -> str:
    """DOCX is a zip of XML; read word/document.xml with the stdlib."""
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise ValueError(
            "This .docx file is not a valid Word document (corrupt or renamed file)."
        ) from exc
    with archive:
        if "word/document.xml" not in archive.namelist():
            raise ValueError(
                "This .docx file is missing word/document.xml (corrupt or renamed file)."
            )
        # Read only what we allow: ZipExtFile.read(n) decompresses at most n bytes.
        data = archive.open("word/document.xml").read(_DOCX_XML_LIMIT + 1)
    if len(data) > _DOCX_XML_LIMIT:
        raise ValueError("This .docx file's document.xml is too large to parse safely.")

    root = ElementTree.fromstring(data)
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paragraphs = []
    for para in root.iter(f"{ns}p"):
        text = "".join(node.text or "" for node in para.iter(f"{ns}t"))
        if text.strip():
            paragraphs.append(text.strip())
    return "\n".join(paragraphs)


def clean_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# --------------------------------------------------------------------------- #
# Skill vocabulary + heuristics
# --------------------------------------------------------------------------- #

SKILL_VOCAB = [
    # languages
    "python", "java", "javascript", "typescript", "c++", "c#", "go", "rust", "kotlin",
    "swift", "ruby", "php", "scala", "sql", "bash", "r", "matlab", "dart",
    # web / frontend
    "react", "next.js", "vue", "angular", "svelte", "html", "css", "tailwind",
    "redux", "node.js", "express", "fastapi", "flask", "django", "spring boot",
    "graphql", "rest api", "webpack", "vite", "streamlit",
    # data / ml
    "machine learning", "deep learning", "nlp", "computer vision", "pytorch",
    "tensorflow", "scikit-learn", "pandas", "numpy", "spark", "hadoop", "kafka",
    "airflow", "dbt", "snowflake", "databricks", "data pipeline", "etl",
    "feature engineering", "model deployment", "mlops", "xgboost", "lightgbm",
    "langchain", "langgraph", "rag", "vector database", "pinecone", "faiss",
    "embeddings", "prompt engineering", "openai api", "fine-tuning", "llm",
    "hugging face", "transformer", "opencv", "statistics", "a/b testing",
    # cloud / infra
    "aws", "gcp", "azure", "docker", "kubernetes", "terraform", "github actions",
    "ci/cd", "linux", "nginx", "redis", "postgresql", "mysql", "mongodb",
    "elasticsearch", "dynamodb", "s3", "lambda", "cloudflare", "serverless",
    "microservices", "rabbitmq", "celery", "monitoring", "grafana", "prometheus",
    # practices / product
    "git", "agile", "scrum", "unit testing", "pytest", "selenium", "playwright",
    "system design", "api design", "code review", "data structures", "algorithms",
    "jira", "figma", "product management", "stakeholder management", "tableau",
    "power bi", "excel", "looker", "analytics",
]

_TITLE_VOCAB = [
    "software engineer", "software developer", "backend engineer", "frontend engineer",
    "full stack developer", "full stack engineer", "data scientist", "data analyst",
    "data engineer", "machine learning engineer", "ml engineer", "ai engineer",
    "genai engineer", "devops engineer", "site reliability engineer", "cloud engineer",
    "product manager", "business analyst", "qa engineer", "solutions architect",
    "research engineer", "analytics engineer", "platform engineer", "tech lead",
]

# Sections where a line mentioning a job title is not an employment entry.
_SECTION_SKIP = (
    "education", "academic", "qualification", "certification", "certificate",
    "license", "award", "publication", "achievement", "project", "volunteer",
)
_SECTION_EXPERIENCE = (
    "experience", "employment", "work history", "professional background", "career",
)

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?:(?:\+?\d{1,3}[\s-]?)?(?:\(?\d{2,5}\)?[\s-]?)?\d{3,5}[\s-]?\d{4})")
_YEARS = re.compile(r"(\d{1,2})(?:\.\d)?\+?\s*(?:years?|yrs?)\s*(?:of\s*)?(?:experience|exp)", re.I)
_DATE_RANGE = re.compile(
    r"(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*)?((?:19|20)\d{2})"
    r"\s*[-–to]+\s*(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*)?"
    r"((?:19|20)\d{2}|present|current)",
    re.I,
)
_LOCATION_HINTS = [
    "bengaluru", "bangalore", "pune", "mumbai", "delhi", "noida", "gurugram",
    "gurgaon", "hyderabad", "chennai", "kolkata", "ahmedabad", "jaipur", "indore",
    "remote", "san francisco", "new york", "seattle", "austin", "london", "berlin",
    "toronto", "singapore", "dubai",
]


def seniority_for(years: float | None) -> str:
    """Map years of experience onto the levels the matcher understands.

    Under a year is entry level (internships and freshers), never "junior": a
    fresher must not be matched against senior postings.
    """
    if years is None:
        return ""
    if years < 1:
        return "intern"
    if years < 2:
        return "junior"
    if years < 5:
        return "mid"
    if years < 8:
        return "senior"
    return "lead"


def detect_skills(text: str) -> list[str]:
    haystack = f" {text.lower()} "
    found: list[str] = []
    for skill in SKILL_VOCAB:
        pattern = r"(?<![\w.+#])" + re.escape(skill) + r"(?![\w+#])"
        if re.search(pattern, haystack):
            found.append(skill)
    return found


def detect_titles(text: str) -> list[str]:
    haystack = text.lower()
    hits = [title for title in _TITLE_VOCAB if title in haystack]
    if hits:
        return hits[:6]
    # Fall back to capitalised lines that look like job titles.
    candidates = []
    for line in text.splitlines():
        line = line.strip(" -–|•\t")
        if 3 < len(line) < 60 and any(
            word in line.lower()
            for word in ("engineer", "developer", "analyst", "scientist", "manager", "architect")
        ):
            candidates.append(line)
    return candidates[:6]


# Section headings let us tell education and project dates apart from real
# employment. Without them a 2021-2025 degree reads as four years of work.
_HEADING_KIND = {
    "experience": "work",
    "work experience": "work",
    "professional experience": "work",
    "relevant experience": "work",
    "employment": "work",
    "employment history": "work",
    "work history": "work",
    "career history": "work",
    "internships": "work",
    "internship experience": "work",
    "education": "education",
    "academics": "education",
    "academic background": "education",
    "academic qualifications": "education",
    "qualifications": "education",
    "skills": "other",
    "technical skills": "other",
    "core skills": "other",
    "projects": "other",
    "personal projects": "other",
    "academic projects": "other",
    "certifications": "other",
    "certificates": "other",
    "courses": "other",
    "awards": "other",
    "achievements": "other",
    "publications": "other",
    "languages": "other",
    "interests": "other",
    "hobbies": "other",
    "summary": "other",
    "professional summary": "other",
    "objective": "other",
    "career objective": "other",
    "profile": "other",
    "about": "other",
    "about me": "other",
    "contact": "other",
    "personal details": "other",
}

# A fresher resume often says so in words when there are no dates to total.
_FRESHER = re.compile(
    r"\b(fresher|entry[- ]level|recent graduate|new grad|graduate trainee|"
    r"looking for (?:an? )?internship|seeking (?:an? )?(?:internship|entry[- ]level)|"
    r"open to internships?)\b",
    re.I,
)

_LEVEL_WORDS = (
    ("intern", re.compile(r"\b(intern|internship|trainee|apprentice|fresher)\b", re.I)),
    ("junior", re.compile(r"\b(junior|jr|associate|entry)\b", re.I)),
    ("lead", re.compile(r"\b(lead|principal|staff|head|director|chief|vp|manager|architect)\b", re.I)),
    ("senior", re.compile(r"\b(senior|sr)\b", re.I)),
)


def _heading_kind(line: str) -> str:
    text = line.strip().strip("•-–—*|+ \t")
    if not text or len(text) > 45 or text.endswith((".", ",", ";")):
        return ""
    key = " ".join(text.lower().strip(":").split())
    if key in _HEADING_KIND:
        return _HEADING_KIND[key]
    # "EXPERIENCE & PROJECTS", "WORK EXPERIENCE / INTERNSHIPS"
    return _HEADING_KIND.get(re.split(r"\s*[&/]\s*", key)[0], "")


def split_sections(text: str) -> tuple[str, str, bool, bool]:
    """(work body, education body, work heading seen, any heading seen)."""
    work: list[str] = []
    education: list[str] = []
    current = ""
    has_work = has_any = False
    for line in text.splitlines():
        kind = _heading_kind(line)
        if kind:
            current = kind
            has_any = True
            has_work = has_work or kind == "work"
            continue
        if current == "work":
            work.append(line)
        elif current == "education":
            education.append(line)
    return "\n".join(work), "\n".join(education), has_work, has_any


def infer_seniority(
    years: float | None, roles: list[Role], titles: list[str], text: str = ""
) -> str:
    """Level from stated years, else from a title, else entry level.

    Unknown is never guessed upward: a fresher resume with no dated employment
    must not be treated as mid/senior because a date could not be parsed.
    """
    if years is not None:
        return seniority_for(years)
    for title in titles:
        for level, pattern in _LEVEL_WORDS:
            if pattern.search(title):
                return level
    if any(role.period for role in roles):
        return ""  # a work history exists, we just cannot total it
    if _FRESHER.search(text) or not roles:
        return "intern"
    return ""


def estimate_years(text: str) -> float | None:
    """Stated total when present, else employment spans from the work section.

    Education and project dates are not work experience, so a degree that ran
    from 2021 to 2025 cannot turn a fresher into a mid-level engineer.
    """
    work, _, has_work, has_any = split_sections(text)
    if has_work:
        scope = work
    elif has_any:
        scope = ""  # headings, but no employment section: nothing dated to count
    else:
        scope = text  # a bare snippet without headings, e.g. "2016 - 2020"

    explicit = [float(m.group(1)) for m in _YEARS.finditer(text)]

    intervals: list[tuple[int, int]] = []
    current_year = datetime.now(timezone.utc).year
    for match in _DATE_RANGE.finditer(scope):
        start = int(match.group(1))
        is_open = match.group(2).lower() in {"present", "current"}
        # Open-ended roles run until today, not a hard-coded year.
        end = current_year if is_open else int(match.group(2))
        if 1990 <= start <= end <= current_year + 1:
            intervals.append((start, end))

    if explicit:
        value = max(explicit)
    elif intervals:
        intervals.sort()
        merged = [list(intervals[0])]
        for start, end in intervals[1:]:
            if start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        value = float(sum(end - start for start, end in merged))
    else:
        return None

    return round(min(value, 45.0), 1)


def _section_lines(text: str, headings: tuple[str, ...]) -> list[str]:
    lines = text.splitlines()
    out: list[str] = []
    capture = False
    for line in lines:
        stripped = line.strip()
        lowered = stripped.lower().strip(":")
        is_heading = any(lowered == h or lowered.startswith(h + " ") for h in headings)
        if is_heading:
            capture = True
            continue
        if capture:
            if stripped and stripped.isupper() and len(stripped) < 40:
                break
            if stripped:
                out.append(stripped)
            elif len(out) > 0 and len(out) < 2:
                continue
    return out[:12]


def heuristic_profile(text: str, filename: str = "") -> ResumeProfile:
    """Deterministic parser used when no API key is configured (or the call fails)."""
    cleaned = clean_text(text)
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]

    email_match = _EMAIL.search(cleaned)
    phone_match = _PHONE.search(cleaned)
    location = ""
    lowered = cleaned.lower()
    for hint in _LOCATION_HINTS:
        if re.search(r"\b" + re.escape(hint) + r"\b", lowered):
            location = hint.title()
            break

    titles = detect_titles(cleaned)
    skills = detect_skills(cleaned)
    years = estimate_years(cleaned)

    name = ""
    for line in lines[:4]:
        if "@" in line or re.search(r"\d{4,}", line):
            continue
        words = line.split()
        if 1 < len(words) <= 4 and all(w[0].isupper() or w[0] in ".'-" for w in words if w):
            name = line.strip("|•- ")
            break
    if not name and filename:
        name = Path(filename).stem.replace("_", " ").replace("-", " ").title()

    summary_lines = _section_lines(
        cleaned, ("summary", "profile", "objective", "about", "professional summary")
    )
    summary = " ".join(summary_lines)[:400]
    if not summary and len(lines) > 1:
        summary = " ".join(lines[1:4])[:300]

    roles: list[Role] = []
    seen_titles: set[str] = set()
    skip_section = False
    for line in lines:
        heading = line.lower().strip(" :")
        if any(heading.startswith(name) for name in _SECTION_SKIP):
            skip_section = True
            continue
        if any(heading.startswith(name) for name in _SECTION_EXPERIENCE):
            skip_section = False
            continue
        if skip_section:
            continue

        lowered_line = line.lower()
        if not any(title in lowered_line for title in _TITLE_VOCAB) or len(line) > 120:
            continue

        span = _DATE_RANGE.search(line)
        parts = re.split(r"\s+[|@–-]\s+|\s+at\s+", line)
        # Only accept job-header shaped lines: a date range, or a compact
        # title | company line. Prose that merely mentions a title is skipped.
        if not span and not (len(parts) > 1 and len(line.split()) <= 12):
            continue

        period = f"{span.group(1)}–{span.group(2)}" if span else ""
        title_key = (parts[0] or line).strip().lower()[:40]
        if title_key in seen_titles:
            continue
        seen_titles.add(title_key)

        company = parts[1][:60] if len(parts) > 1 else ""
        roles.append(Role(title=(parts[0] or line).strip()[:90], company=company, period=period))
        if len(roles) >= 5:
            break

    education: list[Education] = []
    for line in _section_lines(cleaned, ("education", "academics", "qualifications")):
        year = re.search(r"(19|20)\d{2}", line)
        education.append(
            Education(
                degree=line[:100],
                year=year.group(0) if year else "",
            )
        )
    if not education:
        for line in lines:
            if re.search(r"\b(b\.?tech|b\.?e\.?|m\.?tech|mba|b\.?sc|m\.?sc|bca|mca|ph\.?d)\b", line, re.I):
                education.append(Education(degree=line[:100]))
                break

    certifications = [
        line for line in _section_lines(cleaned, ("certifications", "certificates", "licenses"))
    ][:6]

    headline = titles[0].title() if titles else ""
    if not headline and skills:
        headline = f"{skills[0].title()} Developer"

    seniority = infer_seniority(years, roles, titles, cleaned)

    return ResumeProfile(
        name=name,
        email=email_match.group(0) if email_match else "",
        phone=phone_match.group(0) if phone_match else "",
        location=location,
        headline=headline,
        summary=summary,
        years_experience=years,
        seniority=seniority,
        skills=skills,
        domains=[],
        roles=roles,
        education=education,
        certifications=certifications,
        titles=titles,
    )


# --------------------------------------------------------------------------- #
# LLM parsing
# --------------------------------------------------------------------------- #

_SCHEMA = {
    "name": "string",
    "email": "string",
    "phone": "string",
    "location": "string (city, country)",
    "headline": "string (current title)",
    "summary": "string (2 sentences, third person)",
    "years_experience": "number",
    "seniority": "junior | mid | senior | lead",
    "skills": ["lowercase technical and domain skills"],
    "domains": ["industries or problem domains"],
    "roles": [{"title": "string", "company": "string", "period": "string", "highlights": ["string"]}],
    "education": [{"degree": "string", "institution": "string", "year": "string"}],
    "certifications": ["string"],
    "titles": ["distinct job titles the candidate has held or is targeting"],
}


def _parse_with_llm(text: str) -> ResumeProfile:
    import json

    system = (
        "You are a resume parsing engine for a job-matching product. "
        "Extract facts only from the resume text: never invent employers, dates or skills. "
        "Normalise skills to short lowercase canonical names (e.g. 'postgres' -> 'postgresql', "
        "'js' -> 'javascript'). If a field is absent use an empty string, empty list, or null. "
        "Respond with a single JSON object and nothing else."
    )
    user = (
        "Schema:\n"
        + json.dumps(_SCHEMA, indent=2)
        + "\n\nResume text:\n<<<\n"
        + text[:14000]
        + "\n>>>"
    )
    payload = llm.chat_json(system, user, max_tokens=2200)
    profile = ResumeProfile.model_validate(_coerce(payload))
    if profile.years_experience is None:
        profile.years_experience = estimate_years(text)
    if not profile.seniority:
        profile.seniority = infer_seniority(
            profile.years_experience, profile.roles, profile.titles, text
        )
    if not profile.skills:
        profile.skills = detect_skills(text)
    return profile


def _coerce(payload: dict) -> dict:
    """Defensive coercion so a slightly off-schema reply still validates."""
    out: dict = {}
    for key, value in payload.items():
        if key == "roles" and isinstance(value, list):
            out[key] = [r for r in value if isinstance(r, dict)]
        elif key == "education" and isinstance(value, list):
            out[key] = [e for e in value if isinstance(e, dict)]
        elif key in {"skills", "domains", "certifications", "titles"}:
            if isinstance(value, str):
                value = [v.strip() for v in value.split(",") if v.strip()]
            if isinstance(value, list):
                out[key] = [str(v).strip().lower() for v in value if str(v).strip()]
        elif key == "years_experience":
            try:
                out[key] = float(value) if value is not None else None
            except (TypeError, ValueError):
                out[key] = None
        elif isinstance(value, (str, int, float)) or value is None:
            out[key] = "" if value is None else str(value).strip()
    return out


def parse_resume(text: str, filename: str = "") -> tuple[ResumeProfile, str]:
    """Parse a resume, returning (profile, parser_name)."""
    cleaned = clean_text(text)
    if not cleaned:
        raise ValueError("No readable text found in the file (scanned PDFs need OCR).")

    if llm.enabled():
        try:
            return _parse_with_llm(cleaned), settings.openai_model
        except Exception as exc:  # noqa: BLE001 - any model failure degrades to heuristics
            # A rate limit during a demo must not crash the upload, but it also
            # must not vanish: /api/resume reports which fallback ran.
            log.warning("LLM resume parse failed, using heuristics: %s", exc)
    return heuristic_profile(cleaned, filename), "heuristic"


def load_resume(path: Path | str) -> tuple[ResumeProfile, str, int]:
    path = Path(path)
    text, pages = extract_text(path)
    profile, parser = parse_resume(text, path.name)
    return profile, parser, pages
