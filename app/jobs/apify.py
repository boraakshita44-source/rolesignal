"""Apify-backed LinkedIn and Naukri scraping.

Both feeds are run through Apify's synchronous dataset endpoint so a search
returns fresh postings in one HTTP round trip. Actor ids are configurable because
the marketplace actors get renamed and republished; pin the ones on your plan in
APIFY_LINKEDIN_ACTOR / APIFY_NAUKRI_ACTOR.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

import httpx

from .. import upstream
from ..config import settings
from .base import Job, JobSourceError
from .links import is_http_url, search_url

API_ROOT = "https://api.apify.com/v2/acts"


def _lookup(row: dict[str, Any], key: str) -> Any:
    """Resolve a dotted path; actors nest company and location objects."""
    if "." not in key:
        return row.get(key)
    current: Any = row
    for part in key.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


def _as_text(value: Any) -> str:
    """Coerce actor values (strings, numbers, label objects, lists) into one string."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, dict):
        for key in ("label", "name", "title", "text", "value", "city", "formattedAddress"):
            text = _as_text(value.get(key))
            if text:
                return text
        return ""
    if isinstance(value, list):
        parts = [_as_text(item) for item in value]
        return ", ".join(part for part in parts if part)
    return ""


def _first(row: dict[str, Any], *keys: str) -> str:
    for key in keys:
        text = _as_text(_lookup(row, key))
        if text:
            return text
    return ""


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [text for text in (_as_text(item) for item in value) if text]
    if isinstance(value, str):
        return [part.strip() for part in value.replace("|", ",").split(",") if part.strip()]
    return []


def _parse_date(value: str) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y"):
        try:
            parsed = (
                datetime.fromisoformat(text)
                if fmt is None
                else datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            )
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed
        except ValueError:
            continue
    return None


def normalise(row: dict[str, Any], source: str) -> Job | None:
    """Map an arbitrary actor record onto our Job, tolerating key drift."""
    title = _first(row, "title", "jobTitle", "position", "positionName", "designation", "role")
    if not title:
        return None

    company = _first(
        row,
        "company",
        "companyName",
        "company_name",
        "employer",
        "hiringOrganization",
        "companyDetail.name",
        "companyDetail.hiringFor",
        "staticCompanyName.label",
    )
    location = _first(
        row,
        "location",
        "jobLocation",
        "places",
        "city",
        "workplaceAddress",
        "locations",
        "jobLocation.label",
        "basicInfo.location",
    )
    description = _first(
        row, "description", "descriptionText", "jobDescription", "descriptionHtml", "summary", "snippet"
    )
    raw_url = _first(
        row, "url", "link", "jobUrl", "jobLink", "applyUrl", "externalApplyLink", "staticUrl"
    )
    # Actors occasionally return relative paths or empty strings; a bare
    # "linkedin.com/jobs/view/" would send the user to a dead page.
    url = raw_url if is_http_url(raw_url) else ""
    salary = _first(
        row, "salary", "salaryText", "compensation", "salaryRange", "ctc", "salaryDetail.label"
    )
    if salary.lower().startswith("not disclosed"):
        salary = ""
    employment = _first(row, "employmentType", "jobType", "type", "contractType") or "full-time"

    workplace = f"{location} {_first(row, 'workplaceTypes', 'wfhLabel')} {_first(row, 'workMode')}".lower()
    remote = bool(row.get("remote")) or any(word in workplace for word in ("remote", "work from home", "telecommute")) or _first(row, "wfhType") in {"2", "3"}

    skills = _as_list(
        _lookup(row, "skills")
        or _lookup(row, "requiredSkills")
        or _lookup(row, "tags")
        or _lookup(row, "keySkills.other")
        or _lookup(row, "keySkills.preferred")
    )
    for key in ("requirements", "qualifications", "description"):
        if not skills and isinstance(row.get(key), list):
            skills = _as_list(row.get(key))[:8]

    identifier = _first(row, "id", "jobId", "externalId", "jobPostId")
    if not identifier:
        identifier = f"{source}-{abs(hash((title, company, location))) % 10**10}"

    return Job(
        id=str(identifier),
        title=title,
        company=company,
        location=location,
        remote=remote,
        employment_type=employment,
        salary=salary,
        skills=[s.lower() for s in skills][:18],
        description=description[:4000],
        posted_at=_parse_date(
            _first(
                row,
                "postedAt",
                "postedDate",
                "publishedAt",
                "createdAt",
                "createdDate",
                "datePosted",
                "postingDate",
            )
        ),
        source=source,
        url=url or search_url(source, title, location),
        url_kind="posting" if url else "search",
        live=True,
    )


