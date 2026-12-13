# PatientAI: an Egyptian-Arabic front door for hospital patient access

### Business proposal

> **Status.** PatientAI is a working prototype built as a portfolio project. It runs on **synthetic data
> only**, it is **not a medical device**, and its clinical content has **not been reviewed by a clinician**
> yet. This proposal describes what a 90-day pilot with a hospital would test, and what must be true
> before real patients use it ([docs/status.md](status.md) lists every open item).

## Summary

Many patients reach an Egyptian hospital by phone first. When the line is busy they wait, hang up, or
come to the emergency department because it was the only door that answered.

PatientAI answers that first contact, by phone, chat, SMS or messaging app, **in Egyptian Arabic or
English**, at any hour. It does four things:
- finds the patient's file;
- asks what is wrong;
- books the right clinic within a time that fits how urgent it sounds;
- hands over to a person when needed.

Emergency warning signs are caught first, in any message: the patient is told to call 123 and the
on-call doctor is paged within seconds with a short summary.

It is positioned as an **administrative front door** (access, routing, booking, call-centre overflow),
**not** as a diagnosis or triage product. That choice is deliberate, and is explained in section 6.

What makes it different from what Egyptian patients already use:

1. **It works for the hospital, not a marketplace.** It uses the hospital's own patients, clinics,
   calendar and on-call rota.
2. **It speaks Egyptian Arabic, including by voice,** with English and Franco-Arabic (Arabic in Latin
   letters) understood too.
3. **The hospital side is built in:**
   - emergency paging with an acknowledgement deadline and a backup chain;
   - a clinician review queue for urgent cases;
   - a staff console;
   - a tamper-evident audit log of every decision and staff action.

---

## 1. The problem

The problem is **access and coordination**, not medicine.

- **Phone access shapes how patients judge the whole hospital.** A study of 285 US Veterans Health
  Administration facilities found that slower call answering was linked to patients feeling they could not
  get urgent appointments in time [1].
- **Callers give up.** Call-centre abandonment is commonly benchmarked at about 5%, yet it ranges from 5% to
  over 20% at peak hours across healthcare organisations [2]. One children's hospital reported peaks above
  30% before redesigning its phone tree [3]. National urgent-care lines see the same pattern under high
  demand [4].
- **Every call starts from zero.** The receptionist cannot see why the patient called last time, and the
  clinician often meets the patient without a summary.
- **Calls are answered in arrival order.** A caller with chest pain can wait behind a booking change.

We did not find published figures for Egyptian hospital call centres. **The first step of a pilot is to
measure the hospital's own baseline:**
- calls per day by hour;
- time to answer;
- abandoned calls;
- the share of calls that are bookings or simple questions.

The business case (section 5) is built from those numbers, not from international averages.

## 2. Who it serves

| Who | What changes for them |
| --- | --- |
| Patients | Answered at once, any hour, in their own dialect; not asked the same questions twice; told clearly what happens next and why |
| Reception / call centre | Bookings and simple questions are handled without them; they get the calls that need a person, with the conversation so far |
| Clinicians | Urgent cases arrive in a review queue with symptoms, history and the reason for the band; emergencies arrive as a page with a short SBAR summary |
| Emergency team | Earlier warning when a caller describes red-flag symptoms |
| Management | Call volumes, waiting times, bookings and page response times on a dashboard |
| IT and data protection | Consent records, encrypted storage, an audit log that shows if it was altered, and per-user staff accounts with roles |

## 3. What it does today

This is what the prototype does now, and every item is covered by automated tests. The design is in
[technical-framework.md](technical-framework.md).

