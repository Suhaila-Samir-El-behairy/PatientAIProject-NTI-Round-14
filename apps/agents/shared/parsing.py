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


def detect_language(text: str) -> Literal["ar-EG", "en"]:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return "ar-EG"
    arabic = sum(1 for c in letters if _ARABIC_LETTER.match(c))
    return "ar-EG" if arabic / len(letters) >= 0.3 else "en"
