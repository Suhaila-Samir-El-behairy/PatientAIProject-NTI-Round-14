"""WhatsApp channel (Meta WhatsApp Cloud API): text, buttons and voice notes, through the same
conversation core as chat, SMS and Telegram.

One inbound message::

    WhatsApp --(webhook POST /whatsapp/webhook, signed with the app secret)-->
    WhatsAppChannel.handle_payload -> [voice note: download media + Whisper] ->
    Conversations.by_address("whatsapp", wa_id, text) -> replies (POST /{phone-number-id}/messages)
    [+ a spoken reply (uploaded OGG/Opus audio) when the patient sent a voice note]

Rules:
- One open session per WhatsApp number (``by_address``), like SMS. "/new" ends it.
- Phone number: WhatsApp only delivers messages from the number that registered the account, so
  an Egyptian sender number is taken as verified when a session starts and opens the patient's
  file without an SMS code (as with SMS). A number from abroad is asked for, with the SMS code.
- Buttons: Yes / No for consent and 1 / 2 / 3 for slots (WhatsApp allows at most 3 reply
  buttons). Typing always works too.
- Every message is a reply inside WhatsApp's 24-hour customer-service window, except appointment
  reminders: those are sent later, so they use a Meta-approved template, and only to patients who
  tapped "Remind me" after booking (apps/channels/reminders.py).
- Messages from groups, and delivery statuses, are ignored.
- The access token travels only in the Authorization header. It is never logged and never put in
  an error.
"""
from __future__ import annotations

import importlib.util
import logging
import re
from typing import Any, Protocol

import httpx

from apps.agents.shared.guardrails import RedFlagDetector
from apps.agents.shared.parsing import parse_phone
from apps.channels.chat_apps import (
    FAILED,
    HEARD,
    NEW_SESSION,
    REPROMPT,
    SLOW_DOWN,
    UNSUPPORTED,
    VOICE_OFF,
    YES_NO,
    SeenIds,
    accept_transcript,
    demo_sms,
    lang_key,
    split_text,
    to_ogg_opus,
)
from apps.channels.conversations import Conversations
from apps.channels.messaging import OutboxSender
from apps.channels.reminders import INACTIVE, OFFER_BUTTONS, ReminderService, parse_day, parse_payload
from apps.channels.speech import Synthesizer, Transcriber

log = logging.getLogger(__name__)

API_BASE = "https://graph.facebook.com"
API_VERSION = "v24.0"
MAX_TEXT = 4096            # one text message
MAX_BUTTON_BODY = 1024     # the text above reply buttons
_ACCESS_TOKEN = re.compile(r"EAA[A-Za-z0-9]{20,}")
_WA_ID = re.compile(r"\d{6,15}")

WELCOME = (
    "أهلاً، أنا مساعد المستشفى (PatientAI). احكيلي عن الأعراض بالكتابة أو برسالة صوتية، "
    "وأنا أساعدك تعرف تعمل إيه وأحجزلك لو محتاج.\n"
    "Hi, I'm the hospital assistant (PatientAI). Tell me your symptoms in a message or a voice note; "
    "I'll help you decide what to do and book a visit if needed.\n\n"
    "⚠️ مش بديل عن الدكتور. في الطوارئ اتصل بـ 123.\n"
    "Not a doctor and not a medical device. In an emergency call 123.\n\n"
    "اكتب /new عشان تبدأ من الأول · send /new to start over"
)
CHOOSE = {"en": "Choose:", "ar": "اختار:"}
COMMANDS = {"/new", "/start", "/help"}

__all__ = ["FAILED", "HEARD", "NEW_SESSION", "REPROMPT", "SLOW_DOWN", "UNSUPPORTED", "VOICE_OFF", "WELCOME",
           "WhatsAppApi", "WhatsAppChannel", "WhatsAppError", "redact_access_token"]


class WhatsAppError(RuntimeError):
    """A Cloud API call failed. The message never contains the access token."""


def redact_access_token(text: str) -> str:
    return _ACCESS_TOKEN.sub("<whatsapp-token>", text)


