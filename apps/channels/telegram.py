"""Telegram bot channel: text and voice notes, through the same conversation core as chat.

One update::

    Telegram --(webhook POST /telegram/webhook, or long polling: scripts/telegram_bot.py)-->
    TelegramChannel.handle_update -> [voice note: download + Whisper] ->
    Conversations.by_address("telegram", chat_id, text) -> replies (sendMessage)
    [+ a spoken reply (sendVoice, OGG/Opus) when the patient sent a voice note]

Rules:
- Private chats only. Health conversations do not belong in groups.
- One open session per chat (``by_address``), like SMS. ``/new`` ends it and starts over.
- Phone number: the bot shows a "Share my phone number" button. A contact the sender shares
  from their own account (``contact.user_id == from.id``) is vouched for by Telegram, so no SMS
  code is needed; a typed number, or someone else's contact, goes through the SMS code as in chat.
- Voice notes: silence or low confidence asks again, unless a red-flag phrase was heard.
- The bot token is part of every Bot API URL. It is never logged and never put in an error.
"""
from __future__ import annotations

import importlib.util
import io
import logging
import re
from collections import OrderedDict
from typing import Any, Protocol

import httpx

from apps.agents.shared.guardrails import RedFlagDetector
from apps.agents.shared.parsing import parse_phone
from apps.channels.conversations import Conversations
from apps.channels.messaging import OutboxSender, to_e164
from apps.channels.speech import Synthesizer, Transcriber

log = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org"
MAX_TEXT = 4096                    # Telegram's limit for one message
_TOKEN = re.compile(r"\d{5,}:[A-Za-z0-9_-]{30,}")

WELCOME = (
    "أهلاً، أنا مساعد المستشفى (PatientAI). احكيلي عن الأعراض بالكتابة أو برسالة صوتية، "
    "وأنا أساعدك تعرف تعمل إيه وأحجزلك لو محتاج.\n"
    "Hi, I'm the hospital assistant (PatientAI). Tell me your symptoms in a message or a voice note; "
    "I'll help you decide what to do and book a visit if needed.\n\n"
    "⚠️ مش بديل عن الدكتور. في الطوارئ اتصل بـ 123.\n"
    "Not a doctor and not a medical device. In an emergency call 123.\n\n"
    "/new  محادثة جديدة · start over"
)
NEW_SESSION = "تمام، نبدأ من الأول. احكيلي إيه اللي حاسس بيه.\nOK, starting over. What symptoms do you have?"
PRIVATE_ONLY = "Please message me in a private chat. · كلمني في محادثة خاصة لو سمحت."
UNSUPPORTED = "I can read text and voice notes. · بقرا الرسايل المكتوبة والصوتية بس."
VOICE_OFF = "Voice notes are switched off here; please type. · الرسايل الصوتية مقفولة هنا، اكتب لو سمحت."
SLOW_DOWN = "Too many messages. Please wait a minute. · رسايل كتير، استنى دقيقة لو سمحت."
FAILED = ("Sorry, something went wrong. Please try again. If this is an emergency, call 123 now.\n"
          "حصلت مشكلة، جرب تاني. لو دي حالة طوارئ اتصل بـ 123 دلوقتي.")
ALREADY_IDENTIFIED = "Your file is already open in this chat. · ملفك مفتوح بالفعل في المحادثة دي."
REPROMPT = {
    "en": "Sorry, I didn't catch that. Send the voice note again, or type your message.",
    "ar": "معلش، مسمعتكش كويس. ابعت الرسالة الصوتية تاني، أو اكتبها.",
}
HEARD = {"en": "🎙️ I heard: {text}", "ar": "🎙️ سمعتك بتقول: {text}"}
DEMO_SMS = "📱 Demo SMS to {to} (not really sent):\n{body}"
SHARE_PHONE = {"en": "📱 Share my phone number", "ar": "📱 ابعت رقمي"}
YES_NO = {"en": ["Yes", "No"], "ar": ["أيوه", "لا"]}


class TelegramError(RuntimeError):
    """A Bot API call failed. The message never contains the token."""


def redact_token(text: str) -> str:
    return _TOKEN.sub("<telegram-token>", text)


