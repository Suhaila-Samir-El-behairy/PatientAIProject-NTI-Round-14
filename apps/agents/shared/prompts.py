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

# --------------------------------------------------------------------------- #
# Orchestrator messages
# --------------------------------------------------------------------------- #
ORCHESTRATOR_MESSAGES: dict[str, dict[str, str]] = {
    "ask_phone": {
        "en": "To find your file, what is your mobile number?",
        "ar": "عشان أوصل لملفك، ممكن رقم موبايلك؟",
    },
    "invalid_phone": {
        "en": "I couldn't read that number. Please send an Egyptian mobile number, like 01012345678.",
        "ar": "مقدرتش أقرا الرقم. ابعتلي رقم موبايل مصري، زي 01012345678.",
    },
    "no_phone_continue": {
        "en": "No problem, we can continue without opening your file.",
        "ar": "مفيش مشكلة، نقدر نكمل من غير ما نفتح ملفك.",
    },
    "greet_returning": {
        "en": "Welcome back{name}.",
        "ar": "أهلا بيك تاني{name}.",
    },
    "greet_new": {
        "en": "Welcome! I've opened a new file for you.",
        "ar": "أهلا بيك! فتحتلك ملف جديد.",
    },
    "ask_consent": {
        "en": ("Before we continue: to assess your symptoms I need to use your health information "
               "(what you tell me and your medical history at this hospital). It is stored securely, "
               "used only for your care, and you can withdraw this permission at any time. "
               "Do you agree? (yes / no)"),
        "ar": ("قبل ما نكمل: عشان أقدر أقيّم الأعراض محتاج أستخدم بياناتك الصحية "
               "(اللي هتقولهالي وتاريخك الطبي في المستشفى). البيانات محفوظة بأمان ومش هتستخدم "
               "غير لعلاجك، وتقدر تلغي الموافقة في أي وقت. موافق؟ (أيوه / لأ)"),
    },
    "consent_unclear": {
        "en": "Sorry, please answer yes or no.",
        "ar": "معلش، رد بأيوه أو لأ.",
    },
    "consent_thanks": {
        "en": "Thank you.",
        "ar": "شكرا.",
    },
    "refuse": {
        "en": ("No problem. Without your permission I can't assess symptoms, but our reception team "
               "can help you by phone. If this is an emergency, call 123. You can message us again "
               "any time if you change your mind."),
        "ar": ("مفيش مشكلة. من غير موافقتك مقدرش أقيّم الأعراض، بس الاستقبال يقدر يساعدك في التليفون. "
               "لو دي حالة طوارئ اتصل بـ ١٢٣. وتقدر تكلمنا تاني في أي وقت لو غيرت رأيك."),
    },
    "schedule_pending": {
        "en": "Our booking team will contact you to confirm the appointment time.",
        "ar": "فريق الحجز هيكلمك عشان يأكد معاك ميعاد الكشف.",
    },
    "closing": {
        "en": "Thank you for contacting {hospital}. Take care.",
        "ar": "شكرا إنك كلمت {hospital}. ألف سلامة عليك.",
    },
    "session_ended": {
        "en": "This conversation has ended. Please start a new chat if you need anything else.",
        "ar": "المحادثة دي خلصت. ابدأ محادثة جديدة لو محتاج أي حاجة تانية.",
    },
}