class CloudApi(Protocol):
    async def send(self, payload: dict) -> Any: ...
    async def send_voice(self, to: str, ogg: bytes) -> Any: ...
    async def download(self, media_id: str, max_bytes: int) -> bytes: ...
    async def send_template(self, to: str, name: str, language: str, components: list) -> Any: ...
    async def mark_read(self, message_id: str) -> Any: ...


class WhatsAppApi:
    """Minimal async client for the WhatsApp Cloud API
    (https://developers.facebook.com/docs/whatsapp/cloud-api)."""

    def __init__(self, access_token: str, phone_number_id: str, *, client: httpx.AsyncClient | None = None,
                 base_url: str = API_BASE, version: str = API_VERSION, timeout: float = 30.0):
        if not access_token or not re.fullmatch(r"\d{5,20}", phone_number_id or ""):
            raise ValueError("WHATSAPP_ACCESS_TOKEN and a numeric WHATSAPP_PHONE_NUMBER_ID are needed")
        self._headers = {"Authorization": f"Bearer {access_token}"}
        self._base = base_url.rstrip("/")
        self._root = f"{self._base}/{version}"
        self._phone_number_id = phone_number_id
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def _request(self, what: str, method: str, url: str, **kw: Any) -> httpx.Response:
        try:
            resp = await self._client.request(method, url, headers=self._headers, **kw)
        except httpx.HTTPError as exc:
            raise WhatsAppError(f"{what}: {type(exc).__name__}") from None
        if resp.status_code >= 400:
            try:
                err = resp.json().get("error", {})
                detail = f"{err.get('code', '')} {err.get('message', '')}".strip()
            except ValueError:
                detail = ""
            raise WhatsAppError(f"{what}: HTTP {resp.status_code} {redact_access_token(detail)}".rstrip())
        return resp

    async def _json(self, what: str, method: str, url: str, **kw: Any) -> Any:
        resp = await self._request(what, method, url, **kw)
        try:
            return resp.json()
        except ValueError:
            raise WhatsAppError(f"{what}: not JSON") from None

    async def send(self, payload: dict) -> Any:
        body = {"messaging_product": "whatsapp", "recipient_type": "individual", **payload}
        return await self._json("send", "POST", f"{self._root}/{self._phone_number_id}/messages", json=body)

    async def send_voice(self, to: str, ogg: bytes) -> Any:
        uploaded = await self._json(
            "upload", "POST", f"{self._root}/{self._phone_number_id}/media",
            data={"messaging_product": "whatsapp", "type": "audio/ogg"},
            files={"file": ("reply.ogg", ogg, "audio/ogg")})
        media_id = uploaded.get("id") if isinstance(uploaded, dict) else None
        if not media_id:
            raise WhatsAppError("upload: no media id")
        return await self.send({"to": to, "type": "audio", "audio": {"id": media_id}})

    async def download(self, media_id: str, max_bytes: int) -> bytes:
        """Two steps: ask for the media's short-lived URL, then fetch it (with the same token)."""
        if not re.fullmatch(r"\d{1,30}", media_id or ""):
            raise WhatsAppError("media: bad id")
        info = await self._json("media", "GET", f"{self._root}/{media_id}")
        url = info.get("url") if isinstance(info, dict) else None
        # The token goes with the download, so only to an https URL (or to a local stand-in API).
        if not isinstance(url, str) or not (url.startswith("https://") or url.startswith(self._base + "/")):
            raise WhatsAppError("media: no download URL")
        if int(info.get("file_size") or 0) > max_bytes:
            raise WhatsAppError("media: too large")
        resp = await self._request("download", "GET", url)
        if len(resp.content) > max_bytes:
            raise WhatsAppError("download: too large")
        return resp.content

    async def send_template(self, to: str, name: str, language: str, components: list) -> Any:
        """A Meta-approved template: the only kind of message allowed outside the 24-hour window."""
        return await self.send({"to": to, "type": "template", "template": {
            "name": name, "language": {"code": language}, "components": components}})

    async def create_template(self, business_account_id: str, definition: dict) -> Any:
        return await self._json("create template", "POST", f"{self._root}/{business_account_id}/message_templates",
                                json=definition)

    async def templates(self, business_account_id: str, name: str) -> list[dict]:
        body = await self._json("templates", "GET", f"{self._root}/{business_account_id}/message_templates",
                                params={"name": name, "fields": "name,language,status,category,rejected_reason"})
        return body.get("data", []) if isinstance(body, dict) else []

    async def mark_read(self, message_id: str) -> Any:
        """Blue ticks plus a typing indicator while the reply is prepared."""
        return await self.send({"status": "read", "message_id": message_id, "typing_indicator": {"type": "text"}})

    async def aclose(self) -> None:
        await self._client.aclose()


