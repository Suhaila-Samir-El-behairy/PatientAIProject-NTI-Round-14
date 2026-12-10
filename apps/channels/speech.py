"""Speech-to-text and text-to-speech engines, behind two small interfaces.

Any channel that speaks or listens (Twilio calls today; the browser voice page
and Telegram voice notes next) picks an engine by name from these registries:

=================  =====  =========  ============================================
Engine             Kind   Cost       Notes
=================  =====  =========  ============================================
``whisper``        STT    free       Local faster-whisper. ``pip install '.[voice-local]'``;
                                     downloads the model (WHISPER_MODEL) on first use.
``piper``          TTS    free       Local and offline. ``pip install '.[voice-local]'`` and
                                     download a voice (see ``PiperSynthesizer``). The only
                                     Arabic voice is Jordanian (ar_JO), not Egyptian.
``edge``           TTS    free       Microsoft Edge's online voices through ``edge-tts``,
                                     including Egyptian Arabic (ar-EG-SalmaNeural). Needs
                                     internet; an unofficial endpoint, fine for a demo only.
``elevenlabs``     TTS    paid       ElevenLabs API (ELEVENLABS_API_KEY, ELEVENLABS_VOICE_ID).
=================  =====  =========  ============================================

Twilio calls can also use Twilio's own recognition (``VOICE_ASR=twilio``) and
voices (``VOICE_TTS=twilio_say``); those need no engine here.
"""
from __future__ import annotations

import asyncio
import importlib.util
import io
import math
import uuid
import wave
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx
from pydantic import BaseModel

from apps.agents.shared.config import get_settings


class Transcript(BaseModel):
    text: str
    confidence: float | None = None
    language: str | None = None


@dataclass(frozen=True)
class Audio:
    data: bytes
    media_type: str          # "audio/mpeg" or "audio/wav"


class Transcriber(Protocol):
    name: str

    async def transcribe(self, audio: bytes, language: str) -> Transcript: ...


class Synthesizer(Protocol):
    name: str

    async def synthesize(self, text: str, language: str) -> Audio: ...


def _primary(language: str) -> str:
    """'ar-EG' -> 'ar'; anything not English is treated as Arabic."""
    return "en" if language.lower().startswith("en") else "ar"


# --------------------------------------------------------------------------- #
# Speech to text
# --------------------------------------------------------------------------- #
class WhisperTranscriber:
    """Local Whisper via faster-whisper (pip install '.[voice-local]')."""

    name = "whisper"

    def __init__(self, model_size: str | None = None, device: str = "auto", compute_type: str = "int8"):
        self.model_size = model_size or get_settings().whisper_model
        self.device, self.compute_type = device, compute_type
        self._model = None

    def _load(self):
        if self._model is None:
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise RuntimeError("The whisper engine needs: pip install '.[voice-local]'") from exc
            self._model = WhisperModel(self.model_size, device=self.device, compute_type=self.compute_type)
        return self._model

    def _transcribe_sync(self, audio: bytes, language: str) -> Transcript:
        lang = language.split("-")[0] if language and language != "auto" else None   # None: detect
        segments, info = self._load().transcribe(io.BytesIO(audio), language=lang, vad_filter=True)
        segments = list(segments)
        text = " ".join(s.text.strip() for s in segments).strip()
        conf = math.exp(sum(s.avg_logprob for s in segments) / len(segments)) if segments else 0.0
        return Transcript(text=text, confidence=round(conf, 3), language=info.language)

    async def transcribe(self, audio: bytes, language: str) -> Transcript:
        """``language``: "ar-EG", "en-US"..., or "auto" to let Whisper detect it."""
        return await asyncio.to_thread(self._transcribe_sync, audio, language)


# --------------------------------------------------------------------------- #
# Text to speech
# --------------------------------------------------------------------------- #
class PiperSynthesizer:
    """Offline neural TTS with Piper (pip install '.[voice-local]'). Returns WAV.

    Voices are ``<name>.onnx`` + ``<name>.onnx.json`` files in PIPER_VOICES_DIR.
    Download the defaults with::

        python -m piper_tts.download_voices ar_JO-kareem-medium en_US-lessac-medium \\
            --download-dir data/voices
    """

    name = "piper"

    def __init__(self, voices: dict[str, str] | None = None, voices_dir: str | Path | None = None,
                 loader=None, auto_download: bool | None = None, downloader=None):
        s = get_settings()
        self.voices = voices or {"ar": s.piper_voice_ar, "en": s.piper_voice_en}
        self.voices_dir = Path(voices_dir or s.piper_voices_dir)
        self._loader = loader or _load_piper_voice
        self.auto_download = s.piper_auto_download if auto_download is None else auto_download
        self._downloader = downloader or _download_piper_voice
        self._loaded: dict[str, Any] = {}

    def model_path(self, language: str) -> Path:
        return self.voices_dir / f"{self.voices[_primary(language)]}.onnx"

    def missing_voices(self) -> list[str]:
        return [v for v in self.voices.values() if not (self.voices_dir / f"{v}.onnx").exists()]

    def _voice(self, language: str):
        lang = _primary(language)
        if lang not in self._loaded:
            path = self.model_path(language)
            if not path.exists() and self.auto_download:
                self._downloader(self.voices[lang], self.voices_dir)     # ~63 MB from Hugging Face, once
            if not path.exists():
                raise RuntimeError(
                    f"Piper voice {self.voices[lang]!r} is not in {self.voices_dir}/. Download it with: "
                    f"python -m piper_tts.download_voices {self.voices[lang]} --download-dir {self.voices_dir}")
            self._loaded[lang] = self._loader(path)
        return self._loaded[lang]

    def _synthesize_sync(self, text: str, language: str) -> bytes:
        voice = self._voice(language)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            voice.synthesize_wav(text, wav)
        return buf.getvalue()

    async def synthesize(self, text: str, language: str) -> Audio:
        return Audio(await asyncio.to_thread(self._synthesize_sync, text, language), "audio/wav")


