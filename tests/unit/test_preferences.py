"""Reading what a patient asks for when moving an appointment (apps/channels/preferences.py)."""
from datetime import date, time

import pytest

from apps.agents.shared.calendar import MockCalendar
from apps.channels.preferences import Wish, describe, format_time, parse_wish

SUN = date(2026, 6, 14)
TUE = date(2026, 6, 16)
DOCTORS = [{"doctor_id": "D001", "name": "Dr. Hany Fawzy", "name_ar": "د. هاني فوزي"},
           {"doctor_id": "D002", "name": "Dr. Rania Selim", "name_ar": "د. رانيا سليم"}]


@pytest.mark.parametrize("text, want", [
    ("Tuesday", Wish(day=TUE)),
    ("after 5 pm", Wish(after=time(17))),
    ("after 5", Wish(after=time(17))),                          # clinic hours: 5 means 5 pm
    ("after 9 am", Wish(after=time(9))),
    ("before 12", Wish(before=time(12))),
    ("at 10:30", Wish(after=time(10, 30), before=time(11, 30))),
    ("4 م", Wish(after=time(16), before=time(17))),
    ("الساعة 10 الصبح", Wish(after=time(10), before=time(11))),
    ("morning", Wish(after=time(0), before=time(12), part="morning")),
    ("بعد الضهر", Wish(after=time(12), before=time(17), part="afternoon")),
    ("بالليل", Wish(after=time(17), before=time.max, part="evening")),
    ("tomorrow morning", Wish(day=date(2026, 6, 15), after=time(0), before=time(12), part="morning")),
    ("morning after 10", Wish(after=time(10), before=time(12))),
    ("بعد بكرة بالليل", Wish(day=TUE, after=time(17), before=time.max, part="evening")),
    ("Tuesday after 5 pm with Dr. Hany", Wish(day=TUE, after=time(17), doctor_id="D001")),
    ("التلات بعد 5 مع دكتور هاني", Wish(day=TUE, after=time(17), doctor_id="D001")),
    ("دكتورة رانيا يوم الخميس", Wish(day=date(2026, 6, 18), doctor_id="D002")),
    ("Dr. Hany Fawzy", Wish(doctor_id="D001")),
    ("هانى", Wish(doctor_id="D001")),                            # ى and ي are the same letter here
    ("rania please", Wish(doctor_id="D002")),
    ("with dr smith", Wish(doctor_name="smith")),
    ("16/6 after 6pm", Wish(day=date(2026, 6, 16), after=time(18))),
])
def test_wishes(text, want):
    assert parse_wish(text, SUN, DOCTORS) == want


@pytest.mark.parametrize("text", [
    "", "1", "5", "yes", "cancel", "I have had pain since Tuesday", "after", "dr", "after 25", "31/2",
    "tuesday or whenever", "my son has a fever",
])
def test_not_wishes(text):
    assert parse_wish(text, SUN, DOCTORS) is None


def test_describe_both_languages():
    w = parse_wish("Tuesday after 5 pm", SUN, DOCTORS)
    assert describe(w, "en", "Dr. Hany Fawzy") == "on Tue 16 Jun after 5 PM with Dr. Hany Fawzy"
    assert describe(w, "ar", "د. هاني فوزي") == "يوم الثلاثاء 16/6 بعد 5 م مع د. هاني فوزي"
    assert describe(parse_wish("بعد الضهر", SUN), "en") == "in the afternoon"
    assert describe(parse_wish("at 10:30", SUN), "en") == "between 10:30 AM and 11:30 AM"
    assert format_time(time(12), "en") == "12 PM" and format_time(time(9, 5), "ar") == "9:05 ص"


def test_calendar_filters_by_doctor_and_lists_doctors(clock):
    from datetime import timedelta
    cal = MockCalendar.from_file(clock=clock)
    assert [d["doctor_id"] for d in cal.list_doctors("general_practice")] == ["D001", "D002"]
    now = clock()
    slots = cal.find_slots("general_practice", now, now + timedelta(days=3), limit=10, doctor_id="D002")
    assert slots and {s.doctor_id for s in slots} == {"D002"}
