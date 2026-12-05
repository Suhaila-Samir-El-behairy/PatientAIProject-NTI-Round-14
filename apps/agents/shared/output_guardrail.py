"""Output guardrail (docs section 2.1): runs on every assistant message before delivery.

Blocks:
  1. Diagnosis language: a diagnostic phrase ("you have", "عندك", "التشخيص"...) and a
     disease term in the same sentence. ("This is not a diagnosis." passes.)
  2. Clinical triage advice without a cited knowledge-base chunk.
  3. Prescribing: an explicit dose ("500 mg", "2 tablets") or a prescription-only
     medicine (antibiotics, steroids, opioids...). Over-the-counter advice from the
     KB ("paracetamol as directed on the pack") is allowed.
Blocked messages are replaced with a safe fallback and recorded in the trace.

Phase 1-3 text comes from fixed templates, so this is a safety net that becomes
essential once free LLM text reaches patients (FAQ answers, Phase 4).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from apps.agents.shared.text import normalize_text

DIAGNOSTIC_PHRASES = {
    "en": ["you have", "you've got", "you have got", "you are suffering from", "you're suffering from",
           "you probably have", "you likely have", "you might have", "it is likely", "it's likely",
           "it is probably", "it's probably", "this is a", "this is an", "diagnosis is", "diagnosed with",
           "sounds like", "looks like you have", "you are having a", "you're having a"],
    "ar": ["عندك", "انت عندك", "انتي عندك", "مصاب ب", "مصابه ب", "التشخيص", "تشخيصك", "ده غالبا",
           "دي غالبا", "غالبا عندك", "اكيد عندك", "الاعراض دي بتاعه"],
}
DISEASE_TERMS = {
    "en": ["heart attack", "stroke", "pneumonia", "appendicitis", "infection", "cancer", "tumour", "tumor",
           "diabetes", "covid", "influenza", "flu", "migraine", "meningitis", "gastroenteritis", "uti",
           "kidney stone", "ulcer", "angina", "asthma attack", "sepsis", "bronchitis", "sinusitis",
           "tonsillitis", "food poisoning", "fracture", "virus", "viral", "bacterial"],
    "ar": ["جلطه", "ذبحه", "التهاب", "عدوي", "سرطان", "ورم", "سكر", "كورونا", "انفلونزا", "صداع نصفي",
           "حصوه", "قرحه", "نزله معويه", "تسمم", "كسر", "فيروس", "ميكروب", "الزايده"],
}
PRESCRIPTION_TERMS = ["antibiotic", "antibiotics", "amoxicillin", "augmentin", "azithromycin", "ciprofloxacin",
                      "cortisone", "prednisolone", "dexamethasone", "tramadol", "codeine", "morphine",
                      "diazepam", "xanax", "insulin dose", "مضاد حيوي", "مضادات حيويه", "اوجمنتين", "كورتيزون",
                      "ترامادول", "كودايين", "زيثروماكس"]
_DOSE = re.compile(r"\d+(?:[.,]\d+)?\s*(?:mg|mcg|ml|g\b|مجم|ملجم|ملي|مل\b|tablets?|pills?|capsules?|حبايه|حبايات|قرص|اقراص|برشام)")

SAFE_FALLBACK = {
    "en": "I can't give a diagnosis, but a clinician can assess you. If you feel worse, call 123.",
    "ar": "مقدرش أدي تشخيص، بس الدكتور يقدر يكشف عليك. لو حسيت إنك أسوأ اتصل بـ ١٢٣.",
}
_SENTENCES = re.compile(r"[.!?؟\n]+")
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def _compile(words: list[str]) -> re.Pattern:
    alts = "|".join(re.escape(normalize_text(w)) for w in sorted(words, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{alts})")


_PHRASES = _compile(DIAGNOSTIC_PHRASES["en"] + DIAGNOSTIC_PHRASES["ar"])
_TERMS = _compile(DISEASE_TERMS["en"] + DISEASE_TERMS["ar"])
_RX = _compile(PRESCRIPTION_TERMS)


@dataclass
class Verdict:
    ok: bool
    reasons: list[str] = field(default_factory=list)


def check_text(text: str) -> Verdict:
    reasons = []
    for sentence in _SENTENCES.split(normalize_text(text)):
        phrase, term = _PHRASES.search(sentence), _TERMS.search(sentence)
        if phrase and term:
            reasons.append(f"diagnosis language: '{phrase.group(0)}' + '{term.group(0)}'")
        if m := _RX.search(sentence):
            reasons.append(f"prescription-only medicine: '{m.group(0)}'")
        if m := _DOSE.search(sentence.translate(_DIGITS)):
            reasons.append(f"explicit dose: '{m.group(0)}'")
    return Verdict(ok=not reasons, reasons=reasons)


def check_citations(triage) -> Verdict:
    """Clinical advice must be grounded: any non-emergency triage answer needs a citation."""
    if triage is None or triage.next_action in ("need_more_info", "handoff_human", "escalate_emergency"):
        return Verdict(True)
    if not triage.cited_chunks:
        return Verdict(False, ["triage advice without cited chunks"])
    return Verdict(True)
