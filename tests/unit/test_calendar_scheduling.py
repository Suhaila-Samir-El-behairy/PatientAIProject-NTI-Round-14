from datetime import datetime, timedelta

import pytest

from apps.agents.scheduling import SchedulingAgent
from apps.agents.shared.calendar import SlotUnavailableError
from apps.agents.shared.parsing import parse_choice
from apps.agents.shared.schemas import PatientRef, SessionState, TriageOutput
from tests.conftest import CAIRO


def _state(action="schedule_routine", band="yellow", score=0.35, specialty="general_practice",
           pid="P0002") -> SessionState:
    triage = TriageOutput(risk_score=score, band=band, next_action=action, explanation_ar=".",
                          explanation_en=".", cited_chunks=["KB-001"], suggested_specialty=specialty)
    return SessionState(session_id="s", channel="chat", patient=PatientRef(patient_id=pid), triage=triage)


# -- calendar --------------------------------------------------------------- #
def test_slots_follow_clinic_hours(calendar, clock):
    slots = calendar.find_slots("general_practice", clock(), clock() + timedelta(days=7), limit=500)
    assert slots
    for s in slots:
        assert s.start.tzinfo == CAIRO
        assert s.start.weekday() != 4                     # Friday closed
        assert 9 <= s.start.hour < 20 and (s.end - s.start) == timedelta(minutes=20)


def test_options_are_distinct_times(calendar, clock):
    slots = calendar.find_slots("general_practice", clock(), clock() + timedelta(hours=72))
    assert len(slots) == 3 and len({s.start for s in slots}) == 3


def test_booking_is_idempotent_and_exclusive(calendar, clock):
    [slot] = calendar.find_slots("pediatrics", clock(), clock() + timedelta(days=1), limit=1)
    a1 = calendar.book_slot("P0001", slot.slot_id)
    assert calendar.book_slot("P0001", slot.slot_id).appointment_id == a1.appointment_id
    with pytest.raises(SlotUnavailableError):
        calendar.book_slot("P0002", slot.slot_id)
    assert slot.slot_id not in {s.slot_id for s in calendar.find_slots(
        "pediatrics", clock(), clock() + timedelta(days=1), limit=500)}
    assert calendar.cancel_slot(a1.appointment_id)
    assert calendar.book_slot("P0002", slot.slot_id).patient_id == "P0002"


def test_cannot_book_past_or_unknown_slot(calendar):
    with pytest.raises(SlotUnavailableError):
        calendar.book_slot("P0001", "D001-202606140900")   # 09:00 today, already past
    with pytest.raises(SlotUnavailableError):
        calendar.book_slot("P0001", "D001-202606141005")   # not a slot boundary


# -- scheduling agent ------------------------------------------------------- #
def test_yellow_window_72h(calendar, clock):
    out = SchedulingAgent(calendar).propose(_state())
    assert out.status == "options_proposed" and len(out.proposed_slots) == 3
    for s in out.proposed_slots:
        start = datetime.fromisoformat(s["start"])
        assert clock() + timedelta(minutes=30) <= start <= clock() + timedelta(hours=72)


def test_orange_same_day(calendar, clock):
    out = SchedulingAgent(calendar).propose(_state("schedule_urgent", "orange", 0.6, "internal_medicine"))
    first = datetime.fromisoformat(out.proposed_slots[0]["start"])
    assert first.date() == clock().date() and out.specialty == "internal_medicine"


def test_specialist_unavailable_falls_back_to_gp(calendar):
    # Dermatology only Mon/Thu afternoons: nothing within 24 h of Sunday 10:05.
    out = SchedulingAgent(calendar).propose(_state("schedule_urgent", "orange", 0.6, "dermatology"))
    assert out.status == "options_proposed" and out.specialty == "general_practice"
    assert "fallback" in out.reasoning


def test_orange_thursday_night_needs_escalation(calendar, clock):
    clock.now = datetime(2026, 6, 18, 21, 0, tzinfo=CAIRO)     # Thu 21:00, Friday closed
    out = SchedulingAgent(calendar).propose(_state("schedule_urgent", "orange", 0.6, "internal_medicine"))
    assert out.status == "needs_escalation"


