"""Browser voice channel: the page at GET /voice-web, free engines, no phone line.

One turn::

    browser records (MediaRecorder, webm/opus)  --POST /voice-web/turn-->
    Whisper (speech to text) -> the same conversation core as chat -> Piper (text to speech)
    <-- JSON: what was heard, the replies, triage band, booking/page, a URL for the spoken reply

Rules, as on a phone call:
- Silence or low recognition confidence: ask again; the orchestrator is not called.
  A red-flag phrase is acted on even at low confidence.
- The patient can always type instead (``text``); typing skips speech recognition.
- If speech synthesis fails, the reply still arrives as text and the page lets
  the browser's own voice read it. A reply is never lost because audio failed.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from apps.agents.shared.guardrails import RedFlagDetector
from apps.agents.shared.schemas import Language
from apps.channels.conversations import Conversations, summarize
from apps.channels.messaging import OutboxSender, to_e164
from apps.channels.speech import AudioCache, Synthesizer, Transcriber

log = logging.getLogger(__name__)

REPROMPT = {
    "en": "Sorry, I didn't catch that. Hold the button and speak again, or type your message.",
    "ar": "معلش، مسمعتكش كويس. دوس على الزرار واتكلم تاني، أو اكتب رسالتك.",
}


class SpeechUnavailable(RuntimeError):
    """Audio arrived but no speech-to-text engine is configured or it failed to load."""


def _lang_key(language: str | None) -> str:
    return "en" if (language or "").lower().startswith("en") else "ar"


class WebVoiceChannel:
    def __init__(self, conversations: Conversations, transcriber: Transcriber | None,
                 synthesizer: Synthesizer | None, audio_cache: AudioCache, detector: RedFlagDetector,
                 min_confidence: float = 0.4, demo_outbox: OutboxSender | None = None):
        self.conversations = conversations
        self.transcriber = transcriber
        self.synthesizer = synthesizer
        self.audio_cache = audio_cache
        self.detector = detector
        self.min_confidence = min_confidence
        self.demo_outbox = demo_outbox     # set only in demo mode with the in-memory outbox

    async def turn(self, session_id: str | None, *, audio: bytes | None = None, text: str | None = None,
                   language: Language | None = None) -> dict[str, Any]:
        timings: dict[str, int] = {}
        state = self.conversations.store.get(session_id) if session_id else None
        lang = language or (state.patient.language if state else None)

        heard = None
        if text is None or not text.strip():
            if not audio:
                return await self._reprompt(session_id, lang, heard, timings)
            heard = await self._transcribe(audio, lang, timings)
            text = heard["text"]
            urgent = bool(text) and bool(self.detector.scan(text).red_flags)
            low = heard["confidence"] is not None and heard["confidence"] < self.min_confidence
            if not text or (low and not urgent):
                return await self._reprompt(session_id, lang, heard, timings)
            lang = lang or _detected(heard)

        sent_before = len(self.demo_outbox.messages) if self.demo_outbox else 0
        t0 = time.perf_counter()
        turn = await self.conversations.by_session(session_id, text.strip(), channel="web_voice", language=lang)
        timings["agents_ms"] = _ms(t0)
        result = {**turn.summary(), "replies": turn.texts, "heard": heard, "reprompt": False}
        if self.demo_outbox is not None:
            result["demo_sms"] = self._demo_sms(turn.state.patient.phone, sent_before)
        result["audio"] = await self._speak(" ".join(turn.texts), turn.state.patient.language, timings)
        result["timings"] = timings
        return result

    # ------------------------------------------------------------------ #
    async def _transcribe(self, audio: bytes, lang: str | None, timings: dict) -> dict:
        if self.transcriber is None:
            raise SpeechUnavailable("Speech recognition is switched off on this server; please type.")
        t0 = time.perf_counter()
        try:
            t = await self.transcriber.transcribe(audio, lang or "auto")
        except RuntimeError as exc:        # engine not installed / model not downloadable
            raise SpeechUnavailable(str(exc)) from exc
        except Exception:                  # unreadable audio etc.: treat as not heard
            log.exception("web voice transcription failed")
            timings["stt_ms"] = _ms(t0)
            return {"text": "", "confidence": 0.0, "language": None}
        timings["stt_ms"] = _ms(t0)
        return {"text": t.text.strip(), "confidence": t.confidence, "language": t.language}

    async def _speak(self, text: str, language: str, timings: dict) -> dict | None:
        if self.synthesizer is None or not text:
            return None
        t0 = time.perf_counter()
        try:
            audio = await self.synthesizer.synthesize(text, language)
        except Exception:
            log.exception("web voice speech synthesis failed; the page will use the browser's voice")
            return None
        finally:
            timings["tts_ms"] = _ms(t0)
        return {"url": f"/voice-web/audio/{self.audio_cache.put(audio)}", "media_type": audio.media_type}

    def _demo_sms(self, phone: str | None, since: int) -> list[dict]:
        """Messages this turn 'sent' to this conversation's own number (demo mode only)."""
        if not phone:
            return []
        to = to_e164(phone)
        return [{"body": m["body"], "sent_at": m["sent_at"]}
                for m in self.demo_outbox.messages[since:] if m["to"] == to]

    async def _reprompt(self, session_id: str | None, lang: str | None, heard: dict | None,
                        timings: dict) -> dict:
        """Not understood: ask again without running the agents (the session is unchanged)."""
        state = self.conversations.store.get(session_id) if session_id else None
        base = summarize(state) if state else {
            "session_id": None, "current_step": "intake", "awaiting": None, "end_session": False,
            "band": None, "next_action": None, "appointment": None, "escalation": None}
        text = REPROMPT[_lang_key(lang)]
        audio = await self._speak(text, lang or "ar-EG", timings)
        return {**base, "replies": [text], "heard": heard, "reprompt": True, "audio": audio, "timings": timings}


def _detected(heard: dict) -> Language | None:
    return {"ar": "ar-EG", "en": "en"}.get(heard.get("language") or "")


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
