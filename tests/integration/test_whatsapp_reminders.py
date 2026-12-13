"""WhatsApp appointment reminders: opt-in after booking, a template before the visit, Confirm / Cancel."""
import json
import re
from datetime import datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from apps.agents.shared.calendar import MockCalendar
from apps.agents.shared.config import get_settings
from apps.channels import reminders as rem
from apps.channels import whatsapp as wa
from apps.channels.conversations import Conversations
from apps.channels.registry import describe
from apps.storage.db import appointments as appointments_table
from tests.conftest import CAIRO
from tests.integration.test_whatsapp import (
    AHMED,
    FEVER,
    PNID,
    SECRET,
    TOKEN,
    FakeCloudApi,
    message,
    payload,
    session,
)

OTHER = "201000000002"
EVENING = datetime(2026, 6, 14, 21, 0, tzinfo=CAIRO)   # clinics closed: the first slot is tomorrow 9:00


@pytest.fixture
def setup(make_orchestrator, store, calendar, clock, repo):
    """A WhatsApp channel with reminders 2 hours before, booking in the evening for the next morning."""
    clock.now = EVENING

    def _make(hours_before=2, enabled=True):
        orch = make_orchestrator(FEVER)
        api = FakeCloudApi()
        service = rem.ReminderService(calendar, api.send_template, template="appointment_reminder",
                                      languages={"ar": "ar", "en": "en"}, hours_before=hours_before,
                                      hospital_name="Test Hospital", audit=repo.audit)
        c = wa.WhatsAppChannel(Conversations(orch, store), api, phone_number_id=PNID, detector=orch.detector,
                               reminders=service if enabled else None)
        c.store, c.calendar, c.clock, c.service, c.audit = store, calendar, clock, service, repo.audit
        return c
    return _make


def tap(reply_id, title="x", sender=AHMED):
    return message(sender=sender, kind="interactive",
                   interactive={"type": "button_reply", "button_reply": {"id": reply_id, "title": title}})


def template_tap(payload_text, sender=AHMED):
    return message(sender=sender, kind="button", button={"text": "Cancel appointment", "payload": payload_text})


async def book(c, text="I have had a fever for two days", sender=AHMED) -> str:
    await c.handle_payload(payload(message(text, sender=sender)))
    await c.handle_payload(payload(tap("b0", "1", sender=sender)))
    st = session(c, sender)
    assert st.scheduling.status == "booked"
    return st.scheduling.appointment_id


def templates(c):
    return [p for p in c.api.sent if p["type"] == "template"]


# --------------------------------------------------------------------------- #
async def test_offer_after_booking_and_opt_in(setup):
    c = setup()
    appt_id = await book(c)
    offer = c.api.sent[-1]
    assert offer["type"] == "interactive"
    ids = [b["reply"]["id"] for b in offer["interactive"]["action"]["buttons"]]
    assert ids == [f"remind:yes:{appt_id}", f"remind:no:{appt_id}"]
    assert "2 hours" in offer["interactive"]["body"]["text"]
    await c.handle_payload(payload(tap(ids[0], "Remind me")))
    r = c.calendar.get_appointment(appt_id).reminder
    assert r["status"] == "scheduled" and r["to"] == AHMED and r["language"] == "en"
    assert c.api.texts()[-1] == rem.ON["en"].format(hours=2)
    assert c.audit.entries[-1].action == "reminder_opt_in"


