"""Changing the time from a reminder: by SMS ("CHANGE A00001", then "1"-"3") and on WhatsApp (buttons)."""
from datetime import timedelta

import pytest

from apps.channels import reminders as rem
from apps.channels.conversations import Conversations
from apps.channels.twilio_sms import SmsChannel
from tests.integration.test_sms_reminders import book, converse
from tests.integration.test_sms_reminders import setup as setup  # noqa: F401  (fixture)
from tests.integration.test_whatsapp import AHMED as WA_AHMED
from tests.integration.test_whatsapp import payload
from tests.integration.test_whatsapp_reminders import OTHER, tap, template_tap
from tests.integration.test_whatsapp_reminders import book as wa_book
from tests.integration.test_whatsapp_reminders import setup as wa_setup  # noqa: F401  (fixture)

ME, SOMEONE = "+201000000001", "+201100000002"


@pytest.fixture
async def sms(setup, store):  # noqa: F811
    """Ahmed booked Monday 9:00 on the web chat (Sunday evening) and asked for an SMS reminder."""
    orch = setup()
    state, _ = await book(orch)
    await converse(orch, state, "yes")
    channel = SmsChannel(Conversations(orch, store), reminders=orch.service)
    channel.service, channel.cal, channel.audit, channel.store = orch.service, orch.service.calendar, orch.audit, store
    return channel, state.scheduling.appointment_id


def held_by(cal, appt_id):
    return {k for k, (h, _) in cal._holds.items() if h == f"reschedule:{appt_id}"}


# --------------------------------------------------------------------------- #
# SMS
# --------------------------------------------------------------------------- #
async def test_change_lists_held_times_and_keeps_the_booking(sms):
    ch, appt_id = sms
    twiml = await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM1")
    assert f"Other times for appointment {appt_id}" in twiml and "1. Mon 15 Jun" in twiml and "3. " in twiml
    assert "Reply 1, 2 or 3 within 30 minutes" in twiml
    appt = ch.cal.get_appointment(appt_id)
    assert appt.status == "booked"                                  # nothing moves until a choice
    options = appt.reminder["reschedule"]["options"]
    assert len(options) == 3 and appt.slot.slot_id not in options
    assert all(ch.cal.get_slot(s).start != appt.slot.start for s in options)     # a real change of time
    assert held_by(ch.cal, appt_id) == set(options)
    assert all(ch.cal.get_slot(s).specialty == appt.slot.specialty for s in options)
    assert ch.store.get("sms-SM1") is None                          # not a conversation


async def test_choosing_moves_the_booking_and_the_reminder(sms):
    ch, appt_id = sms
    await ch.handle_inbound(ME, f"change {appt_id}", "SM1")
    chosen = ch.cal.get_appointment(appt_id).reminder["reschedule"]["options"][1]
    twiml = await ch.handle_inbound(ME, "2", "SM2")
    assert "Done. Your appointment is now" in twiml and f"{appt_id} is cancelled" in twiml
    old = ch.cal.get_appointment(appt_id)
    new = ch.cal.get_appointment(old.reminder["moved_to"])
    assert old.status == "cancelled" and old.reminder["reply"] == "rescheduled" and "reschedule" not in old.reminder
    assert new.status == "booked" and new.slot.slot_id == chosen and new.patient_id == old.patient_id
    assert new.appointment_id in twiml
    assert new.reminder["status"] == "scheduled" and new.reminder["to"] == "01000000001"
    assert new.reminder["moved_from"] == appt_id
    assert not held_by(ch.cal, appt_id)                             # the other two times are free again
    assert old.slot.slot_id not in ch.cal._booked_slots
    assert ch.audit.entries[-1].action == "appointment_rescheduled"
    # the reminder now comes for the new time, and answers to it work
    ch.cal.clock.now = new.slot.start - timedelta(hours=1)
    assert (await ch.service.send_due())["sent"] == 1
    assert new.appointment_id in ch.service.sms_sender.messages[-1]["body"]
    assert "is cancelled" in await ch.handle_inbound(ME, f"CANCEL {new.appointment_id}", "SM3")


async def test_arabic_words_and_digits(sms):
    ch, appt_id = sms
    twiml = await ch.handle_inbound(ME, f"تغيير {appt_id}", "SM1")
    assert "Other times" in twiml                                   # the reminder's language (English)
    twiml = await ch.handle_inbound(ME, "٣", "SM2")
    assert "Done." in twiml and ch.cal.get_appointment(appt_id).status == "cancelled"


