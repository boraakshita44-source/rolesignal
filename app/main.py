"""FastAPI application: resume upload, live job search, gap analysis, roadmap."""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from html import escape as html_escape
from pathlib import Path

from fastapi import Cookie, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, insights, upstream
from .config import STATIC_DIR, settings
from .jobs.registry import active_feeds, cache_hit, search_jobs
from .matching import rank_jobs
from .resume import SUPPORTED_SUFFIXES, extract_text, parse_resume
from .store import store

VERSION = "1.0.0"

app = FastAPI(
    title="AI-Powered Job Recommendation System",
    description="Resume parsing, live job matching, skill-gap analysis and career roadmaps.",
    version=VERSION,
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# --------------------------------------------------------------------------- #
# Naive per-client rate limiter.
#
# Auth endpoints: block credential stuffing.
# /api/jobs and /api/insights: each call can trigger a *paid* Apify scrape and
# *paid* LLM generation, and neither requires sign-in, so an anonymous client
# looping them burns Groq/Apify credits. The 10-min feed cache only throttles
# identical queries, so these get their own (wider) budgets.
# --------------------------------------------------------------------------- #

# path -> (max requests, window seconds)
_RATE_LIMIT = {
    "/api/auth/signup": (10, 60.0),
    "/api/auth/signin": (20, 60.0),
    "/api/jobs": (20, 600.0),
    "/api/insights": (20, 600.0),
}
_attempts: dict[str, dict[str, deque[float]]] = defaultdict(lambda: defaultdict(deque))
_attempts_lock = threading.Lock()


def _client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[0].strip() or (request.client.host if request.client else "unknown")


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    rule = _RATE_LIMIT.get(request.url.path)
    if rule is not None:
        limit, window = rule
        key = _client_key(request)
        now = time.monotonic()
        with _attempts_lock:
            bucket = _attempts[request.url.path][key]
            while bucket and now - bucket[0] > window:
                bucket.popleft()
            if len(bucket) >= limit:
                retry = max(1.0, window - (now - bucket[0]))
                return Response(
                    "Too many requests, please wait and try again.",
                    status_code=429,
                    headers={"Retry-After": str(int(retry) + 1)},
                )
            bucket.append(now)
    return await call_next(request)


class JobSearchRequest(BaseModel):
    session_id: str
    query: str = ""
    location: str = ""
    limit: int | None = Field(default=None, ge=1, le=200)
    remote_only: bool = False


class InsightRequest(BaseModel):
    session_id: str
    target_role: str = ""
    horizon_weeks: int = Field(default=12, ge=4, le=52)


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=180)
    password: str = Field(min_length=1, max_length=200)
    name: str = Field(default="", max_length=120)


def _parse_notice(parser: str) -> str | None:
    """Why the offline parser ran, so a live key is never wrongly blamed."""
    if parser != "heuristic":
        return None
    if not settings.llm_enabled:
        return "OPENAI_API_KEY not set - parsed with the offline heuristic parser."
    return (
        f"{settings.model_label} call failed (rate limit, timeout or invalid reply) - "
        "parsed with the offline heuristic parser. Try again in a minute."
    )


def _page(filename: str) -> HTMLResponse:
    """Serve a static page with the configured model substituted in.

    Copy that names one vendor goes stale as soon as the endpoint in .env changes,
    so the pages carry {{MODEL_*}} tokens instead of a hardcoded model name.
    """
    html = (STATIC_DIR / filename).read_text(encoding="utf-8")
    tokens = {
        "{{MODEL_NAME}}": settings.model_label,
        "{{MODEL_INLINE}}": settings.model_inline,
        "{{MODEL_PARSING}}": settings.model_parsing,
    }
    for token, value in tokens.items():
        html = html.replace(token, html_escape(value))
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/", include_in_schema=False)
def home() -> HTMLResponse:
    """Marketing home page; the job board itself lives at /app."""
    return _page("home.html")


@app.get("/app", include_in_schema=False)
def board() -> HTMLResponse:
    return _page("index.html")


@app.get("/signin", include_in_schema=False)
@app.get("/signup", include_in_schema=False)
def auth_page() -> HTMLResponse:
    return _page("auth.html")


# --------------------------------------------------------------------------- #
# Accounts: cookie sessions over the small JSON store in app/auth.py
# --------------------------------------------------------------------------- #


def _start(response: Response, email: str) -> None:
    response.set_cookie(
        auth.COOKIE_NAME,
        auth.accounts.start_session(email),
        max_age=auth.SESSION_TTL,
        httponly=True,
        samesite="lax",
        path="/",
    )


@app.post("/api/auth/signup")
def signup(payload: Credentials, response: Response) -> dict:
    try:
        user = auth.accounts.signup(payload.name, payload.email, payload.password)
    except auth.AuthError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    _start(response, user["email"])
    return {"user": user}


@app.post("/api/auth/signin")
def signin(payload: Credentials, response: Response) -> dict:
    try:
        user = auth.accounts.signin(payload.email, payload.password)
    except auth.AuthError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    _start(response, user["email"])
    return {"user": user}


@app.post("/api/auth/signout")
def signout(
    response: Response, rolesignal_session: str | None = Cookie(default=None)
) -> dict:
    auth.accounts.end_session(rolesignal_session)
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return {"ok": True}


