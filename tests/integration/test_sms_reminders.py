"""SMS appointment reminders for bookings made on the web chat, Telegram, a phone call or by SMS."""
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from apps.agents.shared.schemas import PatientRef, SessionState, Symptom, SymptomSet
from apps.channels import reminders as rem
from apps.channels.conversations import Conversations
from apps.channels.messaging import sms_segments
from apps.channels.twilio_sms import SmsChannel
from tests.conftest import CAIRO

FEVER_COUGH = SymptomSet(symptoms=[Symptom(name="fever", severity=6, duration_hours=48),
                                   Symptom(name="cough", severity=4, duration_hours=48)])   # yellow: routine
AHMED = "01000000001"
EVENING = datetime(2026, 6, 14, 21, 0, tzinfo=CAIRO)   # clinics closed: the first slot is tomorrow 9:00


@pytest.fixture
def setup(make_orchestrator, calendar, clock, repo, sms_outbox):
    clock.now = EVENING

    def _make(hours_before=2, sms=True):
        service = rem.ReminderService(calendar, sms_sender=sms_outbox if sms else None,
                                      hours_before=hours_before, hospital_name="Test Hospital", audit=repo.audit)
        orch = make_orchestrator(FEVER_COUGH, reminders=service)
        orch.service, orch.outbox, orch.audit = service, sms_outbox, repo.audit
        return orch
    return _make


def new_state(channel="chat", phone=AHMED, lang="en") -> SessionState:
    return SessionState(session_id="t", channel=channel, patient=PatientRef(phone=phone, language=lang))


async def converse(orch, state, *turns):
    replies = []
    for text in turns:
        state, r = await orch.handle(state, text)
        replies.extend(m.content for m in r)
    return state, replies


async def book(orch, state=None, symptoms="I have had a fever and cough for two days"):
    state, replies = await converse(orch, state or new_state(), symptoms, "1")
    assert state.scheduling.status == "booked"
    return state, replies


# --------------------------------------------------------------------------- #
async def test_offer_after_booking_then_yes(setup):
    orch = setup()
    state, replies = await book(orch)
    assert "SMS reminder 2 hours" in replies[-1]
    assert state.pending_question == "reminder" and not state.end_session
    assert len(orch.outbox.messages) == 1                    # the booking confirmation SMS
    state, replies = await converse(orch, state, "yes")
    assert replies[0] == rem.ON["en"].format(hours=2)
    assert "Thank you for contacting Test Hospital" in replies[-1] and state.end_session
    r = orch.service.calendar.get_appointment(state.scheduling.appointment_id).reminder
    assert r["channel"] == "sms" and r["to"] == AHMED and r["status"] == "scheduled"
    assert len(orch.outbox.messages) == 1                    # no second confirmation SMS
    assert orch.audit.entries[-1].action == "reminder_opt_in"


async def test_due_reminder_is_a_short_sms_without_clinical_details(setup):
    orch = setup()
    state, _ = await book(orch)
    state, _ = await converse(orch, state, "yes")
    appt = orch.service.calendar.get_appointment(state.scheduling.appointment_id)
    assert (await orch.service.send_due())["sent"] == 0       # not due yet
    orch.service.calendar.clock.now = appt.slot.start - timedelta(hours=2) + timedelta(minutes=1)
    assert (await orch.service.send_due())["sent"] == 1
    assert (await orch.service.send_due())["sent"] == 0       # only once
    sms = orch.outbox.messages[-1]
    assert sms["to"] == "+201000000001"
    body = sms["body"]
    assert body.startswith("Reminder Test Hospital: appointment Mon 15 Jun, 9:")
    assert body.endswith(f"Reply CONFIRM {appt.appointment_id} or CANCEL {appt.appointment_id}")
    assert appt.slot.location in body and sms_segments(body) <= rem.MAX_SMS_SEGMENTS
    assert appt.slot.doctor_name not in body and "fever" not in body.lower()
    assert orch.service.calendar.get_appointment(appt.appointment_id).reminder["status"] == "sent"


async def test_arabic_offer_and_reminder(setup):
    orch = setup()
    state, replies = await book(orch, new_state(lang="ar-EG"), "عندي سخونية وكحة من يومين")
    assert "رسالة تذكير" in replies[-1]
    state, replies = await converse(orch, state, "ايوه")
    assert replies[0] == rem.ON["ar"].format(hours=2)
    appt = orch.service.calendar.get_appointment(state.scheduling.appointment_id)
    orch.service.calendar.clock.now = appt.slot.start - timedelta(minutes=90)
    await orch.service.send_due()
    body = orch.outbox.messages[-1]["body"]
    assert body.startswith("تذكير Test Hospital")
    assert f"«تأكيد {appt.appointment_id}»" in body and f"«الغاء {appt.appointment_id}»" in body
    assert sms_segments(body) <= rem.MAX_SMS_SEGMENTS


