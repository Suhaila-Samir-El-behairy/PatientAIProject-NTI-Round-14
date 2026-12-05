"""Session state storage. In-memory for the pilot; Redis later (docs section 4)."""
from __future__ import annotations

import asyncio
from collections import defaultdict

from apps.agents.shared.schemas import SessionState


class InMemorySessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, SessionState] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def lock(self, session_id: str) -> asyncio.Lock:
        """One turn at a time per session, so two messages can't race."""
        return self._locks[session_id]

    def get(self, session_id: str) -> SessionState | None:
        return self._sessions.get(session_id)

    def save(self, state: SessionState) -> None:
        self._sessions[state.session_id] = state