```mermaid
flowchart LR
    A["Patient: WhatsApp, phone, chat, SMS, Telegram, browser voice"] --> RF{"Emergency warning signs?<br/>(checked on every message)"}
    RF -->|Yes| E["Call 123 advice + page on-call doctor<br/>(SBAR summary, 30 s to acknowledge, then backup)"]
    RF -->|No| ID["Find file by phone number<br/>(SMS code to confirm)"]
    ID --> CO["Consent to use the file"]
    CO --> HI["Load history: conditions, medicines, allergies"]
    HI --> Q["Ask about symptoms"]
    Q --> B{"Urgency band"}
    B -->|Green| G["Self-care advice + when to come in"]
    B -->|Yellow| Y["Book within 72 h"]
    B -->|Orange| O["Book within 24 h<br/>+ clinician review queue (60 min target)"]
    B -->|Red| E
    Y --> S["SMS confirmation"]
    O --> S
    A -.->|"'I want a person' at any time"| H["Reception call-back queue"]
```

- **Channels.** WhatsApp (Meta's Cloud API), web chat, SMS, phone calls (Twilio), a browser voice page and a
  Telegram bot share one conversation core, so a new channel is an adapter, not a new product. On WhatsApp the
  patient's own number opens their file, consent and slots are buttons, and patients who opt in get a reminder
  before the visit with buttons to confirm, change the time or cancel. Patients who book on the other channels can opt in to an SMS
  reminder and confirm, move or cancel by replying to it. WhatsApp is built and tested against
  a stand-in for Meta's API, but not yet with a real business account.
- **Language.** Egyptian Arabic, English and Franco-Arabic. Speech-to-text and text-to-speech can run on
  the hospital's own server (Whisper, Piper), or through paid services.
- **Urgency, explained.** The band comes from a fixed scoring formula over the symptoms, their severity
  and duration, the patient's age, pregnancy and conditions. The patient sees the reason in plain words,
  and staff see the full calculation. The language model only reads the patient's words; it does not
  decide the band.
- **Safety rules that do not depend on the model:**
  - a list of red-flag phrases in three scripts;
  - a fever in a baby under 3 months is always red;
  - an output check that blocks diagnoses and medicine doses;
  - medicine suggestions that are left out when the record shows an allergy, liver disease or the same
    medicine already being taken.
- **People stay in charge.**
  - Red cases page a doctor.
  - Orange cases wait in a review queue until a clinician agrees, calls the patient or changes the plan.
  - A patient can ask for a person at any point.
- **Data protection built in:**
  - consent recorded per patient;
  - withdrawal, export and erasure on request;
  - AES-256-GCM encryption of stored records;
  - phone numbers masked in logs;
  - a hash-chained audit log.

## 4. Market and competitors

| Who | What they do | How PatientAI relates |
| --- | --- | --- |
| **Vezeeta** (Egypt and the region) | Marketplace for booking doctors, plus e-pharmacy and home lab tests. The site lists about 15,000 doctors in over 40 specialties [5]; it reported more than 10 million patients in 2022 [6] | Patient-facing and across many providers. PatientAI is the hospital's own door and is connected to its on-call staff. They could work together: a booking made on Vezeeta can land in the same calendar |
| **Altibbi** (Arabic telehealth) | Arabic medical content, doctor consultations and an AI medical assistant ("AskSina") [7]; a $44M Series B in 2022 [8] | Gives advice and consultations outside the hospital. PatientAI routes the hospital's own patients into the hospital's own services |
| **Infermedica**, **Ada Health** (Europe) | Symptom assessment and triage engines, sold as an API or an app [9][10] | Strong clinical content, which PatientAI lacks (15 symptoms today). Licensing such content is the long-term option (section 7). Neither is built around Egyptian Arabic or a hospital's paging |
| **Hyro** and other AI call-centre agents (US) | AI voice and chat agents for health-system call centres, with named US hospital customers [11]; partnered with Infermedica in 2022 for triage [12] | The closest product model. Built for US systems and English first, not Egyptian Arabic or Egyptian rules |

**Where PatientAI fits:** a hospital-side front door for Arabic-speaking patients. It combines
Egyptian-Arabic voice and text with escalation built in (paging, a review queue, an audit trail). Most
local options are patient-facing marketplaces or telehealth apps; most hospital-side options are built
for English-speaking markets.

## 5. Costs and benefits

### 5.1 Pricing (proposal)

- **Pilot (90 days): at cost.** The hospital pays only usage, meaning messages, calls and, if used, a
  hosted language model, and gives staff time for the review queue and the evaluation.
- **After the pilot:** a monthly fee per hospital site, plus usage passed through at cost:
  - SMS, WhatsApp messages and phone minutes;
  - the language model if a hosted one is used.

  The fee is set after the pilot, from the measured savings.

### 5.2 Running costs (per month)

| Item | Depends on | Notes |
| --- | --- | --- |
| Server | 1 VM (CPU is enough for chat; local speech-to-text is faster with a GPU) | One process for now (see [status](status.md#known-design-limits)) |
| Language model | Tokens per conversation × conversations | Gemini Flash in the prototype. A keyword fallback keeps the service running without it |
| SMS | Messages sent (booking confirmations, login codes) | Egyptian sender-ID rules apply |
| WhatsApp | Template messages sent (reminders), priced per message by Meta, by country and category (since July 2025) [13] | Replies inside the 24-hour customer-service window are not charged as templates. Appointment reminders are utility templates, sent only to patients who opted in. Check the current Egypt rates on Meta's rate card |
| Phone | Minutes on the telephony provider | Only if the phone line is used |
| Speech | Free if run locally (Whisper, Piper); per character or minute if a paid voice is used | |

### 5.3 Benefit model

The pilot fills this in from the hospital's own baseline (section 1). No number below is a claim.

```
staff time saved / month   = conversations handled without staff × minutes per call × staff cost per minute
visits recovered / month   = (abandoned calls before − abandoned calls after) × share that would have booked
                             × average revenue per visit
net benefit / month        = staff time saved + visits recovered − running costs − fee
```

The hospital also gets benefits that are harder to price:
- emergencies flagged sooner;
- the clinician has a summary before the call;
- an audit trail for complaints and reviews.

The pilot reports these as measures (section 8), not money.

## 6. Regulation, ethics and positioning

- **Personal data (Law 151 of 2020).** Health data is *sensitive* personal data. The law's executive
  regulations were issued in late 2025 [14]. They require a licence or permit from the Personal Data
  Protection Centre (PDPC) to process such data, and a separate licence to transfer it abroad [14]. The
  prototype's language model and SMS provider are outside Egypt. Therefore:
  - **no real patient data is used** until the hospital's DPO has the licences;
  - the data protection impact assessment ([dpia.md](dpia.md)) and the
    [DPO handover](review/dpo-handover.md) list what is needed;
  - a hosted model in Egypt, or a local one, would remove the cross-border transfer.
- **Medical-device rules.** The Egyptian Drug Authority's draft medical device guidelines include
  *software* in the definition of a medical device [15]. Software that assesses symptoms to decide care is
  likely to be regulated. Until there is a clinical validation study and a regulatory opinion, PatientAI is
  presented as **access and routing**: booking, directing to the right clinic, and a safety net that tells
  people with emergency signs to call 123 and alerts a doctor. It does not diagnose, prescribe or give doses.
- **No overclaiming.**
  - The design follows common privacy principles (consent, minimisation, encryption, audit), but PatientAI
    does **not** claim HIPAA or GDPR compliance.
  - The triage evaluation so far tests the scoring formula on 52 cases written by the developer. That
    cannot show the under-triage target ([evaluation report](evaluation-report.md)).
- **Human oversight.**
  - Every red result pages a doctor.
  - Every orange result goes to a clinician review queue.
  - Every staff action is logged under the staff member's own account.
- **Fairness.** Results should be checked across age, sex, dialect and channel once real conversations
  exist. That check is planned, not done.

## 7. Roadmap

1. **WhatsApp in production.** The channel and appointment reminders (an opt-in template with Confirm, Change
   time and Cancel, so a slot the patient will not use goes back to the pool) are built. Next: a real WhatsApp Business
   account and Meta's approval of the reminder template. Patients who book by phone, chat or SMS can opt in to
   an SMS reminder with the same confirm, change and cancel replies. Telegram stays as a free demo channel.
2. **Clinical content.**
   - A clinician signs off the knowledge base, red flags and rules (the [review kit](review/clinical-review.md) is ready).
   - The 15-symptom knowledge base is replaced or extended with a licensed protocol set.
   - Yes/no questions are used instead of pain scores where possible.
3. **Hospital systems.** The calendar and pager already sit behind interfaces, so connecting the
   hospital's appointment system (HIS) and paging system does not change the agents.
4. **Scale-out.** Pages, locks and rate limits move to a shared store, so more than one server process can
   run.
5. **Egyptian voice.** The free offline Arabic voice is Jordanian. Use an Egyptian voice (edge-tts
   `ar-EG`, or a paid voice) for patients.

## 8. The 90-day pilot

| Weeks | What happens | Gate to continue |
| --- | --- | --- |
| 1–3 | Baseline: measure the hospital's calls (volume, answer time, abandonment, reasons). Clinician review of the content. DPO review | Content signed off; licence route agreed |
| 4–7 | Shadow mode on synthetic and staff-written conversations; staff use the console; red-team by someone other than the builder | No missed red flag; staff can run it without help |
| 8–13 | Limited live use **only if** the PDPC licence is in place; otherwise an extended synthetic run with hospital staff playing patients | See measures below |

**Measures:**
- time to answer;
- abandoned contacts;
- share of contacts handled without staff;
- bookings made;
- time for a page to be acknowledged;
- time for an orange case to be reviewed;
- under-triage found by clinician review of a sample;
- patient satisfaction.

## Sources

1. *Call center performance affects patient perceptions of access and satisfaction.* Am J Manag Care, 2019. https://www.ajmc.com/view/call-center-performance-affects-patient-perceptions-of-access-and-satisfaction
2. JMIR Medical Informatics, 2026: a study on predicting call abandonment from routine call-centre data. https://medinform.jmir.org/2026/1/e88441/PDF
3. Children's Hospital Association. *Don't overlook your hospital's phone system*, 2021. https://childrenshospitals.org/news/childrens-hospitals-today/2021/02/dont-overlook-your-hospitals-phone-system
4. Scottish Government. *Redesign of urgent care: evaluation, main report.* https://gov.scot/publications/main-report-redesign-urgent-care-evaluation/pages/5
5. Vezeeta, about page. https://www.vezeeta.com/en/generic/aboutus
6. The National. *Egyptian healthcare platform Vezeeta raises new funding to fuel expansion*, 11 Oct 2022. https://www.thenationalnews.com/business/start-ups/2022/10/11/egyptian-healthcare-platform-vezeeta-raises-new-funding-to-fuel-expansion
7. Altibbi, site description. https://altibbi.com/llms.txt
8. Pharmaphorum. *Digital health firm Altibbi raises $44m in round backed by Hikma*, 2022. https://pharmaphorum.com/news/digital-health-firm-altibbi-raises-44m-in-round-backed-by-hikma
9. Infermedica. https://infermedica.com
10. Ada Health. https://en.wikipedia.org/wiki/Ada_Health
11. CB Insights. *Hyro customers.* https://www.cbinsights.com/company/hyro-ai/customers
12. Infermedica. *Infermedica partners with conversational AI company Hyro to support patient triage*, 2022. https://infermedica.com/blog/articles/infermedica-partners-with-conversational-ai-company-hyro-to-support-patient-triage
13. Meta. *Pricing on the WhatsApp Business Platform.* https://developers.facebook.com/docs/whatsapp/pricing
14. Chambers and Partners. *A first look at Egypt's personal data protection executive regulations.* https://chambers.com/articles/a-first-look-at-egypt-s-personal-data-protection-executive-regulations
15. Egyptian Drug Authority. *Medical device guidelines, draft for public consultation.* https://www.edaegypt.gov.eg/media/sx5lzoyu/medical-device-guidelines-draft-for-public-c.pdf

Sources were checked in December 2026. Company figures come from the companies or the press and were not
verified independently.
