"""Medicine suggestions in self-care advice, checked against the patient's record.

A protocol may suggest an over-the-counter medicine (``medication`` on the chunk). The suggestion is
left out when the record shows an allergy to it, a condition where it needs a doctor's advice, or that
the patient already takes it; the patient is told to ask a pharmacist or doctor instead. Without a
record (not identified, or no consent) the suggestion comes with a short caution.
The rules live in data/knowledge/medication_safety.json and must be reviewed by a clinician.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from apps.agents.shared.schemas import Chunk, HistoryOutput

SAFETY_PATH = Path(__file__).resolve().parents[3] / "data" / "knowledge" / "medication_safety.json"

ASK_FIRST = {
    "en": "Your record shows a reason to be careful with some medicines, so ask a pharmacist or doctor "
          "before taking any pain or fever medicine.",
    "ar": "ملفك فيه سبب يخلينا نحرص في الأدوية، فاسأل الصيدلي أو الدكتور قبل ما تاخد أي مسكن أو خافض حرارة.",
}
NO_RECORD_CAUTION = {
    "en": "If you have a medicine allergy or liver disease, ask a pharmacist first.",
    "ar": "لو عندك حساسية من أدوية أو مشكلة في الكبد، اسأل الصيدلي الأول.",
}


@lru_cache(maxsize=1)
def load_rules(path: str | None = None) -> dict:
    data = json.loads(Path(path or SAFETY_PATH).read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if not k.startswith("_")}


def _hits(entries: list[str], terms: list[str]) -> bool:
    low = [e.lower() for e in entries]
    return any(t.lower() in e for e in low for t in terms)


def withheld_reason(drug: str, profile: HistoryOutput | None) -> str | None:
    """Why ``drug`` must not be suggested to this patient, or None if it may be."""
    if profile is None:
        return None
    rule = load_rules().get(drug)
    if rule is None:
        return "no safety rule for this medicine"          # unknown medicine: never suggest it
    if _hits(profile.allergies, rule.get("allergy_terms", [])):
        return "allergy"
    if _hits(profile.conditions, rule.get("condition_terms", [])):
        return "condition"
    if _hits(profile.medications, rule.get("already_taking_terms", [])):
        return "already taking"
    return None


def medication_text(chunk: Chunk | None, profile: HistoryOutput | None, lang: str) -> tuple[str, str | None]:
    """(sentence to add to the advice, reason it was withheld or None)."""
    if chunk is None or not chunk.medication:
        return "", None
    sentence = getattr(chunk, f"medication_{lang}", "")
    reason = withheld_reason(chunk.medication, profile)
    if reason:
        return ASK_FIRST[lang], reason
    if profile is None or not profile.found:
        return f"{sentence} {NO_RECORD_CAUTION[lang]}", None
    return sentence, None
