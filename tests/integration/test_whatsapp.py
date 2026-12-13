"""WhatsApp channel: the adapter against a fake Cloud API (no network, no token, no models)."""
import hashlib
import hmac
import io
import json
import math
import struct
import wave

import httpx
import pytest
from fastapi.testclient import TestClient

from apps.agents.shared.config import get_settings
from apps.agents.shared.schemas import Symptom, SymptomSet
from apps.api.deps import get_whatsapp_channel
from apps.api.main import app
from apps.channels import whatsapp as wa
from apps.channels.conversations import Conversations
from apps.channels.registry import describe
from apps.channels.speech import Audio, Transcript
from apps.observability.logging import redact

FEVER = SymptomSet(symptoms=[Symptom(name="fever", severity=6, duration_hours=48)])
PNID = "109876543210987"                        # our business number's id (made up)
AHMED = "201000000001"                          # P0001's number as WhatsApp writes it
NEW = "201099999999"                            # an Egyptian number with no file
ABROAD = "447700900123"                         # a UK number
TOKEN = "EAAGm0PX4ZCpsBAKZBZBexampleexampleexample0123456789"   # made up, right shape
SECRET = "app-secret-for-tests"


def wav_bytes(seconds=0.3) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(b"".join(struct.pack("<h", int(6000 * math.sin(i / 8))) for i in range(int(16000 * seconds))))
    return buf.getvalue()


class FakeCloudApi:
    def __init__(self, voice=b"ogg-voice-note"):
        self.sent, self.voices, self.reads, self.voice = [], [], [], voice

    async def send(self, payload):
        self.sent.append(payload)
        return {"messages": [{"id": f"wamid.out{len(self.sent)}"}]}

    async def send_voice(self, to, ogg):
        self.voices.append((to, ogg))

    async def download(self, media_id, max_bytes):
        return self.voice

    async def mark_read(self, message_id):
        self.reads.append(message_id)

    async def send_template(self, to, name, language, components):
        self.sent.append({"to": to, "type": "template", "template": {
            "name": name, "language": {"code": language}, "components": components}})

    def to(self, who=AHMED):
        return [p for p in self.sent if p["to"] == who]

    def texts(self, who=AHMED):
        out = []
        for p in self.to(who):
            if p["type"] in ("text", "interactive"):
                out.append(p["text"]["body"] if p["type"] == "text" else p["interactive"]["body"]["text"])
        return out

    def last_buttons(self, who=AHMED):
        p = self.to(who)[-1]
        assert p["type"] == "interactive", p
        return [b["reply"]["title"] for b in p["interactive"]["action"]["buttons"]]


class FakeWhisper:
    def __init__(self, *heard):
        self.heard = list(heard)

    async def transcribe(self, audio, language):
        text, conf = self.heard.pop(0)
        return Transcript(text=text, confidence=conf, language="ar")


class FakePiper:
    def __init__(self, data=None):
        self.data, self.spoken = data, []

    async def synthesize(self, text, language):
        self.spoken.append(text)
        return Audio(self.data or wav_bytes(), "audio/wav")


@pytest.fixture
def chan(make_orchestrator, store, sms_outbox):
    def _make(*extracted, verify_phone=True, heard=(), tts=None, transcriber="fake", demo_inbox=False,
              per_minute=20):
        orch = make_orchestrator(*(extracted or (FEVER,)), verify_phone=verify_phone)
        c = wa.WhatsAppChannel(
            Conversations(orch, store), FakeCloudApi(), phone_number_id=PNID, detector=orch.detector,
            transcriber=FakeWhisper(*heard) if transcriber == "fake" else transcriber,
            synthesizer=tts, demo_outbox=sms_outbox if demo_inbox else None, messages_per_minute=per_minute)
        c.store, c.outbox = store, sms_outbox
        return c
    return _make


_ids = iter(range(1, 100_000))


def message(text=None, sender=AHMED, kind=None, **extra):
    msg = {"from": sender, "id": f"wamid.in{next(_ids)}", "timestamp": "1765600000", **extra}
    if text is not None:
        msg.update(type="text", text={"body": text})
    elif kind:
        msg["type"] = kind
    return msg


def payload(*messages, pnid=PNID, statuses=()):
    value = {"messaging_product": "whatsapp", "metadata": {"display_phone_number": "201555000000",
                                                            "phone_number_id": pnid},
             "contacts": [{"profile": {"name": "Patient"}, "wa_id": m["from"]} for m in messages]}
    if messages:
        value["messages"] = list(messages)
    if statuses:
        value["statuses"] = list(statuses)
    return {"object": "whatsapp_business_account",
            "entry": [{"id": "WABA1", "changes": [{"field": "messages", "value": value}]}]}


def tap(title, sender=AHMED):
    return message(sender=sender, kind="interactive",
                   interactive={"type": "button_reply", "button_reply": {"id": "b0", "title": title}})


