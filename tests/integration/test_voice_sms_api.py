"""Phase 4: Twilio webhooks (voice + SMS) over HTTP, with signature checks."""
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from apps.agents.shared.config import get_settings
from apps.agents.shared.schemas import Symptom, SymptomSet
from apps.api.deps import (
    get_audio_cache,
    get_orchestrator,
    get_pager,
    get_session_store,
    get_sms_channel,
    get_voice_channel,
)
from apps.api.main import app
from apps.channels.conversations import Conversations
from apps.channels.speech import Audio, AudioCache, Transcript
from apps.channels.twilio_sms import SmsChannel
from apps.channels.twilio_voice import VoiceChannel
from tests.conftest import STAFF_HEADERS

TOKEN = "test-auth-token"


def ss(*symptoms):
    return SymptomSet(symptoms=[Symptom(name=n, severity=s, duration_hours=d) for n, s, d in symptoms])


@pytest.fixture
def settings(monkeypatch):
    s = get_settings()
    for k, v in {"allow_unsigned_webhooks": True, "twilio_auth_token": TOKEN, "public_base_url": "",
                 "oncall_bridge_number": "", "voice_asr": "twilio", "voice_min_confidence": 0.4}.items():
        monkeypatch.setattr(s, k, v)
    return s


@pytest.fixture
def twilio_app(make_orchestrator, store, pager, settings):
    clients = []

    def _make(*extracted, transcriber=None, synthesizer=None, fetch_audio=None):
        orch = make_orchestrator(*extracted, sla_seconds=5.0)
        cache = AudioCache()
        voice = VoiceChannel(orch, store, transcriber=transcriber, synthesizer=synthesizer,
                             audio_cache=cache, fetch_audio=fetch_audio)
        app.dependency_overrides.update({
            get_orchestrator: lambda: orch, get_session_store: lambda: store, get_pager: lambda: pager,
            get_voice_channel: lambda: voice, get_sms_channel: lambda: SmsChannel(Conversations(orch, store)),
            get_audio_cache: lambda: cache,
        })
        client = TestClient(app, headers=STAFF_HEADERS)
        client.__enter__()
        clients.append(client)
        return client

    yield _make
    for c in clients:
        c.__exit__(None, None, None)
    app.dependency_overrides.clear()


def twiml(resp):
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/xml")
    return ET.fromstring(resp.text)


def said(root):
    return [e.text for e in root.iter() if e.tag == "Say"]


# --------------------------------------------------------------------------- #
# Signatures
# --------------------------------------------------------------------------- #
def test_unsigned_webhook_rejected_when_not_allowed(twilio_app, settings, monkeypatch):
    client = twilio_app()
    monkeypatch.setattr(settings, "allow_unsigned_webhooks", False)
    r = client.post("/voice/incoming", data={"CallSid": "CA1", "From": "+201000000001"})
    assert r.status_code == 403
    r = client.post("/voice/incoming", data={"CallSid": "CA1", "From": "+201000000001"},
                    headers={"X-Twilio-Signature": "bogus"})
    assert r.status_code == 403


def test_signed_webhook_accepted(twilio_app, settings, monkeypatch):
    client = twilio_app()
    monkeypatch.setattr(settings, "allow_unsigned_webhooks", False)
    monkeypatch.setattr(settings, "public_base_url", "https://patientai.example.org")
    form = {"CallSid": "CA1", "From": "+201000000001"}
    sig = RequestValidator(TOKEN).compute_signature("https://patientai.example.org/voice/incoming", form)
    r = client.post("/voice/incoming", data=form, headers={"X-Twilio-Signature": sig})
    root = twiml(r)
    assert root.find("Gather").get("action") == "https://patientai.example.org/voice/turn"


def test_webhooks_disabled_without_auth_token(twilio_app, settings, monkeypatch):
    client = twilio_app()
    monkeypatch.setattr(settings, "allow_unsigned_webhooks", False)
    monkeypatch.setattr(settings, "twilio_auth_token", "")
    assert client.post("/sms/incoming", data={"From": "+201000000001", "Body": "hi"}).status_code == 403


