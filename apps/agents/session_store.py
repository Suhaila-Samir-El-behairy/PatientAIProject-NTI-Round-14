"""Session state storage. In-memory for the pilot; Redis later (docs section 4)."""
from __future__ import annotations

import asyncio
from collections import defaultdict

from apps.agents.shared.schemas import EscalationOutput, SessionState


class InMemorySessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, SessionState] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._escalations: dict[str, EscalationOutput] = {}   # latest watchdog update per session
        self._aliases: dict[str, str] = {}   # channel key (e.g. "sms:010...", "call:CA...") -> session_id

    def get_alias(self, key: str) -> str | None:
        return self._aliases.get(key)

    def set_alias(self, key: str, session_id: str) -> None:
        self._aliases[key] = session_id

    def lock(self, session_id: str) -> asyncio.Lock:
        """One turn at a time per session, so two messages can't race."""
        return self._locks[session_id]

    def get(self, session_id: str) -> SessionState | None:
        state = self._sessions.get(session_id)
        if state is not None:
            self._merge_escalation(state)
        return state

    def save(self, state: SessionState) -> None:
        self._merge_escalation(state)
        self._sessions[state.session_id] = state

    def update_escalation(self, session_id: str, escalation: EscalationOutput) -> None:
        """Called by the escalation watchdog (acknowledged / escalated / unacknowledged)."""
        self._escalations[session_id] = escalation
        if session_id in self._sessions:
            self._merge_escalation(self._sessions[session_id])

    def _merge_escalation(self, state: SessionState) -> None:
        # A watchdog update can arrive before the turn that created the page is saved:
        # keep whichever has more attempts / a final status.
        update = self._escalations.get(state.session_id)
        cur = state.escalation
        if update and cur and update.page_id == cur.page_id and (
                len(update.attempts) > len(cur.attempts) or update.status != "open"):
            state.escalation = update
