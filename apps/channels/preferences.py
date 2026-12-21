"""What a patient asks for when moving an appointment: a day, a time of day and/or a doctor.

``parse_wish("Tuesday after 5 pm with Dr. Hany", today, doctors)`` and its Egyptian-Arabic
equivalents ("التلات بعد 5 مع دكتور هاني", "بكرة الصبح", "بعد الضهر") give a ``Wish``. The
reminder service turns it into calendar searches (``ReminderService.new_times``).

The parser is strict on purpose: every word must be understood (or be a small filler word such as
"on", "please", "يوم", "مع"), otherwise it returns ``None``. A reply to an SMS reminder is told
apart from an ordinary message this way, so "I have had pain since Tuesday" is never taken for a
request to move the appointment to Tuesday.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, time, timedelta

from apps.agents.shared.prompts import _AR_DAYS

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_AR_NORM = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "ـ": None,
                          **dict.fromkeys("ًٌٍَُِّْ", None)})


def norm(text: str) -> str:
    """Lower case, Western digits, one spelling of each Arabic letter (أ/إ/آ -> ا, ة -> ه, ى -> ي)."""
    return " ".join((text or "").lower().translate(_DIGITS).translate(_AR_NORM).split())


def _keys(words: str | tuple[str, ...], value):
    return {norm(w): value for w in (words.split("|") if isinstance(words, str) else words)}


_WEEKDAYS: dict[str, int] = {   # Monday = 0, as datetime.weekday()
    **_keys("monday|mon|الاثنين|الإثنين|الأثنين|الاتنين|اتنين|اثنين", 0),
    **_keys("tuesday|tue|tues|الثلاثاء|الثلاثا|التلات|التلاتاء|تلات|ثلاثاء", 1),
    **_keys("wednesday|wed|الأربعاء|الاربعاء|الأربع|الاربع|اربع|أربع|اربعاء", 2),
    **_keys("thursday|thu|thur|thurs|الخميس|خميس", 3),
    **_keys("friday|fri|الجمعة|الجمعه|جمعة|جمعه", 4),
    **_keys("saturday|sat|السبت|سبت", 5),
    **_keys("sunday|sun|الأحد|الاحد|الحد|حد|أحد|احد", 6),
}
_RELATIVE_WORDS = {**_keys("today|النهارده|النهاردة|اليوم", 0), **_keys("tomorrow|بكرة|بكره|بكرا|غدا", 1)}
_RELATIVE_PHRASES = [(re.compile(rf"(?<!\w){p}(?!\w)"), n) for p, n in (
    (r"(?:the\s+)?day\s+after\s+tomorrow", 2), (r"after\s+tomorrow", 2), (r"بعد\s+بكر[هاة]", 2))]

MORNING, AFTERNOON, EVENING = "morning", "afternoon", "evening"
PARTS = {MORNING: (time(0), time(12)), AFTERNOON: (time(12), time(17)), EVENING: (time(17), time.max)}
_PART_WORDS = {**_keys("morning|early|الصبح|الصباح|صباحا|بدري", MORNING),
               **_keys("afternoon|noon|الضهر|الظهر|العصر", AFTERNOON),
               **_keys("evening|night|بالليل|بليل|الليل|المسا|المساء|بالمسا|مساء|المغرب", EVENING)}
_PART_PHRASES = [(re.compile(rf"(?<!\w){p}(?!\w)"), part) for p, part in (
    (r"in\s+the\s+morning", MORNING), (r"in\s+the\s+afternoon", AFTERNOON), (r"in\s+the\s+evening", EVENING),
    (r"at\s+night", EVENING), (r"بعد\s+ال[ضظ]هر", AFTERNOON))]

_PM = "pm|p\\.m\\.|م|مساء|مساءا|بالليل|الضهر|الظهر|العصر"
_AM = "am|a\\.m\\.|ص|صباحا|الصبح|الصباح"
_TIME = (r"(?:الساعه\s+)?(\d{1,2})(?::(\d{2}))?\s*(?:(" + _PM + r")|(" + _AM + r"))?(?!\w)")
_TIME_PHRASES = [(re.compile(rf"(?<!\w)(?:{words})\s+" + _TIME), kind) for words, kind in (
    (r"after|from|later\s+than|بعد|من", "after"),
    (r"before|until|till|by|earlier\s+than|قبل|لحد|لغايه", "before"),
    (r"at|around|about|حوالي|على", "at"),
)] + [
    (re.compile(r"(?<!\w)الساعه\s+(\d{1,2})(?::(\d{2}))?\s*(?:(" + _PM + r")|(" + _AM + r"))?(?!\w)"), "at"),
    (re.compile(r"(?<!\w)(\d{1,2})(?::(\d{2}))?\s*(?:(" + _PM + r")|(" + _AM + r"))(?!\w)"), "at"),
]
_DATE = re.compile(r"(?<![\w/])(\d{1,2})\s*[/.-]\s*(\d{1,2})(?:\s*[/.-]\s*(\d{4}|\d{2}))?(?![\w/])")
_FILLER = set(norm(w) for w in (
    "on next this coming the in at a an any please pls with or and time day slot appointment "
    "يوم في مع الجاي الجايه الجاية ياريت لو سمحت من فضلك عايز عاوز عايزه عاوزه ميعاد او و").split())
_DOCTOR_MARKERS = set(norm(w) for w in "dr doctor dr. د د. دكتور دكتوره دكتورة الدكتور الدكتوره الدكتورة".split())


@dataclass(frozen=True)
class Wish:
    day: date | None = None
    after: time | None = None            # the slot starts at or after this
    before: time | None = None           # ... and before this
    part: str | None = None              # morning / afternoon / evening, when that is how it was said
    doctor_id: str | None = None
    doctor_name: str | None = None       # a doctor the patient named who does not work in this clinic

    def __bool__(self) -> bool:
        return any((self.day, self.after, self.before, self.doctor_id, self.doctor_name))


def _hour(h: str, m: str | None, pm: str | None, am: str | None) -> time | None:
    hour, minute = int(h), int(m or 0)
    if pm and hour < 12:
        hour += 12
    elif am and hour == 12:
        hour = 0
    elif not pm and not am and 1 <= hour <= 7:
        hour += 12                       # "after 5": clinics run 8 am to 8 pm, so 5 is 5 pm
    return time(hour, minute) if hour <= 23 and minute <= 59 else None


def _doctor_tokens(doctors: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for d in doctors:
        for name in (d.get("name", ""), d.get("name_ar", "")):
            for tok in norm(name).replace(".", " ").split():
                if len(tok) >= 3 and tok not in _DOCTOR_MARKERS:
                    out.setdefault(tok, d)
    return out


def parse_wish(text: str, today: date, doctors: list[dict] | None = None) -> Wish | None:
    """The patient's words -> a ``Wish``, or ``None`` if any word is not understood."""
    t = norm(text).strip(" .!?؟،,")
    if not t:
        return None
    day = after = before = part = None
    for rx, n in _RELATIVE_PHRASES:
        if rx.search(t):
            day, t = today + timedelta(days=n), rx.sub(" ", t)
    m = _DATE.search(t)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
        year = (int(y) + 2000 if len(y) == 2 else int(y)) if y else today.year
        try:
            day = date(year, mo, d)
            if not y and day < today:
                day = date(year + 1, mo, d)          # "5/1" said in December is next January
        except ValueError:
            return None
        t = t[:m.start()] + " " + t[m.end():]
    for rx, kind in _TIME_PHRASES:
        while (m := rx.search(t)):
            at = _hour(*m.groups())
            if at is None:
                return None
            if kind == "after":
                after = at
            elif kind == "before":
                before = at
            else:                                    # "at 10": the hour from 10:00
                after, before = at, (time(at.hour + 1, at.minute) if at.hour < 23 else time.max)
            t = t[:m.start()] + " " + t[m.end():]
    for rx, p in _PART_PHRASES:
        if rx.search(t):
            part, t = p, rx.sub(" ", t)

    names = _doctor_tokens(doctors or [])
    doctor = unknown = None
    tokens = [w.strip(".,!?؟،") for w in t.split()]
    i = 0
    while i < len(tokens):
        w = tokens[i]
        if not w or w in _FILLER:
            pass
        elif w in _WEEKDAYS:
            day = today + timedelta(days=(_WEEKDAYS[w] - today.weekday()) % 7)
        elif w in _RELATIVE_WORDS:
            day = today + timedelta(days=_RELATIVE_WORDS[w])
        elif w in _PART_WORDS:
            part = _PART_WORDS[w]
        elif w in names:
            doctor = names[w]
        elif w in _DOCTOR_MARKERS:
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if nxt in names:
                doctor, i = names[nxt], i + 1
            elif nxt:
                unknown, i = nxt, i + 1
            else:
                return None
            while i + 1 < len(tokens) and tokens[i + 1] in names and names[tokens[i + 1]] is doctor:
                i += 1                               # "Dr. Hany Fawzy": the surname too
        else:
            return None
        i += 1
    explicit = bool(after or before)
    if part:
        lo, hi = PARTS[part]
        after = max(after, lo) if after else lo
        before = min(before, hi) if before else hi
    wish = Wish(day=day, after=after, before=before, part=None if explicit else part,
                doctor_id=doctor["doctor_id"] if doctor else None,
                doctor_name=None if doctor else unknown)
    return wish if wish else None