def test_yellow_no_slot_is_no_availability(calendar, clock):
    clock.now = datetime(2026, 6, 18, 21, 0, tzinfo=CAIRO)
    out = SchedulingAgent(calendar, lead_minutes=30).propose(_state(specialty="urology"))
    # urology only Wednesdays; GP fallback has Saturday/Sunday slots -> still offered
    assert out.status == "options_proposed" and out.specialty == "general_practice"


def test_book_and_existing_appointment(calendar):
    agent = SchedulingAgent(calendar)
    state = _state()
    state.scheduling = agent.propose(state)
    booked = agent.book(state, 1)
    assert booked.status == "booked" and booked.slot_start.isoformat() == state.scheduling.proposed_slots[1]["start"]
    again = agent.propose(_state())
    assert again.status == "booked" and again.appointment_id == booked.appointment_id


def test_unidentified_patient_not_booked(calendar):
    assert SchedulingAgent(calendar).propose(_state(pid=None)).status == "no_availability"
    assert SchedulingAgent(calendar).propose(
        _state("schedule_urgent", "orange", 0.6, pid=None)).status == "needs_escalation"


# -- slot choice parsing ---------------------------------------------------- #
@pytest.mark.parametrize(("text", "n", "expected"), [
    ("2", 3, 1), ("٣", 3, 2), ("التاني", 3, 1), ("the first one please", 3, 0), ("اول واحد", 3, 0),
    ("لا مش مناسب", 3, "no"), ("no", 3, "no"), ("ايوه", 3, None), ("ايوه", 1, 0),
    ("1 or 2", 3, None), ("5", 3, None), ("10:20", 3, None),
])
def test_parse_choice(text, n, expected):
    assert parse_choice(text, n) == expected


# --------------------------------------------------------------------------- #
# Phase 5: holds, so concurrent patients get different options
# --------------------------------------------------------------------------- #
def _window(calendar):
    from datetime import timedelta
    now = calendar.clock()
    return now, now + timedelta(hours=72)


def test_held_slots_are_not_offered_to_others(calendar):
    start, end = _window(calendar)
    first = calendar.find_slots("general_practice", start, end, holder="s1")
    calendar.hold([s.slot_id for s in first], "s1")
    second = calendar.find_slots("general_practice", start, end, holder="s2")
    assert not {s.slot_id for s in first} & {s.slot_id for s in second}
    assert calendar.find_slots("general_practice", start, end, holder="s1") == first   # own holds visible


def test_held_slot_cannot_be_booked_by_another_session(calendar):
    import pytest as _pytest

    from apps.agents.shared.calendar import SlotUnavailableError
    start, end = _window(calendar)
    slot = calendar.find_slots("general_practice", start, end, holder="s1")[0]
    calendar.hold([slot.slot_id], "s1")
    with _pytest.raises(SlotUnavailableError):
        calendar.book_slot("P9", slot.slot_id, holder="s2")
    assert calendar.book_slot("P1", slot.slot_id, holder="s1").slot.slot_id == slot.slot_id


def test_holds_expire_and_release(calendar, clock):
    from datetime import timedelta
    start, end = _window(calendar)
    slots = calendar.find_slots("general_practice", start, end, holder="s1")
    calendar.hold([slots[0].slot_id], "s1", minutes=5)
    assert slots[0].slot_id not in {s.slot_id for s in calendar.find_slots("general_practice", start, end,
                                                                             holder="s2")}
    clock.now = clock.now + timedelta(minutes=6)            # hold expired
    assert slots[0].slot_id in {s.slot_id for s in calendar.find_slots("general_practice", start, end,
                                                                         holder="s2")}
    calendar.hold([slots[0].slot_id], "s1")
    calendar.release("s1")                                  # released explicitly
    assert slots[0].slot_id in {s.slot_id for s in calendar.find_slots("general_practice", start, end,
                                                                         holder="s2")}
