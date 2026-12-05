# AI-Powered Job Recommendation System

Upload a resume, get ranked live job postings, a skill-gap analysis and a week-by-week
roadmap — plus the same pipeline exposed as an MCP server so Claude Desktop (or any MCP
client) can call it as tools.

Built to the spec:

| Requirement | Where it lives |
| --- | --- |
| Web app with GPT-4 resume parsing | `app/main.py`, `app/resume.py`, `app/static/` |
| Real-time matches from LinkedIn + Naukri | `app/jobs/apify.py` (Apify actors) |
| Multi-API pipeline (OpenAI + Apify) | `app/llm.py` + `app/jobs/registry.py` |
| MCP server for cross-platform tool use | `mcp_server.py` (stdio, 6 tools) |
| PDF parsing with PyMuPDF | `app/resume.py::extract_text` |
| LLM prompts for skill gap + roadmap | `app/insights.py` |

## Live vs. fallback

The app is designed to boot with zero API keys, so you can run and demo it immediately:

| Capability | With keys | Without keys |
| --- | --- | --- |
| Resume parsing | GPT-4 structured extraction | Offline heuristic parser (labels/skills/dates) |
| Job source | Apify LinkedIn + Naukri actors | Live Remotive + Jobicy + Arbeitnow boards (no key needed); bundled 34-job demo feed only if those fail |
| Skill gap / roadmap | GPT-4 with posting evidence | Deterministic aggregation of match results |

Nothing pretends to be live: every job and insight carries its `generator`/`live` flag, and
the UI shows a "demo feed" badge when Apify is not configured.

## Architecture

```
resume.pdf ─► PyMuPDF text ─► GPT-4 structured profile ─┐
                                                       ├─► match engine (deterministic score)
Apify: LinkedIn actor ─┐                               │        │
Apify: Naukri actor ───┤                               │        │
Remotive / Jobicy /    ├─► normalised Job objects ─────┘        ├─► ranked matches + reasons
  Arbeitnow (no key) ──┤                                        ├─► skill gap (GPT-4 / heuristics)
local demo feed (last) ┘                                        └─► roadmap  (GPT-4 / heuristics)
```

```
app/
  main.py        FastAPI routes: /api/resume, /api/jobs, /api/insights, /api/health
  resume.py      PyMuPDF extraction, skill vocabulary, heuristic parser, GPT-4 parser
  llm.py         Chat-completions client (plain HTTP, retries, JSON extraction)
  matching.py    Explainable 100-point scoring: skills, title, seniority, location, freshness
                 + a level band: a fresher only sees intern/junior postings
  insights.py    Skill-gap and roadmap generation with deterministic fallbacks
  jobs/
    base.py      Job model and the source protocol
    apify.py     LinkedIn/Naukri actors via run-sync-get-dataset-items + tolerant normaliser
    sample.py    Bundled feed, ages synthesised so the demo always looks fresh
    registry.py  Live-first selection with a reported fallback path
  store.py       In-memory sessions (2 h TTL)
  static/        Single-page UI, no build step
mcp_server.py    MCP stdio server exposing the pipeline as tools
data/jobs.json   Demo corpus
scripts/         Sample resume PDF generator
tests/           Parsing, scoring and end-to-end API tests
```

## Quickstart

```bash
cd job-recommender
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # optional: add OPENAI_API_KEY / APIFY_TOKEN
python run.py               # http://127.0.0.1:8000
```

Generate a resume to try it with:

```bash
python scripts/make_sample_resume.py     # writes data/sample_resume.pdf
```

## Web UI

The front-end is plain HTML/CSS/JS with no build step, in three surfaces:

- **Home** (`/`) — a marketing landing page: resume-match hero with a role/location search
  that opens the board as a guest, live-source strip, how-it-works steps, feature cards and
  a closing call to action. Sign in / Get started live in the header.
- **Job board** (`/app`) — a three-column workspace: resume + filters rail, ranked match
  cards with a match ring and a hard seniority filter, and a detail panel that shows the
  description, matched skills and remaining gaps. Below 1200px the detail panel becomes a
  bottom sheet. Saved jobs are kept in `localStorage`.
- **Accounts** (`/signin`, `/signup`) — email + password with PBKDF2-SHA256 hashes and a
  30-day HttpOnly cookie session, stored in `data/users.json` (git-ignored) locally or in
  Postgres through `DATABASE_URL`. Signed-out visitors are redirected to `/signin`;
  **Continue as guest** opens the board without an account.
- **Activity log** (`/admin/activity?token=…`) — every sign-up, sign-in, sign-out, resume
  upload, job search and roadmap request, appended to the `activity_log` table (kept 90
  days) and shown newest first in IST. The page stays off until `ADMIN_TOKEN` is set, so an
  existing deployment exposes nothing new.

All depth is CSS 3D — rotating brand cube, floating match-card deck on the auth page and a
pointer-tilt hero — so there is no 3D library and no CDN dependency.

## Configuration

All settings are environment variables (see `.env.example`). Nothing is required.

