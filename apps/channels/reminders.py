"""Appointment reminders: a WhatsApp template, or an SMS, sent before the visit to patients who asked.

Two channels, one service:

- **WhatsApp** (bookings made in a WhatsApp chat). Messages sent outside WhatsApp's 24-hour reply
  window must use a Meta-approved template (``data/whatsapp/appointment_reminder.json``). The
  opt-in is two buttons right after the booking; the template's quick-reply buttons carry
  ``remind:confirm:<id>``, ``remind:change:<id>`` and ``remind:cancel:<id>``.
- **SMS** (bookings made by web chat, phone, SMS, the browser voice page or Telegram). After the
  booking the assistant asks "Would you like an SMS reminder?" (``Orchestrator``, step
  ``reminder``). The SMS ends with "reply CONFIRM, CHANGE or CANCEL followed by <id>"
  (Arabic: تأكيد / تغيير / الغاء);
  ``SmsChannel`` passes such a reply here (``parse_sms_command``) before the conversation sees it.

Rules for both:

1. **Opt-in only.** Nothing is sent to anyone who did not say yes. The choice is saved with the
   appointment (``Appointment.reminder``), so it survives a restart when storage is persistent.
2. **Minimal content.** The hospital, the day and time, the place and the booking number. No doctor,
   specialty or symptoms. An SMS stays within 2 segments.
3. **Sending.** ``run`` checks every few minutes for opted-in appointments starting within
   ``hours_before`` hours. A failed send is retried up to 3 times. An appointment that already
   started is marked missed.
4. **Answers.** Only the number the reminder went to can confirm, change or cancel. Cancel frees the
   slot for someone else and is audited.
5. **Changing the time.** "Change" holds up to 3 free times in the same specialty within the next
   two weeks for 30 minutes and lists them; the patient picks one (a "1"-"3" SMS, or a button). Only
   then is the new time booked and the old one cancelled, so the patient is never left without a
   booking. The reminder moves to the new booking.

Runs in the API process (one process only, like the pager watchdog).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Literal

from apps.agents.shared.audit import AuditLog
from apps.agents.shared.backends import CalendarBackend
from apps.agents.shared.calendar import Appointment, SlotUnavailableError
from apps.agents.shared.prompts import format_when
from apps.channels.chat_apps import lang_key
from apps.channels.messaging import MessageSender, sms_segments, to_e164
from apps.channels.preferences import (  # noqa: F401 (parse_day re-exported)
    Wish,
    describe,
    format_day,
    parse_day,
    parse_wish,
)

log = logging.getLogger(__name__)

TEMPLATE_PATH = Path("data/whatsapp/appointment_reminder.json")
OFFER_MARGIN = timedelta(hours=1)     # no offer if the reminder would be due within the hour (or the lead)
SendTemplate = Callable[[str, str, str, list], Awaitable[object]]
Action = Literal["yes", "no", "confirm", "cancel", "change", "move"]
Channel = Literal["whatsapp", "sms"]
MAX_SMS_SEGMENTS = 2
_SMS_WORDS: dict[str, tuple[str, ...]] = {
    "confirm": ("confirm", "yes", "ok", "تأكيد", "تاكيد", "أكد", "اكد"),
    "cancel": ("cancel", "stop", "الغاء", "إلغاء", "الغي", "إلغي"),
    "change": ("change", "move", "reschedule", "تغيير", "تغير", "غير", "غيّر"),
}
_SMS_CHANGE_DAY = re.compile(
    r"^\s*(?:" + "|".join(_SMS_WORDS["change"]) + r")\s+([A-Za-z]\d{3,8})\s+(.+?)\s*$", re.IGNORECASE)
_SMS_CHOICE = re.compile(r"^\s*([1-3١-٣])\s*[.)]?\s*$")
RESCHEDULE_DAYS = 14                  # new times are offered from the next two weeks
RESCHEDULE_HOLD = timedelta(minutes=30)   # and kept for the patient this long
_SMS_COMMAND = re.compile(
    r"^\s*[«\"']?\s*(" + "|".join(w for ws in _SMS_WORDS.values() for w in ws)
    + r")\s+([A-Za-z]\d{3,8})\s*[»\"']?\s*[.!]?\s*$", re.IGNORECASE)

SMS_REMINDER = {
    "en": "Reminder {hospital}: appointment {when}{place}. Reply CONFIRM, CHANGE or CANCEL followed by {ref}",
    "ar": "تذكير {hospital}: ميعادك {when}{place}. ابعت «تأكيد» أو «تغيير» أو «الغاء» وبعدها {ref}",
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
NEW_TIMES = {
    "en": "{header}:\n{options}\n{how} Your current appointment stays booked until you choose.",
    "ar": "{header}:\n{options}\n{how} ميعادك الحالي محجوز لحد ما تختار.",
}
HEADER = {
    "en": {"any": "Other times for appointment {ref}", "wish": "Free times {wish} for appointment {ref}"},
    "ar": {"any": "مواعيد تانية بدل ميعادك {ref}", "wish": "المواعيد الفاضية {wish} بدل ميعادك {ref}"},
}
HOW = {
    "sms": {"en": "Reply 1, 2 or 3 within 30 minutes, or another day, time or doctor (e.g. Tuesday, after 5 pm, "
                  "a doctor's name).",
            "ar": "ابعت 1 أو 2 أو 3 خلال نص ساعة، أو ابعت يوم أو وقت أو دكتور تاني (زي التلات، بعد 5، اسم الدكتور)."},
    "whatsapp": {"en": "Tap the number you want within 30 minutes, or type another day, time or doctor (e.g. "
                       "Tuesday, after 5 pm, a doctor's name).",
                 "ar": "دوس على رقم الميعاد خلال نص ساعة، أو اكتب يوم أو وقت أو دكتور تاني "
                       "(زي التلات، بعد 5، اسم الدكتور)."},
}
ANOTHER_DAY = {
    "sms": {"en": "Reply another day, time or doctor (e.g. Tuesday, after 5 pm, a doctor's name), or CHANGE {ref} "
                  "for the earliest times.",
            "ar": "ابعت يوم أو وقت أو دكتور تاني (زي التلات، بعد 5، اسم الدكتور)، أو تغيير {ref} عشان أقرب المواعيد."},
    "whatsapp": {"en": "Type another day, time or doctor (e.g. Tuesday, after 5 pm, a doctor's name), or tap Change "
                       "time on the reminder for the earliest times.",
                 "ar": "اكتب يوم أو وقت أو دكتور تاني (زي التلات، بعد 5، اسم الدكتور)، أو دوس على تغيير الميعاد "
                       "في التذكير عشان أقرب المواعيد."},
}
NO_WISH_TIMES = {
    "en": "Sorry, there are no free times {wish}{within}. Your appointment {ref} stays booked. {again}",
    "ar": "للأسف مفيش مواعيد فاضية {wish}{within}. ميعادك {ref} لسه محجوز. {again}",
}
WITHIN = {"en": " in the next {days} days", "ar": " في الـ {days} يوم الجايين"}
DAY_OUT_OF_RANGE = {
    "en": "Please choose a day from today to {last}. Your appointment {ref} stays booked. {again}",
    "ar": "ياريت تختار يوم من النهارده لحد {last}. ميعادك {ref} لسه محجوز. {again}",
}
DOCTOR_UNKNOWN = {
    "en": "{name} does not work in this clinic. Its doctors are {doctors}. Your appointment {ref} stays booked. {again}",
    "ar": "{name} مش في العيادة دي. دكاترة العيادة: {doctors}. ميعادك {ref} لسه محجوز. {again}",
}
WISH_UNCLEAR = {
    "en": "I couldn't read the day or time. Your appointment {ref} stays booked. {again}",
    "ar": "مقدرتش أفهم اليوم أو الوقت. ميعادك {ref} لسه محجوز. {again}",
}
NO_TIMES = {
    "en": ("Sorry, there are no other free times in the next {days} days. Your appointment {ref} on {when} stays "
           "booked. Please call reception to arrange another time."),
    "ar": ("للأسف مفيش مواعيد فاضية تانية في الـ {days} يوم الجايين. ميعادك {ref} يوم {when} لسه محجوز. "
           "ياريت تكلم الاستقبال عشان نرتب ميعاد تاني."),
}
MOVED = {
    "en": "Done. Your appointment is now {when}, {location}. New booking number {new}; {old} is cancelled.",
    "ar": "تمام، ميعادك بقى يوم {when}، {location}. رقم الحجز الجديد {new}، والحجز {old} اتلغى.",
}
EXPIRED = {
    "sms": {"en": "Those times are no longer held. Reply CHANGE {ref} for new ones.",
            "ar": "المواعيد دي مبقتش محجوزة ليك. ابعت تغيير {ref} عشان مواعيد جديدة."},
    "whatsapp": {"en": "Those times are no longer held. Tap Change time on the reminder for new ones.",
                 "ar": "المواعيد دي مبقتش محجوزة ليك. دوس على تغيير الميعاد في التذكير عشان مواعيد جديدة."},
}
TAKEN = {
    "sms": {"en": "Sorry, that time was just taken. Reply CHANGE {ref} for other times.",
            "ar": "معلش، الميعاد ده لسه متحجز. ابعت تغيير {ref} عشان مواعيد تانية."},
    "whatsapp": {"en": "Sorry, that time was just taken. Tap Change time on the reminder for other times.",
                 "ar": "معلش، الميعاد ده لسه متحجز. دوس على تغيير الميعاد في التذكير عشان مواعيد تانية."},
}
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


def parse_sms_choice(text: str) -> int | None:
    """'2' / '٢' -> 2: the patient's pick from the new times offered (see ``SmsChannel``)."""
    m = _SMS_CHOICE.match(text or "")
    return int(m.group(1).translate(str.maketrans("١٢٣", "123"))) if m else None


