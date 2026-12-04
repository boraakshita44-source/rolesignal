"""Skill-gap analysis and career roadmap generation.

Both use GPT-4 when a key is configured, and both degrade to a deterministic
aggregation of the match results so the product still answers without a model.
"""

from __future__ import annotations

import json
from collections import Counter

from pydantic import BaseModel, Field

from . import llm, upstream
from .config import settings
from .matching import JobMatch
from .resume import ResumeProfile

RESOURCES = {
    "python": "https://docs.python.org/3/tutorial/",
    "sql": "https://mode.com/sql-tutorial/",
    "postgresql": "https://www.postgresql.org/docs/current/tutorial.html",
    "docker": "https://docs.docker.com/get-started/",
    "kubernetes": "https://kubernetes.io/docs/tutorials/",
    "aws": "https://docs.aws.amazon.com/whitepapers/latest/aws-overview/",
    "terraform": "https://developer.hashicorp.com/terraform/tutorials",
    "llm": "https://www.promptingguide.ai/",
    "rag": "https://python.langchain.com/docs/tutorials/rag/",
    "langchain": "https://python.langchain.com/docs/tutorials/",
    "langgraph": "https://langchain-ai.github.io/langgraph/tutorials/",
    "vector database": "https://www.pinecone.io/learn/vector-database/",
    "embeddings": "https://platform.openai.com/docs/guides/embeddings",
    "prompt engineering": "https://platform.openai.com/docs/guides/prompt-engineering",
    "pytorch": "https://pytorch.org/tutorials/",
    "tensorflow": "https://www.tensorflow.org/tutorials",
    "machine learning": "https://scikit-learn.org/stable/user_guide.html",
    "deep learning": "https://www.deeplearning.ai/courses/",
    "spark": "https://spark.apache.org/docs/latest/quick-start.html",
    "airflow": "https://airflow.apache.org/docs/apache-airflow/stable/tutorial/",
    "kafka": "https://kafka.apache.org/documentation/",
    "react": "https://react.dev/learn",
    "typescript": "https://www.typescriptlang.org/docs/handbook/intro.html",
    "system design": "https://github.com/donnemartin/system-design-primer",
    "mlops": "https://ml-ops.org/",
    "ci/cd": "https://docs.github.com/en/actions/quickstart",
    "dbt": "https://docs.getdbt.com/docs/introduction",
    "snowflake": "https://docs.snowflake.com/en/user-guide-getting-started",
    "statistics": "https://www.khanacademy.org/math/statistics-probability",
    "a/b testing": "https://www.evanmiller.org/ab-testing/",
}


class GapItem(BaseModel):
    skill: str
    priority: str = "medium"  # high | medium | low
    why: str = ""
    how_to_close: str = ""


class SkillGap(BaseModel):
    target_role: str
    readiness: int = 0
    strengths: list[str] = Field(default_factory=list)
    gaps: list[GapItem] = Field(default_factory=list)
    summary: str = ""
    generated_by: str = "heuristic"


class Phase(BaseModel):
    window: str
    focus: str
    outcomes: list[str] = Field(default_factory=list)
    resources: list[str] = Field(default_factory=list)


class Roadmap(BaseModel):
    target_role: str
    horizon_weeks: int = 12
    phases: list[Phase] = Field(default_factory=list)
    milestones: list[str] = Field(default_factory=list)
    portfolio_project: str = ""
    generated_by: str = "heuristic"


def pick_target_role(profile: ResumeProfile, matches: list[JobMatch], requested: str = "") -> str:
    if requested.strip():
        return requested.strip()
    if matches:
        return matches[0].job.title
    if profile.headline:
        return profile.headline
    return "Software Engineer"


def _reference_matches(matches: list[JobMatch]) -> list[JobMatch]:
    """Compare only against genuinely competitive postings.

    Without this, one weak match that happens to need React can make React look like
    a top gap for an AI role.
    """
    if not matches:
        return []
    floor = max(0.0, matches[0].score - 15.0)
    reference = [m for m in matches[:10] if m.score >= floor]
    return reference or matches[:3]