async def test_another_phone_can_neither_ask_nor_choose(sms):
    ch, appt_id = sms
    assert "no longer active" in await ch.handle_inbound(SOMEONE, f"CHANGE {appt_id}", "SM1")
    await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM2")
    await ch.handle_inbound(SOMEONE, "1", "SM3")                    # goes to a conversation of their own
    assert ch.store.get("sms-SM3") is not None
    assert ch.cal.get_appointment(appt_id).status == "booked"


async def test_a_digit_in_an_open_conversation_answers_the_conversation(sms):
    ch, appt_id = sms
    await ch.handle_inbound(ME, "I have a headache", "SM1")
    state = ch.store.get("sms-SM1")
    state.end_session, state.pending_question = False, "slot"      # an SMS conversation is asking for a number
    ch.store.save(state)
    await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM2")         # commands still work
    await ch.handle_inbound(ME, "1", "SM3")
    assert ch.cal.get_appointment(appt_id).status == "booked"       # "1" went to the conversation


async def test_a_digit_without_an_offer_is_a_normal_message(sms):
    ch, appt_id = sms
    await ch.handle_inbound(ME, "1", "SM1")
    assert ch.store.get("sms-SM1") is not None
    assert ch.cal.get_appointment(appt_id).status == "booked"


async def test_late_choice_is_told_the_times_lapsed(sms):
    ch, appt_id = sms
    await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM1")
    ch.cal.clock.now += timedelta(minutes=31)
    twiml = await ch.handle_inbound(ME, "1", "SM2")
    assert f"no longer held. Reply CHANGE {appt_id}" in twiml
    assert ch.cal.get_appointment(appt_id).status == "booked"


async def test_time_taken_meanwhile(sms):
    ch, appt_id = sms
    await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM1")
    first = ch.cal.get_appointment(appt_id).reminder["reschedule"]["options"][0]
    ch.cal._holds.clear()                                           # e.g. staff booked it by hand
    ch.cal.book_slot("P0003", first)
    twiml = await ch.handle_inbound(ME, "1", "SM2")
    assert "that time was just taken" in twiml
    appt = ch.cal.get_appointment(appt_id)
    assert appt.status == "booked" and "reschedule" not in appt.reminder


async def test_no_other_times(sms, monkeypatch):
    ch, appt_id = sms
    monkeypatch.setattr(ch.cal, "find_slots", lambda *a, **k: [])
    twiml = await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM1")
    assert "no other free times in the next 14 days" in twiml and "stays booked" in twiml
    assert "reschedule" not in ch.cal.get_appointment(appt_id).reminder


async def test_cancel_during_an_offer_frees_the_held_times(sms):
    ch, appt_id = sms
    await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM1")
    assert held_by(ch.cal, appt_id)
    assert "is cancelled" in await ch.handle_inbound(ME, f"CANCEL {appt_id}", "SM2")
    assert not held_by(ch.cal, appt_id)
    assert "reschedule" not in ch.cal.get_appointment(appt_id).reminder


async def test_moved_close_to_the_visit_needs_no_second_reminder(sms):
    ch, appt_id = sms
    ch.cal.clock.now = ch.cal.get_appointment(appt_id).slot.start - timedelta(minutes=50)
    await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM1")
    await ch.handle_inbound(ME, "1", "SM2")
    new = ch.cal.get_appointment(ch.cal.get_appointment(appt_id).reminder["moved_to"])
    assert new.slot.start - ch.cal.clock() < timedelta(hours=2)
    assert new.reminder["status"] == "off"                           # the reply already said when


def test_parse_choice_and_change():
    assert rem.parse_sms_command("CHANGE a00001") == ("change", "A00001")
    assert rem.parse_sms_command("reschedule A00001") == ("change", "A00001")
    assert rem.parse_sms_command("تغيير A00001") == ("change", "A00001")
    assert [rem.parse_sms_choice(t) for t in ("1", " 2 ", "3.", "٢", "4", "12", "1 please", "")] == \
        [1, 2, 3, 2, None, None, None, None]


# --------------------------------------------------------------------------- #
# WhatsApp: "Change time" on the template, then a numbered button
# --------------------------------------------------------------------------- #
async def wa_opted_in(c):
    appt_id = await wa_book(c)
    await c.handle_payload(payload(tap(f"remind:yes:{appt_id}")))
    return appt_id


