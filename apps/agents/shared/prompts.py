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
- age / pregnant: only if stated. age_months: for a child under 3 years, the age in months if stated
  (a baby a few days or weeks old = 0).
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
    "otp_sent": {
        "en": "To protect your file, I've sent a 6-digit code by SMS to {masked}. Please type it here.",
        "ar": "عشان نحمي ملفك، بعتنالك كود من ٦ أرقام في رسالة على {masked}. اكتبه هنا من فضلك.",
    },
    "otp_wrong": {
        "en": "That code isn't right. Please check the SMS and try again.",
        "ar": "الكود ده مش صح. بص على الرسالة وجرب تاني.",
    },
    "otp_failed": {
        "en": "I couldn't verify this number, so we'll continue without opening a patient file.",
        "ar": "مقدرتش أتأكد من الرقم، فهنكمل من غير ما نفتح ملف.",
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
    "consent_withdrawn": {
        "en": ("Done: your consent is withdrawn. I won't read or use your medical file from now on, "
               "and this conversation is closed. To get a copy of your data or to have it deleted, "
               "contact our reception. If this is an emergency, call 123."),
        "ar": ("تمام، الموافقة اتلغت. مش هقرا ولا هستخدم ملفك الطبي من دلوقتي، والمحادثة دي اتقفلت. "
               "لو عايز نسخة من بياناتك أو عايز تمسحها كلم الاستقبال. لو دي حالة طوارئ اتصل بـ ١٢٣."),
    },
    "propose_slots": {
        "en": "Here are the earliest available appointments:\n{options}\nReply with the number you want, or \"no\" if none suit you.",
        "ar": "دي أقرب المواعيد المتاحة:\n{options}\nابعت رقم الميعاد اللي يناسبك، أو \"لأ\" لو مفيش حاجة مناسبة.",
    },
    "propose_slots_voice": {
        "en": "Here are the earliest available appointments. {options}. Please say the number you want, or say no.",
        "ar": "دي أقرب المواعيد المتاحة. {options}. قول رقم الميعاد اللي يناسبك، أو قول لأ.",
    },
    "slot_choice_unclear_voice": {
        "en": "Please say one, two or three, or say no.",
        "ar": "قول واحد أو اتنين أو تلاتة، أو قول لأ.",
    },
    "ask_consent_voice": {
        "en": ("Before we continue: to assess your symptoms I need to use your health information. "
               "It is kept secure, used only for your care, and you can withdraw at any time. Do you agree? Please say yes or no."),
        "ar": ("قبل ما نكمل: عشان أقدر أقيّم الأعراض محتاج أستخدم بياناتك الصحية. البيانات محفوظة بأمان "
               "ومش هتستخدم غير لعلاجك، وتقدر تلغي الموافقة في أي وقت. موافق؟ قول أيوه أو لأ."),
    },
    "slot_choice_unclear": {
        "en": "Please reply with the number of the appointment (1, 2 or 3), or \"no\".",
        "ar": "ابعت رقم الميعاد (١ أو ٢ أو ٣)، أو \"لأ\".",
    },
    "slot_taken": {
        "en": "Sorry, that time was just taken.",
        "ar": "معلش، الميعاد ده لسه اتحجز حالا.",
    },
    "booked": {
        "en": "Booked: {doctor} ({specialty}), {when}, {location}. Your booking number is {appointment_id}. Please arrive 15 minutes early.",
        "ar": "تم الحجز: {doctor} ({specialty})، {when}، {location}. رقم الحجز {appointment_id}. ياريت تيجي قبل الميعاد بربع ساعة.",
    },
    "callback": {
        "en": "No problem. Our reception team will call you{phone} to arrange a suitable time.",
        "ar": "مفيش مشكلة. الاستقبال هيكلمك{phone} عشان يحددوا معاك ميعاد مناسب.",
    },
    "no_availability": {
        "en": "There are no free appointments in the next few days, so our reception team will call you{phone} to arrange one. If you feel worse, call 123.",
        "ar": "مفيش مواعيد فاضية في الأيام الجاية، فالاستقبال هيكلمك{phone} عشان يحددوا ميعاد. لو حسيت إنك أسوأ اتصل بـ ١٢٣.",
    },
    "no_urgent_slot": {
        "en": "There is no urgent appointment available in time, so I've asked the on-call doctor to call you back shortly. If you feel worse, call 123 or go to the nearest emergency department.",
        "ar": "مفيش ميعاد مستعجل متاح في الوقت المناسب، فطلبت من الدكتور المناوب يكلمك قريب. لو حسيت إنك أسوأ اتصل بـ ١٢٣ أو روح أقرب طوارئ.",
    },
    "handoff_callback": {
        "en": "I've asked a member of our team to call you back{phone} within about {minutes} minutes.",
        "ar": "طلبت من حد من فريقنا يكلمك{phone} خلال حوالي {minutes} دقيقة.",
    },
    "handoff_no_phone": {
        "en": "Please call our reception and a member of our team will help you.",
        "ar": "ياريت تتصل بالاستقبال وحد من فريقنا هيساعدك.",
    },
    "reminder_offer": {
        "en": "Would you like an SMS reminder {hours} hours before your appointment? Reply yes or no.",
        "ar": "تحب أبعتلك رسالة تذكير قبل الميعاد بـ {hours} ساعة؟ رد بآه أو لأ.",
    },
    "reminder_offer_voice": {
        "en": "Would you like a text message reminder {hours} hours before your appointment? Please say yes or no.",
        "ar": "تحب أبعتلك رسالة تذكير قبل الميعاد بـ {hours} ساعة؟ قول آه أو لأ.",
    },
    "reminder_unclear": {
        "en": "Sorry, I didn't catch that. Should I send you an SMS reminder? Yes or no.",
        "ar": "معلش مفهمتش. أبعتلك رسالة تذكير؟ آه ولا لأ.",
    },
    "reminder_unclear_voice": {
        "en": "Sorry, I didn't catch that. Should I send you a text message reminder? Please say yes or no.",
        "ar": "معلش مفهمتش. أبعتلك رسالة تذكير؟ قول آه أو لأ.",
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


SPECIALTY_NAMES = {
    "general_practice": {"en": "General practice", "ar": "ممارس عام"},
    "internal_medicine": {"en": "Internal medicine", "ar": "باطنة"},
    "pediatrics": {"en": "Pediatrics", "ar": "أطفال"},
    "obstetrics_gynecology": {"en": "Obstetrics & gynaecology", "ar": "نسا وتوليد"},
    "ent": {"en": "ENT", "ar": "أنف وأذن وحنجرة"},
    "orthopedics": {"en": "Orthopedics", "ar": "عظام"},
    "dermatology": {"en": "Dermatology", "ar": "جلدية"},
    "urology": {"en": "Urology", "ar": "مسالك بولية"},
    "cardiology": {"en": "Cardiology", "ar": "قلب"},
}
_AR_DAYS = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]


def format_when(start, lang: str) -> str:
    """'Sun 14 Jun, 10:20 AM' / 'الأحد 14/6 الساعة 10:20 ص' (start is a tz-aware local datetime)."""
    if lang == "en":
        return start.strftime("%a %d %b, %I:%M %p").replace(" 0", " ")
    hour = start.hour % 12 or 12
    return f"{_AR_DAYS[start.weekday()]} {start.day}/{start.month} الساعة {hour}:{start.minute:02d} {'ص' if start.hour < 12 else 'م'}"


def format_slot_option(i: int, slot: dict, start, lang: str) -> str:
    spec = SPECIALTY_NAMES.get(slot["specialty"], {}).get(lang, slot["specialty"])
    doctor = slot.get("doctor_name_ar", slot["doctor_name"]) if lang == "ar" else slot["doctor_name"]
    return f"{i}. {format_when(start, lang)} - {doctor} ({spec})"
