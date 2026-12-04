"""Deterministic, explainable resume-to-job scoring.

Deliberately not an LLM call: scoring 40 jobs per search must be instant, free and
reproducible. The LLM is used for the qualitative parts (parsing, gap analysis,
roadmap); the ranking stays arithmetic so every number can be justified in the UI.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from .jobs.base import Job
from .resume import ResumeProfile, seniority_for

ALIASES = {
    "js": "javascript",
    "ts": "typescript",
    "node": "node.js",
    "nodejs": "node.js",
    "reactjs": "react",
    "nextjs": "next.js",
    "postgres": "postgresql",
    "pg": "postgresql",
    "k8s": "kubernetes",
    "ml": "machine learning",
    "ai": "machine learning",
    "dl": "deep learning",
    "sklearn": "scikit-learn",
    "scikit learn": "scikit-learn",
    "tf": "tensorflow",
    "torch": "pytorch",
    "py": "python",
    "golang": "go",
    "cicd": "ci/cd",
    "ci cd": "ci/cd",
    "llms": "llm",
    "genai": "llm",
    "generative ai": "llm",
    "large language models": "llm",
    "rest": "rest api",
    "api": "rest api",
    "vector db": "vector database",
    "vectordb": "vector database",
    "huggingface": "hugging face",
    "ml ops": "mlops",
    "powerbi": "power bi",
}

SENIORITY_ORDER = ["intern", "junior", "mid", "senior", "lead"]
INDIA_HINTS = {
    "india", "bengaluru", "bangalore", "pune", "mumbai", "delhi", "noida", "gurugram",
    "gurgaon", "hyderabad", "chennai", "kolkata", "ahmedabad", "jaipur", "indore",
}

# The levels a candidate at each level should see. Entry-level candidates
# never see senior/lead ads just because they share skills, and seniors do not
# get intern ads.
LEVEL_WINDOW = {
    "intern": {"intern", "junior"},
    "junior": {"intern", "junior"},
    "mid": {"junior", "mid"},
    "senior": {"mid", "senior", "lead"},
    "lead": {"senior", "lead"},
}

# Plenty of ads carry no level word at all: "Machine Learning Engineer" with
# "5-10 years of experience" three lines down. Without these the title-only
# level check lets them through to a fresher. First match wins, because an
# explicit range is a stronger signal than a stray "3 years" elsewhere.
_YEARS_RANGE = re.compile(r"(\d{1,2})\s*(?:-|–|to)\s*\d{1,2}\s*\+?\s*(?:years?|yrs?)", re.I)
_YEARS_MINIMUM = re.compile(
    r"(?:minimum|min\.?|at least|no less than)\s*(?:of\s*)?(\d{1,2})\s*\+?\s*(?:years?|yrs?)", re.I
)
_YEARS_PLUS = re.compile(r"(\d{1,2})\s*\+\s*(?:years?|yrs?)", re.I)
_YEARS_EXPERIENCE = re.compile(
    r"(\d{1,2})\s*\+?\s*(?:years?|yrs?)\s*(?:of\s*)?"
    r"(?:(?:relevant|professional|hands[- ]on|industry)\s+)?(?:experience|exp)\b",
    re.I,
)
_MONTHS_EXPERIENCE = re.compile(
    r"(\d{1,2})\s*\+?\s*months?\s*(?:of\s*)?"
    r"(?:(?:relevant|professional|hands[- ]on|industry)\s+)?(?:experience|exp)\b",
    re.I,
)
_YEARS_PATTERNS = (_YEARS_RANGE, _YEARS_MINIMUM, _YEARS_PLUS, _YEARS_EXPERIENCE)
_FRESHER_WORDS = re.compile(r"\b(fresher|fresh graduate|no experience required|0-1 year)\b", re.I)

_LEVEL_PATTERNS = (
    ("intern", re.compile(r"\b(intern|internship|trainee|apprentice|fresher|graduate trainee)\b", re.I)),
    ("junior", re.compile(r"\b(junior|jr\.?|entry[- ]level|entry|associate|graduate)\b", re.I)),
    ("lead", re.compile(r"\b(lead|principal|staff|head|director|chief|vp|manager|architect)\b", re.I)),
    ("senior", re.compile(r"\b(senior|sr\.?)\b", re.I)),
    ("mid", re.compile(r"\b(mid|middle|intermediate)\b", re.I)),
)

_WORD = re.compile(r"[a-z0-9+#./]+")


class JobMatch(BaseModel):
    job: Job
    score: float
    fit: str
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    extra_skills: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    breakdown: dict[str, float] = Field(default_factory=dict)


def canon(skill: str) -> str:
    key = " ".join(skill.lower().replace("-", " ").split())
    return ALIASES.get(key, key)


def _tokens(text: str) -> set[str]:
    return {token for token in _WORD.findall(text.lower()) if len(token) > 2}


def _job_tokens(job: Job) -> set[str]:
    return _tokens(" ".join([job.title, " ".join(job.skills), job.description[:600]]))


def _query_points(query: str, job: Job) -> float:
    """How well the posting matches the role the user actually asked for (max 10)."""
    wanted = _tokens(query)
    if not wanted:
        return 5.0
    title_hits = wanted & _tokens(job.title)
    other_hits = wanted & _job_tokens(job)
    ratio = (len(title_hits) * 2 + len(other_hits)) / (len(wanted) * 2)
    return round(10.0 * min(1.0, ratio), 1)


def profile_skill_set(profile: ResumeProfile) -> set[str]:
    skills = {canon(s) for s in profile.skills}
    for role in profile.roles:
        skills.update(canon(s) for s in _expand_role_skills(role.title))
    return skills


_TITLE_SKILLS = {
    "machine learning engineer": {"machine learning", "python", "pytorch"},
    "data engineer": {"python", "sql", "spark"},
    "data scientist": {"python", "statistics", "machine learning"},
    "frontend engineer": {"javascript", "react", "css"},
    "backend engineer": {"python", "sql", "rest api"},
    "full stack": {"javascript", "python", "react"},
    "devops": {"docker", "kubernetes", "ci/cd"},
    "ai engineer": {"python", "llm", "rag"},
    "genai": {"llm", "rag", "prompt engineering"},
}


def _expand_role_skills(title: str) -> set[str]:
    lowered = title.lower()
    out: set[str] = set()
    for needle, skills in _TITLE_SKILLS.items():
        if needle in lowered:
            out.update(skills)
    return out


def _rank(seniority: str) -> int:
    try:
        return SENIORITY_ORDER.index(seniority.lower())
    except ValueError:
        return 1


def _normalise_level(value: str) -> str:
    text = " ".join((value or "").lower().split())
    if not text:
        return ""
    for level, pattern in _LEVEL_PATTERNS:
        if pattern.search(text):
            return level
    return ""


def job_level(job: Job) -> str:
    """The posting's level: its own field first, else the wording in the title."""
    return _normalise_level(job.seniority) or _normalise_level(job.title)


