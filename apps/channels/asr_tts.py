"""Speech-to-text and text-to-speech adapters (docs section 4: Whisper, ElevenLabs).

Two voice set-ups are supported (settings VOICE_ASR / VOICE_TTS):

- ``twilio`` / ``twilio_say`` (default): Twilio does the speech recognition in
  <Gather input="speech" language="ar-EG"> and speaks with <Say>. Needs only a
  Twilio account; nothing runs locally.
- ``whisper`` / ``elevenlabs``: the call is recorded with <Record>, transcribed
  here with Whisper, and replies are synthesized by ElevenLabs and played with
  <Play>. Better Egyptian-Arabic voices; needs the ``voice-local`` extra, a GPU
  or patience on CPU, and an ElevenLabs key.
"""
from __future__ import annotations

import asyncio
import math
import uuid
from collections import OrderedDict
from typing import Protocol

import httpx
from pydantic import BaseModel

from apps.agents.shared.config import get_settings


class Transcript(BaseModel):
    text: str
    confidence: float | None = None
    language: str | None = None


class Transcriber(Protocol):
    async def transcribe(self, audio: bytes, language: str) -> Transcript: ...


class Synthesizer(Protocol):
    async def synthesize(self, text: str, language: str) -> bytes: ...


# --------------------------------------------------------------------------- #
class WhisperTranscriber:
    """Local Whisper via faster-whisper (pip install '.[voice-local]')."""

    def __init__(self, model_size: str | None = None, device: str = "auto", compute_type: str = "int8"):
        self.model_size = model_size or get_settings().whisper_model
        self.device, self.compute_type = device, compute_type
        self._model = None

    def _load(self):
        if self._model is None:
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise RuntimeError("VOICE_ASR=whisper needs: pip install '.[voice-local]'") from exc
            self._model = WhisperModel(self.model_size, device=self.device, compute_type=self.compute_type)
        return self._model

    def _transcribe_sync(self, audio: bytes, language: str) -> Transcript:
        import io
        segments, info = self._load().transcribe(io.BytesIO(audio), language=language.split("-")[0],
                                                 vad_filter=True)
        segments = list(segments)
        text = " ".join(s.text.strip() for s in segments).strip()
        conf = math.exp(sum(s.avg_logprob for s in segments) / len(segments)) if segments else 0.0
        return Transcript(text=text, confidence=round(conf, 3), language=info.language)

    async def transcribe(self, audio: bytes, language: str) -> Transcript:
        return await asyncio.to_thread(self._transcribe_sync, audio, language)


class ElevenLabsSynthesizer:
    URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"

    def __init__(self, api_key: str | None = None, voice_id: str | None = None, model: str | None = None,
                 client: httpx.AsyncClient | None = None):
        s = get_settings()
        self.api_key = api_key or s.elevenlabs_api_key
        self.voice_id = voice_id or s.elevenlabs_voice_id
        self.model = model or s.elevenlabs_model
        if not (self.api_key and self.voice_id):
            raise RuntimeError("VOICE_TTS=elevenlabs needs ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID")
        self.client = client or httpx.AsyncClient(timeout=15)

    async def synthesize(self, text: str, language: str) -> bytes:
        resp = await self.client.post(
            self.URL.format(voice_id=self.voice_id),
            headers={"xi-api-key": self.api_key, "accept": "audio/mpeg"},
            json={"text": text, "model_id": self.model},
        )
        resp.raise_for_status()
        return resp.content


class AudioCache:
    """Short-lived store for synthesized audio served to Twilio's <Play>."""

    def __init__(self, max_items: int = 256):
        self._items: OrderedDict[str, bytes] = OrderedDict()
        self.max_items = max_items

    def put(self, audio: bytes) -> str:
        key = uuid.uuid4().hex
        self._items[key] = audio
        while len(self._items) > self.max_items:
            self._items.popitem(last=False)
        return key

    def get(self, key: str) -> bytes | None:
        return self._items.get(key)


def get_transcriber() -> Transcriber | None:
    return WhisperTranscriber() if get_settings().voice_asr == "whisper" else None


def get_synthesizer() -> Synthesizer | None:
    return ElevenLabsSynthesizer() if get_settings().voice_tts == "elevenlabs" else None
