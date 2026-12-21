"""Twilio SMS adapter: the outbound sender and the inbound SMS conversation.

Only Twilio's protocol lives here (REST client, TwiML replies). The conversation
itself is ``Conversations.by_address``: one session per phone number until it ends.
"""
from __future__ import annotations

import asyncio

from twilio.twiml.messaging_response import MessagingResponse

from apps.agents.shared.parsing import parse_phone
from apps.channels.conversations import Conversations
from apps.channels.reminders import (
    ReminderService,
    parse_change_day,
    parse_sms_choice,
    parse_sms_command,
)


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
        reply = self._reminder_reply(phone, body or "") if self.reminders and phone else None
        if reply is not None:             # a reply to a reminder never reaches the conversation
            resp = MessagingResponse()
            resp.message(reply)
            return str(resp)
        turn = await self.conversations.by_address(
            "sms", phone or from_number, body or "", new_session_id=f"sms-{message_sid}",
            phone=phone, phone_verified=phone is not None)   # the network vouches for the sender
        resp = MessagingResponse()
        for text in turn.texts:
            resp.message(text)
        return str(resp)

    def _reminder_reply(self, phone: str, body: str) -> str | None:
        """"CONFIRM A00001" / "CHANGE A00001" / "CHANGE A00001 Tuesday after 5" / "CANCEL A00001";
        after new times were offered, "1"-"3" to pick one, or a day, time or doctor ("Tuesday",
        "after 5 pm", "Dr. Hany", "بكرة الصبح") for other times. ``None``: not about a reminder, so
        it goes to the conversation."""
        lang = "en" if body.strip()[:1].isascii() else "ar"
        command = parse_sms_command(body)
        if command:
            action, ref = command
            if action == "change":
                return self.reminders.new_times(ref, phone, fallback_language=lang)[0]
            return self.reminders.answer(ref, phone, action, fallback_language=lang)
        change_day = parse_change_day(body)
        if change_day:
            ref, wish = change_day
            return self.reminders.new_times(ref, phone, fallback_language=lang, wish=wish)[0]
        if self._in_conversation(phone):              # a number or a day may answer the assistant's question
            return None
        ref = self.reminders.pending_choice(phone)
        if not ref:
            return None
        choice = parse_sms_choice(body)
        if choice:
            return self.reminders.move(ref, phone, choice, fallback_language=lang)
        found = self.reminders.new_times(ref, phone, fallback_language=lang, wish=body, strict=True)
        return found[0] if found else None           # not a day, time or doctor: a new conversation

    def _in_conversation(self, phone: str) -> bool:
        store = self.conversations.store
        sid = store.get_alias(f"sms:{phone}")
        state = store.get(sid) if sid else None
        return state is not None and not state.end_session