def _load_piper_voice(path: Path):
    try:
        from piper_tts import PiperVoice
    except ImportError as exc:
        raise RuntimeError("The piper engine needs: pip install '.[voice-local]'") from exc
    return PiperVoice.load(str(path))


def _download_piper_voice(name: str, voices_dir: Path) -> None:
    try:
        from piper_tts.download_voices import download_voice
    except ImportError as exc:
        raise RuntimeError("The piper engine needs: pip install '.[voice-local]'") from exc
    voices_dir.mkdir(parents=True, exist_ok=True)
    download_voice(name, voices_dir)


class EdgeSynthesizer:
    """Microsoft Edge online voices via ``edge-tts`` (free, needs internet). Returns MP3.

    It uses the endpoint behind Edge's read-aloud feature, which is not an official
    API: fine for a demo, not for a hospital. It has Egyptian-Arabic voices.
    """

    name = "edge"

    def __init__(self, voices: dict[str, str] | None = None, communicate=None):
        s = get_settings()
        self.voices = voices or {"ar": s.edge_voice_ar, "en": s.edge_voice_en}
        self._communicate = communicate

    async def synthesize(self, text: str, language: str) -> Audio:
        communicate = self._communicate
        if communicate is None:
            try:
                import edge_tts
            except ImportError as exc:
                raise RuntimeError("The edge engine needs: pip install '.[voice-local]'") from exc
            communicate = edge_tts.Communicate
        stream = communicate(text, self.voices[_primary(language)]).stream()
        data = b"".join([chunk["data"] async for chunk in stream if chunk["type"] == "audio"])
        if not data:
            raise RuntimeError("edge-tts returned no audio")
        return Audio(data, "audio/mpeg")


class ElevenLabsSynthesizer:
    """ElevenLabs API (paid). Returns MP3."""

    name = "elevenlabs"
    URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"

    def __init__(self, api_key: str | None = None, voice_id: str | None = None, model: str | None = None,
                 client: httpx.AsyncClient | None = None):
        s = get_settings()
        self.api_key = api_key or s.elevenlabs_api_key
        self.voice_id = voice_id or s.elevenlabs_voice_id
        self.model = model or s.elevenlabs_model
        if not (self.api_key and self.voice_id):
            raise RuntimeError("The elevenlabs engine needs ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID")
        self.client = client or httpx.AsyncClient(timeout=15)

    async def synthesize(self, text: str, language: str) -> Audio:
        resp = await self.client.post(
            self.URL.format(voice_id=self.voice_id),
            headers={"xi-api-key": self.api_key, "accept": "audio/mpeg"},
            json={"text": text, "model_id": self.model},
        )
        resp.raise_for_status()
        return Audio(resp.content, "audio/mpeg")


# --------------------------------------------------------------------------- #
# Registries
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EngineInfo:
    name: str
    kind: str                # "stt" | "tts"
    free: bool
    offline: bool
    packages: tuple[str, ...]   # import names that must be installed

    def installed(self) -> bool:
        return all(importlib.util.find_spec(p) is not None for p in self.packages)


TRANSCRIBERS = {"whisper": WhisperTranscriber}
SYNTHESIZERS = {"piper": PiperSynthesizer, "edge": EdgeSynthesizer, "elevenlabs": ElevenLabsSynthesizer}
ENGINES = [
    EngineInfo("whisper", "stt", free=True, offline=True, packages=("faster_whisper",)),
    EngineInfo("piper", "tts", free=True, offline=True, packages=("piper_tts",)),
    EngineInfo("edge", "tts", free=True, offline=False, packages=("edge_tts",)),
    EngineInfo("elevenlabs", "tts", free=False, offline=False, packages=()),
]


def make_transcriber(name: str) -> Transcriber | None:
    """Engine by name; ``"none"`` or ``""`` means no engine."""
    if name in ("", "none"):
        return None
    if name not in TRANSCRIBERS:
        raise ValueError(f"unknown speech-to-text engine {name!r}; choose one of {sorted(TRANSCRIBERS)}")
    return TRANSCRIBERS[name]()


def make_synthesizer(name: str) -> Synthesizer | None:
    """Engine by name; ``"none"`` or ``""`` means no engine."""
    if name in ("", "none"):
        return None
    if name not in SYNTHESIZERS:
        raise ValueError(f"unknown text-to-speech engine {name!r}; choose one of {sorted(SYNTHESIZERS)}")
    return SYNTHESIZERS[name]()


# Twilio calls: VOICE_ASR=twilio and VOICE_TTS=twilio_say mean "let Twilio do it".
def get_transcriber() -> Transcriber | None:
    name = get_settings().voice_asr
    return None if name == "twilio" else make_transcriber(name)


def get_synthesizer() -> Synthesizer | None:
    name = get_settings().voice_tts
    return None if name == "twilio_say" else make_synthesizer(name)


# --------------------------------------------------------------------------- #
class AudioCache:
    """Short-lived store for synthesized audio served by URL (Twilio's <Play>)."""

    def __init__(self, max_items: int = 256):
        self._items: OrderedDict[str, Audio] = OrderedDict()
        self.max_items = max_items

    def put(self, audio: Audio) -> str:
        key = uuid.uuid4().hex
        self._items[key] = audio
        while len(self._items) > self.max_items:
            self._items.popitem(last=False)
        return key

    def get(self, key: str) -> Audio | None:
        return self._items.get(key)
