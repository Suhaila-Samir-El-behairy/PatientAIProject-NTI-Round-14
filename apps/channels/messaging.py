"""Outbound text messages, independent of the provider.

Agents (Communication: booking confirmations, one-time codes) only see the
``MessageSender`` interface. Providers implement it:

- ``OutboxSender``: keeps messages in memory. The default with no provider
  configured, and what the demo and tests read (``GET /admin/sms/outbox``).
- ``TwilioSmsSender`` (``apps/channels/twilio_sms.py``): real SMS.

Choosing one from the settings is done in ``apps/channels/registry.py``.
"""
from __future__ import annotations

import itertools
from datetime import UTC, datetime
from typing import Protocol

from apps.agents.shared.parsing import parse_phone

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


class MessageSender(Protocol):
    """Send one text message; return the provider's message id. Raise on failure."""

    async def send(self, to: str, body: str) -> str: ...


class OutboxSender:
    """Keeps messages in memory instead of sending them (no provider configured, tests)."""

    name = "outbox"

    def __init__(self) -> None:
        self.messages: list[dict] = []
        self._ids = itertools.count(1)

    async def send(self, to: str, body: str) -> str:
        sid = f"OUTBOX{next(self._ids):05d}"
        self.messages.append({"sid": sid, "to": to, "body": body,
                              "sent_at": datetime.now(UTC).isoformat()})
        return sid