| Variable | Purpose |
| --- | --- |
| `OPENAI_API_KEY` | Enables GPT-4 parsing, gap analysis and roadmaps |
| `OPENAI_MODEL` | Defaults to `gpt-4o` |
| `OPENAI_BASE_URL` | Any OpenAI-compatible endpoint (vLLM, LiteLLM, proxy) |
| `APIFY_TOKEN` | Enables live LinkedIn/Naukri scraping |
| `APIFY_LINKEDIN_ACTOR`, `APIFY_NAUKRI_ACTOR` | Pin the marketplace actors on your plan (defaults exist; leave one empty to skip that source) |
| `APIFY_TIMEOUT` | Seconds to wait for one actor run (240; uploads use `HTTP_TIMEOUT`) |
| `DEFAULT_JOB_LIMIT`, `MAX_JOB_LIMIT` | Result caps |
| `USE_PUBLIC_FEED` | `0` to skip the keyless live boards (Remotive, Jobicy, Arbeitnow) |
| `FEED_TIMEOUT`, `FEED_CACHE_SECONDS` | Per-board HTTP timeout (8s) and result cache TTL (600s) |
| `USE_SAMPLE_FALLBACK` | `0` to disable the bundled demo feed entirely |
| `UPSTREAM_DAILY_CAP` | Total paid LLM + Apify calls per UTC day; `/api/jobs` and `/api/insights` return 503 once it is used up (cache hits and the free keyless boards still work). `0` disables |
| `LLM_CACHE_SECONDS` | How long an identical LLM prompt is served from memory instead of re-billed |
| `ADMIN_TOKEN` | Token for `/admin/activity`; set it on the host, never in the repo. Empty keeps the page off |

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Model/Apify capability report |
| `GET` | `/app` | The job board workspace |
| `GET` | `/signin`, `/signup` | Account pages |
| `POST` | `/api/auth/signup`, `/api/auth/signin`, `/api/auth/signout` | Cookie session |
| `GET` | `/api/auth/me` | Current user or `null` |
| `POST` | `/api/resume` | Multipart upload → structured profile + `session_id` |
| `POST` | `/api/jobs` | `{session_id, query, location, limit, remote_only}` → ranked matches |
| `POST` | `/api/insights` | `{session_id, target_role, horizon_weeks}` → gap + roadmap |
| `GET` | `/admin/activity?token=…&limit=200` | Activity log — needs `ADMIN_TOKEN` |

```bash
curl -s -F "file=@data/sample_resume.pdf" http://127.0.0.1:8000/api/resume
curl -s -X POST http://127.0.0.1:8000/api/jobs \
  -H "Content-Type: application/json" \
  -d '{"session_id":"<id>","query":"AI engineer","location":"Pune"}'
```

## MCP server

The MCP server exposes six tools over stdio: `parse_resume`, `search_jobs`,
`recommend_jobs`, `skill_gap`, `career_roadmap`, `system_status`.