class WhatsAppChannel:
    def __init__(self, conversations: Conversations, api: CloudApi, *, phone_number_id: str,
                 detector: RedFlagDetector, transcriber: Transcriber | None = None,
                 synthesizer: Synthesizer | None = None, min_confidence: float = 0.4,
                 demo_outbox: OutboxSender | None = None, max_voice_bytes: int = 2_000_000,
                 messages_per_minute: int = 20, limiter=None, reminders: ReminderService | None = None):
        from apps.api.middleware.rate_limit import RateLimiter

        self.conversations = conversations
        self.reminders = reminders
        self.api = api
        self.phone_number_id = phone_number_id
        self.detector = detector
        self.transcriber = transcriber
        self.synthesizer = synthesizer
        if synthesizer is not None and importlib.util.find_spec("av") is None:
            log.warning("whatsapp: PyAV is not installed (pip install '.[voice-local]'); no spoken replies")
            self.synthesizer = None
        self.min_confidence = min_confidence
        self.demo_outbox = demo_outbox
        self.max_voice_bytes = max_voice_bytes
        self.messages_per_minute = messages_per_minute
        self.limiter = limiter or RateLimiter()
        self._seen = SeenIds()

    # ------------------------------------------------------------------ #
    async def handle_payload(self, payload: dict) -> None:
        """One webhook delivery (it can hold several messages). Never raises."""
        if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
            return
        for entry in payload.get("entry") or []:
            for change in (entry.get("changes") or []) if isinstance(entry, dict) else []:
                value = change.get("value") if isinstance(change, dict) else None
                if not isinstance(value, dict) or change.get("field") != "messages":
                    continue
                if str((value.get("metadata") or {}).get("phone_number_id")) != self.phone_number_id:
                    continue                          # another number of the same business account
                for status in value.get("statuses") or []:
                    if isinstance(status, dict) and status.get("status") == "failed":
                        codes = [e.get("code") for e in status.get("errors") or [] if isinstance(e, dict)]
                        log.warning("whatsapp: a reply was not delivered (codes %s)", codes)
                for msg in value.get("messages") or []:
                    if isinstance(msg, dict):
                        await self.handle_message(msg)

    async def handle_message(self, msg: dict) -> None:
        wa_id = str(msg.get("from") or "")
        if not _WA_ID.fullmatch(wa_id) or not self._seen.add(msg.get("id") or object()):
            return
        try:
            await self._handle(wa_id, msg)
        except Exception:
            log.exception("whatsapp message failed")
            try:
                await self._send_text(wa_id, FAILED)
            except Exception:
                log.exception("whatsapp: could not tell the patient about the failure")

    async def _handle(self, wa_id: str, msg: dict) -> None:
        if msg.get("group_id"):
            return                                    # health conversations do not belong in groups
        if not self.limiter.check(f"whatsapp:{wa_id}", self.messages_per_minute):
            if self.limiter.check(f"whatsapp-warned:{wa_id}", 1):
                await self._send_text(wa_id, SLOW_DOWN)   # once a minute, then stay quiet
            return

        kind = msg.get("type")
        if kind == "interactive":
            tapped = parse_payload(str(((msg.get("interactive") or {}).get("button_reply") or {}).get("id") or ""))
        elif kind == "button":                        # a quick-reply button of a template (the reminder)
            tapped = parse_payload(str((msg.get("button") or {}).get("payload") or ""))
        else:
            tapped = None
        if tapped:
            await self._mark_read(msg)
            await self._reminder_action(wa_id, *tapped)
            return

        state = self._state(wa_id)
        open_session = state is not None and not state.end_session
        lang = state.patient.language if open_session else None
        heard = None
        if kind == "text":
            text = str((msg.get("text") or {}).get("body") or "").strip()
        elif kind == "interactive":                   # a tap on one of our reply buttons
            reply = (msg.get("interactive") or {}).get("button_reply") or {}
            text = str(reply.get("title") or "").strip()
        elif kind == "button":
            text = str((msg.get("button") or {}).get("text") or "").strip()
        elif kind == "audio":
            await self._mark_read(msg)
            heard = await self._transcribe(wa_id, msg.get("audio") or {}, lang)
            if heard is None:
                return
            text = heard.text
            lang = lang or {"ar": "ar-EG", "en": "en"}.get(heard.language or "")
            await self._send_text(wa_id, HEARD[lang_key(lang)].format(text=text))
        else:
            text = ""
        if not text:
            await self._send_text(wa_id, UNSUPPORTED)
            return
        if text.split()[0].lower() in COMMANDS and len(text.split()) == 1:
            await self._command(wa_id, text.lower())
            return

        if heard is None:
            await self._mark_read(msg)
        if not open_session and await self._reminder_day(wa_id, text, lang):
            return
        # The sender's number is the WhatsApp account's own: vouched for, at the start of a session.
        phone = None if open_session else parse_phone(wa_id)
        booked_before = (state.scheduling.appointment_id
                         if open_session and state.scheduling and state.scheduling.status == "booked" else None)
        sent_before = len(self.demo_outbox.messages) if self.demo_outbox else 0
        turn = await self.conversations.by_address("whatsapp", wa_id, text[:2000], phone=phone,
                                                   phone_verified=phone is not None, language=lang)
        st = turn.state
        for sms in demo_sms(self.demo_outbox, st.patient.phone, sent_before):
            await self._send_text(wa_id, sms)
        texts = [t for t in turn.texts if t]
        buttons = self._buttons(st)
        for i, t in enumerate(texts):
            if buttons and i == len(texts) - 1:
                await self._send_buttons(wa_id, t, buttons, lang_key(st.patient.language))
            else:
                await self._send_text(wa_id, t)
        if heard is not None and texts:
            await self._speak(wa_id, " ".join(texts), st.patient.language)
        if st.scheduling and st.scheduling.status == "booked" and st.scheduling.appointment_id != booked_before:
            await self._offer_reminder(wa_id, st.scheduling.appointment_id, st.patient.language)

    # ------------------------------------------------------------------ #
    async def _offer_reminder(self, wa_id: str, appointment_id: str | None, language: str) -> None:
        """Ask once, right after a booking made in this chat (WhatsApp needs the patient's opt-in)."""
        if self.reminders is None or not appointment_id:
            return
        appt = self.reminders.calendar.get_appointment(appointment_id)
        if appt is None or appt.reminder is not None or not self.reminders.can_offer(appt):
            return
        lang = lang_key(language)
        await self._send_buttons(wa_id, self.reminders.offer_text(lang), OFFER_BUTTONS[lang], lang,
                                 ids=[f"remind:yes:{appointment_id}", f"remind:no:{appointment_id}"])

    async def _reminder_action(self, wa_id: str, action: str, appointment_id: str, choice: int = 0) -> None:
        state = self._state(wa_id)
        lang = state.patient.language if state else None
        if self.reminders is None:
            reply = INACTIVE[lang_key(lang)]
        elif action in ("yes", "no"):
            # The offer was made in this chat's conversation, for the appointment it booked.
            booked_here = bool(state and state.scheduling and state.scheduling.appointment_id == appointment_id)
            reply = (self.reminders.choose(appointment_id, wa_id, lang or "ar-EG", want=action == "yes")
                     if booked_here else INACTIVE[lang_key(lang)])
        elif action == "change":                 # "Change time" on the reminder: up to 3 held times
            reply, n = self.reminders.new_times(appointment_id, wa_id, fallback_language=lang)
            if n:
                await self._send_buttons(wa_id, reply, [str(i) for i in range(1, n + 1)], lang_key(lang),
                                         ids=[f"remind:move:{appointment_id}:{i}" for i in range(1, n + 1)])
                return
        elif action == "move":
            reply = self.reminders.move(appointment_id, wa_id, choice, fallback_language=lang)
        else:
            reply = self.reminders.answer(appointment_id, wa_id, action, fallback_language=lang)
        await self._send_text(wa_id, reply)

    async def _reminder_day(self, wa_id: str, text: str, lang: str | None) -> bool:
        """After "Change time", a typed (or spoken) day lists the free times that day. True if handled."""
        if self.reminders is None:
            return False
        day = parse_day(text, self.reminders.now().astimezone(self.reminders.calendar.tz).date())
        ref = self.reminders.pending_choice(wa_id) if day else None
        if not ref:
            return False
        reply, n = self.reminders.new_times(ref, wa_id, fallback_language=lang, day=day)
        if n:
            await self._send_buttons(wa_id, reply, [str(i) for i in range(1, n + 1)], lang_key(lang),
                                     ids=[f"remind:move:{ref}:{i}" for i in range(1, n + 1)])
        else:
            await self._send_text(wa_id, reply)
        return True

    async def _command(self, wa_id: str, cmd: str) -> None:
        if cmd == "/new":
            await self._end_session(wa_id)
            await self._send_text(wa_id, NEW_SESSION)
        else:
            await self._send_text(wa_id, WELCOME)

    async def _end_session(self, wa_id: str) -> None:
        store = self.conversations.store
        sid = store.get_alias(f"whatsapp:{wa_id}")
        if not sid:
            return
        async with store.lock(sid):
            state = store.get(sid)
            if state and not state.end_session:
                state.end_session, state.end_reason = True, "patient_restarted"
                store.save(state)

    def _state(self, wa_id: str):
        sid = self.conversations.store.get_alias(f"whatsapp:{wa_id}")
        return self.conversations.store.get(sid) if sid else None

    async def _transcribe(self, wa_id: str, media: dict, lang: str | None):
        if self.transcriber is None:
            await self._send_text(wa_id, VOICE_OFF)
            return None
        try:
            audio = await self.api.download(str(media.get("id") or ""), self.max_voice_bytes)
            t = await self.transcriber.transcribe(audio, lang or "auto")
        except Exception:
            log.exception("whatsapp voice note could not be transcribed")
            await self._send_text(wa_id, REPROMPT[lang_key(lang)])
            return None
        heard = accept_transcript(t, self.detector, self.min_confidence)
        if heard is None:
            await self._send_text(wa_id, REPROMPT[lang_key(lang or t.language)])
        return heard

    async def _speak(self, wa_id: str, text: str, language: str) -> None:
        if self.synthesizer is None:
            return
        try:
            audio = await self.synthesizer.synthesize(text, language)
            await self.api.send_voice(wa_id, to_ogg_opus(audio.data))
        except Exception:                             # the text replies were already sent
            log.exception("whatsapp spoken reply failed")

    @staticmethod
    def _buttons(state) -> list[str]:
        """Reply buttons for the question the patient is asked (at most 3, titles up to 20 characters)."""
        if state.end_session:
            return []
        if state.pending_question == "slot" and state.scheduling and state.scheduling.proposed_slots:
            return [str(i) for i in range(1, min(len(state.scheduling.proposed_slots), 3) + 1)]
        if state.pending_question == "consent":
            return YES_NO[lang_key(state.patient.language)]
        return []

    async def _send_text(self, wa_id: str, text: str) -> None:
        for part in split_text(text, MAX_TEXT):
            await self.api.send({"to": wa_id, "type": "text", "text": {"body": part, "preview_url": False}})

    async def _send_buttons(self, wa_id: str, text: str, titles: list[str], lang: str,
                            ids: list[str] | None = None) -> None:
        if len(text) > MAX_BUTTON_BODY:               # the question is too long to sit above the buttons
            await self._send_text(wa_id, text)
            text = CHOOSE[lang]
        await self.api.send({"to": wa_id, "type": "interactive", "interactive": {
            "type": "button", "body": {"text": text},
            "action": {"buttons": [{"type": "reply", "reply": {"id": ids[i] if ids else f"b{i}", "title": t[:20]}}
                                   for i, t in enumerate(titles)]}}})

    async def _mark_read(self, msg: dict) -> None:
        try:
            if msg.get("id"):
                await self.api.mark_read(msg["id"])
        except Exception:
            pass                                      # cosmetic only
