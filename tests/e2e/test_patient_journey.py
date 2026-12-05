"""Phase 3 exit criterion: golden patient journeys (green / yellow / orange / red) over POST /chat.

Clock is fixed to Sunday 14 June 2026, 10:05 Cairo time. The LLM extraction step
is scripted; everything else (guardrails, triage, history, calendar, pager, API)
is the real code.
"""
import time
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from apps.agents.shared.schemas import Symptom, SymptomSet
from apps.api.deps import get_orchestrator, get_pager, get_session_store
from apps.api.main import app
from tests.conftest import CAIRO


def ss(*symptoms, **kw):
    return SymptomSet(symptoms=[Symptom(name=n, severity=s, duration_hours=d) for n, s, d in symptoms], **kw)


@pytest.fixture
def chat_app(make_orchestrator, store, pager):
    clients = []

    def _make(*extracted, sla_seconds=5.0):
        orch = make_orchestrator(*extracted, sla_seconds=sla_seconds)
        app.dependency_overrides[get_orchestrator] = lambda: orch
        app.dependency_overrides[get_session_store] = lambda: store
        app.dependency_overrides[get_pager] = lambda: pager
        client = TestClient(app)
        client.__enter__()          # one event loop for the whole journey (watchdogs live in it)
        clients.append(client)
        return client

    yield _make
    for c in clients:
        c.__exit__(None, None, None)
    app.dependency_overrides.clear()


class Conversation:
    def __init__(self, client, **first):
        self.client, self.first, self.sid, self.last = client, first, None, None

    def say(self, text):
        body = {"text": text, **({"session_id": self.sid} if self.sid else self.first)}
        resp = self.client.post("/chat", json=body)
        assert resp.status_code == 200, resp.text
        self.last = resp.json()
        self.sid = self.last["session_id"]
        return self.last


def wait_for(predicate, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


# --------------------------------------------------------------------------- #
def test_green_self_care_new_patient_arabic(chat_app):
    c = Conversation(chat_app(ss(("runny_nose", 3, 24))))
    assert c.say("عندي رشح وعطس من امبارح")["awaiting"] == "phone"
    r = c.say("01099999999")
    assert "فتحتلك ملف جديد" in r["replies"][0] and r["awaiting"] == "consent"
    r = c.say("ايوه موافق")
    assert r["band"] == "green" and r["next_action"] == "self_care"
    assert r["end_session"] and r["appointment"] is None and r["escalation"] is None
    assert any("في البيت" in x and "مش تشخيص" in x for x in r["replies"])


def test_yellow_routine_booking_within_72h(chat_app, clock):
    c = Conversation(chat_app(ss(("fever", 6, 48), ("cough", 4, 48))))
    c.say("عندي سخونية وكحة من يومين")
    c.say("01100000002")
    r = c.say("ايوه")
    assert r["band"] == "yellow" and r["awaiting"] == "slot"
    options = r["replies"][-1]
    assert options.count("\n2. ") == 1 and "ممارس عام" in options
    r = c.say("التاني")
    appt = r["appointment"]
    assert r["end_session"] and appt["specialty"] == "general_practice"
    start = datetime.fromisoformat(appt["slot_start"])
    assert clock() < start <= clock() + timedelta(hours=72)
    assert any("تم الحجز" in x and appt["appointment_id"] in x for x in r["replies"])


def test_orange_same_day_booking_returning_patient(chat_app, clock):
    c = Conversation(chat_app(ss(("abdominal_pain", 8, 12))), phone="01000000001", language="en")
    r = c.say("I have very bad stomach pain since this morning")
    assert r["replies"][0] == "Welcome back, Ahmed."
    assert r["band"] == "orange" and r["next_action"] == "schedule_urgent" and r["awaiting"] == "slot"
    assert any("seen by a doctor today" in x for x in r["replies"])
    r = c.say("the first one")
    start = datetime.fromisoformat(r["appointment"]["slot_start"])
    assert start.astimezone(CAIRO).date() == clock().date()
    assert r["appointment"]["specialty"] == "internal_medicine" and r["end_session"]


def test_red_emergency_page_acknowledged(chat_app, store):
    client = chat_app()
    c = Conversation(client, language="en")
    r = c.say("My father passed out and he is not responding")
    assert r["band"] == "red" and r["end_session"]
    assert "Call 123" in r["replies"][0] and "contacting a clinician" in r["replies"][0]
    page_id = r["escalation"]["page_id"]
    assert r["escalation"]["status"] == "open" and r["escalation"]["sla_target_seconds"] == 5  # fixture SLA

    open_pages = client.get("/pages", params={"status": "open"}).json()
    assert [p["page_id"] for p in open_pages] == [page_id]
    assert "unconscious" in open_pages[0]["summary"]
    assert client.post(f"/pages/{page_id}/ack", json={"contact_id": "X999"}).status_code == 403
    ack = client.post(f"/pages/{page_id}/ack", json={"contact_id": "D011"}).json()
    assert ack["status"] == "acknowledged"
    assert wait_for(lambda: store.get(c.sid).escalation.status == "acknowledged")
    assert store.get(c.sid).escalation.sla_met is True


def test_red_unacknowledged_walks_chain(chat_app, store):
    client = chat_app(sla_seconds=0.05)
    c = Conversation(client)
    r = c.say("مش قادر اتنفس")
    page_id = r["escalation"]["page_id"]
    assert wait_for(lambda: client.get(f"/pages/{page_id}").json()["status"] == "unacknowledged")
    attempts = client.get(f"/pages/{page_id}").json()["attempts"]
    assert [a["contact_id"] for a in attempts] == ["D011", "D012", "N001"]
    assert wait_for(lambda: store.get(c.sid).escalation.sla_met is False)


def test_orange_no_slot_thursday_night_escalates(chat_app, clock):
    clock.now = datetime(2026, 6, 18, 21, 0, tzinfo=CAIRO)
    c = Conversation(chat_app(ss(("abdominal_pain", 8, 6))), phone="01000000001", language="en")
    r = c.say("severe stomach pain")
    assert r["band"] == "orange" and r["end_session"]
    assert r["escalation"]["reason"] == "no_urgent_slot"
    assert any("on-call doctor to call you back" in x for x in r["replies"])


def test_patient_declines_slots_gets_callback(chat_app):
    c = Conversation(chat_app(ss(("fever", 6, 48), ("cough", 4, 48))), phone="01200000003", language="en")
    c.say("fever and cough")
    r = c.say("no, none of these work")
    assert r["end_session"] and r["appointment"] is None
    assert any("reception team will call you on 01200000003" in x for x in r["replies"])


def test_handoff_with_known_phone_queues_callback(chat_app):
    c = Conversation(chat_app(), phone="01200000003", language="en")
    r = c.say("I want to talk to a human")
    assert r["escalation"]["reason"] == "handoff_human" and r["escalation"]["status"] == "queued"
    assert any("call you back on 01200000003 within about 15 minutes" in x for x in r["replies"])