class ApifySource:
    """Runs one or more Apify actors and merges their datasets."""

    name = "apify"

    def __init__(self, token: str, actors: dict[str, str], timeout: float | None = None) -> None:
        self.token = token
        self.actors = {k: v for k, v in actors.items() if v}
        self.timeout = timeout or settings.apify_timeout

    def _input(self, source: str, query: str, location: str, rows: int) -> dict[str, Any]:
        """Actor input schemas differ per marketplace actor; these match the pinned ones."""
        if source == "linkedin":
            # curious_coder/linkedin-jobs-scraper: AI search filters, no login needed.
            return {
                "urls": [],
                "keywords": query or "software engineer",
                "location": location or "India",
                "datePosted": "pastWeek",
                "limitPerSource": rows,
                "autoConvertToAiSearch": True,
                "scrapeCompany": True,
            }
        # memo23/naukri-scraper: filter-built search (startUrls empty).
        return {
            "startUrls": [],
            "platform": "naukri",
            "searchQuery": query or "software engineer",
            "location": location or "India",
            "maximumJobs": rows,
            # date returns the newest postings regardless of the query; relevance
            # keeps the keyword match, so pair it with a recency filter instead.
            "sortBy": "relevance",
            "timeFilter": "7d",
            "includeDescription": True,
            "cleanHtml": True,
        }

    def _run_actor(self, actor: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
        # Each sync actor run is a billed call: charge the shared daily budget
        # before spending. When exhausted, surface as a source error (the search
        # then degrades to the public feeds / demo corpus, never a silent bill).
        if not upstream.charge_call():
            raise JobSourceError(
                f"{actor}: daily upstream-call cap reached (try again after UTC midnight)"
            )
        url = f"{API_ROOT}/{actor}/run-sync-get-dataset-items"
        try:
            response = httpx.post(
                url,
                params={"token": self.token, "format": "json", "clean": "true"},
                json=payload,
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            raise JobSourceError(f"{actor}: {type(exc).__name__}: {exc}") from exc

        if response.status_code >= 400:
            raise JobSourceError(f"{actor}: HTTP {response.status_code} {response.text[:200]}")
        try:
            data = response.json()
        except ValueError as exc:
            raise JobSourceError(f"{actor}: non-JSON dataset response") from exc
        if isinstance(data, dict):
            data = data.get("items", []) or []
        return [row for row in data if isinstance(row, dict)]

    def search(self, query: str, location: str, limit: int) -> list[Job]:
        if not self.token:
            raise JobSourceError("APIFY_TOKEN is not set")

        per_source = max(1, limit // max(len(self.actors), 1))
        jobs: list[Job] = []
        errors: list[str] = []

        # The two actors are independent HTTP calls: running them one after the
        # other doubled the wait (LinkedIn alone is ~50s). Overlapping them keeps
        # the search close to the slower of the two.
        with ThreadPoolExecutor(max_workers=max(1, len(self.actors))) as pool:
            pending = {
                source: pool.submit(self._run_actor, actor, self._input(source, query, location, per_source))
                for source, actor in self.actors.items()
            }
            for source, future in pending.items():
                try:
                    rows = future.result()
                except JobSourceError as exc:
                    errors.append(str(exc))
                    continue
                for row in rows[:per_source]:
                    job = normalise(row, source)
                    if job is not None:
                        jobs.append(job)

        if not jobs:
            raise JobSourceError("; ".join(errors) or "Apify actors returned no usable postings")

        seen: set[tuple[str, str, str]] = set()
        unique: list[Job] = []
        for job in jobs:
            key = (job.title.lower(), job.company.lower(), job.location.lower())
            if key in seen:
                continue
            seen.add(key)
            unique.append(job)
        return unique[:limit]
