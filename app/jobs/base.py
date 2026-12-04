"""Job model and the source interface every provider implements."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, Field


class Job(BaseModel):
    id: str
    title: str
    company: str = ""
    location: str = ""
    remote: bool = False
    employment_type: str = "full-time"
    salary: str = ""
    seniority: str = ""
    skills: list[str] = Field(default_factory=list)
    nice_to_have: list[str] = Field(default_factory=list)
    description: str = ""
    posted_at: datetime | None = None
    source: str = "sample"
    url: str = ""
    # "posting" = the ad itself, "search" = a live search page for this role.
    url_kind: str = "posting"
    live: bool = False

    def searchable(self) -> str:
        return " ".join(
            [self.title, self.company, self.location, self.description, " ".join(self.skills)]
        ).lower()


class SourceReport(BaseModel):
    source: str
    status: str  # ok | error | disabled | fallback
    count: int = 0
    detail: str = ""


class JobSourceError(RuntimeError):
    """A provider failed; the registry decides whether to fall back."""


class JobSource(Protocol):
    name: str

    def search(self, query: str, location: str, limit: int) -> list[Job]: ...
