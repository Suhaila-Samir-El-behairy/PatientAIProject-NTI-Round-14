"""Telegram bot: the channel against a fake Bot API (no network, no token, no models)."""
import io
import logging
import math
import struct
import wave

import httpx
import pytest
from fastapi.testclient import TestClient

from apps.agents.shared.config import get_settings
from apps.agents.shared.schemas import Symptom, SymptomSet
from apps.api.deps import get_telegram_channel
from apps.api.main import app
from apps.channels import telegram as tg
from apps.channels.conversations import Conversations
from apps.channels.registry import describe
from apps.channels.speech import Audio, Transcript
from apps.observability.logging import redact

FEVER = SymptomSet(symptoms=[Symptom(name="fever", severity=6, duration_hours=48)])
TOKEN = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsawQ"   # made up, right shape
ME = 42                                                   # the patient's Telegram user id


def wav_bytes(seconds=0.3) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(b"".join(struct.pack("<h", int(6000 * math.sin(i / 8))) for i in range(int(16000 * seconds))))
    return buf.getvalue()


class FakeBotApi:
    def __init__(self, voice=b"ogg-voice-note"):
        self.calls, self.voices, self.voice = [], [], voice

    async def call(self, method, **params):
        self.calls.append((method, params))
        return {"message_id": len(self.calls)}

    async def send_voice(self, chat_id, ogg):
        self.voices.append((chat_id, ogg))

    async def download(self, file_id, max_bytes):
        return self.voice

    def sent(self, chat=ME):
        return [p for m, p in self.calls if m == "sendMessage" and p["chat_id"] == chat]

    def texts(self, chat=ME):
        return [p["text"] for p in self.sent(chat)]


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
def bot(make_orchestrator, store, sms_outbox):
    def _make(*extracted, verify_phone=False, heard=(), tts=None, transcriber="fake", demo_inbox=False,
              per_minute=20):
        orch = make_orchestrator(*(extracted or (FEVER,)), verify_phone=verify_phone)
        api = FakeBotApi()
        channel = tg.TelegramChannel(
            Conversations(orch, store), api, detector=orch.detector,
            transcriber=FakeWhisper(*heard) if transcriber == "fake" else transcriber,
            synthesizer=tts, demo_outbox=sms_outbox if demo_inbox else None, messages_per_minute=per_minute)
        channel.store, channel.outbox = store, sms_outbox
        return channel
    return _make


_ids = iter(range(1, 10_000))


def update(text=None, chat=ME, chat_type="private", **message):
    msg = {"message_id": 1, "chat": {"id": chat, "type": chat_type},
           "from": {"id": ME, "language_code": "en"}, **message}
    if text is not None:
        msg["text"] = text
    return {"update_id": next(_ids), "message": msg}


def contact(phone="+201000000001", user_id=ME):
    return update(contact={"phone_number": phone, "user_id": user_id, "first_name": "Ahmed"})


def voice():
    return update(voice={"file_id": "F1", "file_size": 3000, "duration": 2})


def session(channel, chat=ME):
    return channel.store.get(channel.store.get_alias(f"telegram:{chat}"))


# --------------------------------------------------------------------------- #
async def test_start_welcomes_without_opening_a_session(bot):
    b = bot()
    await b.handle_update(update("/start"))
    assert "123" in b.api.texts()[0] and "/new" in b.api.texts()[0]
    assert session(b) is None


async def test_text_journey_shares_phone_with_one_tap(bot):
    b = bot(verify_phone=True)
    await b.handle_update(update("I have had a fever for two days"))
    ask = b.api.sent()[-1]
    assert ask["reply_markup"]["keyboard"][0][0]["request_contact"] is True
    await b.handle_update(contact())                     # the patient's own contact: Telegram vouches
    assert b.outbox.messages == []                       # so no SMS code
    st = session(b)
    assert st.patient.phone_verified and st.patient.patient_id == "P0001"
    assert any("Welcome back" in t for t in b.api.texts())
    st = session(b)
    assert st.pending_question == "slot"                 # slots are offered as number buttons
    n = len(st.scheduling.proposed_slots)
    assert [k["text"] for k in b.api.sent()[-1]["reply_markup"]["keyboard"][0]] == [str(i) for i in range(1, n + 1)]
    await b.handle_update(update("1"))
    assert session(b).scheduling.status == "booked"


async def test_consent_question_gets_yes_no_buttons(bot):
    b = bot()
    await b.handle_update(update("I have had a fever for two days"))
    await b.handle_update(contact(phone="+201099999999"))          # a new patient: consent is asked
    assert session(b).pending_question == "consent"
    assert [k["text"] for k in b.api.sent()[-1]["reply_markup"]["keyboard"][0]] == ["Yes", "No"]
    await b.handle_update(update("Yes"))
    assert session(b).patient.consent_granted
    assert "keyboard" not in b.api.sent()[-1]["reply_markup"] or session(b).pending_question