async def test_no_means_no_reminder(setup):
    orch = setup()
    state, _ = await book(orch)
    state, replies = await converse(orch, state, "no")
    assert replies[0] == rem.OFF["en"] and state.end_session
    appt = orch.service.calendar.get_appointment(state.scheduling.appointment_id)
    assert appt.reminder["status"] == "off"
    appt_start = appt.slot.start
    orch.service.calendar.clock.now = appt_start - timedelta(minutes=90)
    assert (await orch.service.send_due())["sent"] == 0


async def test_unclear_answer_asks_once_then_no_reminder(setup):
    orch = setup()
    state, _ = await book(orch)
    state, replies = await converse(orch, state, "what?")
    assert "didn't catch that" in replies[0] and state.pending_question == "reminder"
    state, replies = await converse(orch, state, "hmm")
    assert replies[0] == rem.OFF["en"] and state.end_session


async def test_emergency_during_the_offer_still_wins(setup):
    orch = setup()
    state, _ = await book(orch)
    state, replies = await converse(orch, state, "I have crushing chest pain and can't breathe")
    assert any("123" in r for r in replies)


async def test_voice_wording(setup):
    orch = setup()
    _, replies = await book(orch, new_state(channel="voice"))
    assert "text message reminder" in replies[-1] and "say yes or no" in replies[-1]


async def test_not_offered_without_phone_whatsapp_or_sms_off(setup):
    orch = setup()
    _, replies = await book(orch, new_state(channel="whatsapp"))     # WhatsApp has its own offer
    assert "Test Hospital" in replies[-1] and "SMS reminder" not in replies[-1]
    orch = setup(sms=False)
    state, replies = await book(orch)
    assert "SMS reminder" not in replies[-1] and state.end_session


async def test_not_offered_when_the_visit_is_too_soon(setup):
    orch = setup(hours_before=24)                          # tomorrow 9:00 is only 12 hours away
    state, replies = await book(orch)
    assert "SMS reminder" not in replies[-1] and state.end_session


async def test_booked_by_sms_gets_the_offer_without_a_duplicate_confirmation(setup):
    orch = setup()
    state, replies = await book(orch, new_state(channel="sms"))
    assert "SMS reminder" in replies[-1]
    assert orch.outbox.messages == []                     # already talking by SMS


# --------------------------------------------------------------------------- #
# Replies to the reminder, by SMS
# --------------------------------------------------------------------------- #
@pytest.fixture
async def booked(setup, store):
    orch = setup()
    state, _ = await book(orch)
    state, _ = await converse(orch, state, "yes")
    channel = SmsChannel(Conversations(orch, store), reminders=orch.service)
    channel.orch = orch
    return channel, state.scheduling.appointment_id


async def test_cancel_from_the_same_phone_cancels(booked):
    channel, appt_id = booked
    twiml = await channel.handle_inbound("+201000000001", f"cancel {appt_id.lower()}", "SM1")
    assert "is cancelled" in twiml and appt_id in twiml
    appt = channel.orch.service.calendar.get_appointment(appt_id)
    assert appt.status == "cancelled" and appt.reminder["reply"] == "cancelled"
    assert channel.orch.audit.entries[-1].action == "appointment_cancelled"
    twiml = await channel.handle_inbound("+201000000001", f"CANCEL {appt_id}", "SM2")
    assert "no longer active" in twiml


async def test_confirm_from_the_same_phone(booked):
    channel, appt_id = booked
    twiml = await channel.handle_inbound("+201000000001", f"confirm {appt_id.lower()}", "SM1")
    assert "Thank you, see you on Mon 15 Jun" in twiml
    appt = channel.orch.service.calendar.get_appointment(appt_id)
    assert appt.status == "booked" and appt.reminder["reply"] == "confirmed"
    assert channel.orch.audit.entries[-1].action == "appointment_confirmed"
    twiml = await channel.handle_inbound("+201000000001", f"CANCEL {appt_id}", "SM2")
    assert "is cancelled" in twiml                     # a confirmed visit can still be cancelled
    twiml = await channel.handle_inbound("+201000000001", f"CONFIRM {appt_id}", "SM3")
    assert "no longer active" in twiml                 # nothing left to confirm


async def test_arabic_confirm_word_as_written_in_the_sms(booked):
    channel, appt_id = booked
    twiml = await channel.handle_inbound("+201000000001", f"«تأكيد {appt_id}»", "SM1")
    assert "see you on" in twiml                       # the reminder's language (English) is kept
    assert channel.orch.service.calendar.get_appointment(appt_id).reminder["reply"] == "confirmed"


