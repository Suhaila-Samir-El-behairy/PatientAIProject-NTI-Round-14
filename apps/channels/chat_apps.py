"""What the messaging-app channels share (Telegram, WhatsApp): bilingual texts, voice-note
handling, audio conversion, message splitting and duplicate tracking.

Each app's own module (``telegram.py``, ``whatsapp.py``) only speaks that app's protocol.
"""
from __future__ import annotations

import io
from collections import OrderedDict
from dataclasses import dataclass

from apps.agents.shared.guardrails import RedFlagDetector
from apps.channels.messaging import OutboxSender, to_e164
from apps.channels.speech import Transcript

UNSUPPORTED = "I can read text and voice notes. · بقرا الرسايل المكتوبة والصوتية بس."
VOICE_OFF = "Voice notes are switched off here; please type. · الرسايل الصوتية مقفولة هنا، اكتب لو سمحت."
SLOW_DOWN = "Too many messages. Please wait a minute. · رسايل كتير، استنى دقيقة لو سمحت."
FAILED = ("Sorry, something went wrong. Please try again. If this is an emergency, call 123 now.\n"
          "حصلت مشكلة، جرب تاني. لو دي حالة طوارئ اتصل بـ 123 دلوقتي.")
NEW_SESSION = "تمام، نبدأ من الأول. احكيلي إيه اللي حاسس بيه.\nOK, starting over. What symptoms do you have?"
REPROMPT = {
    "en": "Sorry, I didn't catch that. Send the voice note again, or type your message.",
    "ar": "معلش، مسمعتكش كويس. ابعت الرسالة الصوتية تاني، أو اكتبها.",
}
HEARD = {"en": "🎙️ I heard: {text}", "ar": "🎙️ سمعتك بتقول: {text}"}
DEMO_SMS = "📱 Demo SMS to {to} (not really sent):\n{body}"
YES_NO = {"en": ["Yes", "No"], "ar": ["أيوه", "لا"]}


def lang_key(language: str | None) -> str:
    return "en" if (language or "").lower().startswith("en") else "ar"


@dataclass
class Heard:
    text: str
    confidence: float | None
    language: str | None


def accept_transcript(t: Transcript, detector: RedFlagDetector, min_confidence: float) -> Heard | None:
    """Silence, or low confidence, means ask again; unless a red-flag phrase was heard anyway."""
    text = t.text.strip()
    urgent = bool(text) and bool(detector.scan(text).red_flags)
    low = t.confidence is not None and t.confidence < min_confidence
    if not text or (low and not urgent):
        return None
    return Heard(text, t.confidence, t.language)


def demo_sms(outbox: OutboxSender | None, phone: str | None, since: int) -> list[str]:
    """SMS the in-memory outbox 'sent' to this patient since ``since``, shown in the chat for demos."""
    if outbox is None or not phone:
        return []
    to = to_e164(phone)
    return [DEMO_SMS.format(to=to, body=m["body"]) for m in outbox.messages[since:] if m["to"] == to]


def to_ogg_opus(data: bytes) -> bytes:
    """Any audio PyAV can read (WAV from Piper, MP3 from edge/ElevenLabs) -> OGG/Opus, the format
    both Telegram and WhatsApp play as a voice note."""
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


def split_text(text: str, limit: int) -> list[str]:
    """Split on line breaks or spaces so each part fits one message."""
    parts, rest = [], text
    while len(rest) > limit:
        cut = max(rest.rfind("\n", 0, limit), rest.rfind(" ", 0, limit))
        cut = cut if cut > limit // 2 else limit
        parts.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return parts + ([rest] if rest else [])


class SeenIds:
    """The last N message or update ids: both apps may deliver the same one twice."""

    def __init__(self, size: int = 2000):
        self._ids: OrderedDict[object, None] = OrderedDict()
        self._size = size

    def add(self, key: object) -> bool:
        if key in self._ids:
            return False
        self._ids[key] = None
        if len(self._ids) > self._size:
            self._ids.popitem(last=False)
        return True
