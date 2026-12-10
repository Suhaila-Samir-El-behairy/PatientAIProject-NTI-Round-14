"""Phase 4: speech adapters (no network: httpx.MockTransport / fake models)."""
import httpx
import pytest

from apps.channels.speech import Audio, AudioCache, ElevenLabsSynthesizer, WhisperTranscriber


async def test_elevenlabs_request_shape():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"], seen["key"], seen["body"] = str(request.url), request.headers["xi-api-key"], request.content
        return httpx.Response(200, content=b"ID3fake-mp3")

    tts = ElevenLabsSynthesizer("key123", "voiceABC", "eleven_multilingual_v2",
                                client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    audio = await tts.synthesize("أهلا بيك", "ar-EG")
    assert audio == Audio(b"ID3fake-mp3", "audio/mpeg")
    assert seen["url"] == "https://api.elevenlabs.io/v1/text-to-speech/voiceABC" and seen["key"] == "key123"
    assert "eleven_multilingual_v2" in seen["body"].decode()


async def test_elevenlabs_error_raises():
    tts = ElevenLabsSynthesizer("k", "v", client=httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(401))))
    with pytest.raises(httpx.HTTPStatusError):
        await tts.synthesize("hi", "en-US")


def test_elevenlabs_needs_credentials(monkeypatch):
    from apps.agents.shared.config import get_settings
    monkeypatch.setattr(get_settings(), "elevenlabs_api_key", "")
    with pytest.raises(RuntimeError):
        ElevenLabsSynthesizer()


async def test_whisper_transcriber_with_fake_model():
    class Seg:
        def __init__(self, text, lp):
            self.text, self.avg_logprob = text, lp

    class FakeModel:
        def transcribe(self, f, language, vad_filter):
            assert language == "ar" and f.read() == b"wav"
            return iter([Seg(" عندي ", -0.1), Seg("سخونية", -0.3)]), type("I", (), {"language": "ar"})()

    w = WhisperTranscriber("tiny")
    w._model = FakeModel()
    t = await w.transcribe(b"wav", "ar-EG")
    assert t.text == "عندي سخونية" and t.language == "ar" and 0.8 < t.confidence < 0.9


def test_audio_cache_evicts_oldest():
    cache = AudioCache(max_items=2)
    a, b, c = (cache.put(Audio(x, "audio/wav")) for x in (b"a", b"b", b"c"))
    assert cache.get(a) is None and cache.get(b).data == b"b" and cache.get(c).data == b"c"
