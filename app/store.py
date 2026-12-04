"""In-memory session store: one parsed resume plus its latest ranked results."""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field

from .jobs.base import SourceReport
from .matching import JobMatch
from .resume import ResumeProfile

TTL_SECONDS = 2 * 60 * 60
MAX_SESSIONS = 200


@dataclass
class Session:
    id: str
    profile: ResumeProfile
    filename: str
    parser: str
    pages: int
    created_at: float
    last_query: str = ""
    matches: list[JobMatch] = field(default_factory=list)
    reports: list[SourceReport] = field(default_factory=list)


class SessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    def create(
        self, profile: ResumeProfile, filename: str, parser: str, pages: int
    ) -> Session:
        session = Session(
            id=uuid.uuid4().hex,
            profile=profile,
            filename=filename,
            parser=parser,
            pages=pages,
            created_at=time.time(),
        )
        with self._lock:
            self._sweep()
            self._sessions[session.id] = session
        return session

    def get(self, session_id: str) -> Session | None:
        with self._lock:
            session = self._sessions.get(session_id)
            if session and time.time() - session.created_at > TTL_SECONDS:
                self._sessions.pop(session_id, None)
                return None
            return session

    def _sweep(self) -> None:
        now = time.time()
        expired = [sid for sid, s in self._sessions.items() if now - s.created_at > TTL_SECONDS]
        for sid in expired:
            self._sessions.pop(sid, None)
        if len(self._sessions) > MAX_SESSIONS:
            oldest = sorted(self._sessions.values(), key=lambda s: s.created_at)
            for session in oldest[: len(self._sessions) - MAX_SESSIONS]:
                self._sessions.pop(session.id, None)


store = SessionStore()