@app.get("/api/auth/me")
def me(rolesignal_session: str | None = Cookie(default=None)) -> dict:
    user = auth.accounts.user_for(rolesignal_session)
    return {"user": user, "signed_in": user is not None}


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/api/resume")
async def upload_resume(file: UploadFile = File(...)) -> dict:
    filename = file.filename or "resume.pdf"
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise HTTPException(
            415, f"Unsupported file type '{suffix or 'none'}'. Use PDF, DOCX, TXT or MD."
        )

    # Read in chunks and stop at the limit: buffering a multi-GB upload in
    # memory before the size check would OOM the (free) instance.
    limit_bytes = settings.max_upload_mb * 1024 * 1024
    chunk_size = 1024 * 1024
    payload = b""
    while len(payload) <= limit_bytes:
        chunk = await file.read(chunk_size)
        if not chunk:
            break
        payload += chunk
    if len(payload) > limit_bytes:
        raise HTTPException(413, f"File exceeds {settings.max_upload_mb} MB.")
    if not payload:
        raise HTTPException(400, "The uploaded file is empty.")

    tmp_dir = Path(__import__("tempfile").gettempdir())
    target = tmp_dir / f"resume-upload-{time.time_ns()}{suffix}"
    target.write_bytes(payload)
    try:
        text, pages = extract_text(target)
        profile, parser = parse_resume(text, filename)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        target.unlink(missing_ok=True)

    if not profile.skills and not profile.roles:
        raise HTTPException(
            422, "Could not extract a usable profile. Is this a scanned/image-only PDF?"
        )

    session = store.create(profile, filename, parser, pages)
    return {
        "session_id": session.id,
        "filename": filename,
        "parser": parser,
        "pages": pages,
        "chars": len(text),
        "profile": profile.model_dump(),
        "notice": _parse_notice(parser),
    }


def _upstream_guarded_fresh_scrape(
    query: str, location: str, fetch_limit: int
) -> tuple["list", "list"]:
    """Run a feed scrape, but refuse to spend on the paid (Apify) path once the
    shared daily cap is exhausted.

    The cap's job is to bound *billable* upstream calls. A cache hit already costs
    nothing, and the keyless public boards plus the bundled demo corpus are free -
    only Apify runs bill. So we only 503 when every one of these is true:
      * the daily paid-call cap is exhausted, and
      * this exact query would NOT come from the feed cache (a real fresh scrape), and
      * Apify is enabled (the source that would actually be billed).
    Anything else keeps working for free."""
    if upstream.exhausted() and not cache_hit(query, location, fetch_limit) and settings.apify_enabled:
        raise HTTPException(
            503,
            "Daily job-search budget is used up for this deployment; try again "
            "after the next UTC day.",
            headers={"Retry-After": str(upstream.retry_after_seconds())},
        )
    return search_jobs(query, location, fetch_limit)


@app.post("/api/jobs")
def search(payload: JobSearchRequest) -> dict:
    session = store.get(payload.session_id)
    if session is None:
        raise HTTPException(404, "Session expired or unknown. Upload the resume again.")

    started = time.perf_counter()
    query = payload.query.strip() or session.profile.headline or "software engineer"
    location = payload.location.strip() or session.profile.location

    wanted = payload.limit or settings.default_limit
    # Fetch a wider pool than requested so ranking has choices, then trim. Every
    # extra posting costs scrape time, so 1.5x is enough for the level filter.
    fetch_limit = min(max(wanted * 2, 40), settings.max_limit)
    jobs, reports = _upstream_guarded_fresh_scrape(query, location, fetch_limit)
    if payload.remote_only:
        jobs = [job for job in jobs if job.remote]

    matches = rank_jobs(session.profile, jobs, limit=wanted, query=query)
    session.matches = matches
    session.reports = reports
    session.last_query = query

    elapsed = int((time.perf_counter() - started) * 1000)
    return {
        "query": query,
        "location": location,
        "count": len(matches),
        "live_count": sum(1 for m in matches if m.job.live),
        "elapsed_ms": elapsed,
        "reports": [r.model_dump() for r in reports],
        "matches": [m.model_dump(mode="json") for m in matches],
    }


@app.post("/api/insights")
def generate_insights(payload: InsightRequest) -> dict:
    session = store.get(payload.session_id)
    if session is None:
        raise HTTPException(404, "Session expired or unknown. Upload the resume again.")

    if not session.matches:
        headline = session.profile.headline or "software engineer"
        jobs, reports = _upstream_guarded_fresh_scrape(
            headline, session.profile.location, settings.default_limit
        )
        session.matches = rank_jobs(session.profile, jobs)
        session.reports = reports

    try:
        gap, roadmap = insights.analyse(
            session.profile,
            session.matches,
            payload.target_role,
            payload.horizon_weeks,
        )
    except upstream.UpstreamLimitReached as exc:
        # The model half of insights is a paid call. When the shared daily cap is
        # exhausted we stop spending and tell the client to come back, rather
        # than silently billing more (or hiding it behind a heuristic answer on
        # the board). Genuine LLM errors still degrade to heuristics.
        raise HTTPException(
            503,
            "Daily insight budget is used up for this deployment; try again after "
            "the next UTC day.",
            headers={"Retry-After": str(upstream.retry_after_seconds())},
        ) from exc
    return {
        "gap": gap.model_dump(),
        "roadmap": roadmap.model_dump(mode="json"),
        "based_on": len(session.matches),
    }


@app.get("/api/meta")
def meta() -> dict:
    """Small helper the UI uses for empty-state copy."""
    return {
        "feeds": active_feeds(),
        "version": VERSION,
        "model": {
            "enabled": settings.llm_enabled,
            "name": settings.openai_model,
            "label": settings.model_label,
        },
        # Where accounts live, and whether that survives a restart. A host with
        # an ephemeral disk needs "persistent": true here, otherwise sign-ups
        # vanish on the next redeploy.
        "storage": {
            "engine": auth.accounts.storage,
            "persistent": auth.accounts.persistent,
        },
        "apify": {
            "enabled": settings.apify_enabled,
            "actors": {
                "linkedin": settings.linkedin_actor,
                "naukri": settings.naukri_actor,
            }
            if settings.apify_enabled
            else {},
        },
    }