async def test_whatsapp_change_time_buttons(wa_setup):  # noqa: F811
    c = wa_setup()
    appt_id = await wa_opted_in(c)
    await c.handle_payload(payload(template_tap(f"remind:change:{appt_id}")))
    offer = c.api.sent[-1]
    assert offer["type"] == "interactive"
    assert "Tap the number you want within 30 minutes" in offer["interactive"]["body"]["text"]
    ids = [b["reply"]["id"] for b in offer["interactive"]["action"]["buttons"]]
    assert ids == [f"remind:move:{appt_id}:{i}" for i in (1, 2, 3)]
    await c.handle_payload(payload(tap(ids[2], "3")))
    assert c.api.texts()[-1].startswith("Done. Your appointment is now")
    old = c.calendar.get_appointment(appt_id)
    new = c.calendar.get_appointment(old.reminder["moved_to"])
    assert old.status == "cancelled" and new.status == "booked"
    assert new.reminder["channel"] == "whatsapp" and new.reminder["to"] == WA_AHMED
    assert c.audit.entries[-1].action == "appointment_rescheduled"


async def test_whatsapp_move_from_another_number_or_late(wa_setup):  # noqa: F811
    c = wa_setup()
    appt_id = await wa_opted_in(c)
    await c.handle_payload(payload(template_tap(f"remind:change:{appt_id}")))
    await c.handle_payload(payload(tap(f"remind:move:{appt_id}:1", "1", sender=OTHER)))
    assert "no longer active" in c.api.texts(OTHER)[-1]
    c.clock.now += timedelta(minutes=31)
    await c.handle_payload(payload(tap(f"remind:move:{appt_id}:1", "1")))
    assert "Tap Change time on the reminder" in c.api.texts()[-1]
    assert c.calendar.get_appointment(appt_id).status == "booked"


# --------------------------------------------------------------------------- #
# Picking a day (Sunday 14 June, 21:00; general practice is closed on Fridays)
# --------------------------------------------------------------------------- #
def offered(ch, appt_id):
    return [ch.cal.get_slot(s) for s in ch.cal.get_appointment(appt_id).reminder["reschedule"]["options"]]


async def test_sms_day_after_the_offer(sms):
    ch, appt_id = sms
    await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM1")
    twiml = await ch.handle_inbound(ME, "Wednesday", "SM2")
    assert f"Free times on Wed 17 Jun for appointment {appt_id}" in twiml and "1. Wed 17 Jun" in twiml
    slots = offered(ch, appt_id)
    assert len(slots) == 3 and all(s.start.date().isoformat() == "2026-06-17" for s in slots)
    assert held_by(ch.cal, appt_id) == {s.slot_id for s in slots}  # the earlier three are released
    assert "Done. Your appointment is now Wed 17 Jun" in await ch.handle_inbound(ME, "1", "SM3")
    new = ch.cal.get_appointment(ch.cal.get_appointment(appt_id).reminder["moved_to"])
    assert new.slot.slot_id == slots[0].slot_id


async def test_sms_change_and_day_in_one_message(sms):
    ch, appt_id = sms
    twiml = await ch.handle_inbound(ME, f"تغيير {appt_id} يوم التلات", "SM1")
    assert "Free times on Tue 16 Jun" in twiml                     # the reminder's language (English)
    assert all(s.start.date().isoformat() == "2026-06-16" for s in offered(ch, appt_id))
    twiml = await ch.handle_inbound(ME, "١٨/٦", "SM2")             # Thursday, as a date in Arabic digits
    assert "Free times on Thu 18 Jun" in twiml


async def test_closed_day_keeps_the_earlier_offer(sms):
    ch, appt_id = sms
    await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM1")
    before = offered(ch, appt_id)
    twiml = await ch.handle_inbound(ME, "friday", "SM2")
    assert "no free times on Fri 19 Jun" in twiml and "stays booked" in twiml and "Reply another day" in twiml
    assert offered(ch, appt_id) == before
    assert "Done." in await ch.handle_inbound(ME, "2", "SM3")       # the earlier list still works
    moved = ch.cal.get_appointment(ch.cal.get_appointment(appt_id).reminder["moved_to"])
    assert moved.slot.slot_id == before[1].slot_id


async def test_today_with_no_time_left(sms):
    ch, appt_id = sms
    twiml = await ch.handle_inbound(ME, f"CHANGE {appt_id} today", "SM1")   # 21:00: clinics closed
    assert "no free times on Sun 14 Jun" in twiml


