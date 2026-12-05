"""Prompts and patient-facing message templates.

Patient-facing triage text comes from fixed bilingual templates plus the
advice stored in the knowledge base. No free LLM text reaches the patient, so
the output can never contain a diagnosis (docs section 2.1, output guardrail).
"""

SYMPTOM_EXTRACTION_SYSTEM = """\
You extract structured symptom information from a patient conversation for a hospital triage system.
The patient may write in Egyptian Arabic, Modern Standard Arabic, or English.

Rules:
- You NEVER diagnose and NEVER estimate risk. You only extract what the patient said.
- Map each symptom to exactly one of these canonical ids: {symptom_ids}.
  If a symptom fits none of them, use "unclear".
- severity: 0-10 only if the patient gave a number or a clear word
  (mild ~3, moderate ~5, severe / "جامد" / "مش قادر" ~8). Otherwise null.
- duration_hours: convert what the patient said ("since yesterday" = 24, "3 days" = 72). Otherwise null.
- red_flags: only ids from {red_flag_ids}, only if clearly described.
- age / pregnant: only if stated.
- refuses_info: true if the patient refuses to describe symptoms.
- wants_human: true if the patient asks for a human / real person / doctor to talk to.
"""

SYMPTOM_EXTRACTION_USER = "Conversation:\n{conversation}"

DISCLAIMER = {
    "en": "This is not a diagnosis.",
    "ar": "ده مش تشخيص.",
}

ACTION_TEMPLATES: dict[str, dict[str, str]] = {
    "self_care": {
        "en": "Your symptoms look suitable for home care for now. {advice} If anything gets worse, contact us again.",
        "ar": "الأعراض اللي عندك ينفع تتعامل معاها في البيت دلوقتي. {advice} لو أي حاجة زادت كلمنا تاني.",
    },
    "schedule_routine": {
        "en": "We recommend seeing a doctor in the next few days, and I can book that for you. {advice}",
        "ar": "ننصحك تكشف عند دكتور خلال الأيام الجاية، وأقدر أحجزلك. {advice}",
    },
    "schedule_urgent": {
        "en": "You should be seen by a doctor today. I will book you an urgent appointment. {advice}",
        "ar": "لازم يكشف عليك دكتور النهارده. هحجزلك ميعاد مستعجل. {advice}",
    },
    "escalate_emergency": {
        "en": "{advice} We are contacting a clinician for you right now.",
        "ar": "{advice} إحنا بنكلم دكتور حالا عشانك.",
    },
    "handoff_human": {
        "en": "Of course. I am connecting you with a member of our team now.",
        "ar": "أكيد. هوصلك بحد من فريقنا دلوقتي.",
    },
    "need_more_info": {
        "en": "{question}",
        "ar": "{question}",
    },
}

EMERGENCY_FALLBACK = {
    "en": "This may be an emergency. Call 123 or go to the nearest emergency department now.",
    "ar": "ده ممكن يكون طوارئ. اتصل بـ ١٢٣ أو روح أقرب طوارئ حالا.",
}

CLARIFYING_QUESTIONS: dict[str, dict[str, str]] = {
    "symptoms": {
        "en": "Can you tell me what you are feeling, and where?",
        "ar": "ممكن تقولي إنت حاسس بإيه بالظبط وفين؟",
    },
    "severity": {
        "en": "From 0 to 10, how bad is it right now?",
        "ar": "من صفر لعشرة، التعب ده شديد قد إيه دلوقتي؟",
    },
    "onset": {
        "en": "When did it start?",
        "ar": "الموضوع ده بدأ من إمتى؟",
    },
}
