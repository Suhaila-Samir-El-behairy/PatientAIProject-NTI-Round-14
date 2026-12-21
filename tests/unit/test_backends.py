"""The calendar and pager interfaces: the built-in mocks meet them, and the agents work with
any other class that does (so a real hospital system can be plugged in without agent changes)."""
import inspect
from datetime import datetime, timedelta

from apps.agents.scheduling import SchedulingAgent
from apps.agents.shared.backends import CalendarBackend, PagerBackend
from apps.agents.shared.calendar import Appointment, MockCalendar, Slot
from apps.agents.shared.pager import MockPager
from apps.agents.shared.schemas import PatientRef, SessionState, TriageOutput
from tests.conftest import CAIRO


def _members(proto) -> list[str]:
    return [n for n, v in vars(proto).items() if inspect.isfunction(v) and not n.startswith("_")]


def test_mocks_meet_the_interfaces(calendar, pager):
    assert isinstance(calendar, CalendarBackend) and isinstance(pager, PagerBackend)
    for proto, impl in ((CalendarBackend, MockCalendar), (PagerBackend, MockPager)):
        for name in _members(proto):
            want = list(inspect.signature(getattr(proto, name)).parameters)
            have = list(inspect.signature(getattr(impl, name)).parameters)
            assert have[:len(want)] == want, f"{impl.__name__}.{name}{have} differs from {want}"
            assert inspect.iscoroutinefunction(getattr(proto, name)) == \
                inspect.iscoroutinefunction(getattr(impl, name)), name


def test_a_class_missing_a_method_is_not_a_backend():
    class Partial:
        tz = CAIRO
        clock = staticmethod(lambda: datetime.now(CAIRO))

        def find_slots(self, *a, **k):
            return []

    assert not isinstance(Partial(), CalendarBackend)


class ListCalendar:
    """A different calendar: a fixed list of slots, as an adapter to a hospital system might return."""

    def __init__(self, now: datetime, slots: list[Slot]):
        self.tz = CAIRO
        self.clock = lambda: now
        self.slots = {s.slot_id: s for s in slots}
        self.booked: dict[str, Appointment] = {}
        self.held: dict[str, str] = {}

    def find_slots(self, specialty, window_start, window_end, limit=3, holder=None, doctor_id=None):
        free = [s for s in self.slots.values() if s.specialty == specialty and window_start <= s.start <= window_end
                and (doctor_id is None or s.doctor_id == doctor_id)
                and s.slot_id not in {a.slot.slot_id for a in self.booked.values()}]
        return sorted(free, key=lambda s: s.start)[:limit]

    def list_doctors(self, specialty):
        return list({s.doctor_id: {"doctor_id": s.doctor_id, "name": s.doctor_name, "name_ar": s.doctor_name_ar}
                     for s in self.slots.values() if s.specialty == specialty}.values())

    def hold(self, slot_ids, holder, minutes=5):
        self.held.update(dict.fromkeys(slot_ids, holder))

    def release(self, holder):
        self.held = {k: v for k, v in self.held.items() if v != holder}

    def book_slot(self, patient_id, slot_id, holder=None):
        appt = Appointment(f"EXT-{len(self.booked) + 1}", patient_id, self.slots[slot_id])
        self.booked[appt.appointment_id] = appt
        return appt

    def cancel_slot(self, appointment_id):
        return self.booked.pop(appointment_id, None) is not None

    def active_appointment(self, patient_id, specialty):
        return None

    def get_appointment(self, appointment_id):
        return self.booked.get(appointment_id)

    def upcoming(self, start, end):
        return sorted((a for a in self.booked.values() if start <= a.slot.start < end), key=lambda a: a.slot.start)

    def set_reminder(self, appointment_id, reminder):
        self.booked[appointment_id].reminder = reminder
        return self.booked[appointment_id]


def test_scheduling_agent_works_with_another_calendar():
    now = datetime(2026, 6, 14, 10, 0, tzinfo=CAIRO)
    slots = [Slot(f"X-{h}", "X1", "Dr X", "د. إكس", "general_practice", "Clinic 1",
                  now + timedelta(hours=h), now + timedelta(hours=h, minutes=20)) for h in (2, 3, 30)]
    cal = ListCalendar(now, slots)
    assert isinstance(cal, CalendarBackend)
    triage = TriageOutput(risk_score=0.35, band="yellow", next_action="schedule_routine", explanation_ar=".",
                          explanation_en=".", cited_chunks=["KB-001"], suggested_specialty="general_practice")
    state = SessionState(session_id="s", channel="chat", patient=PatientRef(patient_id="P0002"), triage=triage)
    agent = SchedulingAgent(cal)
    state.scheduling = agent.propose(state)
    assert [s["slot_id"] for s in state.scheduling.proposed_slots] == ["X-2", "X-3", "X-30"]
    assert cal.held == {"X-2": "s", "X-3": "s", "X-30": "s"}
    out = agent.book(state, 1)
    assert out.status == "booked" and out.appointment_id == "EXT-1" and out.doctor_name == "Dr X"