async def test_day_too_far_or_unreadable(sms):
    ch, appt_id = sms
    twiml = await ch.handle_inbound(ME, f"CHANGE {appt_id} 30/6", "SM1")
    assert "Please choose a day from today to Sun 28 Jun" in twiml
    twiml = await ch.handle_inbound(ME, f"CHANGE {appt_id} when you can", "SM2")
    assert "couldn't read the day" in twiml
    assert ch.cal.get_appointment(appt_id).status == "booked"


async def test_a_day_without_an_offer_or_in_a_conversation_is_a_normal_message(sms):
    ch, appt_id = sms
    await ch.handle_inbound(ME, "tomorrow", "SM1")                   # nothing offered: a conversation
    assert ch.store.get("sms-SM1") is not None
    await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM2")
    before = offered(ch, appt_id)
    state = ch.store.get("sms-SM1")
    state.end_session, state.pending_question = False, "triage"
    ch.store.save(state)
    await ch.handle_inbound(ME, "Tuesday", "SM3")                    # answers the open conversation
    assert offered(ch, appt_id) == before
    await ch.handle_inbound(SOMEONE, "Tuesday", "SM4")               # another number: its own conversation
    assert ch.store.get("sms-SM4") is not None


async def test_whatsapp_typed_day(wa_setup):  # noqa: F811
    c = wa_setup()
    appt_id = await wa_opted_in(c)
    await c.handle_payload(payload(template_tap(f"remind:change:{appt_id}")))
    assert "or type another day" in c.api.texts()[-1]
    from tests.integration.test_whatsapp import message
    await c.handle_payload(payload(message("Thursday")))
    offer = c.api.sent[-1]
    assert offer["type"] == "interactive"
    assert offer["interactive"]["body"]["text"].startswith(f"Free times on Thu 18 Jun for appointment {appt_id}")
    ids = [b["reply"]["id"] for b in offer["interactive"]["action"]["buttons"]]
    await c.handle_payload(payload(tap(ids[0], "1")))
    assert c.api.texts()[-1].startswith("Done. Your appointment is now Thu 18 Jun")
    await c.handle_payload(payload(message("friday")))               # offer used up: a normal message
    assert "no free times" not in c.api.texts()[-1]


def test_parse_day():
    from datetime import date
    sun = date(2026, 6, 14)
    cases = {"Tuesday": date(2026, 6, 16), "on tue": date(2026, 6, 16), "next Tuesday": date(2026, 6, 16),
             "التلات": date(2026, 6, 16), "يوم الأربعاء الجاي": date(2026, 6, 17), "sunday": sun,
             "tomorrow": date(2026, 6, 15), "بكرة": date(2026, 6, 15), "بعد بكرة": date(2026, 6, 16),
             "النهارده": sun, "17/6": date(2026, 6, 17), "١٧/٦": date(2026, 6, 17), "17-06-2026": date(2026, 6, 17),
             "3/1": date(2027, 1, 3)}
    for text, want in cases.items():
        assert rem.parse_day(text, sun) == want, text
    for text in ("", "1", "31/2", "I have a cough", "cancel A00001", "maybe"):
        assert rem.parse_day(text, sun) is None, text
    assert rem.format_day(date(2026, 6, 16), "en") == "Tue 16 Jun"
    assert rem.format_day(date(2026, 6, 16), "ar") == "الثلاثاء 16/6"
    assert rem.parse_change_day("CHANGE a00001 next Tuesday") == ("A00001", "next Tuesday")
    assert rem.parse_change_day("CHANGE A00001") is None


# --------------------------------------------------------------------------- #
# A time of day and/or a doctor. General practice: Dr. Hany Fawzy 9:00-15:00 Sun-Thu,
# Dr. Rania Selim 12:00-20:00 Sun-Thu and 10:00-14:00 on Saturday.
# --------------------------------------------------------------------------- #
async def ask(ch, appt_id, *texts):
    await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM0")
    out = None
    for i, t in enumerate(texts, 1):
        out = await ch.handle_inbound(ME, t, f"SMw{i}")
    return out


async def test_after_a_time(sms):
    ch, appt_id = sms
    twiml = await ask(ch, appt_id, "after 5 pm")
    assert f"Free times after 5 PM for appointment {appt_id}" in twiml
    slots = offered(ch, appt_id)
    assert len(slots) == 3 and all(s.start.hour >= 17 for s in slots)
    assert "Dr. Rania Selim" in twiml                                # the options name the doctor