def profile_level(profile: ResumeProfile) -> str:
    level = _normalise_level(profile.seniority)
    if level:
        return level
    if profile.years_experience is not None:
        return seniority_for(profile.years_experience)
    # No level and no stated experience: entry level, not unknown, so a fresher
    # is never shown senior ads.
    return "intern" if not profile.roles else ""


def job_min_years(job: Job) -> float | None:
    """Lowest experience the ad itself states ('5-10 years' -> 5.0), else None.

    The whole description is scanned, not just the opening: long LinkedIn ads
    put "4-7 years of experience" well past the first paragraph.
    """
    text = " ".join([job.title, job.seniority, job.description])
    if not text.strip():
        return None
    if _FRESHER_WORDS.search(text):
        return 0.0
    for pattern in _YEARS_PATTERNS:
        found = [float(m.group(1)) for m in pattern.finditer(text)]
        if found:
            return max(found)
    months = [float(m.group(1)) for m in _MONTHS_EXPERIENCE.finditer(text)]
    if months:
        return round(max(months) / 12.0, 2)  # "6+ months" -> 0.5 years
    return None


def candidate_year_cap(profile: ResumeProfile) -> float | None:
    """Highest 'X years' requirement this candidate is still a plausible fit for."""
    level = profile_level(profile)
    years = profile.years_experience
    if level in {"intern", "junior"}:
        return 2.0
    if years is None:
        if level == "mid":
            return 5.0
        if level in {"senior", "lead"}:
            return None
        return 3.0  # no level and no stated years: treat as early career
    if years < 2:
        return 2.0
    if years < 5:
        return 5.0
    if years < 8:
        return 8.0
    return None


