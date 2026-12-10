"""Session state storage: in memory, written through to the encrypted ``sessions``
table when a database is given (apps/storage), so a restart keeps conversations."""
from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from datetime import datetime, timezone

from apps.agents.shared.schemas import EscalationOutput, SessionState


class InMemorySessionStore:
    def __init__(self, db=None) -> None:
        self._sessions: dict[str, SessionState] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._escalations: dict[str, EscalationOutput] = {}   # latest watchdog update per session
        # channel key (e.g. "sms:010...", "call:CA...") -> session_id. With a database the key
        # is kept only as its keyed hash, because it contains the phone number.
        self._aliases: dict[str, str] = {}
        self._touched: dict[str, float] = {}  # session_id -> monotonic time of last save
        self._db = db
        # Sessions restored with a page still open: the pager and its watchdog live in memory,
        # so that page was lost in the restart. Staff must call these patients (runbook).
        self.restored_open_pages: set[str] = set()
        if db is not None:
            now = time.monotonic()
            for raw in db.load_sessions():
                state = SessionState.model_validate_json(raw)
                self._sessions[state.session_id] = state
                self._touched[state.session_id] = now      # idle timers restart after a restart
                if state.escalation is not None and state.escalation.status == "open":
                    self.restored_open_pages.add(state.session_id)
            self._aliases = db.load_aliases()
            if self.restored_open_pages:
                import logging
                logging.getLogger("patientai.sessions").error(
                    "%d emergency page(s) were open at restart and are no longer tracked: "
                    "call these patients (GET /admin/sessions)", len(self.restored_open_pages))

    def _alias_key(self, key: str) -> str:
        return self._db.alias_index(key) if self._db is not None else key

    def get_alias(self, key: str) -> str | None:
        return self._aliases.get(self._alias_key(key))

    def set_alias(self, key: str, session_id: str) -> None:
        k = self._alias_key(key)
        self._aliases[k] = session_id
        if self._db is not None:
            self._db.save_alias(k, session_id)

    def _persist(self, state: SessionState) -> None:
        if self._db is not None:
            self._db.save_session(state.session_id, state.patient.patient_id, state.end_session,
                                  state.model_dump_json())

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
        self._persist(state)

    def __len__(self) -> int:
        return len(self._sessions)

    def sessions(self) -> list[SessionState]:
        return list(self._sessions.values())

    def _drop(self, sid: str) -> None:
        del self._sessions[sid]
        self.restored_open_pages.discard(sid)
        self._touched.pop(sid, None)
        self._escalations.pop(sid, None)
        self._locks.pop(sid, None)
        for k in [k for k, v in self._aliases.items() if v == sid]:
            del self._aliases[k]
        if self._db is not None:
            self._db.delete_session(sid)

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
            esc_open = (state.escalation is not None and state.escalation.status == "open"
                        and sid not in self.restored_open_pages)
            if idle >= purge_seconds and not esc_open:
                self._drop(sid)
                purged.append(sid)
            elif idle >= idle_seconds and not state.end_session:
                state.end_session, state.end_reason, state.pending_question = True, "timeout", None
                state.trace.append({"agent": "orch", "ts": datetime.now(timezone.utc).isoformat(),
                                    "step": state.current_step, "decision": "end_session",
                                    "reason": f"idle for {int(idle)} s"})
                self._persist(state)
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
            self._persist(self._sessions[session_id])

    def _merge_escalation(self, state: SessionState) -> None:
        # A watchdog update can arrive before the turn that created the page is saved:
        # keep whichever has more attempts / a final status.
        update = self._escalations.get(state.session_id)
        cur = state.escalation
        if update and cur and update.page_id == cur.page_id and (
                len(update.attempts) > len(cur.attempts) or update.status != "open"):
            state.escalation = update
