"""Local job feed used when Apify is not configured or returns nothing.

The dataset stores `age_minutes` instead of a fixed timestamp so the feed always
looks like a live firehose during a demo. Every job is flagged `live=False` so the
API and UI never claim these came from LinkedIn or Naukri.

The feed carries no posting URLs: invented job ids and half-built slugs open a
404 or somebody else's posting. Each row instead links to a live LinkedIn/Naukri
search for that exact role and city, and is marked `url_kind="search"` so the UI
labels the button honestly.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..config import DATA_DIR
from .base import Job, JobSourceError
from .links import search_url

FEED_PATH = DATA_DIR / "jobs.json"

_STOPWORDS = {
    "a", "an", "the", "and", "or", "of", "for", "in", "at", "with", "to", "job",
    "jobs", "role", "roles", "remote", "engineer", "developer",
}


_WORD = re.compile(r"[a-z0-9+#.]+")


def _tokens(text: str) -> set[str]:
    """Whole-word tokens; substring matching would let 'ai' match 'maintain'."""
    words = _WORD.findall(text.lower())
    return {w for w in words if len(w) > 1 and w not in _STOPWORDS}


class SampleSource:
    name = "local-feed"

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or FEED_PATH
        self._cache: list[dict] | None = None

    def _load(self) -> list[dict]:
        if self._cache is not None:
            return self._cache
        if not self.path.exists():
            raise JobSourceError(f"local feed missing at {self.path}")
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise JobSourceError(f"local feed unreadable: {exc}") from exc
        if not isinstance(rows, list):
            raise JobSourceError("local feed must be a JSON array")
        self._cache = rows
        return rows

    @staticmethod
    def _location_ok(row: dict, loc: str) -> bool:
        """Remote postings are reachable from anywhere; otherwise match the city."""
        if not loc:
            return True
        if row.get("remote"):
            return True
        job_loc = str(row.get("location", "")).lower()
        return loc in job_loc or loc in {"remote", "anywhere"}

    def search(self, query: str, location: str, limit: int) -> list[Job]:
        rows = self._load()
        now = datetime.now(timezone.utc)
        wanted = _tokens(query)
        loc = location.strip().lower()
        limit = max(limit, 0)

        eligible = [row for row in rows if self._location_ok(row, loc)]
        by_freshness = sorted(eligible, key=lambda r: int(r.get("age_minutes", 999)))

        if not wanted:
            chosen = by_freshness[:limit]
        else:
            scored: list[tuple[float, dict]] = []
            for row in eligible:
                haystack = set(
                    _tokens(
                        " ".join(
                            [
                                str(row.get("title", "")),
                                str(row.get("description", "")),
                                " ".join(row.get("skills", [])),
                                " ".join(row.get("nice_to_have", [])),
                            ]
                        )
                    )
                )
                hits = wanted & haystack
                if not hits:
                    continue
                title_hits = wanted & _tokens(str(row.get("title", "")))
                scored.append((len(hits) + 1.5 * len(title_hits), row))

            scored.sort(key=lambda pair: pair[0], reverse=True)
            chosen = [row for _, row in scored[:limit]]

            # A narrow query must not starve the ranker, but topping up to the full
            # page size would flood it with off-topic postings. Fill a small pool.
            target = min(limit, 8)
            if len(chosen) < target:
                have = {row["id"] for row in chosen}
                for row in by_freshness:
                    if row["id"] in have:
                        continue
                    chosen.append(row)
                    if len(chosen) >= target:
                        break

        jobs: list[Job] = []
        for row in chosen:
            age = int(row.get("age_minutes", 240))
            jobs.append(
                Job(
                    id=str(row["id"]),
                    title=str(row["title"]),
                    company=str(row.get("company", "")),
                    location=str(row.get("location", "")),
                    remote=bool(row.get("remote", False)),
                    employment_type=str(row.get("employment_type", "full-time")),
                    salary=str(row.get("salary", "")),
                    seniority=str(row.get("seniority", "")),
                    skills=[str(s) for s in row.get("skills", [])],
                    nice_to_have=[str(s) for s in row.get("nice_to_have", [])],
                    description=str(row.get("description", "")),
                    posted_at=now - timedelta(minutes=age),
                    source=str(row.get("source", "linkedin")),
                    url=search_url(
                        str(row.get("source", "linkedin")),
                        str(row["title"]),
                        str(row.get("location", "")),
                    ),
                    url_kind="search",
                    live=False,
                )
            )
        return jobs