def voice(sender=AHMED):
    return message(sender=sender, kind="audio", audio={"id": "1234567890", "mime_type": "audio/ogg; codecs=opus",
                                                       "voice": True})


def session(c, who=AHMED):
    return c.store.get(c.store.get_alias(f"whatsapp:{who}"))


# --------------------------------------------------------------------------- #
async def test_known_number_opens_the_file_without_an_sms_code(chan):
    c = chan(verify_phone=True)
    await c.handle_payload(payload(message("I have had a fever for two days")))
    st = session(c)
    assert st.channel == "whatsapp" and st.patient.phone == "01000000001" and st.patient.phone_verified
    assert st.patient.patient_id == "P0001" and c.outbox.messages == []
    assert any("Welcome back" in t for t in c.api.texts())
    assert st.pending_question == "slot"
    n = len(st.scheduling.proposed_slots)
    assert c.api.last_buttons() == [str(i) for i in range(1, min(n, 3) + 1)]
    await c.handle_payload(payload(tap("1")))
    assert session(c).scheduling.status == "booked"
    assert c.api.reads                                    # blue ticks on what was read


async def test_new_patient_gets_yes_no_buttons_for_consent(chan):
    c = chan()
    await c.handle_payload(payload(message("I have had a fever for two days", sender=NEW)))
    assert session(c, NEW).pending_question == "consent"
    assert c.api.last_buttons(NEW) == ["Yes", "No"]
    await c.handle_payload(payload(tap("Yes", sender=NEW)))
    assert session(c, NEW).patient.consent_granted


async def test_arabic_buttons(chan):
    c = chan()
    await c.handle_payload(payload(message("عندي سخونية من يومين", sender=NEW)))
    assert c.api.last_buttons(NEW) == ["أيوه", "لا"]


async def test_number_from_abroad_is_asked_for_with_the_sms_code(chan):
    c = chan(verify_phone=True, demo_inbox=True)
    await c.handle_payload(payload(message("fever since yesterday", sender=ABROAD)))
    st = session(c, ABROAD)
    assert st.patient.phone is None and st.pending_question == "phone"
    assert c.api.to(ABROAD)[-1]["type"] == "text"         # no buttons for a typed answer
    await c.handle_payload(payload(message("01000000001", sender=ABROAD)))
    assert session(c, ABROAD).pending_question == "otp" and len(c.outbox.messages) == 1
    assert any(t.startswith("📱 Demo SMS") for t in c.api.texts(ABROAD))


async def test_typed_number_mid_session_is_not_overwritten(chan):
    c = chan(verify_phone=True)
    await c.handle_payload(payload(message("fever since yesterday", sender=ABROAD)))
    await c.handle_payload(payload(message("01000000002", sender=ABROAD)))
    await c.handle_payload(payload(message("123456", sender=ABROAD)))     # wrong code
    assert session(c, ABROAD).patient.phone == "01000000002" and not session(c, ABROAD).patient.phone_verified


async def test_other_business_numbers_and_statuses_are_ignored(chan):
    c = chan()
    await c.handle_payload(payload(message("fever since yesterday"), pnid="999"))
    await c.handle_payload(payload(statuses=[{"id": "wamid.out1", "status": "failed",
                                              "errors": [{"code": 131047, "title": "Re-engagement"}]}]))
    await c.handle_payload({"object": "page", "entry": []})
    await c.handle_payload("not a dict")
    assert c.api.sent == [] and session(c) is None


async def test_groups_are_ignored(chan):
    c = chan()
    await c.handle_payload(payload(message("I have chest pain", group_id="G1")))
    assert c.api.sent == [] and session(c) is None


async def test_duplicate_messages_are_handled_once(chan):
    c = chan()
    m = message("fever since yesterday")
    await c.handle_payload(payload(m))
    n = len(c.api.sent)
    await c.handle_payload(payload(m))
    assert len(c.api.sent) == n


async def test_voice_note_is_heard_and_answered(chan):
    c = chan(heard=[("عندي سخونية من يومين", 0.9)])
    await c.handle_payload(payload(voice()))
    texts = c.api.texts()
    assert texts[0].startswith("🎙️") and "سخونية" in texts[0]
    assert len(texts) >= 2 and session(c).patient.language == "ar-EG"


async def test_voice_note_gets_a_spoken_reply(chan):
    pytest.importorskip("av")
    piper = FakePiper()
    c = chan(heard=[("عندي سخونية من يومين", 0.9)], tts=piper)
    await c.handle_payload(payload(voice()))
    assert piper.spoken
    to, ogg = c.api.voices[0]
    assert to == AHMED and ogg[:4] == b"OggS"