async def test_reminder_is_sent_once_when_due(setup):
    c = setup()
    appt_id = await book(c)
    await c.handle_payload(payload(tap(f"remind:yes:{appt_id}")))
    appt = c.calendar.get_appointment(appt_id)
    assert await c.service.send_due() == {"sent": 0, "failed": 0, "missed": 0}     # not due yet
    c.clock.now = appt.slot.start - timedelta(hours=2) + timedelta(minutes=1)
    assert (await c.service.send_due())["sent"] == 1
    assert (await c.service.send_due())["sent"] == 0                               # not twice
    [t] = templates(c)
    assert t["to"] == AHMED and t["template"]["name"] == "appointment_reminder"
    assert t["template"]["language"] == {"code": "en"}
    body, confirm, change, cancel = t["template"]["components"]
    assert [c["index"] for c in (confirm, change, cancel)] == ["0", "1", "2"]
    assert change["parameters"][0]["payload"] == f"remind:change:{appt_id}"
    params = [p["text"] for p in body["parameters"]]
    assert params[0] == "Test Hospital" and params[2] == appt.slot.location and params[3] == appt_id
    assert params[1].startswith("Mon 15 Jun, 9:")
    assert confirm["parameters"][0]["payload"] == f"remind:confirm:{appt_id}"
    assert cancel["parameters"][0]["payload"] == f"remind:cancel:{appt_id}"
    assert appt.slot.doctor_name not in json.dumps(t, ensure_ascii=False)          # no doctor or specialty
    assert "general" not in json.dumps(t).lower()
    assert c.calendar.get_appointment(appt_id).reminder["status"] == "sent"


async def test_arabic_reminder_uses_the_arabic_template(setup):
    c = setup()
    appt_id = await book(c, "عندي سخونية من يومين")
    await c.handle_payload(payload(tap(f"remind:yes:{appt_id}")))
    assert c.api.texts()[-1] == rem.ON["ar"].format(hours=2)
    c.clock.now = c.calendar.get_appointment(appt_id).slot.start - timedelta(minutes=90)
    await c.service.send_due()
    [t] = templates(c)
    assert t["template"]["language"] == {"code": "ar"}
    assert "الساعة" in t["template"]["components"][0]["parameters"][1]["text"]


async def test_no_reminder_without_opt_in(setup):
    c = setup()
    appt_id = await book(c)
    c.clock.now = c.calendar.get_appointment(appt_id).slot.start - timedelta(minutes=30)
    await c.service.send_due()
    assert templates(c) == []


async def test_no_thanks_is_remembered(setup):
    c = setup()
    appt_id = await book(c)
    await c.handle_payload(payload(tap(f"remind:no:{appt_id}")))
    assert c.calendar.get_appointment(appt_id).reminder["status"] == "off"
    assert c.api.texts()[-1] == rem.OFF["en"]
    c.clock.now = c.calendar.get_appointment(appt_id).slot.start - timedelta(minutes=30)
    await c.service.send_due()
    assert templates(c) == []


async def test_confirm_from_the_reminder(setup):
    c = setup()
    appt_id = await book(c)
    await c.handle_payload(payload(tap(f"remind:yes:{appt_id}")))
    await c.handle_payload(payload(template_tap(f"remind:confirm:{appt_id}")))
    assert c.api.texts()[-1].startswith("Thank you, see you on Mon 15 Jun")
    assert c.calendar.get_appointment(appt_id).reminder["reply"] == "confirmed"
    assert c.calendar.get_appointment(appt_id).status == "booked"


async def test_cancel_from_the_reminder_frees_the_slot(setup):
    c = setup()
    appt_id = await book(c)
    await c.handle_payload(payload(tap(f"remind:yes:{appt_id}")))
    appt = c.calendar.get_appointment(appt_id)
    await c.handle_payload(payload(template_tap(f"remind:cancel:{appt_id}")))
    assert appt.status == "cancelled" and appt.reminder["reply"] == "cancelled"
    assert appt_id in c.api.texts()[-1]
    free = c.calendar.find_slots(appt.slot.specialty, appt.slot.start, appt.slot.start, limit=50)
    assert appt.slot.slot_id in {s.slot_id for s in free}
    assert any(e.action == "appointment_cancelled" for e in c.audit.entries)
    await c.handle_payload(payload(template_tap(f"remind:cancel:{appt_id}")))       # again
    assert c.api.texts()[-1] == rem.INACTIVE["en"]