def parse_change_day(text: str) -> tuple[str, str] | None:
    """'CHANGE A00001 Tuesday' -> ('A00001', 'Tuesday'): a change of time to a named day, in one message."""
    m = _SMS_CHANGE_DAY.match(text or "")
    return (m.group(1).upper(), m.group(2)) if m else None


def parse_payload(payload: str) -> tuple[Action, str] | tuple[Action, str, int] | None:
    """'remind:cancel:A00001' -> ('cancel', 'A00001'); 'remind:move:A00001:2' -> ('move', 'A00001', 2);
    anything else -> None."""
    parts = (payload or "").split(":")
    if (len(parts) == 3 and parts[0] == "remind" and parts[2]
            and parts[1] in ("yes", "no", "confirm", "cancel", "change")):
        return parts[1], parts[2]          # type: ignore[return-value]
    if len(parts) == 4 and parts[:2] == ["remind", "move"] and parts[2] and parts[3] in ("1", "2", "3"):
        return "move", parts[2], int(parts[3])
    return None


class ReminderService:
    def __init__(self, calendar: CalendarBackend, send_template: SendTemplate | None = None, *,
                 sms_sender: MessageSender | None = None, template: str = "appointment_reminder",
                 languages: dict[str, str] | None = None, hours_before: float = 24,
                 hospital_name: str = "the hospital", audit: AuditLog | None = None, max_attempts: int = 3,
                 slot_lead_minutes: float = 30):
        self.calendar = calendar
        self.send_template = send_template    # WhatsApp: set when WhatsApp reminders are on
        self.sms_sender = sms_sender          # SMS: set when SMS reminders are on
        self.template = template
        self.languages = languages or {"ar": "ar", "en": "en"}   # our language key ("ar"/"en") -> the template's language code
        self.hours_before = hours_before
        self.hospital_name = hospital_name
        self.audit = audit or AuditLog()
        self.max_attempts = max_attempts
        self.slot_lead = timedelta(minutes=slot_lead_minutes)   # earliest new time, as for a booking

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
              for i, action in enumerate(("confirm", "change", "cancel"))),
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
    def _active(self, appointment_id: str, sender: str, fallback_language: str | None):
        """(appointment, reminder, language, None) if ``sender`` may answer for this booking,
        else (None, {}, language, the reply to give)."""
        appt = self.calendar.get_appointment(appointment_id)
        r = (appt.reminder or {}) if appt else {}
        lang = lang_key(r.get("language") or fallback_language)
        if (appt is None or r.get("to") != sender          # only the number the reminder went to
                or appt.status != "booked" or appt.slot.start <= self.now()):
            return None, {}, lang, INACTIVE[lang]
        return appt, r, lang, None

    def answer(self, appointment_id: str, sender: str, action: Literal["confirm", "cancel"],
               fallback_language: str | None = None) -> str:
        """A reply to a reminder. ``sender``: the WhatsApp id, or the SMS sender's phone (01...)."""
        from apps.observability.metrics import REMINDERS

        appt, r, lang, refused = self._active(appointment_id, sender, fallback_language)
        if refused:
            return refused
        when = format_when(appt.slot.start.astimezone(self.calendar.tz), lang)
        if action == "confirm":
            self.calendar.set_reminder(appointment_id, {**r, "reply": "confirmed",
                                                        "replied_at": self.now().isoformat()})
            self.audit.record(f"patient:{appt.patient_id}", "appointment_confirmed", agent="communication",
                              input={"appointment_id": appointment_id})
            REMINDERS.labels(r["channel"], "confirmed").inc()
            return CONFIRMED[lang].format(when=when)
        self.calendar.cancel_slot(appointment_id)
        self.calendar.release(self._holder(appointment_id))
        self.calendar.set_reminder(appointment_id, {**_without_offer(r), "reply": "cancelled",
                                                    "replied_at": self.now().isoformat()})
        self.audit.record(f"patient:{appt.patient_id}", "appointment_cancelled", agent="communication",
                          input={"appointment_id": appointment_id, "via": f"{r['channel']}_reminder"})
        REMINDERS.labels(r["channel"], "cancelled").inc()
        return CANCELLED[lang].format(id=appointment_id, when=when)

    # -- rescheduling ------------------------------------------------------- #
    @staticmethod
    def _holder(appointment_id: str) -> str:
        return f"reschedule:{appointment_id}"

    def new_times(self, appointment_id: str, sender: str, fallback_language: str | None = None,
                  wish: str | Wish | date | None = None, strict: bool = False) -> tuple[str, int] | None:
        """The patient asked to change the time: hold up to 3 free times in the same specialty and
        list them. ``wish``: what they asked for (a day, a time of day, a doctor), as their words
        (``parse_wish``) or already parsed. Returns (the reply, the number of options). The booking
        is not touched yet, and if nothing matches the wish an earlier offer stays as it was.
        ``strict``: words that are not a wish return ``None`` (an ordinary message, not a reply)."""
        appt, r, lang, refused = self._active(appointment_id, sender, fallback_language)
        if refused:
            return None if strict else (refused, 0)
        now, holder, tz = self.now(), self._holder(appointment_id), self.calendar.tz
        today, last = now.astimezone(tz).date(), (now + timedelta(days=RESCHEDULE_DAYS)).astimezone(tz).date()
        again = ANOTHER_DAY[r["channel"]][lang].format(ref=appointment_id)
        doctors = self.calendar.list_doctors(appt.slot.specialty)
        if isinstance(wish, date):
            wish = Wish(day=wish)
        elif isinstance(wish, str):
            wish = parse_wish(wish, today, doctors)
            if wish is None:
                return None if strict else (WISH_UNCLEAR[lang].format(ref=appointment_id, again=again), 0)
        wish = wish or Wish()
        if wish.doctor_name:
            listed = " / ".join(_doctor_label(d, lang) for d in doctors)
            return DOCTOR_UNKNOWN[lang].format(name=_title(wish.doctor_name, lang), doctors=listed, ref=appointment_id,
                                               again=again), 0
        if wish.day and not today <= wish.day <= last:
            return DAY_OUT_OF_RANGE[lang].format(last=format_day(last, lang), ref=appointment_id, again=again), 0

        slots = self._search(appt, wish, now, last, holder)
        doctor = next((d for d in doctors if d["doctor_id"] == wish.doctor_id), None)
        said = describe(wish, lang, _doctor_label(doctor, lang) if doctor else None)
        if not slots and wish:
            within = "" if wish.day else WITHIN[lang].format(days=RESCHEDULE_DAYS)
            return NO_WISH_TIMES[lang].format(wish=said, within=within, ref=appointment_id, again=again), 0
        if not slots:
            when = format_when(appt.slot.start.astimezone(tz), lang)
            return NO_TIMES[lang].format(days=RESCHEDULE_DAYS, ref=appointment_id, when=when), 0
        self.calendar.hold([s.slot_id for s in slots], holder, minutes=RESCHEDULE_HOLD.total_seconds() / 60)
        self.calendar.set_reminder(appointment_id, {**r, "reschedule": {
            "options": [s.slot_id for s in slots], "expires": (now + RESCHEDULE_HOLD).isoformat()}})
        options = "\n".join(
            f"{i}. {format_when(s.start.astimezone(tz), lang)} - "
            f"{s.doctor_name_ar if lang == 'ar' else s.doctor_name}" for i, s in enumerate(slots, 1))
        header = (HEADER[lang]["wish"].format(wish=said, ref=appointment_id) if wish
                  else HEADER[lang]["any"].format(ref=appointment_id))
        return NEW_TIMES[lang].format(header=header, options=options, how=HOW[r["channel"]][lang]), len(slots)

    def _search(self, appt: Appointment, wish: Wish, now: datetime, last: date, holder: str) -> list:
        """Up to 3 free slots matching the wish, earliest first, day by day over the window. The
        appointment's own time (even with another doctor) is no change, so it is left out."""
        tz, found = self.calendar.tz, []
        day = wish.day or now.astimezone(tz).date()
        while day <= (wish.day or last) and len(found) < 3:
            lo = max(now + self.slot_lead, datetime.combine(day, wish.after or time.min, tz))
            hi = datetime.combine(day, wish.before or time.max, tz)
            if wish.before:
                hi -= timedelta(microseconds=1)              # "before 12": a slot starting at 12 is not
            if lo <= hi:
                found += [s for s in self.calendar.find_slots(appt.slot.specialty, lo, hi, limit=4, holder=holder,
                                                              doctor_id=wish.doctor_id)
                          if s.start != appt.slot.start]
            day += timedelta(days=1)
        return found[:3]

    def pending_choice(self, sender: str) -> str | None:
        """The booking this sender was offered new times for, up to a day after the offer lapsed (so a
        late "1" is told the times are gone instead of starting a new conversation)."""
        now = self.now()
        for appt in self.calendar.upcoming(now, now + timedelta(days=366)):
            r = appt.reminder or {}
            offer = r.get("reschedule") or {}
            if r.get("to") == sender and offer and datetime.fromisoformat(offer["expires"]) > now - timedelta(days=1):
                return appt.appointment_id
        return None

    def move(self, appointment_id: str, sender: str, choice: int, fallback_language: str | None = None) -> str:
        """Book option ``choice`` (1-3) of the times offered, then cancel the old booking. The
        reminder moves with it."""
        from apps.observability.metrics import REMINDERS

        appt, r, lang, refused = self._active(appointment_id, sender, fallback_language)
        if refused:
            return refused
        now, holder = self.now(), self._holder(appointment_id)
        offer = r.get("reschedule") or {}
        options = offer.get("options") or []
        if not options or datetime.fromisoformat(offer["expires"]) <= now or not 1 <= choice <= len(options):
            return EXPIRED[r["channel"]][lang].format(ref=appointment_id)
        try:
            new = self.calendar.book_slot(appt.patient_id, options[choice - 1], holder=holder)
        except SlotUnavailableError:
            self.calendar.release(holder)
            self.calendar.set_reminder(appointment_id, _without_offer(r))
            return TAKEN[r["channel"]][lang].format(ref=appointment_id)
        self.calendar.release(holder)
        self.calendar.cancel_slot(appointment_id)
        self.calendar.set_reminder(appointment_id, {**_without_offer(r), "reply": "rescheduled",
                                                    "moved_to": new.appointment_id, "replied_at": now.isoformat()})
        due_later = new.slot.start - now > self.lead
        self.calendar.set_reminder(new.appointment_id, {
            "channel": r["channel"], "to": r["to"], "language": lang,
            "status": "scheduled" if due_later else "off",      # too close: the reply below is the reminder
            "opted_in_at": r.get("opted_in_at"), "attempts": 0, "moved_from": appointment_id})
        self.audit.record(f"patient:{appt.patient_id}", "appointment_rescheduled", agent="communication",
                          input={"from": appointment_id, "to": new.appointment_id, "via": f"{r['channel']}_reminder"})
        REMINDERS.labels(r["channel"], "rescheduled").inc()
        return MOVED[lang].format(when=format_when(new.slot.start.astimezone(self.calendar.tz), lang),
                                  location=new.slot.location, new=new.appointment_id, old=appointment_id)


def _without_offer(r: dict) -> dict:
    return {k: v for k, v in r.items() if k != "reschedule"}


def _doctor_label(d: dict, lang: str) -> str:
    return d["name_ar"] if lang == "ar" else d["name"]


def _title(name: str, lang: str) -> str:
    """The name the patient gave, as a doctor's name: 'smith' -> 'Dr. Smith', 'سامي' -> 'د. سامي'."""
    return f"Dr. {name.title()}" if lang == "en" else f"د. {name}"