# --------------------------------------------------------------------------- #
# Voice
# --------------------------------------------------------------------------- #
def test_incoming_call_greets_in_arabic_and_listens(twilio_app, store):
    root = twiml(twilio_app().post("/voice/incoming", data={"CallSid": "CA1", "From": "+201000000001"}))
    g = root.find("Gather")
    assert g.get("input") == "speech" and g.get("language") == "ar-EG" and g.get("action") == "/voice/turn"
    assert "123" in g.find("Say").text and g.find("Say").get("language") == "ar-XA"
    state = store.get("call-CA1")
    assert state.channel == "voice" and state.patient.phone == "01000000001"


def test_silence_reprompts_twice_then_hangs_up(twilio_app, store):
    client = twilio_app()
    client.post("/voice/incoming", data={"CallSid": "CA2", "From": "+201000000001"})
    for _ in range(2):
        root = twiml(client.post("/voice/turn", data={"CallSid": "CA2"}))
        assert "مسمعتكش" in root.find("Gather/Say").text
    root = twiml(client.post("/voice/turn", data={"CallSid": "CA2"}))
    assert root.find("Hangup") is not None and "123" in said(root)[0]
    assert store.get("call-CA2").end_reason == "voice_no_input"


def test_low_confidence_reprompts_but_red_flag_is_acted_on(twilio_app, store):
    client = twilio_app()
    client.post("/voice/incoming", data={"CallSid": "CA3", "From": "+201000000001"})
    root = twiml(client.post("/voice/turn", data={"CallSid": "CA3", "SpeechResult": "عندي برد", "Confidence": "0.2"}))
    assert root.find("Gather") is not None and store.get("call-CA3").triage is None
    root = twiml(client.post("/voice/turn", data={"CallSid": "CA3", "SpeechResult": "مش قادر اتنفس",
                                                  "Confidence": "0.2"}))
    assert root.find("Hangup") is not None and any("١٢٣" in s for s in said(root))
    state = store.get("call-CA3")
    assert state.triage.band == "red" and state.escalation.reason == "emergency"
    assert "Ahmed" in client.get(f"/pages/{state.escalation.page_id}").json()["summary"]


def test_emergency_bridges_to_oncall_when_configured(twilio_app, store, settings, monkeypatch):
    monkeypatch.setattr(settings, "oncall_bridge_number", "+201099990000")
    client = twilio_app()
    client.post("/voice/incoming", data={"CallSid": "CA4", "From": "+201000000001"})
    root = twiml(client.post("/voice/turn", data={"CallSid": "CA4", "SpeechResult": "أبويا أغمى عليه ومش بيرد",
                                                  "Confidence": "0.9"}))
    assert root.find("Dial").text == "+201099990000"
    assert store.get("call-CA4").escalation.voice_bridge["status"] == "dialing"


def test_hangup_status_closes_session(twilio_app, store):
    client = twilio_app(ss(("fever", 6, 48)))
    client.post("/voice/incoming", data={"CallSid": "CA5", "From": "+201100000002"})
    assert client.post("/voice/status", data={"CallSid": "CA5", "CallStatus": "in-progress"}).status_code == 204
    assert not store.get("call-CA5").end_session
    assert client.post("/voice/status", data={"CallSid": "CA5", "CallStatus": "completed"}).status_code == 204
    state = store.get("call-CA5")
    assert state.end_session and state.end_reason == "caller_hung_up"
    root = twiml(client.post("/voice/turn", data={"CallSid": "CA5", "SpeechResult": "الو"}))
    assert root.find("Hangup") is not None


def test_turn_for_unknown_call_restarts(twilio_app):
    root = twiml(twilio_app().post("/voice/turn", data={"CallSid": "CA404", "SpeechResult": "hello"}))
    assert root.find("Redirect").text == "/voice/incoming"


def test_assistant_failure_gives_safe_message(twilio_app, store):
    client = twilio_app(RuntimeError("GOOGLE_API_KEY is not set"))     # LLM extraction fails
    client.post("/voice/incoming", data={"CallSid": "CA6", "From": "+201000000001"})
    root = twiml(client.post("/voice/turn", data={"CallSid": "CA6", "SpeechResult": "عندي صداع",
                                                  "Confidence": "0.9"}))
    assert root.find("Hangup") is not None and "123" in said(root)[-1]
    assert store.get("call-CA6").end_reason == "assistant_unavailable"


