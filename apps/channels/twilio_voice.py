"""Voice channel: Twilio Programmable Voice webhooks -> orchestrator -> TwiML.

Call flow (one session per call, id ``call-<CallSid>``)::

    POST /voice/incoming   greeting + <Gather input="speech" language="ar-EG">
    POST /voice/turn       caller's words (Twilio ASR) -> orchestrator -> <Say> replies + <Gather>
    POST /voice/recording  (VOICE_ASR=whisper) <Record> audio -> Whisper -> same as /voice/turn
    POST /voice/status     call ended (hang-up) -> session closed

Rules
- The caller's number (From) is used to identify them, so no phone question.
- Silence or low ASR confidence: re-ask up to 2 times, then end politely with
  the reception number. A red-flag phrase is acted on even at low confidence.
- Emergency: after the 123 instructions the call is bridged to the on-call
  number (ONCALL_BRIDGE_NUMBER) with <Dial> when one is configured.
- If the assistant fails mid-call, the caller hears a safe fallback; the call
  never goes silent.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import httpx
from twilio.twiml.voice_response import Gather, VoiceResponse

from apps.agents.shared.config import get_settings
from apps.agents.shared.parsing import parse_phone
from apps.agents.shared.schemas import Message, PatientRef, SessionState
from apps.channels.asr_tts import AudioCache, Synthesizer, Transcriber

if TYPE_CHECKING:
    from apps.agents.orchestrator import Orchestrator
    from apps.agents.session_store import InMemorySessionStore

log = logging.getLogger(__name__)

MAX_REPROMPTS = 2
FINISHED_STATUSES = {"completed", "busy", "failed", "no-answer", "canceled"}
GATHER_LANGUAGE = {"ar": "ar-EG", "en": "en-US"}
SAY_LANGUAGE = {"ar": "ar-XA", "en": "en-US"}   # Twilio <Say> locale for the configured voices

VOICE_MESSAGES = {
    "greeting": {
        "en": ("Hello, you have reached the {hospital} patient assistant. I am an automated assistant, "
               "not a doctor. If this is an emergency, hang up and call 123. "
               "Please tell me what symptoms you have."),
        "ar": ("أهلا بيك في المساعد الآلي لـ{hospital}. أنا مساعد آلي ومش دكتور. لو دي حالة طوارئ "
               "اقفل واتصل بـ 123. احكيلي إيه الأعراض اللي عندك؟"),
    },
    "reprompt": {
        "en": "Sorry, I didn't catch that. Could you say it again?",
        "ar": "معلش، مسمعتكش كويس. ممكن تقول تاني؟",
    },
    "no_input_goodbye": {
        "en": ("I'm sorry, I still can't hear you. Please call the hospital reception, or use our web chat. "
               "If this is an emergency, call 123. Goodbye."),
        "ar": "للأسف مش قادر أسمعك. من فضلك كلم استقبال المستشفى أو استخدم الشات. لو دي حالة طوارئ اتصل بـ 123. مع السلامة.",
    },
    "bridge": {
        "en": "I am connecting you to the on-call doctor now. Please stay on the line.",
        "ar": "هوصلك دلوقتي بالدكتور المناوب. خليك معايا على الخط.",
    },
    "unavailable": {
        "en": ("Sorry, the assistant is not available right now. Please call the hospital reception. "
               "If this is an emergency, call 123."),
        "ar": "معلش، المساعد مش متاح دلوقتي. من فضلك كلم استقبال المستشفى. لو دي حالة طوارئ اتصل بـ 123.",
    },
}

# Speech hints help Twilio's recogniser with the short answers we expect.
HINTS = {
    "consent": "ايوه, أيوه, لأ, موافق, مش موافق, yes, no",
    "slot": "واحد, اتنين, تلاتة, الأول, التاني, التالت, لأ, one, two, three, no",
}

AudioFetcher = Callable[[str], Awaitable[bytes]]


def _lang(state: SessionState) -> str:
    return "en" if state.patient.language == "en" else "ar"


class VoiceChannel:
    def __init__(self, orchestrator: Orchestrator, store: InMemorySessionStore,
                 transcriber: Transcriber | None = None, synthesizer: Synthesizer | None = None,
                 audio_cache: AudioCache | None = None, fetch_audio: AudioFetcher | None = None,
                 hospital_name: str | None = None):
        self.orchestrator = orchestrator
        self.store = store
        self.transcriber = transcriber
        self.synthesizer = synthesizer
        self.audio_cache = audio_cache or AudioCache()
        self.fetch_audio = fetch_audio or _twilio_recording_fetcher
        self.hospital_name = hospital_name or orchestrator.hospital_name

    # ------------------------------------------------------------------ #
    # Webhooks
    # ------------------------------------------------------------------ #
    async def incoming(self, call_sid: str, from_number: str) -> str:
        session_id = f"call-{call_sid}"
        async with self.store.lock(session_id):
            state = self.store.get(session_id)
            if state is None:            # (a Twilio retry of the same call re-uses the session)
                state = SessionState(session_id=session_id, channel="voice",
                                     patient=PatientRef(phone=parse_phone(from_number or ""), language="ar-EG",
                                                        phone_verified=True))   # caller ID
                self.store.set_alias(f"call:{call_sid}", session_id)
            text = VOICE_MESSAGES["greeting"][_lang(state)].format(hospital=self.hospital_name)
            state.messages.append(Message(role="assistant", content=text, agent="voice"))
            self.store.save(state)
            return str(await self._listen(state, [text]))

    async def turn(self, call_sid: str, speech: str | None, confidence: float | None) -> str:
        session_id = f"call-{call_sid}"
        async with self.store.lock(session_id):
            state = self.store.get(session_id)
            if state is None:            # turn for a call we never saw: start over politely
                return await self._restart(call_sid)
            if state.end_session:
                resp = VoiceResponse()
                await self._speak(resp, state, "session_ended_voice")
                resp.hangup()
                return str(resp)

            speech = (speech or "").strip()
            low_conf = confidence is not None and confidence < get_settings().voice_min_confidence
            urgent = bool(speech) and bool(self.orchestrator.detector.scan(speech).red_flags)
            if not speech or (low_conf and not urgent):
                return str(await self._reprompt(state, heard=speech, confidence=confidence))

            state.retries.pop("voice_reprompt", None)
            try:
                state, replies = await self.orchestrator.handle(state, speech)
            except Exception as exc:     # LLM down etc.: never leave the caller in silence
                log.exception("voice turn failed for %s", session_id)
                state.end_session, state.end_reason = True, "assistant_unavailable"
                state.trace.append(self._trace("assistant_unavailable", error=f"{type(exc).__name__}: {exc}"))
                self.store.save(state)
                resp = VoiceResponse()
                await self._speak(resp, state, VOICE_MESSAGES["unavailable"][_lang(state)], raw=True)
                resp.hangup()
                return str(resp)

            texts = [m.content for m in replies]
            if state.end_session:
                resp = await self._finish(state, texts)
            else:
                resp = await self._listen(state, texts)
            self.store.save(state)
            return str(resp)

    async def recording(self, call_sid: str, recording_url: str | None) -> str:
        """VOICE_ASR=whisper: transcribe the recorded answer, then continue like /voice/turn."""
        if not recording_url or self.transcriber is None:
            return await self.turn(call_sid, None, None)
        state = self.store.get(f"call-{call_sid}")
        language = GATHER_LANGUAGE[_lang(state)] if state else "ar-EG"
        try:
            audio = await self.fetch_audio(recording_url)
            t = await self.transcriber.transcribe(audio, language)
        except Exception:
            log.exception("transcription failed for call %s", call_sid)
            return await self.turn(call_sid, None, None)
        return await self.turn(call_sid, t.text, t.confidence)

    async def status(self, call_sid: str, call_status: str) -> None:
        """Twilio status callback. A hang-up closes the session (an open page keeps running)."""
        if call_status not in FINISHED_STATUSES:
            return
        session_id = f"call-{call_sid}"
        async with self.store.lock(session_id):
            state = self.store.get(session_id)
            if state is None:
                return
            if not state.end_session:
                state.end_session, state.end_reason = True, "caller_hung_up"
                state.pending_question = None
            state.trace.append(self._trace("call_ended", call_status=call_status))
            self.store.save(state)

    # ------------------------------------------------------------------ #
    # TwiML builders
    # ------------------------------------------------------------------ #
    async def _listen(self, state: SessionState, texts: list[str]) -> VoiceResponse:
        """Speak, then wait for the caller's answer."""
        s = get_settings()
        resp = VoiceResponse()
        if s.voice_asr == "whisper":
            for t in texts:
                await self._speak(resp, state, t, raw=True)
            resp.record(action=self._url("/voice/recording"), method="POST", max_length=30,
                        timeout=3, play_beep=False, trim="trim-silence")
            resp.redirect(self._url("/voice/recording"), method="POST")   # nothing recorded
            return resp
        extra = {"hints": HINTS[state.pending_question]} if state.pending_question in HINTS else {}
        gather = Gather(input="speech", action=self._url("/voice/turn"), method="POST",
                        language=GATHER_LANGUAGE[_lang(state)], speech_timeout="auto",
                        action_on_empty_result=True, **extra)
        for t in texts:                  # inside <Gather> so the caller can interrupt (barge-in)
            await self._speak(gather, state, t, raw=True)
        resp.append(gather)
        return resp

    async def _reprompt(self, state: SessionState, heard: str, confidence: float | None) -> VoiceResponse:
        n = state.retries.get("voice_reprompt", 0) + 1
        state.retries["voice_reprompt"] = n
        state.trace.append(self._trace("no_input" if not heard else "low_confidence",
                                       attempt=n, confidence=confidence))
        if n > MAX_REPROMPTS:
            state.end_session, state.end_reason, state.pending_question = True, "voice_no_input", None
            self.store.save(state)
            resp = VoiceResponse()
            await self._speak(resp, state, VOICE_MESSAGES["no_input_goodbye"][_lang(state)], raw=True)
            resp.hangup()
            return resp
        self.store.save(state)
        return await self._listen(state, [VOICE_MESSAGES["reprompt"][_lang(state)]])

    async def _finish(self, state: SessionState, texts: list[str]) -> VoiceResponse:
        resp = VoiceResponse()
        for t in texts:
            await self._speak(resp, state, t, raw=True)
        esc = state.escalation
        bridge = get_settings().oncall_bridge_number
        if esc and esc.reason == "emergency" and bridge:
            await self._speak(resp, state, VOICE_MESSAGES["bridge"][_lang(state)], raw=True)
            resp.dial(bridge, timeout=20)
            esc.voice_bridge = {"number": bridge, "status": "dialing",
                                "started_at": datetime.now(timezone.utc).isoformat()}
            state.trace.append(self._trace("voice_bridge", page_id=esc.page_id))
        resp.hangup()
        return resp

    async def _restart(self, call_sid: str) -> str:
        resp = VoiceResponse()
        resp.redirect(self._url("/voice/incoming"), method="POST")
        return str(resp)

    async def _speak(self, verb, state: SessionState, text_or_key: str, raw: bool = False) -> None:
        """<Play> synthesized audio (VOICE_TTS=elevenlabs) or <Say> with Twilio's voice."""
        lang = _lang(state)
        text = text_or_key if raw else _VOICE_KEYS[text_or_key][lang]
        s = get_settings()
        if self.synthesizer is not None and s.public_base_url:
            try:
                audio = await self.synthesizer.synthesize(text, GATHER_LANGUAGE[lang])
                verb.play(self._url(f"/voice/audio/{self.audio_cache.put(audio)}"))
                return
            except Exception:            # TTS provider down: fall back to Twilio's own voice
                log.exception("speech synthesis failed; falling back to <Say>")
        voice = s.voice_name_en if lang == "en" else s.voice_name_ar
        verb.say(text, voice=voice, language=SAY_LANGUAGE[lang])

    @staticmethod
    def _url(path: str) -> str:
        base = get_settings().public_base_url.rstrip("/")
        return f"{base}{path}" if base else path

    @staticmethod
    def _trace(decision: str, **kw) -> dict:
        return {"agent": "voice", "ts": datetime.now(timezone.utc).isoformat(), "decision": decision, **kw}


_VOICE_KEYS = {
    "session_ended_voice": {
        "en": "This call has ended. Goodbye.",
        "ar": "المكالمة خلصت. مع السلامة.",
    },
}


async def _twilio_recording_fetcher(url: str) -> bytes:
    """Download a Twilio recording (needs the account credentials)."""
    s = get_settings()
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(url + ".wav", auth=(s.twilio_account_sid, s.twilio_auth_token))
        r.raise_for_status()
        return r.content