class BotApi(Protocol):
    async def call(self, method: str, **params: Any) -> Any: ...
    async def send_voice(self, chat_id: int, ogg: bytes) -> Any: ...
    async def download(self, file_id: str, max_bytes: int) -> bytes: ...


class TelegramApi:
    """Minimal async Bot API client (https://core.telegram.org/bots/api)."""

    def __init__(self, token: str, *, client: httpx.AsyncClient | None = None, base_url: str = API_BASE,
                 timeout: float = 40.0):
        if not _TOKEN.fullmatch(token or ""):
            raise ValueError("TELEGRAM_BOT_TOKEN does not look like a bot token (123456:ABC...)")
        self._token = token
        self._base = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def call(self, method: str, *, files: dict | None = None, **params: Any) -> Any:
        url = f"{self._base}/bot{self._token}/{method}"
        try:
            if files:
                resp = await self._client.post(url, data={k: str(v) for k, v in params.items()}, files=files)
            else:
                resp = await self._client.post(url, json=params)
        except httpx.HTTPError as exc:
            raise TelegramError(f"{method}: {type(exc).__name__}") from None
        try:
            body = resp.json()
        except ValueError:
            raise TelegramError(f"{method}: HTTP {resp.status_code}") from None
        if not body.get("ok"):
            raise TelegramError(f"{method}: {redact_token(str(body.get('description', resp.status_code)))}")
        return body.get("result")

    async def send_voice(self, chat_id: int, ogg: bytes) -> Any:
        return await self.call("sendVoice", chat_id=chat_id, files={"voice": ("reply.ogg", ogg, "audio/ogg")})

    async def download(self, file_id: str, max_bytes: int) -> bytes:
        info = await self.call("getFile", file_id=file_id)
        path = info.get("file_path") if isinstance(info, dict) else None
        if not path or (info.get("file_size") or 0) > max_bytes:
            raise TelegramError("getFile: file missing or too large")
        try:
            resp = await self._client.get(f"{self._base}/file/bot{self._token}/{path}")
        except httpx.HTTPError as exc:
            raise TelegramError(f"download: {type(exc).__name__}") from None
        if resp.status_code != 200 or len(resp.content) > max_bytes:
            raise TelegramError(f"download: HTTP {resp.status_code}")
        return resp.content

    async def aclose(self) -> None:
        await self._client.aclose()


def to_ogg_opus(data: bytes) -> bytes:
    """Any audio PyAV can read (WAV from Piper, MP3 from edge/ElevenLabs) -> OGG/Opus, as sendVoice needs."""
    import av  # voice-local extra

    out_buf = io.BytesIO()
    with av.open(io.BytesIO(data)) as src, av.open(out_buf, "w", format="ogg") as dst:
        stream = dst.add_stream("libopus", rate=48000, layout="mono")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=48000)
        for frame in src.decode(audio=0):
            for f in resampler.resample(frame):
                for packet in stream.encode(f):
                    dst.mux(packet)
        for f in resampler.resample(None):
            for packet in stream.encode(f):
                dst.mux(packet)
        for packet in stream.encode(None):
            dst.mux(packet)
    return out_buf.getvalue()


def split_text(text: str, limit: int = MAX_TEXT) -> list[str]:
    """Split on paragraph or line breaks so each part fits one Telegram message."""
    parts, rest = [], text
    while len(rest) > limit:
        cut = max(rest.rfind("\n", 0, limit), rest.rfind(" ", 0, limit))
        cut = cut if cut > limit // 2 else limit
        parts.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return parts + ([rest] if rest else [])


def _lang_key(language: str | None) -> str:
    return "en" if (language or "").lower().startswith("en") else "ar"


class _Seen:
    """The last N update ids: Telegram may deliver an update twice (webhook retries)."""

    def __init__(self, size: int = 2000):
        self._ids: OrderedDict[int, None] = OrderedDict()
        self._size = size

    def add(self, update_id: int) -> bool:
        if update_id in self._ids:
            return False
        self._ids[update_id] = None
        if len(self._ids) > self._size:
            self._ids.popitem(last=False)
        return True