def _missing_counter(matches: list[JobMatch]) -> Counter[str]:
    counter: Counter[str] = Counter()
    for match in _reference_matches(matches):
        weight = 3 if match.score >= 60 else 2
        for skill in match.missing_skills:
            counter[skill] += weight
    return counter


def heuristic_gap(
    profile: ResumeProfile, matches: list[JobMatch], target_role: str
) -> SkillGap:
    reference = _reference_matches(matches)
    counter = _missing_counter(matches)
    matched_counter: Counter[str] = Counter()
    for match in reference:
        for skill in match.matched_skills:
            matched_counter[skill] += 1

    top_score = matches[0].score if matches else 0.0
    readiness = int(round(sum(m.score for m in matches[:5]) / max(len(matches[:5]), 1)))
    gaps = [
        GapItem(
            skill=skill,
            priority="high" if count >= 6 else "medium" if count >= 3 else "low",
            why=f"Required by {count // 2 + count % 2} of your {len(reference)} strongest matches",
            how_to_close=f"Build one small project or complete a focused course in {skill}.",
        )
        for skill, count in counter.most_common(8)
    ]
    strengths = [skill for skill, _ in matched_counter.most_common(6)]
    summary = (
        f"Against {len(matches)} ranked postings for {target_role}, your strongest overlap is "
        f"{', '.join(strengths[:3]) or 'not yet measurable'}. "
        f"Best current fit scores {top_score:.0f}/100, so closing "
        f"{', '.join(g.skill for g in gaps[:2]) or 'no major gaps'} moves you into the strong-fit band."
    )
    return SkillGap(
        target_role=target_role,
        readiness=min(readiness, 100),
        strengths=strengths,
        gaps=gaps,
        summary=summary,
        generated_by="heuristic",
    )


def heuristic_roadmap(gap: SkillGap, horizon_weeks: int) -> Roadmap:
    focus_skills = [item.skill for item in gap.gaps[:3]] or ["system design"]
    primary = focus_skills[0]
    secondary = focus_skills[1] if len(focus_skills) > 1 else "testing"
    third = focus_skills[2] if len(focus_skills) > 2 else "system design"

    def resources_for(*skills: str) -> list[str]:
        links = [RESOURCES[s] for s in skills if s in RESOURCES]
        return links or [RESOURCES["system design"]]

    return Roadmap(
        target_role=gap.target_role,
        horizon_weeks=horizon_weeks,
        phases=[
            Phase(
                window=f"Weeks 1-{max(2, horizon_weeks // 6)}",
                focus=f"Close the {primary} gap",
                outcomes=[f"Ship a small working {primary} feature", "Document what you learned in a README"],
                resources=resources_for(primary),
            ),
            Phase(
                window=f"Weeks {max(3, horizon_weeks // 6 + 1)}-{max(6, horizon_weeks // 2)}",
                focus=f"Combine {primary} with {secondary} in one end-to-end project",
                outcomes=[f"Deploy a project that uses {primary} and {secondary}", "Add tests and a demo link"],
                resources=resources_for(primary, secondary),
            ),
            Phase(
                window=f"Weeks {max(7, horizon_weeks // 2 + 1)}-{horizon_weeks}",
                focus=f"Position for {gap.target_role}",
                outcomes=[
                    "Rewrite resume bullets around measurable outcomes",
                    f"Prepare one deep-dive story on {third}",
                    "Apply to 5 strong-fit roles per week and track responses",
                ],
                resources=resources_for(third),
            ),
        ],
        milestones=[
            f"Readiness above {min(95, gap.readiness + 15)}/100 on the match score",
            "One deployed project linked from the resume",
            "Three interview-ready stories with metrics",
        ],
        portfolio_project=(
            f"An end-to-end {gap.target_role.lower()} project that uses {primary} and {secondary}, "
            "with a public repo, tests and a short write-up."
        ),
        generated_by="heuristic",
    )


