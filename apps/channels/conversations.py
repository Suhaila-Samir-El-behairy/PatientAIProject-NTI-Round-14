"""The part every channel shares: one inbound message -> one patient turn.

A channel adapter (web chat, Twilio SMS, Twilio voice, and later the browser
voice page and Telegram) only translates its own protocol. Finding or starting
the session, locking it, running the orchestrator and saving the result happen
here, so every channel behaves the same way.

Two ways a channel finds its session:

- ``by_session``: the client holds the session id (web chat, browser voice).
  The first message starts a session and the reply returns its id.
- ``by_address``: the channel knows who is writing (a phone number, a chat id),
  not the session. The address is mapped to the open session; once that session
  has ended, the next message starts a new one.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from apps.agents.shared.parsing import detect_language
from apps.agents.shared.schemas import Channel, Language, Message, PatientRef, SessionState

if TYPE_CHECKING:
    from apps.agents.orchestrator import Orchestrator
    from apps.agents.session_store import InMemorySessionStore


class UnknownSession(KeyError):
    """The client sent a session id this server does not know (expired or never existed)."""


@dataclass
class Turn:
    state: SessionState
    replies: list[Message]
    started: bool          # True when this message opened a new session

    @property
    def texts(self) -> list[str]:
        return [m.content for m in self.replies]

    def summary(self) -> dict[str, Any]:
        return summarize(self.state)


def summarize(s: SessionState) -> dict[str, Any]:
    """What a client needs after a turn: progress, triage result, booking, page."""
    return {
        "session_id": s.session_id,
        "current_step": s.current_step,
        "awaiting": s.pending_question,
        "end_session": s.end_session,
        "band": s.triage.band if s.triage else None,
        "next_action": s.triage.next_action if s.triage else None,
        "appointment": (s.scheduling.model_dump(
            mode="json", include={"appointment_id", "doctor_name", "specialty", "slot_start",
                                  "slot_end", "location"})
            if s.scheduling and s.scheduling.status == "booked" else None),
        "escalation": (s.escalation.model_dump(
            mode="json", include={"page_id", "reason", "status", "clinician_name", "sla_target_seconds"})
            if s.escalation else None),
    }


class Conversations:
    def __init__(self, orchestrator: Orchestrator, store: InMemorySessionStore):
        self.orchestrator = orchestrator
        self.store = store

    @staticmethod
    def new_state(session_id: str, channel: Channel, *, phone: str | None = None,
                  phone_verified: bool = False, language: Language | None = None,
                  first_text: str = "") -> SessionState:
        """A fresh session. Without a language, it is detected from the first message."""
        lang = language or (detect_language(first_text) if first_text else "ar-EG")
        return SessionState(session_id=session_id, channel=channel,
                            patient=PatientRef(phone=phone, language=lang, phone_verified=phone_verified))

    async def by_session(self, session_id: str | None, text: str, *, channel: Channel,
                         phone: str | None = None, language: Language | None = None) -> Turn:
        """Client-held session id. ``None`` starts a session; an unknown id raises UnknownSession."""
        sid = session_id or uuid.uuid4().hex
        async with self.store.lock(sid):
            state = self.store.get(sid)
            started = state is None
            if started:
                if session_id:
                    raise UnknownSession(session_id)
                state = self.new_state(sid, channel, phone=phone, language=language, first_text=text)
            return await self._run(state, text, started)

    async def by_address(self, channel: Channel, address: str, text: str, *, new_session_id: str | None = None,
                         phone: str | None = None, phone_verified: bool = False,
                         language: Language | None = None) -> Turn:
        """Sender-addressed channel (SMS number, chat id): one open session per address."""
        key = f"{channel}:{address}"
        sid = self.store.get_alias(key)
        async with self.store.lock(sid or key):
            state = self.store.get(sid) if sid else None
            started = state is None or state.end_session
            if started:
                sid = new_session_id or f"{channel}-{uuid.uuid4().hex[:12]}"
                state = self.new_state(sid, channel, phone=phone, phone_verified=phone_verified,
                                       language=language, first_text=text)
                self.store.set_alias(key, sid)
            elif phone and phone_verified and not state.patient.patient_id:
                # The channel vouches for a number mid-session (a Telegram contact shared from the
                # sender's own account): it replaces a typed one and its pending SMS code.
                state.patient.phone, state.patient.phone_verified, state.otp = phone, True, None
            return await self._run(state, text, started)

    async def _run(self, state: SessionState, text: str, started: bool) -> Turn:
        """Run the orchestrator and save. Called with the session lock held.

        If the orchestrator fails (e.g. the LLM is down), nothing is saved and the
        error reaches the channel, which tells the patient in its own way.
        """
        state, replies = await self.orchestrator.handle(state, text)
        self.store.save(state)
        return Turn(state, replies, started)