async def test_confirm_from_another_phone_is_refused(booked):
    channel, appt_id = booked
    twiml = await channel.handle_inbound("+201100000002", f"CONFIRM {appt_id}", "SM1")
    assert "no longer active" in twiml
    assert "reply" not in channel.orch.service.calendar.get_appointment(appt_id).reminder


async def test_arabic_cancel_word(booked):
    channel, appt_id = booked
    twiml = await channel.handle_inbound("+201000000001", f"إلغاء {appt_id}", "SM1")
    assert "is cancelled" in twiml        # the reminder's language (English) is kept
    assert channel.orch.service.calendar.get_appointment(appt_id).status == "cancelled"


async def test_cancel_from_another_phone_is_refused(booked):
    channel, appt_id = booked
    twiml = await channel.handle_inbound("+201100000002", f"CANCEL {appt_id}", "SM1")
    assert "no longer active" in twiml
    assert channel.orch.service.calendar.get_appointment(appt_id).status == "booked"


async def test_other_texts_still_start_a_conversation(booked, store):
    channel, _ = booked
    twiml = await channel.handle_inbound("+201000000001", "cancel my cough please", "SM9")
    assert store.get("sms-SM9") is not None and "is cancelled" not in twiml


def test_parse_sms_command():
    assert rem.parse_sms_command("CANCEL A00001") == ("cancel", "A00001")
    assert rem.parse_sms_command("  stop a12345 ") == ("cancel", "A12345")
    assert rem.parse_sms_command("الغاء A00001") == ("cancel", "A00001")
    assert rem.parse_sms_command("cancel") is None
    assert rem.parse_sms_command("cancel A00001 please") is None
    assert rem.parse_sms_command("CONFIRM A00001") == ("confirm", "A00001")
    assert rem.parse_sms_command("yes a00001") == ("confirm", "A00001")
    assert rem.parse_sms_command("تأكيد A00001") == ("confirm", "A00001")
    assert rem.parse_sms_command("«الغاء A00001»") == ("cancel", "A00001")
    assert rem.parse_sms_command("yes") is None          # a plain answer in an SMS conversation
    assert rem.parse_sms_command("ok") is None


async def test_long_location_is_dropped_to_stay_within_two_segments(setup):
    orch = setup()
    state, _ = await book(orch)
    appt = orch.service.calendar.get_appointment(state.scheduling.appointment_id)
    long_place = "مبنى " + "س" * 120
    fake = replace(appt, slot=replace(appt.slot, location=long_place))
    body = orch.service.sms_text(fake, "ar")
    assert long_place not in body and sms_segments(body) <= rem.MAX_SMS_SEGMENTS
    assert "، ." not in body and "ميعادك الاثنين" in body and f"«تأكيد {appt.appointment_id}»" in body
    assert appt.slot.location in orch.service.sms_text(appt, "ar")      # a normal place is kept


# --------------------------------------------------------------------------- #
# The whole app: settings, wiring, the reminder loop's service, a restart
# --------------------------------------------------------------------------- #
def test_app_offers_sms_reminders_and_keeps_the_choice_after_a_restart(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from apps.agents.shared.config import get_settings
    from apps.api import deps
    from apps.api.main import app
    from apps.storage.crypto import new_key_spec

    s = get_settings()
    for k, v in {"database_url": f"sqlite:///{tmp_path / 'db.sqlite'}",
                 "data_encryption_key": new_key_spec(), "chroma_persist_dir": str(tmp_path / "chroma"),
                 "chat_phone_verification": False, "symptom_extractor": "keyword",
                 "sms_reminders": True, "reminder_hours_before": 0.01,
                 "reminder_check_seconds": 3600}.items():
        monkeypatch.setattr(s, k, v)

    def boot():
        deps.get_services.cache_clear()
        return TestClient(app, headers={"X-Staff-Key": s.staff_api_key})

    try:
        with boot() as c:
            sms = next(ch for ch in c.get("/channels").json()["channels"] if ch["name"] == "sms")
            assert sms["reminders"]["hours_before"] == 0.01
            r = c.post("/chat", json={"text": "my back has been hurting for a week, moderate pain",
                                      "phone": "01000000001", "language": "en"}).json()
            sid = r["session_id"]
            r = c.post("/chat", json={"session_id": sid, "text": "1"}).json()
            assert r["awaiting"] == "reminder" and not r["end_session"], r
            assert "SMS reminder" in r["replies"][-1]
            r = c.post("/chat", json={"session_id": sid, "text": "yes"}).json()
            assert r["end_session"]
            appt_id = r["appointment"]["appointment_id"]
            assert deps.get_services().reminders.channels == {"sms"}
        with boot():                                     # a new process, the same database
            appt = deps.get_services().calendar.get_appointment(appt_id)
            assert appt.reminder["channel"] == "sms" and appt.reminder["status"] == "scheduled"
            assert appt.reminder["to"] == "01000000001"
    finally:
        deps.get_services.cache_clear()
