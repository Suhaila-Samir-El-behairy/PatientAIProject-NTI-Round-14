"""Channel layer: the shared conversation core, free speech engines, the registry."""
import json
import wave
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from apps.agents.shared.config import get_settings
from apps.agents.shared.schemas import Symptom, SymptomSet
from apps.api.main import app
from apps.channels import registry, speech
from apps.channels.conversations import Conversations, UnknownSession
from apps.channels.messaging import OutboxSender
from apps.channels.speech import Audio, EdgeSynthesizer, PiperSynthesizer
from apps.channels.twilio_sms import TwilioSmsSender

FEVER = SymptomSet(symptoms=[Symptom(name="fever", severity=6, duration_hours=48)])


@pytest.fixture
def conversations(make_orchestrator, store):
    return Conversations(make_orchestrator(FEVER), store)


# --------------------------------------------------------------------------- #
# Conversations core
# --------------------------------------------------------------------------- #
async def test_by_session_starts_then_continues(conversations, store):
    first = await conversations.by_session(None, "I have a fever", channel="chat")
    assert first.started and first.state.channel == "chat" and first.texts
    assert first.state.patient.language == "en"                    # detected from the first message
    again = await conversations.by_session(first.state.session_id, "no thanks", channel="chat")
    assert not again.started and again.state.session_id == first.state.session_id
    assert store.get(first.state.session_id) is not None


async def test_by_session_unknown_id(conversations):
    with pytest.raises(UnknownSession):
        await conversations.by_session("never-existed", "hi", channel="chat")


async def test_failed_turn_is_not_saved(store, monkeypatch):
    class BrokenOrchestrator:
        async def handle(self, state, text):
            raise RuntimeError("LLM down")

    saves = []
    monkeypatch.setattr(store, "save", saves.append)      # save() is also the database write
    with pytest.raises(RuntimeError, match="LLM down"):
        await Conversations(BrokenOrchestrator(), store).by_session(None, "hi", channel="chat")
    assert saves == []


async def test_by_address_one_session_per_sender(conversations):
    a1 = await conversations.by_address("sms", "01100000002", "عندي سخونية", phone="01100000002",
                                        phone_verified=True)
    a2 = await conversations.by_address("sms", "01100000002", "ايوه")
    b1 = await conversations.by_address("sms", "01100000003", "عندي سخونية")
    assert a1.started and not a2.started and b1.started
    assert a1.state.session_id == a2.state.session_id != b1.state.session_id
    assert a1.state.patient.phone_verified and a1.state.patient.language == "ar-EG"


async def test_by_address_restarts_after_the_session_ended(conversations, store):
    first = await conversations.by_address("sms", "01100000004", "hello", new_session_id="sms-SM1")
    assert first.state.session_id == "sms-SM1"
    first.state.end_session = True
    store.save(first.state)
    nxt = await conversations.by_address("sms", "01100000004", "hello again", new_session_id="sms-SM2")
    assert nxt.started and nxt.state.session_id == "sms-SM2"


async def test_turn_summary_shape(conversations):
    turn = await conversations.by_session(None, "hi", channel="chat")
    assert set(turn.summary()) == {"session_id", "current_step", "awaiting", "end_session", "band",
                                   "next_action", "appointment", "escalation"}


# --------------------------------------------------------------------------- #
# Speech engines
# --------------------------------------------------------------------------- #
class FakePiperVoice:
    def __init__(self, path):
        self.path, self.calls = path, []

    def synthesize_wav(self, text, wav_file):
        self.calls.append(text)
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(22050)
        wav_file.writeframes(b"\x00\x00" * 2205)        # 0.1 s of silence


def _voices_dir(tmp_path, *names):
    for n in names:
        (tmp_path / f"{n}.onnx").write_bytes(b"onnx")
        (tmp_path / f"{n}.onnx.json").write_text("{}")
    return tmp_path


async def test_piper_returns_wav_and_picks_voice_by_language(tmp_path):
    loaded = []

    def loader(path):
        loaded.append(path.name)
        return FakePiperVoice(path)

    tts = PiperSynthesizer({"ar": "ar_voice", "en": "en_voice"}, _voices_dir(tmp_path, "ar_voice", "en_voice"),
                           loader=loader)
    audio = await tts.synthesize("أهلا بيك", "ar-EG")
    assert audio.media_type == "audio/wav"
    with wave.open(BytesIO(audio.data)) as w:
        assert w.getframerate() == 22050 and w.getnframes() == 2205
    await tts.synthesize("again", "ar-EG")
    await tts.synthesize("hello", "en-US")
    assert loaded == ["ar_voice.onnx", "en_voice.onnx"]              # each voice loaded once