def _llm_gap(
    profile: ResumeProfile, matches: list[JobMatch], target_role: str
) -> SkillGap:
    evidence = [
        {
            "title": m.job.title,
            "company": m.job.company,
            "score": m.score,
            "required": m.job.skills,
            "missing": m.missing_skills,
        }
        for m in matches[:8]
    ]
    system = (
        "You are a technical career coach. Ground every claim in the supplied data; never "
        "invent skills the candidate has. Return JSON only."
    )
    user = (
        "Candidate profile:\n"
        + json.dumps(
            {
                "headline": profile.headline,
                "years_experience": profile.years_experience,
                "seniority": profile.seniority,
                "skills": profile.skills,
                "roles": [r.title for r in profile.roles],
            },
            indent=2,
        )
        + "\n\nRanked job matches (best first):\n"
        + json.dumps(evidence, indent=2)
        + f"\n\nTarget role: {target_role}"
        + """
Return:
{"target_role": string,
 "readiness": integer 0-100 (chance of passing a screen for the target role today),
 "strengths": [3-5 short strings, only skills present in the profile],
 "gaps": [{"skill": string, "priority": "high"|"medium"|"low",
           "why": string referencing the postings, "how_to_close": string with a concrete action}],
 "summary": string, 2-3 sentences, no flattery}
Give 4-8 gaps ordered by how many target postings require them."""
    )
    payload = llm.chat_json(system, user, max_tokens=1400)
    gap = SkillGap.model_validate({**payload, "generated_by": settings.openai_model})
    gap.readiness = max(0, min(100, int(gap.readiness)))
    return gap


def _llm_roadmap(gap: SkillGap, profile: ResumeProfile, horizon_weeks: int) -> Roadmap:
    system = (
        "You are a career coach writing a week-by-week plan. Be concrete and realistic for "
        "someone with limited evening hours. Return JSON only."
    )
    user = (
        f"Target role: {gap.target_role}\nHorizon: {horizon_weeks} weeks\n"
        f"Candidate years of experience: {profile.years_experience}\n"
        f"Current strengths: {gap.strengths}\n"
        f"Gaps: {[{'skill': g.skill, 'priority': g.priority} for g in gap.gaps]}\n"
        """Return:
{"target_role": string, "horizon_weeks": integer,
 "phases": [{"window": "Weeks 1-3", "focus": string,
             "outcomes": [string], "resources": [string URLs or course names]}],
 "milestones": [string], "portfolio_project": string}
Use 3-4 phases covering the whole horizon."""
    )
    payload = llm.chat_json(system, user, max_tokens=1500)
    roadmap = Roadmap.model_validate({**payload, "generated_by": settings.openai_model})
    roadmap.horizon_weeks = horizon_weeks
    return roadmap


def analyse(
    profile: ResumeProfile,
    matches: list[JobMatch],
    target_role: str = "",
    horizon_weeks: int = 12,
) -> tuple[SkillGap, Roadmap]:
    role = pick_target_role(profile, matches, target_role)

    gap: SkillGap
    if llm.enabled():
        try:
            gap = _llm_gap(profile, matches, role)
        except upstream.UpstreamLimitReached:
            raise  # the daily cap is a hard stop; the endpoint turns it into a 503
        except Exception:  # noqa: BLE001
            gap = heuristic_gap(profile, matches, role)
    else:
        gap = heuristic_gap(profile, matches, role)

    roadmap: Roadmap
    if llm.enabled():
        try:
            roadmap = _llm_roadmap(gap, profile, horizon_weeks)
        except upstream.UpstreamLimitReached:
            raise
        except Exception:  # noqa: BLE001
            roadmap = heuristic_roadmap(gap, horizon_weeks)
    else:
        roadmap = heuristic_roadmap(gap, horizon_weeks)

    return gap, roadmap
