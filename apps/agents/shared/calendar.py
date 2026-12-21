"""Mock calendar (docs section 8.1: "JSON file of doctor slots").

Slots are generated on the fly from each doctor's weekly clinic hours, in the
hospital's local time zone. Bookings live in memory, written through to the
encrypted ``appointments`` table when a ``persist`` hook is given (apps/storage). The method names match
the Scheduling Agent tools (find_slots / book_slot / cancel_slot). It is one implementation of
``CalendarBackend`` (apps/agents/shared/backends.py); a real HIS / Google Calendar adapter
implements the same interface and is passed to ``build_services``.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo

from apps.agents.shared.config import get_settings

Clock = Callable[[], datetime]
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


class SlotUnavailableError(Exception):
    pass


@dataclass(frozen=True)
class Slot:
    slot_id: str
    doctor_id: str
    doctor_name: str
    doctor_name_ar: str
    specialty: str
    location: str
    start: datetime
    end: datetime

    def as_dict(self) -> dict:
        return {"slot_id": self.slot_id, "doctor_id": self.doctor_id, "doctor_name": self.doctor_name,
                "doctor_name_ar": self.doctor_name_ar, "specialty": self.specialty, "location": self.location,
                "start": self.start.isoformat(), "end": self.end.isoformat()}


@dataclass
class Appointment:
    appointment_id: str
    patient_id: str
    slot: Slot
    status: str = "booked"     # booked | cancelled
    # The patient's reminder choice and its progress (apps/channels/reminders.py), saved with the
    # booking: {"channel", "to", "language", "status": scheduled|sent|failed|missed|off, ...}.
    reminder: dict | None = None

    def as_dict(self) -> dict:
        return {"appointment_id": self.appointment_id, "patient_id": self.patient_id,
                "status": self.status, "slot": self.slot.as_dict(), "reminder": self.reminder}

    @classmethod
    def from_dict(cls, d: dict) -> Appointment:
        slot = {**d["slot"], "start": datetime.fromisoformat(d["slot"]["start"]),
                "end": datetime.fromisoformat(d["slot"]["end"])}
        return cls(d["appointment_id"], d["patient_id"], Slot(**slot), d["status"], d.get("reminder"))


def system_clock(tz: str | None = None) -> Clock:
    zone = ZoneInfo(tz or get_settings().timezone)
    return lambda: datetime.now(zone)


class MockCalendar:
    def __init__(self, config: dict, clock: Clock | None = None,
                 appointments: list[dict] | None = None, persist: Callable[[Appointment], None] | None = None):
        self.tz = ZoneInfo(config.get("timezone", get_settings().timezone))
        self.slot_minutes = int(config.get("slot_minutes", 20))
        self.doctors = {d["doctor_id"]: d for d in config["doctors"]}
        self.clock = clock or system_clock(str(self.tz))
        self._appointments: dict[str, Appointment] = {}
        self._booked_slots: set[str] = set()
        self._holds: dict[str, tuple[str, datetime]] = {}   # slot_id -> (holder, expires_at)
        self._lock = Lock()
        self._persist = persist
        for d in appointments or []:                       # bookings saved before a restart
            appt = Appointment.from_dict(d)
            self._appointments[appt.appointment_id] = appt
            if appt.status == "booked":
                self._booked_slots.add(appt.slot.slot_id)

    @classmethod
    def from_file(cls, path: str | Path | None = None, clock: Clock | None = None,
                  **kw) -> MockCalendar:
        path = Path(path or get_settings().doctors_path)
        return cls(json.loads(path.read_text(encoding="utf-8")), clock, **kw)

    # ------------------------------------------------------------------ #
    def _slots_for_day(self, doc: dict, day: date) -> list[Slot]:
        slots = []
        for start_s, end_s in doc["schedule"].get(WEEKDAYS[day.weekday()], []):
            cur = datetime.combine(day, time.fromisoformat(start_s), self.tz)
            end = datetime.combine(day, time.fromisoformat(end_s), self.tz)
            while cur + timedelta(minutes=self.slot_minutes) <= end:
                slot_end = cur + timedelta(minutes=self.slot_minutes)
                slots.append(Slot(
                    slot_id=f"{doc['doctor_id']}-{cur:%Y%m%d%H%M}", doctor_id=doc["doctor_id"],
                    doctor_name=doc["name"], doctor_name_ar=doc.get("name_ar", doc["name"]),
                    specialty=doc["specialty"], location=doc["location"], start=cur, end=slot_end,
                ))
                cur = slot_end
        return slots

    def _held_by_other(self, slot_id: str, holder: str | None) -> bool:
        hold = self._holds.get(slot_id)
        return hold is not None and hold[0] != holder and hold[1] > self.clock()

    def hold(self, slot_ids: list[str], holder: str, minutes: float = 5) -> None:
        """Keep proposed slots for one session for a few minutes, so patients chatting at the
        same time are offered different slots instead of racing for the same three."""
        until = self.clock() + timedelta(minutes=minutes)
        with self._lock:
            for k in [k for k, (h, exp) in self._holds.items() if h == holder or exp <= self.clock()]:
                del self._holds[k]
            for sid in slot_ids:
                if not self._held_by_other(sid, holder):
                    self._holds[sid] = (holder, until)

    def release(self, holder: str) -> None:
        with self._lock:
            for k in [k for k, (h, _) in self._holds.items() if h == holder]:
                del self._holds[k]

    def find_slots(self, specialty: str, window_start: datetime, window_end: datetime,
                   limit: int = 3, holder: str | None = None, doctor_id: str | None = None) -> list[Slot]:
        """Free slots for ``specialty`` starting inside the window, earliest first.
        Slots held for another session (``hold``) are skipped. ``doctor_id``: that doctor only."""
        found: list[Slot] = []
        day = window_start.astimezone(self.tz).date()
        last_day = window_end.astimezone(self.tz).date()
        while day <= last_day:
            for doc in self.doctors.values():
                if doc["specialty"] != specialty or (doctor_id and doc["doctor_id"] != doctor_id):
                    continue
                found.extend(s for s in self._slots_for_day(doc, day)
                             if window_start <= s.start <= window_end
                             and s.slot_id not in self._booked_slots
                             and not self._held_by_other(s.slot_id, holder))
            day += timedelta(days=1)
        found.sort(key=lambda s: (s.start, s.doctor_id))
        # Spread options across doctors / times instead of 3 back-to-back slots of one doctor.
        picked, seen_times = [], set()
        for s in found:
            if s.start not in seen_times:
                picked.append(s)
                seen_times.add(s.start)
            if len(picked) == limit:
                break
        return picked

    def list_doctors(self, specialty: str) -> list[dict]:
        """The doctors of one specialty: ``{"doctor_id", "name", "name_ar"}`` (for "with Dr. ...")."""
        return [{"doctor_id": d["doctor_id"], "name": d["name"], "name_ar": d.get("name_ar", d["name"])}
                for d in self.doctors.values() if d["specialty"] == specialty]

    def get_slot(self, slot_id: str) -> Slot | None:
        doctor_id, stamp = slot_id.rsplit("-", 1)
        doc = self.doctors.get(doctor_id)
        if not doc:
            return None
        start = datetime.strptime(stamp, "%Y%m%d%H%M").replace(tzinfo=self.tz)
        return next((s for s in self._slots_for_day(doc, start.date()) if s.slot_id == slot_id), None)

    def book_slot(self, patient_id: str, slot_id: str, holder: str | None = None) -> Appointment:
        """Idempotent on (patient_id, slot_id). A slot held for another session is unavailable."""
        with self._lock:
            if self._held_by_other(slot_id, holder):
                raise SlotUnavailableError(slot_id)
            for appt in self._appointments.values():
                if appt.slot.slot_id == slot_id and appt.status == "booked":
                    if appt.patient_id == patient_id:
                        return appt
                    raise SlotUnavailableError(slot_id)
            slot = self.get_slot(slot_id)
            if slot is None or slot.start < self.clock():
                raise SlotUnavailableError(slot_id)
            appt = Appointment(f"A{len(self._appointments) + 1:05d}", patient_id, slot)
            if self._persist:
                self._persist(appt)        # saved before it counts: a failed write books nothing
            self._appointments[appt.appointment_id] = appt
            self._booked_slots.add(slot_id)
            for k in [k for k, (h, _) in self._holds.items() if h == holder] if holder else []:
                del self._holds[k]           # the other proposed slots go back to the pool
            return appt

    def cancel_slot(self, appointment_id: str) -> bool:
        with self._lock:
            appt = self._appointments.get(appointment_id)
            if not appt or appt.status != "booked":
                return False
            appt.status = "cancelled"
            if self._persist:
                self._persist(appt)
            self._booked_slots.discard(appt.slot.slot_id)
            return True

    def get_appointment(self, appointment_id: str) -> Appointment | None:
        return self._appointments.get(appointment_id)

    def upcoming(self, start: datetime, end: datetime) -> list[Appointment]:
        """Booked appointments starting in [start, end), earliest first."""
        return sorted((a for a in self._appointments.values()
                       if a.status == "booked" and start <= a.slot.start < end), key=lambda a: a.slot.start)

    def set_reminder(self, appointment_id: str, reminder: dict | None) -> Appointment:
        """Save the reminder state of one appointment (written through, like a booking)."""
        with self._lock:
            appt = self._appointments[appointment_id]
            previous, appt.reminder = appt.reminder, reminder
            if self._persist:
                try:
                    self._persist(appt)
                except Exception:
                    appt.reminder = previous
                    raise
            return appt

    def active_appointment(self, patient_id: str, specialty: str) -> Appointment | None:
        now = self.clock()
        return next((a for a in self._appointments.values()
                     if a.patient_id == patient_id and a.status == "booked"
                     and a.slot.specialty == specialty and a.slot.start >= now), None)
