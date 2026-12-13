"""Browser voice page: POST /voice-web/turn with fake speech engines (no models needed)."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.agents.shared.schemas import Symptom, SymptomSet
from apps.api.deps import get_audio_cache, get_web_voice
from apps.api.main import app
from apps.channels.conversations import Conversations
from apps.channels.messaging import OutboxSender
from apps.channels.speech import Audio, AudioCache, Transcript
from apps.channels.web_voice import REPROMPT, WebVoiceChannel

FEVER = SymptomSet(symptoms=[Symptom(name="fever", severity=6, duration_hours=48)])


class FakeWhisper:
    name = "whisper"

    def __init__(self, *heard):
        self.heard = list(heard)
        self.calls = []

    async def transcribe(self, audio, language):
        self.calls.append((audio, language))
        text, conf = self.heard.pop(0)
        return Transcript(text=text, confidence=conf, language="ar")


class FakePiper:
    name = "piper"

    def __init__(self, fail=False):
        self.fail, self.spoken = fail, []

    async def synthesize(self, text, language):
        if self.fail:
            raise ConnectionError("tts down")
        self.spoken.append((text, language))
        return Audio(b"RIFF" + text.encode(), "audio/wav")


@pytest.fixture
def web(make_orchestrator, store, sms_outbox):
    clients = []

    def _make(*heard, extracted=FEVER, tts=None, transcriber="fake", demo_inbox=False):
        orch = make_orchestrator(extracted, verify_phone=demo_inbox)
        outbox = sms_outbox if demo_inbox else None      # the outbox the agents send to
        cache = AudioCache()
        stt = FakeWhisper(*heard) if transcriber == "fake" else transcriber
        channel = WebVoiceChannel(Conversations(orch, store), stt, tts or FakePiper(), cache,
                                  orch.detector, 0.4, demo_outbox=outbox)
        app.dependency_overrides.update({get_web_voice: lambda: channel, get_audio_cache: lambda: cache})
        client = TestClient(app)
        clients.append(client)
        client.channel = channel
        return client

    yield _make
    app.dependency_overrides.clear()


def turn(client, audio=b"webm-bytes", **form):
    files = {"audio": ("speech.webm", audio, "audio/webm")} if audio is not None else None
    return client.post("/voice-web/turn", data=form, files=files)


def test_page_is_served():
    client = TestClient(app)
    r = client.get("/voice-web")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert 'id="mic"' in r.text
    js = client.get("/voice-web/voice.js")
    assert js.headers["content-type"].startswith("text/javascript") and "123" in js.text
    assert client.get("/voice-web/voice.css").headers["content-type"].startswith("text/css")


def test_page_security_headers():
    client = TestClient(app)
    for path in ("/voice-web", "/voice-web/voice.js", "/voice-web/voice.css"):
        h = client.get(path).headers
        csp = h["content-security-policy"]
        assert "script-src 'self'" in csp and "unsafe-inline" not in csp and "frame-ancestors 'none'" in csp
        assert "media-src 'self'" in csp
        assert "microphone=(self)" in h["permissions-policy"]
        assert h["x-content-type-options"] == "nosniff"
    for bad in ("voice.html", "staff.js", "..%2Fapi%2Fmain.py"):
        assert client.get(f"/voice-web/{bad}").status_code == 404


def test_page_has_no_inline_code():
    web = Path(__file__).resolve().parents[2] / "apps" / "web"
    html = (web / "voice.html").read_text(encoding="utf-8")
    js = (web / "voice.js").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert not re.search(r"\son\w+=", html) and "<style" not in html and " style=" not in html
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js


def test_spoken_turn_runs_the_agents_and_returns_audio(web):
    client = web(("عندي سخونية من يومين", 0.9))
    r = turn(client, language="ar-EG").json()
    assert r["heard"]["text"] == "عندي سخونية من يومين" and not r["reprompt"]
    assert r["session_id"] and r["replies"] and r["awaiting"] == "phone"
    assert r["audio"]["media_type"] == "audio/wav"
    audio = client.get(r["audio"]["url"])
    assert audio.status_code == 200 and audio.headers["content-type"] == "audio/wav"
    assert {"stt_ms", "agents_ms", "tts_ms"} <= set(r["timings"])
    assert client.channel.transcriber.calls[0][1] == "ar-EG"


def test_spoken_wording_is_used(web, store):
    client = web(("عندي سخونية", 0.9), ("مش عايز", 0.9), ("مش عايز", 0.9), ("مش عايز", 0.9))
    sid = turn(client, language="ar-EG").json()["session_id"]
    for _ in range(3):
        r = turn(client, session_id=sid).json()
    assert store.get(sid).channel == "web_voice"
    assert r["awaiting"] == "consent" and "قول أيوه أو لأ" in r["replies"][-1]    # *_voice variant


def test_low_confidence_asks_again_without_running_agents(web, store):
    client = web(("حاجة مش واضحة", 0.1))
    r = turn(client, language="ar-EG").json()
    assert r["reprompt"] and r["replies"] == [REPROMPT["ar"]] and r["session_id"] is None
    assert len(store) == 0


def test_red_flag_is_acted_on_even_at_low_confidence(web):
    client = web(("مش قادر اتنفس", 0.2))
    r = turn(client, language="ar-EG").json()
    assert not r["reprompt"] and r["band"] == "red" and r["escalation"]["reason"] == "emergency"


def test_silence_is_a_reprompt(web):
    r = turn(web(("", None)), language="en").json()
    assert r["reprompt"] and r["replies"] == [REPROMPT["en"]]


def test_typing_skips_speech_recognition(web):
    client = web()
    r = turn(client, audio=None, text="I have a fever", language="en").json()
    assert r["heard"] is None and r["replies"] and client.channel.transcriber.calls == []


def test_tts_failure_still_returns_the_text(web):
    r = turn(web(("عندي سخونية", 0.9), tts=FakePiper(fail=True)), language="ar-EG").json()
    assert r["audio"] is None and r["replies"]          # the page lets the browser read it


def test_no_speech_engine_asks_to_type(web):
    client = web(transcriber=None)
    r = turn(client, language="ar-EG")
    assert r.status_code == 503 and "type" in r.json()["detail"]
    assert turn(client, audio=None, text="عندي سخونية").status_code == 200


def test_errors(web, monkeypatch):
    from apps.agents.shared.config import get_settings
    client = web(("x", 0.9))
    assert turn(client, session_id="never-existed").status_code == 404
    monkeypatch.setattr(get_settings(), "web_voice_max_bytes", 10)
    assert turn(client, audio=b"x" * 11).status_code == 413
    assert client.get("/voice-web/audio/nope").status_code == 404


def test_demo_inbox_shows_the_code_sent_to_this_number(web, sms_outbox):
    client = web(demo_inbox=True)
    sid = turn(client, audio=None, text="عندي سخونية", language="ar-EG").json()["session_id"]
    r = turn(client, audio=None, text="01000000001", session_id=sid).json()
    assert r["awaiting"] == "otp" and len(r["demo_sms"]) == 1
    code = re.search(r"\d{6}", r["demo_sms"][0]["body"]).group()
    r = turn(client, audio=None, text=code, session_id=sid).json()
    assert r["awaiting"] != "otp"                       # verified with the code from the inbox


async def test_demo_inbox_filters_other_numbers():
    outbox = OutboxSender()
    channel = WebVoiceChannel(None, None, None, AudioCache(), None, demo_outbox=outbox)
    await outbox.send("+201000000001", "mine 123456")
    await outbox.send("+201099999999", "someone else 111111")
    assert [m["body"] for m in channel._demo_sms("01000000001", 0)] == ["mine 123456"]
    assert channel._demo_sms(None, 0) == []


def test_demo_inbox_is_off_by_default(web):
    r = turn(web(), audio=None, text="عندي سخونية", language="ar-EG").json()
    assert "demo_sms" not in r


def test_demo_inbox_never_with_real_sms(monkeypatch):
    """DEMO_SHOW_SMS is ignored when messages really leave the server."""
    from apps.agents.shared.config import get_settings
    from apps.api import deps
    from apps.channels.twilio_sms import TwilioSmsSender

    monkeypatch.setattr(get_settings(), "demo_show_sms", True)
    services = deps.get_services()
    monkeypatch.setattr(services, "message_sender", TwilioSmsSender("AC", "tok", "+15550001111", client=object()))
    channel = deps.get_web_voice(Conversations(services.orchestrator, services.store))
    assert channel.demo_outbox is None
