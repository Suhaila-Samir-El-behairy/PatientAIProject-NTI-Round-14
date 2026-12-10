"""Phase 4: SMS helpers and the Communication agent."""
from datetime import datetime, timedelta

import pytest

from apps.agents.communication import MAX_SEGMENTS, CommunicationAgent
from apps.agents.shared.schemas import PatientRef, SchedulingOutput, SessionState
from apps.channels.messaging import OutboxSender, sms_segments, to_e164
from apps.channels.twilio_sms import TwilioSmsSender
from tests.conftest import CAIRO


@pytest.mark.parametrize("text,segments", [
    ("a" * 160, 1), ("a" * 161, 2), ("a" * 306, 2), ("a" * 307, 3),
    ("م" * 70, 1), ("م" * 71, 2), ("م" * 134, 2), ("م" * 135, 3),
    ("price 5€", 1),          # € is not in the basic GSM set -> UCS-2, still 1 segment
])
def test_sms_segments(text, segments):
    assert sms_segments(text) == segments


@pytest.mark.parametrize("raw,e164", [
    ("01000000001", "+201000000001"), ("+201112345678", "+201112345678"),
    ("00201212345678", "+201212345678"), ("٠١٥٠٠٠٠٠٠٠٠", "+201500000000"),
])
def test_to_e164(raw, e164):
    assert to_e164(raw) == e164


def test_to_e164_rejects_non_egyptian():
    with pytest.raises(ValueError):
        to_e164("+447700900000")


def booked_state(lang="ar-EG", location="Building A, 2nd floor, clinic 4", phone="01000000001"):
    start = datetime(2026, 6, 14, 12, 30, tzinfo=CAIRO)
    return SessionState(
        session_id="s1", channel="voice", patient=PatientRef(phone=phone, language=lang),
        scheduling=SchedulingOutput(status="booked", appointment_id="APT-0001", doctor_id="D001",
                                    specialty="general_practice", slot_start=start,
                                    slot_end=start + timedelta(minutes=20), location=location))


async def test_booking_sms_arabic_is_sent_within_two_segments():
    outbox = OutboxSender()
    agent = CommunicationAgent(outbox, "Test Hospital", tz=CAIRO)
    state = await agent.run(booked_state())
    assert state.communication.delivered and state.communication.message_id == "OUTBOX00001"
    msg = outbox.messages[0]
    assert msg["to"] == "+201000000001"
    assert "APT-0001" in msg["body"] and "Building A" in msg["body"]
    assert sms_segments(msg["body"]) <= MAX_SEGMENTS
    assert state.trace[-1]["decision"] == "sms_sent"


async def test_booking_sms_english_has_no_clinical_details():
    outbox = OutboxSender()
    state = booked_state("en")
    state.patient.name = "Sara"
    await CommunicationAgent(outbox, "Test Hospital", tz=CAIRO).send_booking_confirmation(state)
    body = outbox.messages[0]["body"]
    assert body.startswith("Test Hospital: appointment ")
    for word in ("fever", "triage", "general_practice", "Sara"):
        assert word not in body


def test_long_location_is_dropped_to_respect_segment_limit():
    agent = CommunicationAgent(OutboxSender(), "Test Hospital", tz=CAIRO)
    body = agent.booking_sms(booked_state(location="مبنى العيادات الخارجية " * 6))
    assert sms_segments(body) <= MAX_SEGMENTS and "العيادات" not in body


class FlakySender:
    def __init__(self, failures):
        self.failures, self.calls = failures, 0

    async def send(self, to, body):
        self.calls += 1
        if self.calls <= self.failures:
            raise ConnectionError("provider timeout")
        return "SM123"


async def test_sms_retries_once_then_succeeds():
    sender = FlakySender(failures=1)
    state = await CommunicationAgent(sender, "H", tz=CAIRO).run(booked_state())
    assert sender.calls == 2 and state.communication.delivered and state.communication.message_id == "SM123"


async def test_sms_failure_is_recorded_not_raised():
    sender = FlakySender(failures=5)
    state = await CommunicationAgent(sender, "H", tz=CAIRO).run(booked_state())
    assert sender.calls == 2 and not state.communication.delivered
    assert "provider timeout" in state.communication.error
    assert state.trace[-1]["decision"] == "sms_failed"


async def test_run_without_booking_or_phone_sends_nothing():
    outbox = OutboxSender()
    agent = CommunicationAgent(outbox, "H", tz=CAIRO)
    await agent.run(SessionState(session_id="x", channel="chat"))
    await agent.run(booked_state(phone=None))
    assert outbox.messages == []


async def test_twilio_sender_uses_client():
    class FakeMessages:
        def create(self, **kw):
            self.kw = kw
            return type("M", (), {"sid": "SM999"})()
    client = type("C", (), {"messages": FakeMessages()})()
    sender = TwilioSmsSender("AC", "tok", "+15005550006", client=client)
    assert await sender.send("+201000000001", "hi") == "SM999"
    assert client.messages.kw == {"to": "+201000000001", "from_": "+15005550006", "body": "hi"}
