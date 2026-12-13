"""WhatsApp appointment reminders, sent as a Meta-approved message template.

Messages sent outside WhatsApp's 24-hour reply window must use an approved template, so a reminder
the day before cannot be ordinary text. The flow:

1. **Opt-in.** Right after a booking in a WhatsApp conversation, the patient is asked whether they
   want a reminder (two buttons). Nothing is sent to anyone who did not tap "Remind me", as
   WhatsApp's business policy requires. The choice is saved with the appointment
   (``Appointment.reminder``), so it survives a restart when storage is persistent.
2. **Sending.** ``ReminderService.run`` checks every few minutes for opted-in appointments that start
   within ``hours_before`` hours, and sends the template ``data/whatsapp/appointment_reminder.json``.
   It holds the hospital, the day and time, the place and the booking number. It does not hold the
   doctor, specialty or symptoms. A failed send is retried; an appointment that has already started
   is marked missed.
3. **Answers.** The template's two quick-reply buttons carry ``remind:confirm:<id>`` and
   ``remind:cancel:<id>``. Cancel frees the slot for someone else. Only the number the reminder went
   to can act on it.

Runs in the API process (one process only, like the pager watchdog).
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from apps.agents.shared.audit import AuditLog
from apps.agents.shared.backends import CalendarBackend
from apps.agents.shared.calendar import Appointment
from apps.agents.shared.prompts import format_when
from apps.channels.chat_apps import lang_key

log = logging.getLogger(__name__)

TEMPLATE_PATH = Path("data/whatsapp/appointment_reminder.json")
OFFER_MARGIN = timedelta(hours=1)     # no offer if the reminder would be due within the hour (or the lead)
SendTemplate = Callable[[str, str, str, list], Awaitable[object]]
Action = Literal["yes", "no", "confirm", "cancel"]

OFFER = {
    "en": "Would you like a WhatsApp reminder {hours} hours before your appointment? You can cancel from it too.",
    "ar": "تحب أبعتلك تذكير على واتساب قبل الميعاد بـ {hours} ساعة؟ وتقدر تلغي الميعاد منه كمان.",
}
OFFER_BUTTONS = {"en": ["Remind me", "No thanks"], "ar": ["فكرني", "لا شكرًا"]}
ON = {"en": "Done. I'll send a reminder {hours} hours before your appointment.",
      "ar": "تمام، هبعتلك تذكير قبل الميعاد بـ {hours} ساعة."}
OFF = {"en": "OK, no reminder.", "ar": "تمام، من غير تذكير."}
CONFIRMED = {"en": "Thank you, see you on {when}. Please come 15 minutes early.",
             "ar": "شكرًا، مستنيينك يوم {when}. ياريت تيجي قبل الميعاد بربع ساعة."}
CANCELLED = {"en": "Your appointment {id} on {when} is cancelled. Write to us any time to book again.",
             "ar": "اتلغى ميعادك رقم {id} يوم {when}. ابعتلنا في أي وقت لو حابب تحجز تاني."}
INACTIVE = {"en": "This appointment is no longer active. Write to us to book a new one.",
            "ar": "الميعاد ده مبقاش ساري. ابعتلنا لو حابب تحجز ميعاد جديد."}


def load_template(path: Path = TEMPLATE_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def meta_definitions(template: dict, languages: dict[str, str]) -> list[dict]:
    """The template file -> one Meta "message_templates" request per language."""
    out = []
    for key, code in languages.items():
        lang = template["languages"][key]
        out.append({
            "name": template["name"], "language": code, "category": template["category"],
            "components": [
                {"type": "BODY", "text": lang["body"], "example": {"body_text": [lang["example"]]}},
                {"type": "BUTTONS", "buttons": [{"type": "QUICK_REPLY", "text": t} for t in lang["buttons"]]},
            ],
        })
    return out


def parse_payload(payload: str) -> tuple[Action, str] | None:
    """'remind:cancel:A00001' -> ('cancel', 'A00001'); anything else -> None."""
    parts = (payload or "").split(":")
    if len(parts) == 3 and parts[0] == "remind" and parts[1] in ("yes", "no", "confirm", "cancel") and parts[2]:
        return parts[1], parts[2]          # type: ignore[return-value]
    return None


class ReminderService:
    def __init__(self, calendar: CalendarBackend, send_template: SendTemplate, *, template: str,
                 languages: dict[str, str], hours_before: float = 24, hospital_name: str = "the hospital",
                 audit: AuditLog | None = None, max_attempts: int = 3):
        self.calendar = calendar
        self.send_template = send_template
        self.template = template
        self.languages = languages            # our language key ("ar"/"en") -> the template's language code
        self.hours_before = hours_before
        self.hospital_name = hospital_name
        self.audit = audit or AuditLog()
        self.max_attempts = max_attempts

    @property
    def lead(self) -> timedelta:
        return timedelta(hours=self.hours_before)

    def now(self) -> datetime:
        return self.calendar.clock()

    # -- opt-in ------------------------------------------------------------- #
    def can_offer(self, appt: Appointment) -> bool:
        """Only for bookings far enough ahead that the reminder is still useful."""
        margin = min(OFFER_MARGIN, self.lead)
        return appt.status == "booked" and appt.slot.start - self.now() >= self.lead + margin

    def offer_text(self, lang: str) -> str:
        return OFFER[lang_key(lang)].format(hours=f"{self.hours_before:g}")

    def choose(self, appointment_id: str, wa_id: str, language: str, want: bool) -> str:
        """The patient's answer to the offer. Returns the reply to send."""
        lang = lang_key(language)
        appt = self.calendar.get_appointment(appointment_id)
        if appt is None or appt.status != "booked" or appt.slot.start <= self.now():
            return INACTIVE[lang]
        if want:
            self.calendar.set_reminder(appointment_id, {
                "channel": "whatsapp", "to": wa_id, "language": lang, "status": "scheduled",
                "opted_in_at": self.now().isoformat(), "attempts": 0})
            self.audit.record(f"patient:{appt.patient_id}", "reminder_opt_in", agent="communication",
                              input={"appointment_id": appointment_id})
            return ON[lang].format(hours=f"{self.hours_before:g}")
        self.calendar.set_reminder(appointment_id, {"channel": "whatsapp", "to": wa_id, "language": lang,
                                                    "status": "off"})
        return OFF[lang]

    # -- sending ------------------------------------------------------------ #
    def components(self, appt: Appointment, lang: str) -> list[dict]:
        when = format_when(appt.slot.start.astimezone(self.calendar.tz), lang)
        params = [self.hospital_name, when, appt.slot.location, appt.appointment_id]
        return [
            {"type": "body", "parameters": [{"type": "text", "text": p} for p in params]},
            *({"type": "button", "sub_type": "quick_reply", "index": str(i),
               "parameters": [{"type": "payload", "payload": f"remind:{action}:{appt.appointment_id}"}]}
              for i, action in enumerate(("confirm", "cancel"))),
        ]

    async def send_due(self) -> dict[str, int]:
        """Send every reminder that is due now. Returns counts by result."""
        from apps.observability.metrics import WHATSAPP_REMINDERS

        now, counts = self.now(), {"sent": 0, "failed": 0, "missed": 0}
        # Missed: the appointment started and the reminder never went out (e.g. the server was down).
        for appt in self.calendar.upcoming(now - timedelta(days=2), now):
            r = appt.reminder or {}
            if r.get("status") == "scheduled":
                self.calendar.set_reminder(appt.appointment_id, {**r, "status": "missed"})
                counts["missed"] += 1
                WHATSAPP_REMINDERS.labels("missed").inc()
        for appt in self.calendar.upcoming(now, now + self.lead):
            r = appt.reminder or {}
            if r.get("status") != "scheduled" or r.get("channel") != "whatsapp":
                continue
            lang = lang_key(r.get("language"))
            try:
                await self.send_template(r["to"], self.template, self.languages[lang], self.components(appt, lang))
            except Exception as exc:
                attempts = int(r.get("attempts", 0)) + 1
                status = "failed" if attempts >= self.max_attempts else "scheduled"
                self.calendar.set_reminder(appt.appointment_id, {**r, "attempts": attempts, "status": status,
                                                                 "last_error": str(exc)[:200]})
                log.warning("whatsapp reminder %s not sent (attempt %d): %s", appt.appointment_id, attempts,
                            type(exc).__name__)
                if status == "failed":
                    counts["failed"] += 1
                    WHATSAPP_REMINDERS.labels("failed").inc()
                continue
            self.calendar.set_reminder(appt.appointment_id, {**r, "status": "sent", "sent_at": now.isoformat(),
                                                             "attempts": int(r.get("attempts", 0)) + 1})
            self.audit.record("system", "reminder_sent", agent="communication", tool="whatsapp_template",
                              input={"appointment_id": appt.appointment_id})
            counts["sent"] += 1
            WHATSAPP_REMINDERS.labels("sent").inc()
        return counts

    async def run(self, interval: float) -> None:
        while True:
            try:
                counts = await self.send_due()
                if any(counts.values()):
                    log.info("whatsapp reminders: %s", counts)
            except Exception:
                log.exception("whatsapp reminder check failed")
            await asyncio.sleep(interval)

    # -- answers to the reminder ------------------------------------------- #
    def answer(self, appointment_id: str, wa_id: str, action: Literal["confirm", "cancel"],
               fallback_language: str | None = None) -> str:
        from apps.observability.metrics import WHATSAPP_REMINDERS

        appt = self.calendar.get_appointment(appointment_id)
        r = (appt.reminder or {}) if appt else {}
        lang = lang_key(r.get("language") or fallback_language)
        if appt is None or r.get("to") != wa_id:      # only the number the reminder went to
            return INACTIVE[lang]
        if appt.status != "booked" or appt.slot.start <= self.now():
            return INACTIVE[lang]
        when = format_when(appt.slot.start.astimezone(self.calendar.tz), lang)
        if action == "confirm":
            self.calendar.set_reminder(appointment_id, {**r, "reply": "confirmed",
                                                        "replied_at": self.now().isoformat()})
            self.audit.record(f"patient:{appt.patient_id}", "appointment_confirmed", agent="communication",
                              input={"appointment_id": appointment_id})
            WHATSAPP_REMINDERS.labels("confirmed").inc()
            return CONFIRMED[lang].format(when=when)
        self.calendar.cancel_slot(appointment_id)
        self.calendar.set_reminder(appointment_id, {**r, "reply": "cancelled", "replied_at": self.now().isoformat()})
        self.audit.record(f"patient:{appt.patient_id}", "appointment_cancelled", agent="communication",
                          input={"appointment_id": appointment_id, "via": "whatsapp_reminder"})
        WHATSAPP_REMINDERS.labels("cancelled").inc()
        return CANCELLED[lang].format(id=appointment_id, when=when)
