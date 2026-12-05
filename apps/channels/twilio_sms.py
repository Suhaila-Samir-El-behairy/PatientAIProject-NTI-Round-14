"""SMS: outbound senders and the inbound SMS conversation channel."""
from __future__ import annotations

import asyncio
import itertools
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Protocol

from twilio.twiml.messaging_response import MessagingResponse

from apps.agents.shared.config import get_settings
from apps.agents.shared.parsing import detect_language, parse_phone
from apps.agents.shared.schemas import PatientRef, SessionState

if TYPE_CHECKING:   # runtime import would be circular (orchestrator -> communication -> here)
    from apps.agents.orchestrator import Orchestrator
    from apps.agents.session_store import InMemorySessionStore

# GSM 03.38 basic character set (+ space/newline). Anything else -> UCS-2 (Arabic).
_GSM = set("@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZ"
           "ÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà")


def sms_segments(text: str) -> int:
    """Number of SMS segments: GSM-7 160/153 chars, UCS-2 (e.g. Arabic) 70/67 chars."""
    single, multi = (160, 153) if set(text) <= _GSM else (70, 67)
    return 1 if len(text) <= single else -(-len(text) // multi)


def to_e164(phone: str) -> str:
    """01XXXXXXXXX -> +201XXXXXXXXX (Egyptian mobile)."""
    local = parse_phone(phone)
    if not local:
        raise ValueError(f"not an Egyptian mobile number: {phone!r}")
    return "+20" + local[1:]


class SmsSender(Protocol):
    async def send(self, to: str, body: str) -> str: ...


class OutboxSmsSender:
    """Default without Twilio credentials: keeps messages in memory (and in tests)."""

    def __init__(self) -> None:
        self.messages: list[dict] = []
        self._ids = itertools.count(1)

    async def send(self, to: str, body: str) -> str:
        sid = f"OUTBOX{next(self._ids):05d}"
        self.messages.append({"sid": sid, "to": to, "body": body,
                              "sent_at": datetime.now(timezone.utc).isoformat()})
        return sid


class TwilioSmsSender:
    def __init__(self, account_sid: str, auth_token: str, from_number: str, client=None):
        from twilio.rest import Client
        self.from_number = from_number
        self.client = client or Client(account_sid, auth_token)

    async def send(self, to: str, body: str) -> str:
        msg = await asyncio.to_thread(self.client.messages.create, to=to, from_=self.from_number, body=body)
        return msg.sid


def get_sms_sender() -> SmsSender:
    s = get_settings()
    if s.twilio_account_sid and s.twilio_auth_token and s.twilio_phone_number:
        return TwilioSmsSender(s.twilio_account_sid, s.twilio_auth_token, s.twilio_phone_number)
    return OutboxSmsSender()


# --------------------------------------------------------------------------- #
class SmsChannel:
    """Inbound SMS conversation: one session per phone number until it ends."""

    def __init__(self, orchestrator: Orchestrator, store: InMemorySessionStore):
        self.orchestrator = orchestrator
        self.store = store

    async def handle_inbound(self, from_number: str, body: str, message_sid: str) -> str:
        phone = parse_phone(from_number)
        key = f"sms:{phone or from_number}"
        session_id = self.store.get_alias(key)
        async with self.store.lock(session_id or key):
            state = self.store.get(session_id) if session_id else None
            if state is None or state.end_session:
                session_id = f"sms-{message_sid}"
                state = SessionState(session_id=session_id, channel="sms",
                                     patient=PatientRef(phone=phone, language="ar-EG",
                                                        phone_verified=phone is not None))
                if body:
                    state.patient.language = detect_language(body)
                self.store.set_alias(key, session_id)
            state, replies = await self.orchestrator.handle(state, body or "")
            self.store.save(state)
        resp = MessagingResponse()
        for m in replies:
            resp.message(m.content)
        return str(resp)