async def test_someone_elses_contact_needs_the_sms_code(bot):
    b = bot(verify_phone=True, demo_inbox=True)
    await b.handle_update(update("fever since yesterday"))
    await b.handle_update(contact(user_id=999))
    assert not session(b).patient.phone_verified
    assert len(b.outbox.messages) == 1
    demo = [t for t in b.api.texts() if t.startswith("📱 Demo SMS")]
    assert len(demo) == 1 and "+201000000001" in demo[0]


async def test_own_contact_replaces_a_pending_sms_code(bot):
    b = bot(verify_phone=True)
    await b.handle_update(update("fever since yesterday"))
    await b.handle_update(update("01000000001"))         # typed: an SMS code is sent
    assert session(b).pending_question == "otp"
    await b.handle_update(contact())
    st = session(b)
    assert st.patient.phone_verified and st.otp is None and st.patient.patient_id == "P0001"


async def test_contact_after_identification_changes_nothing(bot):
    b = bot()
    await b.handle_update(update("fever since yesterday"))
    await b.handle_update(contact())
    before = session(b).patient.patient_id
    await b.handle_update(contact(phone="+201000000002"))
    assert b.api.texts()[-1] == tg.ALREADY_IDENTIFIED
    assert session(b).patient.patient_id == before


async def test_groups_are_refused(bot):
    b = bot()
    await b.handle_update(update("I have chest pain", chat=-100, chat_type="group"))
    assert b.api.texts(-100) == [tg.PRIVATE_ONLY]
    assert session(b, -100) is None


async def test_duplicate_updates_are_handled_once(bot):
    b = bot()
    u = update("fever since yesterday")
    await b.handle_update(u)
    n = len(b.api.calls)
    await b.handle_update(u)
    assert len(b.api.calls) == n


async def test_voice_note_is_heard_and_answered(bot):
    b = bot(heard=[("عندي سخونية من يومين", 0.9)])
    await b.handle_update(voice())
    texts = b.api.texts()
    assert texts[0].startswith("🎙️") and "سخونية" in texts[0]
    assert len(texts) >= 2
    assert session(b).patient.language == "ar-EG"


async def test_voice_note_gets_a_spoken_reply(bot):
    pytest.importorskip("av")
    piper = FakePiper()
    b = bot(heard=[("عندي سخونية من يومين", 0.9)], tts=piper)
    await b.handle_update(voice())
    assert piper.spoken
    chat, ogg = b.api.voices[0]
    assert chat == ME and ogg[:4] == b"OggS"            # converted for sendVoice


async def test_no_spoken_reply_without_pyav(bot, monkeypatch):
    real = tg.importlib.util.find_spec
    monkeypatch.setattr(tg.importlib.util, "find_spec", lambda name: None if name == "av" else real(name))
    b = bot(heard=[("fever for two days", 0.9)], tts=FakePiper())
    assert b.synthesizer is None
    await b.handle_update(voice())
    assert len(b.api.texts()) >= 2 and b.api.voices == []


async def test_text_message_gets_no_spoken_reply(bot):
    piper = FakePiper()
    b = bot(tts=piper)
    await b.handle_update(update("fever since yesterday"))
    assert piper.spoken == [] and b.api.voices == []


async def test_spoken_reply_failure_keeps_the_text(bot):
    b = bot(heard=[("fever for two days", 0.9)], tts=FakePiper(data=b"not audio"))
    await b.handle_update(voice())
    assert len(b.api.texts()) >= 2 and b.api.voices == []


async def test_unclear_voice_note_asks_again_without_running_agents(bot):
    b = bot(heard=[("mmm", 0.1), ("", None)])
    await b.handle_update(voice())
    await b.handle_update(voice())
    assert b.api.texts() == [tg.REPROMPT["ar"]] * 2
    assert session(b) is None


async def test_red_flag_is_acted_on_even_when_unclear(bot):
    b = bot(heard=[("my father passed out and is not responding", 0.2)])
    await b.handle_update(voice())
    assert session(b).escalation is not None
    assert any("123" in t or "١٢٣" in t for t in b.api.texts())


async def test_voice_notes_off(bot):
    b = bot(transcriber=None)
    await b.handle_update(voice())
    assert b.api.texts() == [tg.VOICE_OFF]


async def test_photos_and_stickers_are_explained(bot):
    b = bot()
    await b.handle_update(update(photo=[{"file_id": "x"}]))
    assert b.api.texts() == [tg.UNSUPPORTED]


async def test_rate_limit_warns_once_then_stays_quiet(bot):
    b = bot(per_minute=2)
    for _ in range(4):
        await b.handle_update(update("fever since yesterday"))
    assert b.api.texts().count(tg.SLOW_DOWN) == 1


async def test_failure_tells_the_patient_and_does_not_raise(bot, monkeypatch):
    b = bot()

    async def boom(*a, **k):
        raise RuntimeError("LLM down")
    monkeypatch.setattr(b.conversations.orchestrator, "handle", boom)
    await b.handle_update(update("fever since yesterday"))
    assert b.api.texts()[-1] == tg.FAILED


