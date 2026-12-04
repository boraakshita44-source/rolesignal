"""Links that always resolve to a real, relevant page.

The demo feed must never ship invented LinkedIn job ids or half-built Naukri
slugs - those 404, or worse, land on somebody else's postings, which reads as a
broken product. When we do not hold a verified posting URL we link to the
platform's own search page for that exact role and city instead, so a click
always shows real current postings for that job.
"""

from __future__ import annotations

import re
from urllib.parse import quote_plus, urlsplit

LINKEDIN_SEARCH = "https://www.linkedin.com/jobs/search/"
NAUKRI_BASE = "https://www.naukri.com/"

# "Remote" is not a city, so it must not become part of a location filter.
_NOT_A_CITY = {"remote", "anywhere", "remote - india", "worldwide", "india"}
_CITY_TAIL = re.compile(r"[,|/].*$")
_SLUG = re.compile(r"[^a-z0-9]+")


def is_http_url(value: object) -> bool:
    """True only for an absolute http(s) URL with a host."""
    if not isinstance(value, str):
        return False
    parts = urlsplit(value.strip())
    return parts.scheme in {"http", "https"} and bool(parts.netloc)


def _slug(text: str) -> str:
    return _SLUG.sub("-", text.strip().lower()).strip("-")


def _city(location: str) -> str:
    """'Bengaluru, India' -> 'Bengaluru'; 'Remote - India' -> ''."""
    head = _CITY_TAIL.sub("", (location or "").strip())
    return "" if head.strip().lower() in _NOT_A_CITY else head.strip()


def linkedin_url(title: str, location: str) -> str:
    url = (
        f"{LINKEDIN_SEARCH}?keywords={quote_plus(title.strip() or 'software engineer')}"
        "&f_TPR=r604800&sortBy=DD"
    )
    city = _city(location)
    if city:
        url += f"&location={quote_plus(city)}"
    return url


def naukri_url(title: str, location: str) -> str:
    role = _slug(title) or "software-engineer"
    city = _slug(_city(location))
    return f"{NAUKRI_BASE}{role}-jobs-in-{city}" if city else f"{NAUKRI_BASE}{role}-jobs"


def search_url(source: str, title: str, location: str) -> str:
    """A live search page for this role on the platform it came from."""
    if str(source).lower().startswith("naukri"):
        return naukri_url(title, location)
    return linkedin_url(title, location)
