"""Session state storage. In-memory for the pilot; Redis later (docs section 4)."""
from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from datetime import datetime, timezone

from apps.agents.shared.schemas import EscalationOutput, SessionState


class InMemorySessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, SessionState] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._escalations: dict[str, EscalationOutput] = {}   # latest watchdog update per session
        self._aliases: dict[str, str] = {}   # channel key (e.g. "sms:010...", "call:CA...") -> session_id
        self._touched: dict[str, float] = {}  # session_id -> monotonic time of last save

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
        self._touched[state.session_id] = time.monotonic()

    def __len__(self) -> int:
        return len(self._sessions)

    def sessions(self) -> list[SessionState]:
        return list(self._sessions.values())

    def _drop(self, sid: str) -> None:
        del self._sessions[sid]
        self._touched.pop(sid, None)
        self._escalations.pop(sid, None)
        self._locks.pop(sid, None)
        for k in [k for k, v in self._aliases.items() if v == sid]:
            del self._aliases[k]

    def forget_patient(self, patient_id: str) -> list[str]:
        """Erasure: delete every stored session of one patient. Returns the deleted ids."""
        dropped = [sid for sid, st in self._sessions.items() if st.patient.patient_id == patient_id]
        for sid in dropped:
            self._drop(sid)
        return dropped

    def expire_idle(self, idle_seconds: float, purge_seconds: float, now: float | None = None) -> dict:
        """No orphan sessions: close sessions idle for ``idle_seconds`` (end_reason=timeout),
        and delete sessions untouched for ``purge_seconds`` (data minimisation).
        Sessions with an escalation still open are kept until it resolves."""
        now = time.monotonic() if now is None else now
        closed, purged = [], []
        for sid, state in list(self._sessions.items()):
            idle = now - self._touched.get(sid, now)
            if self._locks[sid].locked():
                continue
            esc_open = state.escalation is not None and state.escalation.status == "open"
            if idle >= purge_seconds and not esc_open:
                self._drop(sid)
                purged.append(sid)
            elif idle >= idle_seconds and not state.end_session:
                state.end_session, state.end_reason, state.pending_question = True, "timeout", None
                state.trace.append({"agent": "orch", "ts": datetime.now(timezone.utc).isoformat(),
                                    "step": state.current_step, "decision": "end_session",
                                    "reason": f"idle for {int(idle)} s"})
                closed.append(sid)
        if closed:
            from apps.observability import metrics
            for sid in closed:
                metrics.record_session_end(self._sessions[sid])
        return {"closed": closed, "purged": purged}

    def update_escalation(self, session_id: str, escalation: EscalationOutput) -> None:
        """Called by the escalation watchdog (acknowledged / escalated / unacknowledged)."""
        self._escalations[session_id] = escalation
        if escalation.status in ("acknowledged", "unacknowledged"):
            from apps.observability import metrics
            metrics.record_escalation_update(escalation)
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
