"""Keyless live job feeds: Remotive, Jobicy and Arbeitnow.

The bundled demo corpus is illustrative, so its company names and descriptions can
never match a real posting page. These boards publish open JSON APIs, so every
card's title, company, description, salary and URL come from the *same* posting -
whatever the UI shows is exactly what the link opens.

No key and no Apify credits are needed. Each search costs three HTTP round trips,
so results are cached for ``settings.feed_cache_seconds``.
"""

from __future__ import annotations

import html
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Callable

import httpx

from ..config import settings
from ..resume import detect_skills
from .base import Job, JobSourceError, SourceReport
from .links import is_http_url

REMOTIVE = "https://remotive.com/api/remote-jobs"
JOBICY = "https://jobicy.com/api/v2/remote-jobs"
ARBEITNOW = "https://www.arbeitnow.com/api/job-board-api"

USER_AGENT = "job-recommender/1.0 (+https://github.com/)"
_DESCRIPTION_LIMIT = 4000

_STOPWORDS = {
    "a", "an", "the", "and", "or", "of", "for", "in", "at", "with", "to", "job",
    "jobs", "role", "roles", "remote", "hiring", "we", "us", "it", "is", "as", "by",
    "on", "be", "do", "my", "me", "no", "up", "if", "so", "our", "you", "your",
}
# Title words that say nothing about the discipline: every board has thousands.
_GENERIC = {
    "engineer", "engineering", "developer", "software", "senior", "sr", "junior", "jr",
    "mid", "lead", "staff", "principal", "head", "chief", "remote", "full", "stack",
    "fullstack", "time", "part", "contract", "manager", "specialist", "consultant",
    "architect", "intern", "trainee", "graduate", "and", "for",
}
# "AI engineer" should also reach a "machine learning" posting (and vice versa).
_ALIASES = {
    "ai": ("ml", "machine", "llm", "genai", "deep"),
    "ml": ("ai", "machine", "llm"),
    "llm": ("ai", "ml", "genai", "nlp"),
    "frontend": ("front", "react", "ui"),
    "backend": ("back", "server", "api"),
    "devops": ("sre", "infrastructure", "platform", "cloud"),
    "qa": ("test", "testing", "quality"),
}
_WORD = re.compile(r"[a-z0-9+#.]+")

