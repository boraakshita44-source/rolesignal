"""Provider selection: Apify if configured, then keyless public boards, then the demo feed.

The public boards come before the bundled corpus because they return real postings:
company, description and URL all belong to the same live advert, so what a card
shows is what its link opens. The local feed is an offline fallback only.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

from ..config import settings
from .apify import ApifySource
from .base import Job, JobSourceError, SourceReport
from .public import PublicSource
from .sample import SampleSource

PUBLIC_FEEDS = ["remotive", "jobicy", "arbeitnow"]

# Below this many postings a location filter is considered too narrow and is widened.
_NARROW_THRESHOLD = 10

# A live scrape costs 30-90 seconds and real money per run, so the same query is
# served from memory for FEED_CACHE_SECONDS. Re-uploading a resume and searching
# again is then instant instead of another full scrape.
_CACHE: dict[tuple[str, str, int], tuple[float, list[Job], list[SourceReport]]] = {}
_CACHE_LOCK = Lock()


def _providers() -> tuple[ApifySource | None, PublicSource | None, SampleSource | None]:
    apify = None
    if settings.apify_enabled:
        apify = ApifySource(settings.apify_token, settings.apify_actors)
    public = PublicSource() if settings.use_public_feed else None
    sample = SampleSource() if settings.use_sample_fallback else None
    return apify, public, sample


def active_feeds() -> list[str]:
    """The feeds a search will actually try.

    Apify and the public boards run in parallel and their results are merged,
    so when both are enabled all of them are live - not a first-wins cascade.
    """
    feeds: list[str] = []
    if settings.apify_enabled:
        feeds.extend(["linkedin", "naukri"])
    if settings.use_public_feed:
        feeds.extend(PUBLIC_FEEDS)
    if settings.use_sample_fallback:
        feeds.append("local-feed")
    return feeds


def _attempt(query: str, location: str, limit: int) -> tuple[list[Job], list[SourceReport]]:
    """Run every enabled live source and merge the results.

    Apify (LinkedIn + Naukri) and the keyless public boards cover different
    postings, so they are combined instead of the first source that finds
    anything winning the whole search. That is what the homepage promises:
    LinkedIn, Naukri, Remotive, Jobicy and Arbeitnow all contribute to one
    board. The public boards are free and cached, so joining them in parallel
    adds no billable calls - the daily-cap guard only gates the paid Apify
    path - and the wait is dominated by the slower Apify actor, not the sum.
    """
    apify, public, sample = _providers()
    reports: list[SourceReport] = []
    jobs: list[Job] = []

    def apify_task() -> tuple[list[Job], list[SourceReport]]:
        try:
            found = apify.search(query, location, limit)
        except JobSourceError as exc:
            return [], [SourceReport(source="apify", status="error", detail=str(exc)[:300])]
        return found, [SourceReport(source="apify", status="ok", count=len(found))]

    def public_task() -> tuple[list[Job], list[SourceReport]]:
        try:
            found = public.search(query, location, limit)
        except JobSourceError as exc:
            return [], [SourceReport(source="public-feeds", status="error", detail=str(exc)[:300])]
        return found, (
            public.last_reports
            or [SourceReport(source="public-feeds", status="ok", count=len(found))]
        )

    apify_jobs: list[Job] = []
    public_jobs: list[Job] = []
    apify_reports: list[SourceReport] = []
    public_reports: list[SourceReport] = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        apify_future = pool.submit(apify_task) if apify is not None else None
        public_future = pool.submit(public_task) if public is not None else None
        if apify_future is not None:
            apify_jobs, apify_reports = apify_future.result()
        if public_future is not None:
            public_jobs, public_reports = public_future.result()

    if apify is None:
        apify_reports = [
            SourceReport(
                source="apify",
                status="disabled",
                detail="APIFY_TOKEN not set - LinkedIn/Naukri scraping skipped",
            )
        ]
    reports.extend(apify_reports)
    reports.extend(public_reports)

    # The same posting can appear on more than one source; Apify first, so its
    # (usually richer) record wins the duplicate.
    seen = set()
    for job in apify_jobs + public_jobs:
        key = _key(job)
        if key not in seen:
            seen.add(key)
            jobs.append(job)

    # The bundled corpus is a last resort, only when no live source produced a
    # single posting, so demo rows never crowd out real ones.
    if not jobs and sample is not None:
        try:
            jobs = sample.search(query, location, limit)
            reports.append(SourceReport(source="local-feed", status="fallback", count=len(jobs)))
        except JobSourceError as exc:
            reports.append(SourceReport(source="local-feed", status="error", detail=str(exc)))

    return jobs, reports


def _key(job: Job) -> tuple[str, str, str]:
    return (job.title.lower(), job.company.lower(), job.location.lower())


def _cache_key(query: str, location: str, limit: int) -> tuple[str, str, int]:
    return (query.strip().lower(), location.strip().lower(), limit)


def _recall(
    query: str, location: str, limit: int
) -> tuple[list[Job], list[SourceReport]] | None:
    ttl = settings.feed_cache_seconds
    if ttl <= 0:
        return None
    key = _cache_key(query, location, limit)
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry is None or (time.time() - entry[0]) >= ttl:
            _CACHE.pop(key, None)
            return None
        return [job.model_copy() for job in entry[1]], [report.model_copy() for report in entry[2]]


def _remember(
    query: str, location: str, limit: int, jobs: list[Job], reports: list[SourceReport]
) -> None:
    with _CACHE_LOCK:
        now = time.time()
        for key, entry in list(_CACHE.items()):
            if now - entry[0] >= settings.feed_cache_seconds:
                _CACHE.pop(key, None)
        _CACHE[_cache_key(query, location, limit)] = (now, jobs, reports)


def cache_hit(query: str, location: str = "", limit: int | None = None) -> bool:
    """True when this exact search would be answered from the feed cache.

    Used by the upstream-call cap: a cached query costs nothing, so a request
    that is a cache hit must keep working even when the daily paid-call budget
    is exhausted; only a genuine fresh scrape is what gets blocked.
    """
    limit = min(limit or settings.default_limit, settings.max_limit)
    location = location.strip()
    return _recall(query, location, limit) is not None


def search_jobs(
    query: str, location: str = "", limit: int | None = None
) -> tuple[list[Job], list[SourceReport]]:
    """Return (jobs, per-source reports) for one search."""
    limit = min(limit or settings.default_limit, settings.max_limit)
    location = location.strip()

    cached = _recall(query, location, limit)
    if cached is not None:
        return cached

    jobs, reports = _attempt(query, location, limit)

    # A small city rarely has enough postings for a useful ranking, so widen to
    # everywhere and let the scorer weigh distance. Never silently drop the report.
    if location and len(jobs) < min(limit, _NARROW_THRESHOLD):
        wider, _ = _attempt(query, "", limit)
        seen = {_key(job) for job in jobs}
        added = 0
        for job in wider:
            if _key(job) in seen:
                continue
            seen.add(_key(job))
            jobs.append(job)
            added += 1
            if len(jobs) >= limit:
                break
        if added:
            reports.append(
                SourceReport(
                    source="location",
                    status="ok",
                    count=added,
                    detail=f"widened beyond '{location}' - too few postings there",
                )
            )

    trimmed = jobs[:limit]
    _remember(query, location, limit, trimmed, reports)
    return trimmed, reports