async def test_new_command_starts_over(bot):
    b = bot()
    await b.handle_update(update("fever since yesterday"))
    first = session(b).session_id
    await b.handle_update(update("/new"))
    assert b.store.get(first).end_reason == "patient_restarted"
    await b.handle_update(update("headache since this morning"))
    assert session(b).session_id != first


async def test_long_replies_are_split():
    parts = tg.split_text("word " * 2000)
    assert len(parts) == 3 and all(len(p) <= tg.MAX_TEXT for p in parts)
    assert tg.split_text("short") == ["short"]


# --------------------------------------------------------------------------- #
# Bot API client: the token never leaves the URL
def api_with(handler):
    return tg.TelegramApi(TOKEN, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_api_calls_and_downloads():
    seen = []

    def handler(req):
        seen.append(str(req.url))
        if req.url.path.endswith("/getFile"):
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/f.oga", "file_size": 5}})
        if "/file/" in req.url.path:
            return httpx.Response(200, content=b"audio")
        return httpx.Response(200, json={"ok": True, "result": {"username": "bot"}})
    api = api_with(handler)
    assert (await api.call("getMe"))["username"] == "bot"
    assert await api.download("F1", 100) == b"audio"
    assert seen[0] == f"https://api.telegram.org/bot{TOKEN}/getMe"
    assert seen[-1] == f"https://api.telegram.org/file/bot{TOKEN}/voice/f.oga"
    with pytest.raises(tg.TelegramError):
        await api.download("F1", 3)                      # larger than allowed


async def test_api_errors_never_contain_the_token():
    def refused(req):
        return httpx.Response(401, json={"ok": False, "description": f"Unauthorized {TOKEN}"})

    def broken(req):
        raise httpx.ConnectError(f"cannot reach {req.url}")
    for handler in (refused, broken):
        with pytest.raises(tg.TelegramError) as exc:
            await api_with(handler).call("getMe")
        assert TOKEN not in str(exc.value) and "AAHdq" not in str(exc.value)


def test_bad_token_is_rejected_without_echoing_it():
    with pytest.raises(ValueError) as exc:
        tg.TelegramApi("not-a-token-secretvalue")
    assert "secretvalue" not in str(exc.value)


def test_logs_redact_the_token(caplog):
    assert TOKEN not in redact(f"POST https://api.telegram.org/bot{TOKEN}/sendMessage")
    assert "<telegram-token>" in redact(f"bot{TOKEN}")


# --------------------------------------------------------------------------- #
# Webhook route
@pytest.fixture
def hook(bot, monkeypatch):
    b = bot()
    monkeypatch.setattr(get_settings(), "telegram_webhook_secret", "s3cret-value")
    app.dependency_overrides[get_telegram_channel] = lambda: b
    with TestClient(app) as c:
        c.bot = b
        yield c
    app.dependency_overrides.clear()


def test_webhook_needs_the_secret(hook):
    u = update("fever since yesterday")
    assert hook.post("/telegram/webhook", json=u).status_code == 403
    assert hook.post("/telegram/webhook", json=u, headers={"X-Telegram-Bot-Api-Secret-Token": "nope"}).status_code == 403
    r = hook.post("/telegram/webhook", json=u, headers={"X-Telegram-Bot-Api-Secret-Token": "s3cret-value"})
    assert r.status_code == 200 and hook.bot.api.texts()


def test_webhook_rejects_bad_bodies(hook):
    h = {"X-Telegram-Bot-Api-Secret-Token": "s3cret-value", "content-type": "application/json"}
    assert hook.post("/telegram/webhook", content=b"{nope", headers=h).status_code == 400
    assert hook.post("/telegram/webhook", content=b"x" * 1_000_001, headers=h).status_code == 413


def test_webhook_off_without_configuration(monkeypatch):
    app.dependency_overrides[get_telegram_channel] = lambda: None
    try:
        assert TestClient(app).post("/telegram/webhook", json={}).status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_channels_endpoint_lists_telegram(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "telegram_bot_token", "")
    entry = next(c for c in describe(s)["channels"] if c["name"] == "telegram")
    assert entry["enabled"] is False
    monkeypatch.setattr(s, "telegram_bot_token", TOKEN)
    out = str(describe(s))
    assert TOKEN not in out
    assert next(c for c in describe(s)["channels"] if c["name"] == "telegram")["enabled"] is True


def test_script_refuses_without_a_token(monkeypatch, capsys):
    from scripts import telegram_bot
    monkeypatch.setattr(get_settings(), "telegram_bot_token", "")
    get_telegram_channel.cache_clear()
    assert telegram_bot.main(["info"]) == 1
    assert "TELEGRAM_BOT_TOKEN is empty" in capsys.readouterr().out
    logging.getLogger("httpx").setLevel(logging.NOTSET)