def parse_day(text: str, today: date) -> date | None:
    """Only a day ('Tuesday', 'بكرة', '16/12'), nothing else; ``None`` otherwise."""
    wish = parse_wish(text, today)
    return wish.day if wish and wish.day and not (wish.after or wish.before) else None


def format_day(d: date, lang: str) -> str:
    """'Tue 16 Dec' / 'الثلاثاء 16/12'."""
    if lang == "en":
        return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"
    return f"{_AR_DAYS[d.weekday()]} {d.day}/{d.month}"


def format_time(t: time, lang: str) -> str:
    """'5 PM', '5:30 PM' / '5 م', '10 ص'."""
    hour = t.hour % 12 or 12
    clock = f"{hour}" if t.minute == 0 else f"{hour}:{t.minute:02d}"
    if lang == "en":
        return f"{clock} {'AM' if t.hour < 12 else 'PM'}"
    return f"{clock} {'ص' if t.hour < 12 else 'م'}"


_PART_TEXT = {"en": {MORNING: "in the morning", AFTERNOON: "in the afternoon", EVENING: "in the evening"},
              "ar": {MORNING: "الصبح", AFTERNOON: "بعد الضهر", EVENING: "بالليل"}}


def describe(wish: Wish, lang: str, doctor_label: str | None = None) -> str:
    """'on Tue 16 Dec after 5 PM with Dr. Hany Fawzy' / 'يوم الثلاثاء 16/12 بعد 5 م مع د. هاني فوزي'."""
    en = lang == "en"
    parts = []
    if wish.day:
        parts.append(("on " if en else "يوم ") + format_day(wish.day, lang))
    if wish.part:
        parts.append(_PART_TEXT[lang][wish.part])
    elif wish.after and wish.before:
        a, b = format_time(wish.after, lang), format_time(wish.before, lang)
        parts.append(f"between {a} and {b}" if en else f"من {a} لـ {b}")
    elif wish.after:
        parts.append(("after " if en else "بعد ") + format_time(wish.after, lang))
    elif wish.before:
        parts.append(("before " if en else "قبل ") + format_time(wish.before, lang))
    if doctor_label:
        parts.append(("with " if en else "مع ") + doctor_label)
    return " ".join(parts)