async def test_cancelled_appointment_gets_no_reminder(setup):
    c = setup()
    appt_id = await book(c)
    await c.handle_payload(payload(tap(f"remind:yes:{appt_id}")))
    c.calendar.cancel_slot(appt_id)
    c.clock.now = c.calendar.get_appointment(appt_id).slot.start - timedelta(minutes=30)
    await c.service.send_due()
    assert templates(c) == []


async def test_another_number_cannot_act_on_the_reminder(setup):
    c = setup()
    appt_id = await book(c)
    await c.handle_payload(payload(tap(f"remind:yes:{appt_id}")))
    await c.handle_payload(payload(template_tap(f"remind:cancel:{appt_id}", sender=OTHER)))
    assert c.calendar.get_appointment(appt_id).status == "booked"
    assert c.api.texts(OTHER)[-1] in (rem.INACTIVE["en"], rem.INACTIVE["ar"])


async def test_opt_in_only_for_the_appointment_booked_in_this_chat(setup):
    c = setup()
    appt_id = await book(c)
    await c.handle_payload(payload(tap(f"remind:yes:{appt_id}", sender=OTHER)))   # forged by someone else
    assert c.calendar.get_appointment(appt_id).reminder is None
    await c.handle_payload(payload(tap("remind:yes:A99999")))                        # not this chat's booking
    assert c.api.texts()[-1] == rem.INACTIVE["en"]


async def test_no_offer_when_the_appointment_is_too_soon(setup):
    c = setup(hours_before=24)                                   # 9:00 tomorrow is 12 hours away
    await book(c)
    assert all("reminder" not in t.lower() for t in c.api.texts())


async def test_no_offer_when_reminders_are_off(setup):
    c = setup(enabled=False)
    appt_id = await book(c)
    assert all(not p.get("interactive", {}).get("action", {}).get("buttons", [{}])[0].get("reply", {})
               .get("id", "").startswith("remind:") for p in c.api.sent)
    await c.handle_payload(payload(template_tap(f"remind:cancel:{appt_id}")))
    assert c.calendar.get_appointment(appt_id).status == "booked"


async def test_failed_sends_are_retried_then_given_up(setup):
    c = setup()
    appt_id = await book(c)
    await c.handle_payload(payload(tap(f"remind:yes:{appt_id}")))

    async def refused(*a):
        raise wa.WhatsAppError("send: HTTP 400 132001 Template name does not exist in the translation")
    c.service.send_template = refused
    c.clock.now = c.calendar.get_appointment(appt_id).slot.start - timedelta(minutes=90)
    for expected in ("scheduled", "scheduled", "failed"):
        await c.service.send_due()
        assert c.calendar.get_appointment(appt_id).reminder["status"] == expected
    assert c.calendar.get_appointment(appt_id).reminder["attempts"] == 3


async def test_missed_when_the_server_was_down(setup):
    c = setup()
    appt_id = await book(c)
    await c.handle_payload(payload(tap(f"remind:yes:{appt_id}")))
    c.clock.now = c.calendar.get_appointment(appt_id).slot.start + timedelta(minutes=5)
    assert (await c.service.send_due())["missed"] == 1
    assert c.calendar.get_appointment(appt_id).reminder["status"] == "missed" and templates(c) == []


async def test_the_choice_survives_a_restart(setup, tmp_path):
    from apps.storage.crypto import FieldCipher, new_key_spec
    from apps.storage.db import Database

    db = Database(f"sqlite:///{tmp_path / 'r.db'}", FieldCipher(new_key_spec()))
    c = setup()
    cal = MockCalendar.from_file(clock=c.clock, persist=db.save_appointment)
    [slot] = cal.find_slots("general_practice", EVENING, EVENING + timedelta(days=1), limit=1)
    appt = cal.book_slot("P0001", slot.slot_id)
    cal.set_reminder(appt.appointment_id, {"channel": "whatsapp", "to": AHMED, "language": "ar",
                                           "status": "scheduled"})
    again = MockCalendar.from_file(clock=c.clock, appointments=db.load_appointments())
    assert again.get_appointment(appt.appointment_id).reminder["to"] == AHMED
    with db.engine.connect() as conn:                 # the WhatsApp number is in the encrypted part only
        rows = [dict(r._mapping) for r in conn.execute(select(appointments_table)).all()]
    assert AHMED not in json.dumps(rows, default=str)


