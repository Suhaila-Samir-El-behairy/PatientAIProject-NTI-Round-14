"""Phase 4 exit criterion: a voice round trip in Egyptian Arabic.

Twilio is simulated by posting the same form fields it sends (CallSid, From,
SpeechResult, Confidence). Twilio's own ASR/TTS are the only parts not exercised;
everything from the webhook to the TwiML, the booking and the SMS is real code.
"""
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

from apps.agents.shared.schemas import Symptom, SymptomSet
from apps.channels.twilio_sms import sms_segments
from tests.integration.test_voice_sms_api import settings, twilio_app  # noqa: F401 (fixtures)


def turn(client, path, **form):
    r = client.post(path, data={"CallSid": "CA-E2E", **form})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/xml"), r.text
    root = ET.fromstring(r.text)
    return root, [e.text for e in root.iter("Say")]


def test_arabic_call_books_appointment_and_sends_sms(twilio_app, store, sms_outbox, clock):
    client = twilio_app(SymptomSet(symptoms=[Symptom(name="fever", severity=6, duration_hours=48),
                                             Symptom(name="cough", severity=4, duration_hours=48)]))
    # 1. Mona calls (known number, no consent yet): greeting, listening in ar-EG
    root, spoken = turn(client, "/voice/incoming", From="+201100000002")
    assert root.find("Gather").get("language") == "ar-EG" and "احكيلي" in spoken[0]

    # 2. symptoms -> recognised, asked for consent in spoken wording
    root, spoken = turn(client, "/voice/turn", SpeechResult="عندي سخونية وكحة من يومين", Confidence="0.87")
    assert any("قول أيوه أو لأ" in s for s in spoken)
    assert "موافق" in root.find("Gather").get("hints")

    # 3. consent -> triage -> slots read out ("say the number")
    root, spoken = turn(client, "/voice/turn", SpeechResult="أيوه موافق", Confidence="0.91")
    state = store.get("call-CA-E2E")
    assert state.triage.band == "yellow" and state.pending_question == "slot"
    assert any("قول رقم الميعاد" in s for s in spoken)
    assert "اتنين" in root.find("Gather").get("hints")

    # 4. picks the second slot by voice -> booked, closing, hang up
    root, spoken = turn(client, "/voice/turn", SpeechResult="التاني", Confidence="0.8")
    state = store.get("call-CA-E2E")
    appt = state.scheduling
    assert appt.status == "booked" and clock() < appt.slot_start <= clock() + timedelta(hours=72)
    assert any("تم الحجز" in s for s in spoken) and root.find("Hangup") is not None
    assert state.end_session

    # 5. confirmation SMS in Arabic, to the caller, within 2 segments
    [sms] = sms_outbox.messages
    assert sms["to"] == "+201100000002" and appt.appointment_id in sms["body"] and "ميعادك" in sms["body"]
    assert sms_segments(sms["body"]) <= 2
    assert state.communication.delivered

    # 6. the caller hangs up afterwards: session stays as booked
    client.post("/voice/status", data={"CallSid": "CA-E2E", "CallStatus": "completed"})
    assert store.get("call-CA-E2E").end_reason != "caller_hung_up"
