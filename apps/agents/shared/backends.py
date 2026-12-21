"""Interfaces for the hospital systems PatientAI talks to: the appointment calendar and the pager.

The agents, the API and the staff routes depend on these interfaces only. ``MockCalendar``
(apps/agents/shared/calendar.py) and ``MockPager`` (apps/agents/shared/pager.py) are the
built-in implementations. A real hospital information system or paging service is added by
writing a class with the same methods and returning it from ``apps.api.deps.build_services``;
no agent changes. ``tests/unit/test_backends.py`` holds the contract both must meet.
"""
from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable
from zoneinfo import ZoneInfo

from apps.agents.shared.calendar import Appointment, Clock, Slot
from apps.agents.shared.pager import Contact, Page, Priority


@runtime_checkable
class CalendarBackend(Protocol):
    """Appointment slots for each specialty, and bookings against them."""

    tz: ZoneInfo          # the hospital's local time zone
    clock: Clock          # "now" in that zone (tests pass a fixed clock)

    def find_slots(self, specialty: str, window_start: datetime, window_end: datetime,
                   limit: int = 3, holder: str | None = None, doctor_id: str | None = None) -> list[Slot]:
        """Free slots starting inside the window, earliest first. Skip slots held for another holder.
        ``doctor_id``: only that doctor's slots."""
        ...

    def list_doctors(self, specialty: str) -> list[dict]:
        """The specialty's doctors as ``{"doctor_id", "name", "name_ar"}`` (rescheduling "with Dr. ...")."""
        ...

    def hold(self, slot_ids: list[str], holder: str, minutes: float = 5) -> None:
        """Keep the proposed slots for one session for a few minutes."""
        ...

    def release(self, holder: str) -> None:
        """Give back every slot held for ``holder``."""
        ...

    def book_slot(self, patient_id: str, slot_id: str, holder: str | None = None) -> Appointment:
        """Book, idempotent on (patient_id, slot_id). Raise ``SlotUnavailableError`` if taken or past."""
        ...

    def cancel_slot(self, appointment_id: str) -> bool:
        ...

    def active_appointment(self, patient_id: str, specialty: str) -> Appointment | None:
        """The patient's upcoming booking in this specialty, so it is not booked twice."""
        ...

    def get_appointment(self, appointment_id: str) -> Appointment | None:
        ...

    def upcoming(self, start: datetime, end: datetime) -> list[Appointment]:
        """Booked appointments starting in [start, end), earliest first (for reminders)."""
        ...

    def set_reminder(self, appointment_id: str, reminder: dict | None) -> Appointment:
        """Save an appointment's reminder state with the booking. Raise KeyError for an unknown id."""
        ...


@runtime_checkable
class PagerBackend(Protocol):
    """Pages to on-call staff, and their acknowledgements."""

    def create(self, session_id: str, reason: str, priority: Priority, summary: str,
               patient_phone: str | None) -> Page:
        """Open a page with the escalation chain for ``reason``. Nothing is sent yet."""
        ...

    def send(self, page: Page, contact: Contact, method: str = "pager") -> dict:
        """Alert one contact of the chain; returns the attempt record."""
        ...

    def acknowledge(self, page_id: str, contact_id: str) -> Page:
        ...

    async def wait_for_ack(self, page: Page, timeout: float) -> bool:
        """True once the page is acknowledged, False after ``timeout`` seconds."""
        ...

    def get(self, page_id: str) -> Page:
        """Raise ``UnknownPageError`` for an unknown id."""
        ...

    def list(self, status: str | None = None) -> list[Page]:
        ...