async def test_text_message_gets_no_spoken_reply(chan):
    piper = FakePiper()
    c = chan(tts=piper)
    await c.handle_payload(payload(message("fever since yesterday")))
    assert piper.spoken == [] and c.api.voices == []


async def test_unclear_voice_note_asks_again(chan):
    c = chan(heard=[("mmm", 0.1), ("", None)])
    await c.handle_payload(payload(voice(), voice()))
    assert c.api.texts() == [wa.REPROMPT["ar"]] * 2 and session(c) is None


async def test_red_flag_is_acted_on_even_when_unclear(chan):
    c = chan(heard=[("my father passed out and is not responding", 0.2)])
    await c.handle_payload(payload(voice()))
    assert session(c).escalation is not None
    assert any("123" in t or "١٢٣" in t for t in c.api.texts())


async def test_voice_notes_off(chan):
    c = chan(transcriber=None)
    await c.handle_payload(payload(voice()))
    assert c.api.texts() == [wa.VOICE_OFF]


async def test_images_and_stickers_are_explained(chan):
    c = chan()
    await c.handle_payload(payload(message(kind="image", image={"id": "1"}),
                                   message(kind="sticker", sticker={"id": "2"})))
    assert c.api.texts() == [wa.UNSUPPORTED] * 2


async def test_rate_limit_warns_once_then_stays_quiet(chan):
    c = chan(per_minute=2)
    await c.handle_payload(payload(*[message("fever since yesterday") for _ in range(4)]))
    assert c.api.texts().count(wa.SLOW_DOWN) == 1


async def test_failure_tells_the_patient_and_does_not_raise(chan, monkeypatch):
    c = chan()

    async def boom(*a, **k):
        raise RuntimeError("LLM down")
    monkeypatch.setattr(c.conversations.orchestrator, "handle", boom)
    await c.handle_payload(payload(message("fever since yesterday")))
    assert c.api.texts()[-1] == wa.FAILED


async def test_new_command_starts_over_and_help_explains(chan):
    c = chan()
    await c.handle_payload(payload(message("fever since yesterday")))
    first = session(c).session_id
    await c.handle_payload(payload(message("/new")))
    assert c.store.get(first).end_reason == "patient_restarted"
    await c.handle_payload(payload(message("/help")))
    assert "123" in c.api.texts()[-1]
    await c.handle_payload(payload(message("headache since this morning")))
    assert session(c).session_id != first


async def test_long_question_goes_above_short_buttons(chan):
    c = chan()
    await c._send_buttons(AHMED, "x " * 700, ["Yes", "No"], "en")
    first, second = c.api.sent[-2:]
    assert first["type"] == "text" and second["interactive"]["body"]["text"] == wa.CHOOSE["en"]


# --------------------------------------------------------------------------- #
# Cloud API client: the token only in the Authorization header
def api_with(handler, base="https://graph.facebook.com"):
    return wa.WhatsAppApi(TOKEN, PNID, base_url=base,
                          client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_api_sends_with_bearer_token():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"messages": [{"id": "wamid.1"}]})
    await api_with(handler).send({"to": AHMED, "type": "text", "text": {"body": "hi"}})
    req = seen[0]
    assert str(req.url) == f"https://graph.facebook.com/v24.0/{PNID}/messages"
    assert req.headers["authorization"] == f"Bearer {TOKEN}" and TOKEN not in str(req.url)
    body = json.loads(req.content)
    assert body["messaging_product"] == "whatsapp" and body["to"] == AHMED


async def test_api_downloads_media_in_two_steps():
    seen = []

    def handler(req):
        seen.append(str(req.url))
        if req.url.host == "graph.facebook.com":
            return httpx.Response(200, json={"url": "https://lookaside.fbsbx.com/whatsapp/m?id=1",
                                             "mime_type": "audio/ogg", "file_size": 5})
        return httpx.Response(200, content=b"audio")
    api = api_with(handler)
    assert await api.download("1234567890", 100) == b"audio"
    assert seen == ["https://graph.facebook.com/v24.0/1234567890", "https://lookaside.fbsbx.com/whatsapp/m?id=1"]
    with pytest.raises(wa.WhatsAppError):
        await api.download("1234567890", 3)              # larger than allowed
    with pytest.raises(wa.WhatsAppError):
        await api.download("../me", 100)                 # not a media id


async def test_api_refuses_to_send_the_token_over_plain_http():
    def handler(req):
        if req.url.path.endswith("/1234567890"):
            return httpx.Response(200, json={"url": "http://evil.example/x", "file_size": 1})
        raise AssertionError("must not be fetched")
    with pytest.raises(wa.WhatsAppError):
        await api_with(handler).download("1234567890", 100)