# Shared by every request: the registry builds a fresh source per search, so an
# instance cache would never be hit. Keyed by query only (see search()).
#
# Two bounds keep this from leaking on a long-running instance: an entry is
# dropped once it is older than its TTL, and the total number of distinct
# queries held is capped (oldest first). Without the cap, every role title a
# user ever searched would keep a copy of up to 40 postings with 4000-char
# descriptions in RAM forever.
_CACHE: dict[str, tuple[float, list[Job], list[SourceReport]]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_MAX_KEYS = 64


def _evict(now: float, cache_seconds: int) -> None:
    """Drop expired entries, then enforce the key cap (oldest first)."""
    stale = [key for key, (stamp, _, _) in _CACHE.items() if now - stamp >= cache_seconds]
    for key in stale:
        _CACHE.pop(key, None)
    overflow = len(_CACHE) - _CACHE_MAX_KEYS
    if overflow > 0:
        for key, _ in sorted(_CACHE.items(), key=lambda item: item[1][0])[:overflow]:
            _CACHE.pop(key, None)


# --------------------------------------------------------------- text helpers


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def to_text(value: Any) -> str:
    """HTML (sometimes double-escaped, as Arbeitnow ships it) -> one line of text."""
    raw = html.unescape(str(value or ""))
    if "<" in raw:
        parser = _TextExtractor()
        try:
            parser.feed(raw)
            raw = " ".join(parser.parts)
        except Exception:  # malformed markup: fall back to the stripped string
            raw = re.sub(r"<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(raw)).strip()


def _tokens(text: str) -> set[str]:
    # Two-letter tokens matter ("ai", "ml", "qa", "ui", "go"), so only single
    # characters and stopwords are dropped.
    return {
        word
        for word in _WORD.findall((text or "").lower())
        if len(word) > 1 and word not in _STOPWORDS
    }


def _first(row: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
    return ""


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [part.strip() for part in value.replace("|", ",").split(",") if part.strip()]
    return []


def _true(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "remote"}


def _parse_iso(value: str) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    for candidate in (text, text.split(" ")[0]):
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def _parse_unix(value: str) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None


def _seniority(title: str) -> str:
    lowered = (title or "").lower()
    if re.search(r"\b(intern|internship|trainee|apprentice|graduate trainee|werkstudent)\b", lowered):
        return "intern"
    if re.search(r"\b(junior|jr|entry|graduate)\b", lowered):
        return "junior"
    if re.search(r"\b(principal|staff|head|director|vp|chief)\b", lowered):
        return "lead"
    if re.search(r"\b(senior|sr)\b", lowered):
        return "senior"
    return ""


def _query_terms(query: str) -> tuple[set[str], set[str]]:
    """(all query tokens, the discipline-specific ones) with aliases expanded."""
    wanted = _tokens(query)
    if not wanted:
        return set(), set()
    expanded = set(wanted)
    for token in wanted:
        expanded.update(_ALIASES.get(token, ()))
    return expanded, {token for token in expanded if token not in _GENERIC}


def _relevant(job: Job, wanted: set[str], specific: set[str]) -> bool:
    """Title, skills and the opening of the ad - not the whole description,
    which name-drops every technology going."""
    haystack = _tokens(job.title + " " + " ".join(job.skills) + " " + job.description[:600])
    if specific:
        return bool(specific & haystack)
    return bool(wanted & haystack)


def _enrich(job: Job) -> Job:
    """Scan the description for skills once a posting has survived filtering.

    Running detect_skills over all 300+ board rows costs seconds; over the few
    dozen postings we actually rank it is negligible.
    """
    found = detect_skills(job.description[:1200])
    if found:
        job.skills = list(dict.fromkeys(job.skills + found))[:18]
    return job


def _skills(tags: list[str], description: str = "") -> list[str]:
    """Vocabulary hits first, then the board's own tags, so pills stay meaningful."""
    known = detect_skills(" ".join(tags) + " " + description[:800])
    extra = [
        tag.lower()
        for tag in tags
        if 1 < len(tag) <= 24 and tag.lower() not in known
    ]
    return (known + extra)[:18]


def _salary(value: str, currency: str = "") -> str:
    text = to_text(value)
    if not text or text.lower() in {"n/a", "none", "null"}:
        return ""
    if currency and currency.lower() not in text.lower():
        return f"{text} {currency}"
    return text


# ------------------------------------------------------------------ providers


def from_remotive(row: dict[str, Any]) -> Job | None:
    title = to_text(_first(row, "title"))
    url = _first(row, "url")
    if not title or not is_http_url(url):
        return None
    description = to_text(_first(row, "description", "descriptionHtml"))
    tags = _as_list(row.get("tags"))
    return Job(
        id=f"remotive-{_first(row, 'id') or abs(hash((title, url))) % 10**10}",
        title=title,
        company=to_text(_first(row, "company_name", "companyName", "company")),
        location=to_text(_first(row, "candidate_required_location", "location")) or "Remote",
        remote=True,
        employment_type=to_text(_first(row, "job_type", "employmentType")) or "full-time",
        salary=_salary(_first(row, "salary"), _first(row, "salary_currency")),
        seniority=_seniority(title),
        skills=_skills(tags),
        nice_to_have=[],
        description=description[:_DESCRIPTION_LIMIT],
        posted_at=_parse_iso(_first(row, "publication_date", "postedAt", "date")),
        source="remotive",
        url=url,
        url_kind="posting",
        live=True,
    )


def from_jobicy(row: dict[str, Any]) -> Job | None:
    title = to_text(_first(row, "jobTitle", "title"))
    url = _first(row, "url", "jobUrl")
    if not title or not is_http_url(url):
        return None
    description = to_text(_first(row, "jobDescription", "jobExcerpt", "description"))
    tags = _as_list(row.get("jobTags")) or _as_list(row.get("jobIndustry"))
    low, high, currency = (
        _first(row, "annualSalaryMin"),
        _first(row, "annualSalaryMax"),
        _first(row, "salaryCurrency"),
    )
    salary = f"{low}-{high} {currency}".strip() if low or high else ""
    return Job(
        id=f"jobicy-{_first(row, 'id') or abs(hash((title, url))) % 10**10}",
        title=title,
        company=to_text(_first(row, "companyName", "company")),
        location=to_text(_first(row, "jobGeo", "jobLocation")) or "Remote",
        remote=True,
        employment_type=(_as_list(row.get("jobType")) or ["full-time"])[0],
        salary=_salary(salary),
        seniority=_seniority(title) or to_text(_first(row, "jobLevel")).lower(),
        skills=_skills(tags),
        nice_to_have=[],
        description=description[:_DESCRIPTION_LIMIT],
        posted_at=_parse_iso(_first(row, "pubDate", "publicationDate")) or _parse_unix(_first(row, "id")),
        source="jobicy",
        url=url,
        url_kind="posting",
        live=True,
    )


def from_arbeitnow(row: dict[str, Any]) -> Job | None:
    title = to_text(_first(row, "title", "jobTitle"))
    url = _first(row, "url", "jobUrl")
    if not title or not is_http_url(url):
        return None
    description = to_text(_first(row, "description", "descriptionHtml"))
    tags = _as_list(row.get("tags")) or _as_list(row.get("job_types"))
    return Job(
        id=f"arbeitnow-{_first(row, 'slug', 'id') or abs(hash((title, url))) % 10**10}",
        title=title,
        company=to_text(_first(row, "company_name", "companyName", "company")),
        location=to_text(_first(row, "location", "city")) or "Remote",
        remote=_true(row.get("remote")),
        employment_type=(_as_list(row.get("job_types")) or ["full-time"])[0],
        salary=_salary(_first(row, "salary")),
        seniority=_seniority(title),
        skills=_skills(tags),
        nice_to_have=[],
        description=description[:_DESCRIPTION_LIMIT],
        posted_at=_parse_unix(_first(row, "created_at", "createdAt"))
        or _parse_iso(_first(row, "created_at")),
        source="arbeitnow",
        url=url,
        url_kind="posting",
        live=True,
    )


class PublicSource:
    """Runs the keyless boards in parallel and merges their postings."""

    name = "public-feeds"

    def __init__(self, timeout: float | None = None, cache_seconds: int | None = None) -> None:
        self.timeout = timeout or settings.feed_timeout
        self.cache_seconds = (
            settings.feed_cache_seconds if cache_seconds is None else cache_seconds
        )
        self.last_reports: list[SourceReport] = []

    # -- transport ---------------------------------------------------------

    def _fetch(self, url: str, params: dict[str, Any]) -> Any:
        response = httpx.get(
            url,
            params={k: v for k, v in params.items() if v not in (None, "")},
            timeout=self.timeout,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=True,
        )
        response.raise_for_status()
        return response.json()

    def _rows(self, url: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        payload = self._fetch(url, params)
        if isinstance(payload, dict):
            rows = payload.get("jobs") or payload.get("data") or []
        elif isinstance(payload, list):
            rows = payload
        else:
            rows = []
        return [row for row in rows if isinstance(row, dict)]

    # -- individual boards -------------------------------------------------

    def _remotive(self, query: str, limit: int) -> list[Job]:
        rows = self._rows(REMOTIVE, {"limit": 100, "search": query})
        return [job for job in (from_remotive(row) for row in rows) if job is not None][:limit]

    def _jobicy(self, query: str, limit: int) -> list[Job]:
        rows = self._rows(JOBICY, {"count": max(limit, 50)})
        return [job for job in (from_jobicy(row) for row in rows) if job is not None][:limit]

    def _arbeitnow(self, query: str, limit: int) -> list[Job]:
        rows = self._rows(ARBEITNOW, {"page": 1})
        return [job for job in (from_arbeitnow(row) for row in rows) if job is not None][:limit]

    # -- public API --------------------------------------------------------

    def search(self, query: str, location: str, limit: int) -> list[Job]:
        # These boards are worldwide remote listings: the location filter never
        # changes their results, so keying the cache on it would refetch the same
        # postings for every city the user tries.
        key = query.strip().lower()
        now = time.time()
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
        if cached and now - cached[0] < self.cache_seconds:
            jobs, reports = cached[1], cached[2]
            self.last_reports = [
                report.model_copy(update={"detail": (report.detail + " (cached)").strip()})
                for report in reports
            ]
            return list(jobs)[:limit]

        wanted, specific = _query_terms(query)
        boards: dict[str, Callable[[str, int], list[Job]]] = {
            "remotive": self._remotive,
            "jobicy": self._jobicy,
            "arbeitnow": self._arbeitnow,
        }

        jobs: list[Job] = []
        unfiltered: list[Job] = []  # the other boards' newest postings, pre-query
        reports: list[SourceReport] = []
        with ThreadPoolExecutor(max_workers=len(boards)) as pool:
            futures = {
                pool.submit(fetch, query, max(limit, 40)): name
                for name, fetch in boards.items()
            }
            for future in as_completed(futures):
                name = futures[future]
                try:
                    rows = future.result()
                except Exception as exc:  # network, JSON, HTTP status
                    reports.append(
                        SourceReport(
                            source=name,
                            status="error",
                            detail=f"{type(exc).__name__}: {exc}"[:240],
                        )
                    )
                    continue
                # Remotive applies the query server-side too, but its text search
                # still returns tangents, so every board gets the same filter.
                if not wanted:
                    kept = rows
                else:
                    unfiltered.extend(rows)
                    kept = [row for row in rows if _relevant(row, wanted, specific)]
                jobs.extend(kept)
                reports.append(SourceReport(source=name, status="ok", count=len(kept)))

        # An empty page would drop the app onto the demo corpus, so before giving up
        # accept any query word in the title of a board's newest postings.
        if wanted and not jobs and unfiltered:
            have = {job.id for job in jobs}
            for row in unfiltered:
                if row.id not in have and wanted & _tokens(row.title):
                    jobs.append(row)
                    have.add(row.id)

        if not jobs:
            detail = "; ".join(f"{r.source}: {r.detail or r.status}" for r in reports)
            raise JobSourceError(detail[:400] or "public feeds returned no usable postings")

        seen: set[tuple[str, str, str]] = set()
        unique: list[Job] = []
        for job in jobs:
            # Different cities for the same role at the same company are
            # near-duplicates in a recommendation list; keep the first.
            identity = (job.title.lower(), job.company.lower())
            if identity in seen:
                continue
            seen.add(identity)
            unique.append(job)

        unique = [_enrich(job) for job in unique[: max(limit, 60)]]
        unique.sort(key=lambda job: job.posted_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        unique = unique[: max(limit, 40)]

        with _CACHE_LOCK:
            _CACHE[key] = (now, unique, reports)
            _evict(now, self.cache_seconds)
        self.last_reports = reports
        return unique[:limit]