async def test_piper_missing_voice_says_how_to_download(tmp_path):
    tts = PiperSynthesizer({"ar": "ar_JO-kareem-medium", "en": "en_voice"}, _voices_dir(tmp_path, "en_voice"),
                           loader=FakePiperVoice, auto_download=False)
    assert tts.missing_voices() == ["ar_JO-kareem-medium"]
    with pytest.raises(RuntimeError, match="download_voices ar_JO-kareem-medium"):
        await tts.synthesize("أهلا", "ar-EG")


async def test_edge_collects_audio_chunks_with_egyptian_voice():
    used = {}

    class FakeCommunicate:
        def __init__(self, text, voice):
            used["text"], used["voice"] = text, voice

        async def stream(self):
            yield {"type": "audio", "data": b"ID3"}
            yield {"type": "WordBoundary", "offset": 0}
            yield {"type": "audio", "data": b"-mp3"}

    tts = EdgeSynthesizer({"ar": "ar-EG-SalmaNeural", "en": "en-US-JennyNeural"}, communicate=FakeCommunicate)
    audio = await tts.synthesize("أهلا بيك", "ar-EG")
    assert audio == Audio(b"ID3-mp3", "audio/mpeg") and used["voice"] == "ar-EG-SalmaNeural"


async def test_edge_without_audio_raises():
    class Silent:
        def __init__(self, text, voice):
            pass

        async def stream(self):
            yield {"type": "WordBoundary"}

    with pytest.raises(RuntimeError, match="no audio"):
        await EdgeSynthesizer(communicate=Silent).synthesize("hi", "en-US")


def test_engine_names(monkeypatch):
    assert speech.make_synthesizer("none") is None and speech.make_transcriber("") is None
    assert isinstance(speech.make_synthesizer("piper"), PiperSynthesizer)
    with pytest.raises(ValueError, match="choose one of"):
        speech.make_synthesizer("festival")
    s = get_settings()
    monkeypatch.setattr(s, "voice_tts", "twilio_say")
    monkeypatch.setattr(s, "voice_asr", "twilio")
    assert speech.get_synthesizer() is None and speech.get_transcriber() is None
    monkeypatch.setattr(s, "voice_tts", "edge")
    assert isinstance(speech.get_synthesizer(), EdgeSynthesizer)


def test_real_library_apis_match_what_we_call():
    """Guards against API drift in the optional engines (skipped when not installed)."""
    edge_tts = pytest.importorskip("edge_tts")
    import inspect
    assert inspect.isasyncgenfunction(edge_tts.Communicate.stream)
    piper_tts = pytest.importorskip("piper_tts")
    assert hasattr(piper_tts.PiperVoice, "load") and hasattr(piper_tts.PiperVoice, "synthesize_wav")


# --------------------------------------------------------------------------- #
# Registry and GET /channels
# --------------------------------------------------------------------------- #
SECRETS = {"twilio_account_sid": "ACsecret123", "twilio_auth_token": "tok-secret-456",
           "twilio_phone_number": "+15550001111", "elevenlabs_api_key": "xi-secret-789",
           "elevenlabs_voice_id": "voice-secret", "public_base_url": "https://secret.example.org"}


def test_message_sender_follows_settings(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "twilio_account_sid", "")
    assert isinstance(registry.get_message_sender(s), OutboxSender)
    for k, v in SECRETS.items():
        monkeypatch.setattr(s, k, v)
    assert isinstance(registry.get_message_sender(s), TwilioSmsSender)


def test_describe_without_providers(monkeypatch):
    s = get_settings()
    for k in ("twilio_account_sid", "twilio_auth_token", "twilio_phone_number"):
        monkeypatch.setattr(s, k, "")
    monkeypatch.setattr(s, "allow_unsigned_webhooks", False)
    d = registry.describe(s)
    chans = {c["name"]: c for c in d["channels"]}
    assert chans["chat"]["enabled"] and not chans["sms"]["enabled"] and not chans["voice"]["enabled"]
    assert d["outbound_messages"]["provider"] == "outbox"
    assert {e["name"] for e in d["speech_engines"]} == {"whisper", "piper", "edge", "elevenlabs"}


def test_channels_endpoint_never_shows_secrets(monkeypatch):
    s = get_settings()
    for k, v in SECRETS.items():
        monkeypatch.setattr(s, k, v)
    r = TestClient(app).get("/channels")
    assert r.status_code == 200
    body = json.dumps(r.json())
    assert r.json()["outbound_messages"]["provider"] == "twilio"
    assert not [v for v in SECRETS.values() if v in body]


async def test_piper_downloads_a_missing_voice_once(tmp_path):
    fetched = []

    def downloader(name, voices_dir):
        fetched.append(name)
        _voices_dir(voices_dir, name)

    tts = PiperSynthesizer({"ar": "ar_voice", "en": "en_voice"}, tmp_path, loader=FakePiperVoice,
                           auto_download=True, downloader=downloader)
    await tts.synthesize("أهلا", "ar-EG")
    await tts.synthesize("تاني", "ar-EG")
    assert fetched == ["ar_voice"]