def test_whisper_mode_records_and_transcribes(twilio_app, store, settings, monkeypatch):
    monkeypatch.setattr(settings, "voice_asr", "whisper")

    class FakeWhisper:
        async def transcribe(self, audio, language):
            assert audio == b"RIFF..." and language == "ar-EG"
            return Transcript(text="مش قادر اتنفس", confidence=0.9)

    async def fetch(url):
        assert url == "https://api.twilio.com/rec/RE1"
        return b"RIFF..."

    client = twilio_app(transcriber=FakeWhisper(), fetch_audio=fetch)
    root = twiml(client.post("/voice/incoming", data={"CallSid": "CA7", "From": "+201000000001"}))
    assert root.find("Record").get("action") == "/voice/recording"
    root = twiml(client.post("/voice/recording", data={"CallSid": "CA7",
                                                       "RecordingUrl": "https://api.twilio.com/rec/RE1"}))
    assert root.find("Hangup") is not None and store.get("call-CA7").triage.band == "red"


def test_elevenlabs_audio_is_played_and_served(twilio_app, settings, monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "https://patientai.example.org")

    class FakeTTS:
        async def synthesize(self, text, language):
            return Audio(b"MP3:" + text.encode(), "audio/mpeg")

    client = twilio_app(synthesizer=FakeTTS())
    root = twiml(client.post("/voice/incoming", data={"CallSid": "CA8", "From": "+201000000001"}))
    url = root.find("Gather/Play").text
    assert url.startswith("https://patientai.example.org/voice/audio/")
    audio = client.get(url.removeprefix("https://patientai.example.org"))
    assert audio.headers["content-type"] == "audio/mpeg" and audio.content.startswith(b"MP3:")
    assert client.get("/voice/audio/nope").status_code == 404


def test_free_piper_wav_is_served_as_wav(twilio_app, settings, monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "https://patientai.example.org")

    class FakePiper:
        name = "piper"

        async def synthesize(self, text, language):
            return Audio(b"RIFF....WAVE", "audio/wav")

    client = twilio_app(synthesizer=FakePiper())
    root = twiml(client.post("/voice/incoming", data={"CallSid": "CA10", "From": "+201000000001"}))
    audio = client.get(root.find("Gather/Play").text.removeprefix("https://patientai.example.org"))
    assert audio.headers["content-type"] == "audio/wav" and audio.content.startswith(b"RIFF")


def test_tts_failure_falls_back_to_say(twilio_app, settings, monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "https://patientai.example.org")

    class BrokenTTS:
        async def synthesize(self, text, language):
            raise ConnectionError("down")

    root = twiml(twilio_app(synthesizer=BrokenTTS()).post(
        "/voice/incoming", data={"CallSid": "CA9", "From": "+201000000001"}))
    assert root.find("Gather/Say") is not None and root.find("Gather/Play") is None


# --------------------------------------------------------------------------- #
# SMS conversation
# --------------------------------------------------------------------------- #
def test_sms_conversation_keeps_one_session_per_number(twilio_app, store, sms_outbox):
    client = twilio_app(ss(("fever", 6, 48), ("cough", 4, 48)))
    root = twiml(client.post("/sms/incoming", data={"From": "+201100000002", "Body": "عندي سخونية وكحة",
                                                    "MessageSid": "SM1"}))
    assert any("موافق" in m.text for m in root.iter("Message"))          # consent question
    root = twiml(client.post("/sms/incoming", data={"From": "+201100000002", "Body": "ايوه",
                                                    "MessageSid": "SM2"}))
    state = store.get("sms-SM1")
    assert state.channel == "sms" and state.pending_question == "slot"
    twiml(client.post("/sms/incoming", data={"From": "+201100000002", "Body": "1", "MessageSid": "SM3"}))
    state = store.get("sms-SM1")
    assert state.scheduling.status == "booked" and state.end_session
    assert sms_outbox.messages == []      # already talking by SMS: no duplicate confirmation SMS
    # a new message after the session ended starts a fresh session
    twiml(client.post("/sms/incoming", data={"From": "+201100000002", "Body": "مرحبا", "MessageSid": "SM4"}))
    assert store.get("sms-SM4") is not None