_ENTRY_LEVELS = {"intern", "junior"}


def _is_entry_candidate(profile: ResumeProfile) -> bool:
    """Freshers and students: the group that must not be shown mid-level ads."""
    if profile_level(profile) in _ENTRY_LEVELS:
        return True
    years = profile.years_experience
    return years is not None and years < 2


def level_allows(profile: ResumeProfile, job: Job) -> bool:
    """False when the posting is clearly above or far below the candidate."""
    level = job_level(job)
    need = job_min_years(job)
    cap = candidate_year_cap(profile)

    if _is_entry_candidate(profile):
        # A fresher's board must be able to say why a posting fits: an intern or
        # junior label, or a stated requirement they already meet. A "Software
        # Engineer III" ad that only mentions "strong hands-on experience" is a
        # mid-level role even though it never prints a year count.
        if level in _ENTRY_LEVELS:
            return True
        if level in {"mid", "senior", "lead"}:
            return False
        if need is None:
            return False
        return cap is not None and need <= cap

    window = LEVEL_WINDOW.get(profile_level(profile))
    if level and window is not None and level not in window:
        return False
    # The title often says nothing about level, so the stated years decide.
    if need is not None and cap is not None and need > cap:
        return False
    return True


def _is_india(location: str) -> bool:
    lowered = location.lower()
    return any(hint in lowered for hint in INDIA_HINTS)


def _recency_points(posted_at: datetime | None) -> tuple[float, str]:
    if posted_at is None:
        return 3.0, "posting date unknown"
    now = datetime.now(timezone.utc)
    stamp = posted_at if posted_at.tzinfo else posted_at.replace(tzinfo=timezone.utc)
    hours = max((now - stamp).total_seconds() / 3600.0, 0.0)
    if hours < 24:
        return 5.0, "posted in the last 24 hours"
    if hours < 72:
        return 4.0, f"posted {int(hours // 24)} day(s) ago"
    if hours < 168:
        return 3.0, f"posted {int(hours // 24)} days ago"
    if hours < 720:
        return 1.5, "posted this month"
    return 0.5, "older posting"


