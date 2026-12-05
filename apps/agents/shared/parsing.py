"""Deterministic parsers for the orchestrator's structured questions."""
from __future__ import annotations

import re
from typing import Literal

from apps.agents.shared.text import normalize_text

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_PHONE = re.compile(r"(?:\+?20|0020)?0?(1[0125]\d{8})")
_ARABIC_LETTER = re.compile(r"[؀-ۿ]")

_NO = ["مش موافق", "مش موافقه", "مش عايز", "مش عايزه", "لا", "لاء", "رافض", "رافضه", "مرفوض",
       "no", "nope", "don't agree", "do not agree", "disagree", "i don't", "refuse"]
_YES = ["ايوه", "ايوا", "اه", "نعم",   # not "ايه": in Egyptian Arabic it means "what?"
 "موافق", "موافقه", "ماشي", "تمام", "اكيد", "اوكي",
        "yes", "yeah", "yep", "ok", "okay", "agree", "i agree", "sure", "of course"]


def parse_phone(text: str) -> str | None:
    """Extract an Egyptian mobile number, returned as 01XXXXXXXXX."""
    digits = re.sub(r"[\s\-()]", "", text.translate(_ARABIC_DIGITS))
    m = _PHONE.search(digits)
    return f"0{m.group(1)}" if m else None


def _has_phrase(norm: str, phrase: str) -> bool:
    return re.search(rf"(?<![\w]){re.escape(normalize_text(phrase))}(?![\w])", norm) is not None


def parse_consent(text: str) -> Literal["yes", "no", "unclear"]:
    norm = normalize_text(text)
    if any(_has_phrase(norm, p) for p in _NO):     # check "no" first: "مش موافق" contains "موافق"
        return "no"
    if any(_has_phrase(norm, p) for p in _YES):
        return "yes"
    return "unclear"


_FRANCO_DIGIT_WORD = re.compile(r"\b[a-z]*[a-z][2357][a-z]+\b|\b[2357][a-z]{2,}\b|\b[a-z]{2,}[2357]\b")
_FRANCO_WORDS = {"msh", "mesh", "mish", "ana", "enta", "enty", "ezay", "keda", "awi", "gamed", "abouya",
                 "ommy", "ebny", "benty", "3ayez", "3ayza", "embare7", "delwa2ty", "fe", "3andy", "3ando",
                 "w", "ya", "el", "men", "mn", "bas", "aywa", "la2", "tamam", "shwaya"}


def is_franco(text: str) -> bool:
    """Egyptian Arabic written in Latin letters + digits (Arabizi), e.g. "msh 2ader atnafas"."""
    low = text.lower()
    words = re.findall(r"[a-z0-9']+", low)
    if not words:
        return False
    digit_words = len(_FRANCO_DIGIT_WORD.findall(low))
    franco_words = sum(w in _FRANCO_WORDS for w in words)
    return digit_words >= 1 or franco_words >= max(2, len(words) // 3)


def detect_language(text: str) -> Literal["ar-EG", "en"]:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return "ar-EG"
    arabic = sum(1 for c in letters if _ARABIC_LETTER.match(c))
    if arabic / len(letters) >= 0.3 or is_franco(text):
        return "ar-EG"
    return "en"


_ORDINALS = [
    ["الاول", "الاولي", "اول واحد", "first", "1st", "one", "واحد"],
    ["التاني", "التانيه", "تاني واحد", "second", "2nd", "two", "اتنين"],
    ["التالت", "التالته", "تالت واحد", "third", "3rd", "three", "تلاته"],
]


def parse_choice(text: str, n_options: int) -> int | Literal["no"] | None:
    """Which proposed option (0-based) the patient picked; "no" to decline; None if unclear."""
    if parse_consent(text) == "no":
        return "no"
    norm = normalize_text(text.translate(_ARABIC_DIGITS))
    digits = [int(d) for d in re.findall(r"(?<!\d)([1-9])(?!\d)", norm)]
    picks = {d - 1 for d in digits if 1 <= d <= n_options}
    for i, words in enumerate(_ORDINALS[:n_options]):
        if any(_has_phrase(norm, w) for w in words):
            picks.add(i)
    if len(picks) == 1:
        return picks.pop()
    if not picks and n_options == 1 and parse_consent(text) == "yes":
        return 0
    return None