# --------------------------------------------------------------------------- #
# The template file and what is sent must agree
def test_template_file_matches_what_is_sent():
    t = rem.load_template()
    assert t["category"] == "UTILITY"
    for lang, spec in t["languages"].items():
        placeholders = sorted(set(re.findall(r"\{\{(\d+)\}\}", spec["body"])))
        assert placeholders == ["1", "2", "3", "4"] and len(spec["example"]) == 4, lang
        assert len(spec["body"]) <= 1024 and len(spec["buttons"]) == 3     # confirm, change, cancel
        assert all(len(b) <= 25 for b in spec["buttons"])           # Meta's quick-reply limit
    defs = rem.meta_definitions(t, {"ar": "ar", "en": "en"})
    assert [d["language"] for d in defs] == ["ar", "en"]
    assert defs[0]["components"][1]["buttons"][1] == {"type": "QUICK_REPLY", "text": "تغيير الميعاد"}
    assert defs[0]["components"][1]["buttons"][2] == {"type": "QUICK_REPLY", "text": "إلغاء الميعاد"}


def test_payload_parsing():
    assert rem.parse_payload("remind:cancel:A00001") == ("cancel", "A00001")
    assert rem.parse_payload("remind:change:A00001") == ("change", "A00001")
    assert rem.parse_payload("remind:move:A00001:2") == ("move", "A00001", 2)
    for bad in ("", "remind:drop:A1", "remind:cancel:", "other:yes:A1", "remind:yes:A1:x",
                "remind:move:A1", "remind:move:A1:4", "remind:move::1", "remind:change:A1:1"):
        assert rem.parse_payload(bad) is None


async def test_api_sends_a_template():
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"messages": [{"id": "wamid.t"}]})
    api = wa.WhatsAppApi(TOKEN, PNID, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await api.send_template(AHMED, "appointment_reminder", "ar", [{"type": "body", "parameters": []}])
    assert seen[0]["type"] == "template" and seen[0]["template"]["language"] == {"code": "ar"}
    assert seen[0]["messaging_product"] == "whatsapp"


def test_script_show_needs_no_credentials(capsys):
    from scripts import whatsapp_templates
    assert whatsapp_templates.main(["show"]) == 0
    defs = json.loads(capsys.readouterr().out)
    assert {d["language"] for d in defs} == {"ar", "en"}


def test_script_refuses_without_credentials(monkeypatch, capsys):
    from scripts import whatsapp_templates
    monkeypatch.setattr(get_settings(), "whatsapp_business_account_id", "")
    assert whatsapp_templates.main(["status"]) == 1
    assert "WHATSAPP_BUSINESS_ACCOUNT_ID" in capsys.readouterr().out


def test_channels_endpoint_shows_reminders(monkeypatch):
    s = get_settings()
    for name, value in (("whatsapp_access_token", TOKEN), ("whatsapp_phone_number_id", PNID),
                        ("whatsapp_app_secret", SECRET), ("whatsapp_verify_token", "v")):
        monkeypatch.setattr(s, name, value)
    entry = next(c for c in describe(s)["channels"] if c["name"] == "whatsapp")
    assert entry["reminders"] is None
    monkeypatch.setattr(s, "whatsapp_reminders", True)
    entry = next(c for c in describe(s)["channels"] if c["name"] == "whatsapp")
    assert entry["reminders"] == {"template": "appointment_reminder", "hours_before": 24}