class TelegramChannel:
    def __init__(self, conversations: Conversations, api: BotApi, *, detector: RedFlagDetector,
                 transcriber: Transcriber | None = None, synthesizer: Synthesizer | None = None,
                 min_confidence: float = 0.4, demo_outbox: OutboxSender | None = None,
                 max_voice_bytes: int = 2_000_000, messages_per_minute: int = 20, limiter=None):
        from apps.api.middleware.rate_limit import RateLimiter

        self.conversations = conversations
        self.api = api
        self.detector = detector
        self.transcriber = transcriber
        self.synthesizer = synthesizer
        if synthesizer is not None and importlib.util.find_spec("av") is None:
            log.warning("telegram: PyAV is not installed (pip install '.[voice-local]'); no spoken replies")
            self.synthesizer = None
        self.min_confidence = min_confidence
        self.demo_outbox = demo_outbox
        self.max_voice_bytes = max_voice_bytes
        self.messages_per_minute = messages_per_minute
        self.limiter = limiter or RateLimiter()
        self._seen = _Seen()

    # ------------------------------------------------------------------ #
    async def handle_update(self, update: dict) -> None:
        """Handle one Bot API update. Never raises: failures are logged and the patient is told."""
        if not isinstance(update, dict) or not self._seen.add(int(update.get("update_id", -1))):
            return
        msg = update.get("message")
        if not isinstance(msg, dict) or not isinstance(msg.get("chat"), dict):
            return                                    # edits, channel posts, etc. are ignored
        chat_id = msg["chat"]["id"]
        try:
            await self._handle_message(chat_id, msg)
        except Exception:
            log.exception("telegram update failed")
            try:
                await self._send(chat_id, FAILED)
            except Exception:
                log.exception("telegram: could not tell the patient about the failure")

    async def _handle_message(self, chat_id: int, msg: dict) -> None:
        if msg["chat"].get("type") != "private":
            await self._send(chat_id, PRIVATE_ONLY)
            return
        if not self.limiter.check(f"telegram:{chat_id}", self.messages_per_minute):
            if self.limiter.check(f"telegram-warned:{chat_id}", 1):
                await self._send(chat_id, SLOW_DOWN)  # once a minute, then stay quiet
            return

        sender = msg.get("from") or {}
        text = (msg.get("text") or "").strip()
        state = self._state(chat_id)
        lang = state.patient.language if state and not state.end_session else None

        if text.startswith("/"):
            await self._command(chat_id, text.split()[0].split("@")[0].lower())
            return

        phone, verified, heard = None, False, None
        if isinstance(msg.get("contact"), dict):
            contact = msg["contact"]
            if state and not state.end_session and state.patient.patient_id:
                await self._send(chat_id, ALREADY_IDENTIFIED)
                return
            text = contact.get("phone_number", "")
            phone = parse_phone(text)
            verified = phone is not None and contact.get("user_id") == sender.get("id")
            if not lang and (sender.get("language_code") or "").startswith("en"):
                lang = "en"
        elif isinstance(msg.get("voice") or msg.get("audio"), dict):
            heard = await self._transcribe(chat_id, msg.get("voice") or msg.get("audio"), lang)
            if heard is None:
                return
            text = heard["text"]
            lang = lang or {"ar": "ar-EG", "en": "en"}.get(heard.get("language") or "")
            await self._send(chat_id, HEARD[_lang_key(lang)].format(text=text))
        elif not text:
            await self._send(chat_id, UNSUPPORTED)
            return

        await self._typing(chat_id)
        sent_before = len(self.demo_outbox.messages) if self.demo_outbox else 0
        turn = await self.conversations.by_address("telegram", str(chat_id), text[:2000], phone=phone,
                                                   phone_verified=verified, language=lang)
        st = turn.state
        for sms in self._demo_sms(st.patient.phone, sent_before):
            await self._send(chat_id, sms)
        texts = [t for t in turn.texts if t]
        markup = self._keyboard(st)
        for i, t in enumerate(texts):
            await self._send(chat_id, t, markup if i == len(texts) - 1 else None)
        if heard is not None and texts:
            await self._speak(chat_id, " ".join(texts), st.patient.language)

    # ------------------------------------------------------------------ #
    async def _command(self, chat_id: int, cmd: str) -> None:
        if cmd == "/new":
            await self._end_session(chat_id)
            await self._send(chat_id, NEW_SESSION, {"remove_keyboard": True})
        else:                                         # /start, /help and anything unknown
            await self._send(chat_id, WELCOME)

    async def _end_session(self, chat_id: int) -> None:
        store = self.conversations.store
        sid = store.get_alias(f"telegram:{chat_id}")
        if not sid:
            return
        async with store.lock(sid):
            state = store.get(sid)
            if state and not state.end_session:
                state.end_session, state.end_reason = True, "patient_restarted"
                store.save(state)

    def _state(self, chat_id: int):
        sid = self.conversations.store.get_alias(f"telegram:{chat_id}")
        return self.conversations.store.get(sid) if sid else None

    async def _transcribe(self, chat_id: int, media: dict, lang: str | None) -> dict | None:
        """Download and transcribe a voice note. None: the patient was already told why not."""
        if self.transcriber is None:
            await self._send(chat_id, VOICE_OFF)
            return None
        if (media.get("file_size") or 0) > self.max_voice_bytes:
            await self._send(chat_id, REPROMPT[_lang_key(lang)])
            return None
        await self._typing(chat_id)
        try:
            audio = await self.api.download(media["file_id"], self.max_voice_bytes)
            t = await self.transcriber.transcribe(audio, lang or "auto")
        except Exception:
            log.exception("telegram voice note could not be transcribed")
            await self._send(chat_id, REPROMPT[_lang_key(lang)])
            return None
        text = t.text.strip()
        urgent = bool(text) and bool(self.detector.scan(text).red_flags)
        low = t.confidence is not None and t.confidence < self.min_confidence
        if not text or (low and not urgent):
            await self._send(chat_id, REPROMPT[_lang_key(lang or t.language)])
            return None
        return {"text": text, "confidence": t.confidence, "language": t.language}

    async def _speak(self, chat_id: int, text: str, language: str) -> None:
        if self.synthesizer is None:
            return
        try:
            audio = await self.synthesizer.synthesize(text, language)
            await self.api.send_voice(chat_id, to_ogg_opus(audio.data))
        except Exception:                             # the text replies were already sent
            log.exception("telegram spoken reply failed")

    def _demo_sms(self, phone: str | None, since: int) -> list[str]:
        if self.demo_outbox is None or not phone:
            return []
        to = to_e164(phone)
        return [DEMO_SMS.format(to=to, body=m["body"]) for m in self.demo_outbox.messages[since:] if m["to"] == to]

    @staticmethod
    def _keyboard(state) -> dict:
        """Reply buttons for the question the patient is asked; typing always works too."""
        lang, pending = _lang_key(state.patient.language), state.pending_question
        if state.end_session:
            return {"remove_keyboard": True}
        if pending == "slot" and state.scheduling and state.scheduling.proposed_slots:
            n = len(state.scheduling.proposed_slots)
            return {"keyboard": [[{"text": str(i)} for i in range(1, n + 1)]],
                    "resize_keyboard": True, "one_time_keyboard": True}
        if pending == "phone":
            return {"keyboard": [[{"text": SHARE_PHONE[lang], "request_contact": True}]],
                    "resize_keyboard": True, "one_time_keyboard": True}
        if pending == "consent":
            return {"keyboard": [[{"text": t} for t in YES_NO[lang]]],
                    "resize_keyboard": True, "one_time_keyboard": True}
        return {"remove_keyboard": True}

    async def _send(self, chat_id: int, text: str, markup: dict | None = None) -> None:
        parts = split_text(text)
        for i, part in enumerate(parts):
            params: dict[str, Any] = {"chat_id": chat_id, "text": part}
            if markup is not None and i == len(parts) - 1:
                params["reply_markup"] = markup
            await self.api.call("sendMessage", **params)

    async def _typing(self, chat_id: int) -> None:
        try:
            await self.api.call("sendChatAction", chat_id=chat_id, action="typing")
        except Exception:
            pass                                      # cosmetic only