Register it in `claude_desktop_config.json` (macOS:
`~/Library/Application Support/Claude/claude_desktop_config.json`, Windows:
`%APPDATA%\Claude\claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "job-recommender": {
      "command": "python",
      "args": ["C:\\absolute\\path\\job-recommender\\mcp_server.py"],
      "env": { "OPENAI_API_KEY": "...", "APIFY_TOKEN": "..." }
    }
  }
}
```

Restart Claude Desktop and ask it to "parse this resume and recommend jobs" — it will call
the tools. Any other MCP client works too: `python mcp_server.py` speaks JSON-RPC over stdio.

## How the match score works

Arithmetic, not an LLM call, so 40 jobs rank in milliseconds and every number is auditable:

| Component | Max | Rule |
| --- | --- | --- |
| Required skills | 48 | fraction of the posting's required skills present in the profile |
| Nice-to-have skills | 8 | fraction matched |
| Query relevance | 10 | overlap with the role the user searched for |
| Title alignment | 12 | overlap between posting title and the candidate's titles |
| Seniority | 7 | exact match 7, one level off 4, otherwise 1 |
| Location | 10 | same city 10, remote 9, same country 6, else 2 |
| Freshness | 5 | under 24 h 5, under 3 days 4, under a week 3, older less |

Two adjustments keep the ranking honest: a posting two levels below the candidate is
multiplied by 0.75 (and two above by 0.9), and when a query is supplied, postings with no
overlap at all are dropped as long as at least five on-topic postings remain.

Skill names are canonicalised through an alias map (`postgres` → `postgresql`,
`genai` → `llm`), and each match returns `matched_skills`, `missing_skills` and reasons, which
is what drives the gap analysis.

## Tests

```bash
pytest -q
```

Covers heuristic extraction, PDF text round-trip, alias canonicalisation, score ordering,
API validation (415 on bad file types) and the upload → search → insights pipeline.

## Deploy (public URL)

The app is a single container that reads `PORT` from the environment, so any Docker host works.
`render.yaml` is a ready-made Render Blueprint for the free plan.

1. Push this folder to a **new** Git repo of its own. `.env` and `data/users.json` are
   gitignored, so no key or account record is ever committed.
2. On Render: **New → Blueprint → connect the repo → Apply**. The blueprint creates one free
   Docker web service named `rolesignal`, health-checked on `/api/health`.
3. Paste `OPENAI_API_KEY` and `APIFY_TOKEN` when Render asks (`sync: false` keeps them out of
   the repo). `OPENAI_BASE_URL`, `OPENAI_MODEL` and the actor ids are already set in the file.
4. Set `DATABASE_URL` — **required on the free plan**, see below. Without it, sign-ups are
   written to `data/users.json` and disappear on the next restart/redeploy. It is `sync: false`
   in the blueprint, so paste it in the dashboard: **Render → rolesignal → Environment → Add
   Environment Variable → key `DATABASE_URL`, value the `postgresql://…?sslmode=require` string
   Neon gives you → Save** (the service restarts on its own). Check `GET /api/meta`: it should
   report `"storage": {"engine": "postgres", "persistent": true}`.

The free plan is a demo tier, and the trade-offs matter here:

- **512 MB RAM, 0.1 CPU.** Enough for this app, but a job scrape plus uploads is not fast.
- **Sleeps after 15 idle minutes** and takes about a minute to wake on the next request.
- **Ephemeral filesystem.** Anything written to disk — including `data/users.json` — is lost on
  every deploy, restart and spin-down. That is why accounts must live in a database: set
  `DATABASE_URL` (a `postgresql://…` URL) and `app/auth.py` stores accounts and cookie
  sessions in Postgres instead of the file. `GET /api/health` reports `"storage"`
  (`postgres`/`sqlite`/`json`) and `"persistent"`, so you can check at a glance whether a
  sign-up will survive the next restart. Resume uploads stay in process memory either way.
- **Which Postgres?** Render's own free database works but **expires 30 days after creation**
  (then 14 days of grace before deletion). Neon's free plan has no expiry and needs no card:
  create a project, copy its connection string (it includes `?sslmode=require`) and paste it as
  `DATABASE_URL` on Render. Supabase/Aiven free tiers work the same way. The schema
  (`accounts`, `auth_sessions`) is created automatically on first connect.
- **Local runs and tests** need no database: with `DATABASE_URL`/`USERS_DB` unset the app keeps
  using `data/users.json` exactly as before.

Anywhere else: `docker build -t rolesignal . && docker run -p 8000:8000 --env-file .env rolesignal`.
Railway's free plan and Fly.io (card) run the same image.

## Notes and limits

- **Scraping.** LinkedIn and Naukri are read through Apify actors; actor ids change over time,
  so pin them in `.env`. Respect both platforms' terms and your Apify plan's rate limits.
- **What the activity log stores.** Each event keeps a timestamp, the account email (empty
  for guests), the event kind and a short detail — the search query and location, the
  uploaded filename, or the sign-in IP. Rows live in the same database as the accounts,
  nothing older than 90 days is kept, and only `ADMIN_TOKEN` opens the page. Without the
  page: `SELECT to_timestamp(at), email, kind, detail FROM activity_log ORDER BY at DESC
  LIMIT 50;` in your database console.
- **Scanned PDFs** (image-only) produce no text. They need OCR before upload; the API returns a
  clear 422 rather than an empty profile.
- **Sessions** are in-memory with a two-hour TTL — fine for a single instance, swap `app/store.py`
  for Redis before running multiple workers.

- **Single-instance by design.** Accounts and cookie sessions can be shared through Postgres
  (`DATABASE_URL`), but resume sessions still live only in process memory (`app/store.py`): with
  more than one instance or worker, an upload on one process is invisible to the other, and the
  in-memory rate limiting and feed cache are per process too. Move `app/store.py` onto Redis and
  keep the deployment to a single instance until then.
- **Live boards.** Remotive, Jobicy and Arbeitnow need no key and return real postings, so a
  card's company, description, salary and link all come from the same advert — clicking
  "View posting" opens exactly that job. All three are queried in parallel and cached for
  `FEED_CACHE_SECONDS` to keep repeat searches instant.
- **Seniority band.** Experience comes from the resume's work section only: education dates
  such as a 2021-2025 degree are not years on the job, and a resume with no dated
  employment is treated as entry level. A fresher is shown intern/junior postings only, and
  an experienced candidate does not get intern ads; when nothing in band is available the
  board honestly shows no matches rather than surfacing a senior ad.
- **Demo feed** timestamps are synthesised from `age_minutes`, so the corpus always looks
  current. Job text is illustrative, not scraped from real postings — it is used only when the
  live boards are unreachable (offline demos) or disabled, and its rows link to a live search
  rather than claiming to be a specific advert.
- **Job links.** Demo postings have no stable public URL, so each one links to a live
  LinkedIn/Naukri search for that exact role and city (`url_kind: "search"`, the button reads
  "Search live postings"). Apify postings link straight to the ad (`url_kind: "posting"`); when
  an actor returns no usable URL the job falls back to the same search link instead of a dead
  `/jobs/view/` page.