def score_job(profile: ResumeProfile, job: Job, query: str = "") -> JobMatch:
    owned = profile_skill_set(profile)
    required = {canon(s) for s in job.skills}
    nice = {canon(s) for s in job.nice_to_have}

    matched = sorted(required & owned)
    missing = sorted(required - owned)
    bonus = sorted(nice & owned)

    skill_ratio = len(matched) / len(required) if required else 0.5
    skill_points = 48.0 * skill_ratio
    bonus_points = (8.0 * len(bonus) / len(nice)) if nice else 0.0
    query_points = _query_points(query, job)

    job_tokens = _tokens(job.title)
    profile_tokens = _tokens(" ".join([profile.headline, *profile.titles]))
    overlap = len(job_tokens & profile_tokens)
    title_points = min(12.0, overlap * 4.0)
    if overlap == 0 and job_tokens & owned:
        title_points = 3.0  # partial credit: title names a technology they know

    job_seniority = job_level(job)
    profile_seniority = profile_level(profile)
    signed_delta = 0
    if job_seniority and profile_seniority:
        signed_delta = _rank(job_seniority) - _rank(profile_seniority)
        delta = abs(signed_delta)
        seniority_points = 7.0 if delta == 0 else (4.0 if delta == 1 else 1.0)
    else:
        seniority_points = 4.0

    # A senior candidate should not rank a junior posting highly on skills alone.
    level_penalty = 1.0
    if signed_delta <= -2:
        level_penalty = 0.75
    elif signed_delta >= 2:
        level_penalty = 0.9

    location_points = 6.0
    if job.remote:
        location_points = 9.0
    elif profile.location:
        if profile.location.split(",")[0].strip().lower() in job.location.lower():
            location_points = 10.0
        elif _is_india(profile.location) and _is_india(job.location):
            location_points = 6.0
        else:
            location_points = 2.0

    recency_points, recency_note = _recency_points(job.posted_at)

    base = (
        skill_points
        + bonus_points
        + title_points
        + query_points
        + seniority_points
        + location_points
        + recency_points
    )
    score = round(min(100.0, base * level_penalty), 1)
    fit = "Strong" if score >= 75 else "Good" if score >= 55 else "Stretch" if score >= 35 else "Weak"

    reasons: list[str] = []
    if required:
        reasons.append(f"{len(matched)}/{len(required)} required skills matched")
    if bonus:
        reasons.append(f"Bonus skills: {', '.join(bonus[:3])}")
    if title_points >= 4:
        reasons.append(f"Title aligns with your experience ({job.title})")
    if query_points >= 8:
        reasons.append("Posting matches the requested role")
    if job_seniority and profile_seniority:
        if seniority_points >= 7:
            reasons.append(f"Seniority matches ({job_seniority})")
        elif signed_delta <= -2:
            reasons.append(f"Below your level ({job_seniority} role, you are {profile_seniority})")
        elif seniority_points <= 1:
            reasons.append(f"Seniority gap ({job_seniority} vs {profile_seniority})")
    if job.remote:
        reasons.append("Remote-friendly")
    elif location_points >= 10:
        reasons.append(f"Same city ({job.location})")
    reasons.append(recency_note)
    if missing:
        reasons.append(f"Needs {', '.join(missing[:3])}")

    return JobMatch(
        job=job,
        score=score,
        fit=fit,
        matched_skills=matched,
        missing_skills=missing,
        extra_skills=bonus,
        reasons=reasons,
        breakdown={
            "skills": round(skill_points, 1),
            "bonus_skills": round(bonus_points, 1),
            "title": round(title_points, 1),
            "query": query_points,
            "seniority": round(seniority_points, 1),
            "location": round(location_points, 1),
            "recency": round(recency_points, 1),
        },
    )


def rank_jobs(
    profile: ResumeProfile,
    jobs: list[Job],
    limit: int = 40,
    min_score: float = 20.0,
    query: str = "",
) -> list[JobMatch]:
    wanted = _tokens(query)
    if wanted:
        on_topic = [job for job in jobs if wanted & _job_tokens(job)]
        # Only prune when the on-topic pool can still fill a page.
        if len(on_topic) >= min(5, len(jobs)):
            jobs = on_topic

    # A fresher must never see senior posts just to fill a page. When nothing
    # in band survives, fall back only to postings with no stated level.
    on_level = [job for job in jobs if level_allows(profile, job)]
    if not on_level:
        on_level = [job for job in jobs if not job_level(job) and level_allows(profile, job)]
    jobs = on_level

    matches = [score_job(profile, job, query) for job in jobs]
    matches.sort(key=lambda m: (m.score, m.job.posted_at or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    filtered = [m for m in matches if m.score >= min_score]
    return (filtered or matches)[:limit]
