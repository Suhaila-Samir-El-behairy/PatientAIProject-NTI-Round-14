"""Offline symptom extractor: keyword matching against the knowledge base.

Used when the LLM is not available (no GOOGLE_API_KEY, quota, network) so the
assistant degrades instead of failing, and for demos without a key. It is
deliberately simple and cautious:

- symptoms come from the KB ``keywords`` (+ a few extra phrasings below);
- severity from intensity words ("شديد", "جامد", "very bad" -> 8; "خفيف", "mild" -> 3; else 5);
- duration from phrases like "من يومين", "since yesterday", "3 days";
- age and pregnancy when stated.

Red flags never depend on this: the deterministic guardrail runs first.
Accuracy is measured separately (``python -m apps.eval.report``); the LLM is
the primary extractor.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from apps.agents.shared.config import get_settings
from apps.agents.shared.schemas import Message, Symptom, SymptomSet
from apps.agents.shared.text import normalize_text

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

# Egyptian-Arabic verb forms and Franco-Arabic (Arabizi) spellings the KB keyword lists lack.
EXTRA_KEYWORDS = {
    "fever": ["feverish", "high temperature", "سخنان", "سخنه", "عندي حراره", "sokhoneya", "sokhonia", "s5oneya",
              "7arara"],
    "cough": ["ka7a", "kaha", "bako7", "bakoh"],
    "dizziness": ["بيدوخ", "بدوخ", "دايخه", "بتدوخ", "dayekh", "da2ekh", "dokha"],
    "runny_nose": ["bard", "zokam", "rash7"],
    "abdominal_pain": ["stomach pain", "stomach hurts", "tummy", "belly", "بطني بتوجعني", "وجع في بطني", "مغص",
                       "maghas", "ma8as", "batny"],
    "headache": ["headaches", "head hurts", "راسي بتوجعني", "وجع في راسي", "suda3", "soda3"],
    "sore_throat": ["throat", "زوري بيوجعني", "التهاب في الزور", "zoory", "zoori", "zore"],
    "rash": ["itchy", "itching", "hives"],
    "vomiting": ["vomit", "throw up", "threw up", "رجعت", "بيرجع", "بترجع"],
    "diarrhea": ["loose motion", "بطني ماشيه"],
    "back_pain": ["back hurts", "my back"],
    "joint_pain": ["knee", "joint", "joints", "elbow", "shoulder pain"],
    "ear_pain": ["ear", "ears", "ودنه", "ودنها", "ودني بتوجعني"],
    "shortness_of_breath": ["short of breath", "out of breath", "نفسي قصير"],
    "urinary_pain": ["burning when i pee", "burns when i pee", "حرقان وانا بعمل حمام"],
}
# Words too ambiguous on their own (e.g. "hot" weather, "حبوب" = pills or spots, "بول" alone).
SKIP_KEYWORDS = {"hot", "بلع", "حبوب", "بول", "cold", "spots", "حرقان"}

SEVERE = ["severe", "very bad", "really bad", "terrible", "unbearable", "worst", "extreme", "a lot",
          "شديد", "شديده", "جامد", "جامده", "اوي", "مش قادر استحمل", "مش طايق", "فظيع", "جدا"]
MODERATE = ["bad", "high", "strong", "quite bad", "قوي", "قويه", "عالي", "عاليه", "كتير"]
MILD = ["mild", "slight", "a little", "a bit", "not bad", "خفيف", "خفيفه", "بسيط", "بسيطه", "شويه"]

_DURATIONS = [
    (r"(\d+)\s*(?:hours?|hrs?|ساعه|ساعات)", 1), (r"(\d+)\s*(?:days?|يوم|ايام)", 24),
    (r"(\d+)\s*(?:weeks?|اسبوع|اسابيع)", 168), (r"(\d+)\s*(?:months?|شهر|شهور)", 720),
]
_FIXED = [
    ("اسبوعين", 336), ("two weeks", 336), ("يومين", 48), ("two days", 48), ("تلات ايام", 72),
    ("three days", 72), ("اسبوع", 168), ("a week", 168), ("شهر", 720), ("a month", 720),
    ("امبارح", 24), ("yesterday", 24), ("last night", 12), ("النهارده", 6), ("today", 6),
    ("الصبح", 6), ("this morning", 6), ("من ساعه", 1), ("an hour", 1),
]


def _pattern(word: str) -> re.Pattern:
    w = re.escape(normalize_text(word))
    if re.search(r"[a-z]", word):
        return re.compile(rf"(?<![a-z]){w}(?![a-z])")
    return re.compile(w)       # Arabic: substring (prefixes like و/ب/ال attach to words)


class KeywordSymptomExtractor:
    def __init__(self, protocols_path: str | Path | None = None):
        kb = json.loads(Path(protocols_path or get_settings().protocols_path).read_text(encoding="utf-8"))
        self._symptoms: dict[str, list[re.Pattern]] = {}
        for c in kb["chunks"]:
            if c["kind"] != "symptom" or c["symptom"] == "unclear":
                continue
            words = [k for k in c.get("keywords", []) if normalize_text(k) not in SKIP_KEYWORDS]
            words += EXTRA_KEYWORDS.get(c["symptom"], [])
            self._symptoms[c["symptom"]] = [_pattern(w) for w in words]
        self._severe = [_pattern(w) for w in SEVERE]
        self._moderate = [_pattern(w) for w in MODERATE]
        self._mild = [_pattern(w) for w in MILD]

    def extract(self, text: str) -> SymptomSet:
        norm = normalize_text(text.translate(_DIGITS))
        names = [s for s, pats in self._symptoms.items() if any(p.search(norm) for p in pats)]
        severity = 8 if any(p.search(norm) for p in self._severe) else \
            7 if any(p.search(norm) for p in self._moderate) else \
            3 if any(p.search(norm) for p in self._mild) else 5
        duration = self._duration(norm)
        age = self._age(norm)
        age_months = self._age_months(norm)
        if age_months is not None and age is None:
            age = age_months // 12
        pregnant = True if re.search(r"pregnan|حامل", norm) else None
        return SymptomSet(
            chief_complaint=text[:200],
            symptoms=[Symptom(name=n, severity=severity, duration_hours=duration) for n in names],
            age=age, age_months=age_months, pregnant=pregnant,
        )

    @staticmethod
    def _duration(norm: str) -> float | None:
        for pat, mult in _DURATIONS:
            if m := re.search(pat, norm):
                return float(m.group(1)) * mult
        for phrase, hours in _FIXED:
            if _pattern(phrase).search(norm):
                return float(hours)
        return None

    @staticmethod
    def _age(norm: str) -> int | None:
        if m := re.search(r"(\d{1,3})\s*(?:years? old|year-old|yo\b|سنه|سنين|سنة)", norm):
            age = int(m.group(1))
            return age if age <= 120 else None
        if m := re.search(r"(\d{1,2})\s*(?:months? old|شهور|شهر)", norm):
            if re.search(r"baby|ابني|بنتي|رضيع|بيبي|عمره|عمرها", norm):
                return 0
        if re.search(r"newborn|infant|رضيع|مولود", norm):
            return 0
        return None

    @staticmethod
    def _age_months(norm: str) -> int | None:
        """A baby's age in months, only when said as an age ("3 months old", "عمره شهرين"), never a duration."""
        if re.search(r"newborn|new born|\d+\s*(?:days?|weeks?)[\s-]*old|مولود|حديث الولاده|عمر[هو]ا? (?:ايام|اسبوع)", norm):
            return 0
        if m := re.search(r"(\d{1,2})[\s-]*months?[\s-]*old", norm):
            return int(m.group(1))
        if m := re.search(r"عمر(?:ه|ها) (\d{1,2}) ?(?:شهور|شهر)", norm):
            return int(m.group(1))
        if re.search(r"عمر(?:ه|ها) شهرين", norm):
            return 2
        if re.search(r"عمر(?:ه|ها) شهر(?!ين)", norm):
            return 1
        return None

    async def __call__(self, messages: list[Message]) -> SymptomSet:
        return self.extract("\n".join(m.content for m in messages if m.role == "user"))


class FallbackExtractor:
    """Primary (LLM) extractor; on any failure, the keyword extractor. Records which one ran."""

    def __init__(self, primary, fallback: KeywordSymptomExtractor):
        self.primary, self.fallback = primary, fallback
        self.last_used = "llm"
        self.failures = 0

    async def __call__(self, messages: list[Message]) -> SymptomSet:
        try:
            result = await self.primary(messages)
            self.last_used = "llm"
            return result
        except Exception:
            import logging
            logging.getLogger(__name__).exception("LLM extraction failed; using keyword fallback")
            self.failures += 1
            self.last_used = "keyword"
            return await self.fallback(messages)
