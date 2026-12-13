"""Twilio SMS adapter: the outbound sender and the inbound SMS conversation.

Only Twilio's protocol lives here (REST client, TwiML replies). The conversation
itself is ``Conversations.by_address``: one session per phone number until it ends.
"""
from __future__ import annotations

import asyncio

from twilio.twiml.messaging_response import MessagingResponse

from apps.agents.shared.parsing import parse_phone
from apps.channels.conversations import Conversations
from apps.channels.reminders import ReminderService, parse_sms_command


class TwilioSmsSender:
    """``MessageSender`` that sends real SMS through Twilio."""

    name = "twilio"

    def __init__(self, account_sid: str, auth_token: str, from_number: str, client=None):
        from twilio.rest import Client
        self.from_number = from_number
        self.client = client or Client(account_sid, auth_token)

    async def send(self, to: str, body: str) -> str:
        msg = await asyncio.to_thread(self.client.messages.create, to=to, from_=self.from_number, body=body)
        return msg.sid


class SmsChannel:
    """Inbound SMS webhook -> patient turn -> TwiML ``<Message>`` replies."""

    def __init__(self, conversations: Conversations, reminders: ReminderService | None = None):
        self.conversations = conversations
        self.reminders = reminders

    async def handle_inbound(self, from_number: str, body: str, message_sid: str) -> str:
        phone = parse_phone(from_number)
        command = parse_sms_command(body) if self.reminders and phone else None
        if command:                       # "CONFIRM A00001" / "CANCEL A00001": a reply to a reminder
            resp = MessagingResponse()
            resp.message(self.reminders.answer(command[1], phone, command[0],
                                               fallback_language="en" if body.strip()[:1].isascii() else "ar"))
            return str(resp)
        turn = await self.conversations.by_address(
            "sms", phone or from_number, body or "", new_session_id=f"sms-{message_sid}",
            phone=phone, phone_verified=phone is not None)   # the network vouches for the sender
        resp = MessagingResponse()
        for text in turn.texts:
            resp.message(text)
        return str(resp)