async def test_before_a_time_excludes_that_hour(sms):
    ch, appt_id = sms
    await ask(ch, appt_id, "before 10")
    slots = offered(ch, appt_id)
    assert slots and all(s.start.hour < 10 for s in slots)
    assert ch.cal.get_appointment(appt_id).slot.start not in {s.start for s in slots}


async def test_day_and_part_of_day(sms):
    ch, appt_id = sms
    twiml = await ask(ch, appt_id, "Tuesday morning")
    assert "Free times on Tue 16 Jun in the morning" in twiml
    assert all(s.start.date().isoformat() == "2026-06-16" and s.start.hour < 12 for s in offered(ch, appt_id))


async def test_a_doctor(sms):
    ch, appt_id = sms
    twiml = await ask(ch, appt_id, "Dr Rania")
    assert "Free times with Dr. Rania Selim" in twiml
    assert {s.doctor_id for s in offered(ch, appt_id)} == {"D002"}
    assert "Done." in await ch.handle_inbound(ME, "1", "SMx")
    moved = ch.cal.get_appointment(ch.cal.get_appointment(appt_id).reminder["moved_to"])
    assert moved.slot.doctor_id == "D002"


async def test_arabic_day_time_and_doctor_together(sms):
    ch, appt_id = sms
    twiml = await ask(ch, appt_id, "التلات بعد 5 مع دكتورة رانيا")
    assert "Free times on Tue 16 Jun after 5 PM with Dr. Rania Selim" in twiml   # the reminder is English
    slots = offered(ch, appt_id)
    assert slots and all(s.start.date().isoformat() == "2026-06-16" and s.start.hour >= 17
                         and s.doctor_id == "D002" for s in slots)


async def test_everything_in_one_change_message(sms):
    ch, appt_id = sms
    twiml = await ch.handle_inbound(ME, f"CHANGE {appt_id} Dr Hany after 2", "SM1")
    assert "Free times after 2 PM with Dr. Hany Fawzy" in twiml
    assert all(s.doctor_id == "D001" and s.start.hour >= 14 for s in offered(ch, appt_id))


async def test_a_doctor_from_another_clinic(sms):
    ch, appt_id = sms
    await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM1")
    before = offered(ch, appt_id)
    twiml = await ch.handle_inbound(ME, "with dr smith", "SM2")
    assert "Dr. Smith does not work in this clinic" in twiml
    assert "Dr. Hany Fawzy / Dr. Rania Selim" in twiml and "stays booked" in twiml
    assert offered(ch, appt_id) == before


async def test_no_time_matching(sms):
    ch, appt_id = sms
    await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM1")
    before = offered(ch, appt_id)
    twiml = await ch.handle_inbound(ME, "after 9 pm", "SM2")           # every clinic is closed by then
    assert "no free times after 9 PM in the next 14 days" in twiml
    twiml = await ch.handle_inbound(ME, "Saturday morning Dr Hany", "SM3")   # he does not work Saturdays
    assert "no free times on Sat 20 Jun in the morning with Dr. Hany Fawzy" in twiml
    assert "in the next 14 days" not in twiml
    assert offered(ch, appt_id) == before


async def test_a_sentence_is_not_a_wish(sms):
    ch, appt_id = sms
    await ch.handle_inbound(ME, f"CHANGE {appt_id}", "SM1")
    before = offered(ch, appt_id)
    await ch.handle_inbound(ME, "I have had pain since Tuesday", "SM2")
    assert ch.store.get("sms-SM2") is not None                      # a conversation, not a new offer
    assert offered(ch, appt_id) == before


async def test_whatsapp_typed_time_of_day(wa_setup):  # noqa: F811
    c = wa_setup()
    appt_id = await wa_opted_in(c)
    await c.handle_payload(payload(template_tap(f"remind:change:{appt_id}")))
    from tests.integration.test_whatsapp import message
    await c.handle_payload(payload(message("evening with Dr Rania")))
    body = c.api.sent[-1]["interactive"]["body"]["text"]
    assert body.startswith(f"Free times in the evening with Dr. Rania Selim for appointment {appt_id}")
    opts = c.calendar.get_appointment(appt_id).reminder["reschedule"]["options"]
    assert all(c.calendar.get_slot(s).start.hour >= 17 and s.startswith("D002") for s in opts)
