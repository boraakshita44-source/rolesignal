"""MCP server exposing the job-recommendation pipeline to Claude Desktop and other clients.

Run over stdio:  python mcp_server.py
Register in claude_desktop_config.json (see README) with the absolute path to this file.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _MCPServer  # noqa: E402
    _SERVER_KIND = "FastMCP"
except ImportError:  # mcp 2.x renamed FastMCP to MCPServer
    from mcp.server.mcpserver import MCPServer as _MCPServer  # noqa: E402
    _SERVER_KIND = "MCPServer"

from app.config import settings  # noqa: E402
from app.insights import analyse  # noqa: E402
from app.jobs.registry import search_jobs as run_search  # noqa: E402
from app.matching import rank_jobs  # noqa: E402
from app.resume import load_resume  # noqa: E402

mcp = _MCPServer("ai-job-recommender")


def _checked_path(file_path: str) -> Path:
    path = Path(file_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"No such file: {path}")
    if path.suffix.lower() not in {".pdf", ".docx", ".txt", ".md", ".text"}:
        raise ValueError("Resume must be a PDF, DOCX, TXT or MD file.")
    if path.stat().st_size > settings.max_upload_mb * 1024 * 1024:
        raise ValueError(f"File exceeds {settings.max_upload_mb} MB.")
    return path


@mcp.tool()
def parse_resume(file_path: str) -> dict:
    """Parse a resume PDF/DOCX/TXT into a structured profile (skills, roles, years, education)."""
    profile, parser, pages = load_resume(_checked_path(file_path))
    return {"parser": parser, "pages": pages, "profile": profile.model_dump()}


@mcp.tool()
def search_jobs(query: str, location: str = "", limit: int = 20) -> dict:
    """Search live LinkedIn/Naukri postings (via Apify) for a role and location."""
    jobs, reports = run_search(query, location, limit)
    return {
        "count": len(jobs),
        "reports": [r.model_dump() for r in reports],
        "jobs": [job.model_dump(mode="json") for job in jobs],
    }


@mcp.tool()
def recommend_jobs(
    file_path: str, query: str = "", location: str = "", limit: int = 12
) -> dict:
    """Rank live postings against a resume, with per-job match scores and missing skills."""
    profile, parser, _ = load_resume(_checked_path(file_path))
    pool = min(max(limit * 4, 40), settings.max_limit)
    jobs, reports = run_search(
        query or profile.headline, location or profile.location, pool
    )
    matches = rank_jobs(profile, jobs, limit=limit, query=query)
    return {
        "parser": parser,
        "candidate": {"name": profile.name, "headline": profile.headline},
        "reports": [r.model_dump() for r in reports],
        "matches": [m.model_dump(mode="json") for m in matches],
    }


@mcp.tool()
def skill_gap(file_path: str, target_role: str = "", query: str = "") -> dict:
    """Analyse which skills are missing for a target role, based on ranked market postings."""
    profile, parser, _ = load_resume(_checked_path(file_path))
    role_query = query or target_role or profile.headline
    jobs, _ = run_search(role_query, profile.location, 40)
    matches = rank_jobs(profile, jobs, limit=20, query=role_query)
    gap, _roadmap = analyse(profile, matches, target_role)
    return {"parser": parser, "gap": gap.model_dump()}


@mcp.tool()
def career_roadmap(file_path: str, target_role: str = "", horizon_weeks: int = 12) -> dict:
    """Generate a phased week-by-week roadmap to close the gaps for a target role."""
    profile, parser, _ = load_resume(_checked_path(file_path))
    role_query = target_role or profile.headline
    jobs, _ = run_search(role_query, profile.location, 40)
    matches = rank_jobs(profile, jobs, limit=20, query=role_query)
    gap, roadmap = analyse(profile, matches, target_role, horizon_weeks)
    return {
        "parser": parser,
        "target_role": gap.target_role,
        "readiness": gap.readiness,
        "roadmap": roadmap.model_dump(mode="json"),
    }


@mcp.tool()
def system_status() -> dict:
    """Report which capabilities are live: GPT-4 key, Apify token, feed mode."""
    return {
        "model": {"enabled": settings.llm_enabled, "name": settings.openai_model},
        "apify": {
            "enabled": settings.apify_enabled,
            "linkedin_actor": settings.linkedin_actor,
            "naukri_actor": settings.naukri_actor,
        },
        "fallback_feed": settings.use_sample_fallback,
        "feeds_live": settings.apify_enabled,
    }


if __name__ == "__main__":
    mcp.run()
