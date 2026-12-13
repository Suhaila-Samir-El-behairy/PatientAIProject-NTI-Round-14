"""Appointment reminders: a WhatsApp template, or an SMS, sent before the visit to patients who asked.

Two channels, one service:

- **WhatsApp** (bookings made in a WhatsApp chat). Messages sent outside WhatsApp's 24-hour reply
  window must use a Meta-approved template (``data/whatsapp/appointment_reminder.json``). The
  opt-in is two buttons right after the booking; the template's quick-reply buttons carry
  ``remind:confirm:<id>`` and ``remind:cancel:<id>``.
- **SMS** (bookings made by web chat, phone, SMS, the browser voice page or Telegram). After the
  booking the assistant asks "Would you like an SMS reminder?" (``Orchestrator``, step
  ``reminder``). The SMS ends with "reply CONFIRM <id> or CANCEL <id>" (Arabic: تأكيد / الغاء);
  ``SmsChannel`` passes such a reply here (``parse_sms_command``) before the conversation sees it.

Rules for both:

1. **Opt-in only.** Nothing is sent to anyone who did not say yes. The choice is saved with the
   appointment (``Appointment.reminder``), so it survives a restart when storage is persistent.
2. **Minimal content.** The hospital, the day and time, the place and the booking number. No doctor,
   specialty or symptoms. An SMS stays within 2 segments.
3. **Sending.** ``run`` checks every few minutes for opted-in appointments starting within
   ``hours_before`` hours. A failed send is retried up to 3 times. An appointment that already
   started is marked missed.
4. **Answers.** Only the number the reminder went to can confirm or cancel. Cancel frees the slot for
   someone else and is audited.

Runs in the API process (one process only, like the pager watchdog).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from apps.agents.shared.audit import AuditLog
from apps.agents.shared.backends import CalendarBackend
from apps.agents.shared.calendar import Appointment
from apps.agents.shared.prompts import format_when
from apps.channels.chat_apps import lang_key
from apps.channels.messaging import MessageSender, sms_segments, to_e164

log = logging.getLogger(__name__)

TEMPLATE_PATH = Path("data/whatsapp/appointment_reminder.json")
OFFER_MARGIN = timedelta(hours=1)     # no offer if the reminder would be due within the hour (or the lead)
SendTemplate = Callable[[str, str, str, list], Awaitable[object]]
Action = Literal["yes", "no", "confirm", "cancel"]
Channel = Literal["whatsapp", "sms"]
MAX_SMS_SEGMENTS = 2
_SMS_WORDS: dict[str, tuple[str, ...]] = {
    "confirm": ("confirm", "yes", "ok", "تأكيد", "تاكيد", "أكد", "اكد"),
    "cancel": ("cancel", "stop", "الغاء", "إلغاء", "الغي", "إلغي"),
}
_SMS_COMMAND = re.compile(
    r"^\s*[«\"']?\s*(" + "|".join(w for ws in _SMS_WORDS.values() for w in ws)
    + r")\s+([A-Za-z]\d{3,8})\s*[»\"']?\s*[.!]?\s*$", re.IGNORECASE)

SMS_REMINDER = {
    "en": "Reminder {hospital}: appointment {when}{place}. Reply CONFIRM {ref} or CANCEL {ref}",
    "ar": "تذكير {hospital}: ميعادك {when}{place}. ابعت «تأكيد {ref}» أو «الغاء {ref}»",
}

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


def parse_sms_command(text: str) -> tuple[Action, str] | None:
    """'CONFIRM A00001' / 'تأكيد A00001' -> ('confirm', 'A00001'); 'CANCEL A00001' / 'الغاء A00001' ->
    ('cancel', 'A00001'); anything else -> None. The booking number is required, so an ordinary "yes" or
    "cancel" in an SMS conversation is never taken for an answer to a reminder."""
    m = _SMS_COMMAND.match(text or "")
    if not m:
        return None
    word = m.group(1).lower()
    action = next(a for a, words in _SMS_WORDS.items() if word in words)
    return action, m.group(2).upper()


def parse_payload(payload: str) -> tuple[Action, str] | None:
    """'remind:cancel:A00001' -> ('cancel', 'A00001'); anything else -> None."""
    parts = (payload or "").split(":")
    if len(parts) == 3 and parts[0] == "remind" and parts[1] in ("yes", "no", "confirm", "cancel") and parts[2]:
        return parts[1], parts[2]          # type: ignore[return-value]
    return None


class ReminderService:
    def __init__(self, calendar: CalendarBackend, send_template: SendTemplate | None = None, *,
                 sms_sender: MessageSender | None = None, template: str = "appointment_reminder",
                 languages: dict[str, str] | None = None, hours_before: float = 24,
                 hospital_name: str = "the hospital", audit: AuditLog | None = None, max_attempts: int = 3):
        self.calendar = calendar
        self.send_template = send_template    # WhatsApp: set when WhatsApp reminders are on
        self.sms_sender = sms_sender          # SMS: set when SMS reminders are on
        self.template = template
        self.languages = languages or {"ar": "ar", "en": "en"}   # our language key ("ar"/"en") -> the template's language code
        self.hours_before = hours_before
        self.hospital_name = hospital_name
        self.audit = audit or AuditLog()
        self.max_attempts = max_attempts

    @property
    def channels(self) -> set[str]:
        return ({"whatsapp"} if self.send_template else set()) | ({"sms"} if self.sms_sender else set())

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

    def choose(self, appointment_id: str, to: str, language: str, want: bool, channel: Channel = "whatsapp") -> str:
        """The patient's answer to the offer. ``to``: the WhatsApp id, or the phone (01...) for SMS.
        Returns the reply to give."""
        lang = lang_key(language)
        appt = self.calendar.get_appointment(appointment_id)
        if appt is None or appt.status != "booked" or appt.slot.start <= self.now():
            return INACTIVE[lang]
        if want:
            self.calendar.set_reminder(appointment_id, {
                "channel": channel, "to": to, "language": lang, "status": "scheduled",
                "opted_in_at": self.now().isoformat(), "attempts": 0})
            self.audit.record(f"patient:{appt.patient_id}", "reminder_opt_in", agent="communication",
                              input={"appointment_id": appointment_id, "channel": channel})
            return ON[lang].format(hours=f"{self.hours_before:g}")
        self.calendar.set_reminder(appointment_id, {"channel": channel, "to": to, "language": lang,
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

    def sms_text(self, appt: Appointment, lang: str) -> str:
        when = format_when(appt.slot.start.astimezone(self.calendar.tz), lang)
        fields = {"hospital": self.hospital_name, "when": when, "ref": appt.appointment_id}
        sep = "، " if lang == "ar" else ", "
        body = SMS_REMINDER[lang].format(place=f"{sep}{appt.slot.location}", **fields)
        if sms_segments(body) > MAX_SMS_SEGMENTS:     # drop the place before breaking the 2-segment rule
            body = SMS_REMINDER[lang].format(place="", **fields)
        return body

    async def _deliver(self, appt: Appointment, r: dict) -> None:
        lang = lang_key(r.get("language"))
        if r["channel"] == "whatsapp":
            await self.send_template(r["to"], self.template, self.languages[lang], self.components(appt, lang))
        else:
            await self.sms_sender.send(to_e164(r["to"]), self.sms_text(appt, lang))

    async def send_due(self) -> dict[str, int]:
        """Send every reminder that is due now. Returns counts by result."""
        from apps.observability.metrics import REMINDERS

        now, counts = self.now(), {"sent": 0, "failed": 0, "missed": 0}
        # Missed: the appointment started and the reminder never went out (e.g. the server was down).
        for appt in self.calendar.upcoming(now - timedelta(days=2), now):
            r = appt.reminder or {}
            if r.get("status") == "scheduled":
                self.calendar.set_reminder(appt.appointment_id, {**r, "status": "missed"})
                counts["missed"] += 1
                REMINDERS.labels(r.get("channel", "?"), "missed").inc()
        for appt in self.calendar.upcoming(now, now + self.lead):
            r = appt.reminder or {}
            if r.get("status") != "scheduled" or r.get("channel") not in self.channels:
                continue
            try:
                await self._deliver(appt, r)
            except Exception as exc:
                attempts = int(r.get("attempts", 0)) + 1
                status = "failed" if attempts >= self.max_attempts else "scheduled"
                self.calendar.set_reminder(appt.appointment_id, {**r, "attempts": attempts, "status": status,
                                                                 "last_error": str(exc)[:200]})
                log.warning("%s reminder %s not sent (attempt %d): %s", r["channel"], appt.appointment_id,
                            attempts, type(exc).__name__)
                if status == "failed":
                    counts["failed"] += 1
                    REMINDERS.labels(r["channel"], "failed").inc()
                continue
            self.calendar.set_reminder(appt.appointment_id, {**r, "status": "sent", "sent_at": now.isoformat(),
                                                             "attempts": int(r.get("attempts", 0)) + 1})
            self.audit.record("system", "reminder_sent", agent="communication",
                              tool="whatsapp_template" if r["channel"] == "whatsapp" else "send_sms",
                              input={"appointment_id": appt.appointment_id})
            counts["sent"] += 1
            REMINDERS.labels(r["channel"], "sent").inc()
        return counts

    async def run(self, interval: float) -> None:
        while True:
            try:
                counts = await self.send_due()
                if any(counts.values()):
                    log.info("reminders: %s", counts)
            except Exception:
                log.exception("reminder check failed")
            await asyncio.sleep(interval)

    # -- answers to the reminder ------------------------------------------- #
    def answer(self, appointment_id: str, sender: str, action: Literal["confirm", "cancel"],
               fallback_language: str | None = None) -> str:
        """A reply to a reminder. ``sender``: the WhatsApp id, or the SMS sender's phone (01...)."""
        from apps.observability.metrics import REMINDERS

        appt = self.calendar.get_appointment(appointment_id)
        r = (appt.reminder or {}) if appt else {}
        lang = lang_key(r.get("language") or fallback_language)
        if appt is None or r.get("to") != sender:     # only the number the reminder went to
            return INACTIVE[lang]
        if appt.status != "booked" or appt.slot.start <= self.now():
            return INACTIVE[lang]
        when = format_when(appt.slot.start.astimezone(self.calendar.tz), lang)
        if action == "confirm":
            self.calendar.set_reminder(appointment_id, {**r, "reply": "confirmed",
                                                        "replied_at": self.now().isoformat()})
            self.audit.record(f"patient:{appt.patient_id}", "appointment_confirmed", agent="communication",
                              input={"appointment_id": appointment_id})
            REMINDERS.labels(r["channel"], "confirmed").inc()
            return CONFIRMED[lang].format(when=when)
        self.calendar.cancel_slot(appointment_id)
        self.calendar.set_reminder(appointment_id, {**r, "reply": "cancelled", "replied_at": self.now().isoformat()})
        self.audit.record(f"patient:{appt.patient_id}", "appointment_cancelled", agent="communication",
                          input={"appointment_id": appointment_id, "via": f"{r['channel']}_reminder"})
        REMINDERS.labels(r["channel"], "cancelled").inc()
        return CANCELLED[lang].format(id=appointment_id, when=when)
