"""Scheduling Agent (docs section 5.2.1, contract 4).

Proposes up to 3 slots inside the band's time window, then books the one the
patient picks (booking always needs the patient's confirmation).

    yellow (schedule_routine) -> within 72 h
    orange (schedule_urgent)  -> within 24 h (earliest first); none -> needs_escalation
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from apps.agents.base import Agent
from apps.agents.shared.backends import CalendarBackend
from apps.agents.shared.calendar import SlotUnavailableError
from apps.agents.shared.config import get_settings
from apps.agents.shared.schemas import SchedulingOutput, SessionState

WINDOW_HOURS = {"schedule_routine": 72, "schedule_urgent": 24}
FALLBACK_SPECIALTY = "general_practice"


HOLD_MINUTES = 5          # proposed slots are kept for the patient while they choose

class SchedulingAgent(Agent):
    name = "scheduling"
    description = "Finds and books appointment slots inside the triage band's time window."
    tools = ["find_slots", "book_slot", "cancel_slot"]
    memory_scopes = ["calendar:rw"]

    def __init__(self, calendar: CalendarBackend, lead_minutes: int | None = None):
        self.calendar = calendar
        self.lead = timedelta(minutes=lead_minutes if lead_minutes is not None
                              else get_settings().slot_lead_minutes)

    def _trace(self, state: SessionState, decision: str, **extra) -> None:
        state.trace.append({"agent": self.name, "ts": datetime.now(UTC).isoformat(),
                            "decision": decision, **extra})

    async def run(self, state: SessionState) -> SessionState:
        state.scheduling = self.propose(state)
        return state

    def propose(self, state: SessionState) -> SchedulingOutput:
        triage = state.triage
        action = triage.next_action if triage and triage.next_action in WINDOW_HOURS else "schedule_routine"
        urgent = action == "schedule_urgent"
        specialty = (triage.suggested_specialty if triage else None) or FALLBACK_SPECIALTY
        pid = state.patient.patient_id
        now = self.calendar.clock()
        window_end = now + timedelta(hours=WINDOW_HOURS[action])

        if not pid:
            out = SchedulingOutput(status="needs_escalation" if urgent else "no_availability",
                                   specialty=specialty, confidence=0.0,
                                   reasoning="patient not identified; cannot book")
            self._trace(state, out.status, reason=out.reasoning)
            return out

        existing = self.calendar.active_appointment(pid, specialty)
        if existing and existing.slot.start <= window_end:
            out = self._booked_output(existing, reasoning="existing appointment inside the window")
            self._trace(state, "existing_appointment", appointment_id=existing.appointment_id)
            return out

        sid = state.session_id
        slots = self.calendar.find_slots(specialty, now + self.lead, window_end, holder=sid)
        used = specialty
        if not slots and specialty not in (FALLBACK_SPECIALTY, "pediatrics"):
            slots = self.calendar.find_slots(FALLBACK_SPECIALTY, now + self.lead, window_end, holder=sid)
            used = FALLBACK_SPECIALTY

        if slots:
            self.calendar.hold([s.slot_id for s in slots], sid, HOLD_MINUTES)
            out = SchedulingOutput(
                status="options_proposed", specialty=used,
                proposed_slots=[s.as_dict() for s in slots],
                reasoning=f"{action}: {len(slots)} option(s) within {WINDOW_HOURS[action]} h"
                          + ("" if used == specialty else f" (fallback from {specialty})"),
            )
        else:
            out = SchedulingOutput(
                status="needs_escalation" if urgent else "no_availability", specialty=specialty,
                reasoning=f"no {specialty} slot within {WINDOW_HOURS[action]} h",
            )
        self._trace(state, out.status, specialty=used, options=[s["slot_id"] for s in out.proposed_slots])
        return out

    def book(self, state: SessionState, index: int) -> SchedulingOutput:
        """Book proposed option ``index``. Raises SlotUnavailableError if it was taken meanwhile."""
        current = state.scheduling
        slot_id = current.proposed_slots[index]["slot_id"]
        appt = self.calendar.book_slot(state.patient.patient_id, slot_id, holder=state.session_id)
        out = self._booked_output(appt, reasoning=f"patient chose option {index + 1}")
        out.proposed_slots = current.proposed_slots
        self._trace(state, "booked", appointment_id=appt.appointment_id, slot_id=slot_id)
        return out

    @staticmethod
    def _booked_output(appt, reasoning: str) -> SchedulingOutput:
        s = appt.slot
        return SchedulingOutput(
            status="booked", appointment_id=appt.appointment_id, doctor_id=s.doctor_id,
            doctor_name=s.doctor_name, specialty=s.specialty, slot_start=s.start, slot_end=s.end,
            location=s.location, reasoning=reasoning,
        )


__all__ = ["SchedulingAgent", "SlotUnavailableError"]