async def test_api_uploads_then_sends_audio():
    seen = []

    def handler(req):
        seen.append(req)
        if req.url.path.endswith("/media"):
            return httpx.Response(200, json={"id": "555"})
        return httpx.Response(200, json={"messages": [{"id": "wamid.2"}]})
    await api_with(handler).send_voice(AHMED, b"OggS...")
    assert seen[0].url.path.endswith(f"/{PNID}/media") and b"audio/ogg" in seen[0].content
    assert json.loads(seen[1].content)["audio"] == {"id": "555"}


async def test_api_errors_never_contain_the_token():
    def refused(req):
        return httpx.Response(401, json={"error": {"code": 190, "message": f"Invalid OAuth token {TOKEN}"}})

    def broken(req):
        raise httpx.ConnectError(f"cannot reach {req.url} {req.headers['authorization']}")
    for handler in (refused, broken):
        with pytest.raises(wa.WhatsAppError) as exc:
            await api_with(handler).send({"to": AHMED, "type": "text", "text": {"body": "x"}})
        assert TOKEN not in str(exc.value) and "EAAGm0" not in str(exc.value)


def test_api_needs_token_and_numeric_id():
    for token, pnid in (("", PNID), (TOKEN, ""), (TOKEN, "abc")):
        with pytest.raises(ValueError) as exc:
            wa.WhatsAppApi(token, pnid)
        assert TOKEN not in str(exc.value)


def test_logs_redact_the_token():
    assert TOKEN not in redact(f"Authorization: Bearer {TOKEN}")
    assert "<whatsapp-token>" in redact(TOKEN)


# --------------------------------------------------------------------------- #
# Webhook route
def sign(body: bytes, secret=SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture
def hook(chan, monkeypatch):
    c = chan()
    s = get_settings()
    monkeypatch.setattr(s, "whatsapp_app_secret", SECRET)
    monkeypatch.setattr(s, "whatsapp_verify_token", "verify-me")
    app.dependency_overrides[get_whatsapp_channel] = lambda: c
    with TestClient(app) as client:
        client.chan = c
        yield client
    app.dependency_overrides.clear()


def test_webhook_verification(hook):
    q = {"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "1158201444"}
    r = hook.get("/whatsapp/webhook", params=q)
    assert r.status_code == 200 and r.text == "1158201444"
    assert hook.get("/whatsapp/webhook", params={**q, "hub.verify_token": "nope"}).status_code == 403
    assert hook.get("/whatsapp/webhook", params={**q, "hub.mode": "unsubscribe"}).status_code == 403


def test_webhook_needs_a_valid_signature(hook):
    body = json.dumps(payload(message("fever since yesterday"))).encode()
    h = {"content-type": "application/json"}
    assert hook.post("/whatsapp/webhook", content=body, headers=h).status_code == 403
    bad = {**h, "X-Hub-Signature-256": sign(body, "wrong-secret")}
    assert hook.post("/whatsapp/webhook", content=body, headers=bad).status_code == 403
    tampered = {**h, "X-Hub-Signature-256": sign(body)}
    assert hook.post("/whatsapp/webhook", content=body.replace(b"fever", b"fewer"), headers=tampered).status_code == 403
    assert hook.chan.api.sent == []
    r = hook.post("/whatsapp/webhook", content=body, headers={**h, "X-Hub-Signature-256": sign(body)})
    assert r.status_code == 200 and hook.chan.api.texts()


def test_webhook_rejects_bad_bodies(hook):
    for body, code in ((b"{nope", 400), (b"x" * 1_000_001, 413)):
        r = hook.post("/whatsapp/webhook", content=body,
                      headers={"content-type": "application/json", "X-Hub-Signature-256": sign(body)})
        assert r.status_code == code


def test_webhook_off_without_configuration():
    app.dependency_overrides[get_whatsapp_channel] = lambda: None
    try:
        client = TestClient(app)
        assert client.post("/whatsapp/webhook", json={}).status_code == 404
        assert client.get("/whatsapp/webhook", params={"hub.mode": "subscribe"}).status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_channels_endpoint_lists_whatsapp_without_secrets(monkeypatch):
    s = get_settings()
    entry = next(c for c in describe(s)["channels"] if c["name"] == "whatsapp")
    assert entry["enabled"] is False and entry["endpoint"] is None
    for name, value in (("whatsapp_access_token", TOKEN), ("whatsapp_phone_number_id", PNID),
                        ("whatsapp_app_secret", SECRET)):
        monkeypatch.setattr(s, name, value)
    assert next(c for c in describe(s)["channels"] if c["name"] == "whatsapp")["enabled"] is False  # no verify token
    monkeypatch.setattr(s, "whatsapp_verify_token", "verify-me")
    entry = next(c for c in describe(s)["channels"] if c["name"] == "whatsapp")
    assert entry["enabled"] is True and entry["endpoint"] == "POST /whatsapp/webhook"
    out = str(describe(s))
    for secret in (TOKEN, PNID, SECRET, "verify-me"):
        assert secret not in out
