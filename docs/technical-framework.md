# Patient AI Assistant — Technical Framework Planning

> PatientAI: a multi-agent, RAG-grounded, voice-and-chat hospital assistant.
> Aligned with the [Business Proposal](business-proposal.md) [26-06-14] and designed for a 90-day pilot.

## Table of Contents
1. [Goals and Non-Goals](#1-goals-and-non-goals)
2. [Architecture Overview](#2-architecture-overview)
3. [Agent Framework](#3-agent-framework)
4. [Tech Stack](#4-tech-stack)
5. [Agent Architecture](#5-agent-architecture--internal-design)
6. [RAG Architecture](#6-rag-architecture)
7. [Data Architecture](#7-data-architecture)
8. [Integration Layer](#8-integration-layer)
9. [Security and Compliance](#9-security-and-compliance-architecture)
10. [Observability](#10-observability)
11. [Repository Structure](#11-repository-structure)
12. [Testing Strategy](#12-testing-strategy)
13. [Deployment Architecture](#13-deployment-architecture)
14. [Performance Budgets](#14-performance-budgets)
15. [Development Phases](#15-development-phases)

---

## 1. Goals and Non-Goals

### Goals

| #  | Goal                                 | Success Looks Like                                                  |
| -- | ------------------------------------ | ------------------------------------------------------------------- |
| G1 | Multi-agent system, clear separation | 5 agents, single responsibility each, defined communication protocol |
| G2 | Voice and chat on a shared brain     | Same orchestrator, memory, risk score across channels               |
| G3 | RAG-grounded answers for safety      | Every clinical answer cites a chunk ID                              |
| G4 | Egyptian-Arabic-first                | Works in Egyptian Arabic voice and text, MSA fallback               |
| G5 | Compliant by design                  | Law 151/2020 controls, audit log, consent, DPO hooks from day one   |
| G6 | Observable end-to-end                | Every agent decision traceable, every tool call logged              |
| G7 | Demo-ready in 90 days                | Pilot scope achievable in one semester                              |

### Non-Goals (Out of Scope for This Version)
- Production-scale multi-tenant SaaS
- Real EHR integration (use mock EHR with realistic schema)
- Real patient data (the pilot runs on **synthetic data only**; see §9)
- Imaging, voice-of-customer analytics, predictive readmission
- Native mobile app (web responsive only for the pilot)
- Full Arabic NLP localization (use Arabic-capable models as-is)

---

## 2. Architecture Overview

### 2.1 Three-Layer View

```mermaid
flowchart TB
    subgraph L1["Channel Layer (Untrusted Edge)"]
        VOICE[Voice Channel<br/>Twilio + ASR + TTS]
        CHAT[Web Chat Widget]
        SMS[SMS Inbound]
    end

    subgraph L2["Intelligence Layer (Core System)"]
        GW[API Gateway<br/>Auth + Rate Limit + Audit]
        IG[Input Guardrail<br/>red-flag scan, PII, injection]
        ORC[Orchestrator<br/>State Machine + Planner]
        A1[Triage Agent]
        A2[History Agent]
        A3[Scheduling Agent]
        A4[Communication Agent]
        A5[Escalation Agent]
        OG[Output Guardrail<br/>no diagnosis, citations present]
        RAG[RAG Service<br/>Embed + Retrieve + Rerank]
    end

    subgraph L3["Data and Integration Layer (Trusted)"]
        PG[(Postgres<br/>Patients, appointments,<br/>audit log)]
        VEC[(Vector Store<br/>Chroma / pgvector)]
        MOCK[Mock EHR API]
        MOCKCAL[Mock Calendar API]
        TEL[Telephony Provider]
        SMSGW[SMS Provider]
        PAG[Pager / Alert API]
    end

    VOICE --> GW
    CHAT --> GW
    SMS --> GW
    GW --> IG --> ORC
    ORC --> A1
    ORC --> A2
    ORC --> A3
    ORC --> A5
    A1 --> OG
    OG --> A4
    A1 --> RAG
    A2 --> RAG
    A4 --> RAG
    A1 --> PG
    A2 --> PG
    A3 --> PG
    A3 --> MOCKCAL
    A2 --> MOCK
    A4 --> TEL
    A4 --> SMSGW
    A5 --> PAG
    RAG --> VEC
    RAG --> PG
```

**Guardrails** (from the business proposal):
- **Input guardrail** sits post-transcription / pre-routing. It runs the deterministic red-flag keyword scan (§5.2.3), strips PII from logs, and blocks prompt injection.
- **Output guardrail** sits post-generation / pre-delivery, between Triage and the Communication Agent. It blocks diagnosis language, unsupported clinical claims, and answers with no cited chunk. Implemented in [`output_guardrail.py`](../apps/agents/shared/output_guardrail.py) and applied to **every** outgoing message in `Orchestrator.handle`: a blocked message is replaced by a safe fallback and logged in the trace.

### 2.2 Two Trust Boundaries

| Boundary     | What Crosses It      | Controls                                                  |
| ------------ | -------------------- | --------------------------------------------------------- |
| Edge to Core | Untrusted user input | Auth, rate limit, input guardrail, consent check          |
| Core to Data | Agent tool calls     | RBAC, scoped API tokens, audit log on every read/write    |

---

## 3. Agent Framework

| Option          | Strengths                                        | Weaknesses                | Best For                 |
| --------------- | ------------------------------------------------ | ------------------------- | ------------------------ |
| **LangGraph**   | Graph-based, stateful, native multi-agent, great viz | Steeper learning curve | **Chosen for this project** |
| CrewAI          | Role-based, easy to read                         | Less control over state   | Quick demos              |
| AutoGen         | Conversational, mature                           | State management is looser | Research prototypes     |
| Semantic Kernel | Enterprise-friendly, .NET                        | Smaller community         | Microsoft shops          |
| Custom          | Full control                                     | Reinventing the wheel     | Last resort              |

**Why LangGraph:** it maps directly to the swim-lane diagram, supports the planner-orchestrator pattern, and has a large, active community.

---

## 4. Tech Stack

| Layer               | Choice                                        | Why                                         |
| ------------------- | --------------------------------------------- | ------------------------------------------- |
| Language            | Python 3.11+                                  | LLM ecosystem standard                      |
| Agent framework     | LangGraph + LangChain                         | Multi-agent native                          |
| LLM (primary)       | Google Gemini Flash via AI Studio (free tier for dev) | Free to start, multilingual, tool use, structured output |
| LLM (fallback / future) | Self-hosted open model (e.g. Llama / Qwen) | Cost control, data stays in-country, offline mode |
| ASR                 | Whisper-large-v3 (local) or Deepgram          | Egyptian Arabic support                     |
| TTS                 | ElevenLabs or Coqui XTTS                      | Natural Egyptian Arabic voices              |
| Vector DB           | Chroma (dev) to pgvector (prod)               | Same engine as Postgres = simpler ops       |
| Relational DB       | PostgreSQL 16                                 | Mature, JSONB, pgvector extension           |
| Cache               | Redis                                         | Session state, rate limits                  |
| Telephony           | Twilio (programmable voice)                   | Reliable, well-documented                   |
| SMS                 | Twilio or local SMS provider                  | Same vendor for voice and SMS               |
| Backend             | FastAPI                                       | Async, fast, OpenAPI docs free              |
| Frontend (chat)     | Simple HTML/JS widget (Next.js later)         | Easy embed into hospital portal             |
| Orchestration       | Docker Compose (dev) to Kubernetes (prod)     | Standard                                    |
| Observability       | LangSmith (dev) + OpenTelemetry + Grafana     | Full traceability                           |
| Eval                | Ragas + custom Python scripts                 | Free, open source                           |
| Auth                | OAuth 2.0 (patient: phone OTP, staff: SSO)    | Standard                                    |

The model name is configured only in `.env` (`LLM_MODEL`), so swapping models needs no code change.

### 4.2 Cost Estimate (Pilot, 90 days, ~500 interactions/day)

| Component                                   | Monthly Cost (USD) |
| ------------------------------------------- | ------------------ |
| LLM API (free tier in dev; paid Flash tier at pilot volume, est. < $0.005/interaction) | $0 – $75 |
| ASR + TTS                                   | $200               |
| Twilio (voice + SMS)                        | $400               |
| Cloud (small VM + DB)                       | $150               |
| Observability                               | $50                |
| **Total per month**                         | **~$800 – $875**   |
| **Pilot total (3 months)**                  | **~$2,400 – $2,600** |

> Free-tier limits: AI Studio's free tier is rate-limited, and Google may use free-tier prompts to improve its products. That is acceptable only because the pilot uses synthetic data (§9).

---

## 5. Agent Architecture — Internal Design

### 5.1 Per-Agent Contract

```python
class Agent:
    name: str
    description: str          # used by orchestrator to decide when to call
    tools: list[Tool]         # tools the orchestrator can grant access to
    memory_scopes: list[str]  # which memory layers it can read/write

    async def run(self, state: SessionState) -> AgentOutput:
        """Pure function: state in, decision out."""
```

### 5.2 The Five Agents

| Agent         | Responsibility                  | Tools                                              | Memory Access                  |
| ------------- | ------------------------------- | -------------------------------------------------- | ------------------------------ |
| Triage        | Collect symptoms, compute score | `ask_symptom`, `score_risk`, `retrieve_protocol`   | Patient history (R)            |
| History       | Load and update patient profile | `lookup_patient`, `update_profile`, `search_episodes`, `add_episode` | Patient DB (R/W), vector (R/W) |
| Scheduling    | Find and book slots             | `find_slots`, `book_slot`, `cancel_slot`           | Calendar (R/W)                 |
| Communication | Speak and send messages, answer FAQ | `send_sms`, `make_call`, `tts_speak`, `retrieve_faq` | Session (R/W), Hospital FAQ (R) |
| Escalation    | Page clinician, hand off        | `page_clinician`, `open_voice_bridge`, `send_summary` | Session (R), audit (W)       |

### 5.2.1 Agent Input / Output Contracts

This section is the source of truth for what goes in, what comes out, and what gets persisted. The code lives in [`apps/agents/shared/schemas.py`](../apps/agents/shared/schemas.py). Keep the two in sync.

#### 0. Shared State (what every agent reads and writes)

Every agent operates on the same `SessionState` object passed by the orchestrator.

```python
Channel = Literal["voice", "chat", "sms"]
Language = Literal["ar-EG", "ar-MSA", "en"]
Band = Literal["green", "yellow", "orange", "red"]

class Message(BaseModel):
    role: Literal["user", "assistant", "system", "tool"]
    content: str
    ts: datetime
    agent: Optional[str] = None          # which agent produced it
    tool_call_id: Optional[str] = None

class PatientRef(BaseModel):
    patient_id: Optional[str] = None     # null for new patients
    phone: Optional[str] = None
    name: Optional[str] = None
    language: Language = "ar-EG"
    consent_granted: bool = False
    consent_scope: list[str] = []        # ["clinical", "scheduling", ...]

class SessionState(BaseModel):
    # Identity & session
    session_id: str
    channel: Channel
    started_at: datetime
    patient: PatientRef

    # Conversation
    messages: list[Message] = []

    # Working memory (each agent reads/writes its own slice)
    triage: Optional[TriageOutput] = None
    history: Optional[HistoryOutput] = None
    scheduling: Optional[SchedulingOutput] = None
    communication: Optional[CommunicationOutput] = None
    escalation: Optional[EscalationOutput] = None

    # Routing control
    current_step: Literal[
        "intake", "identify", "consent", "history", "triage",
        "self_care", "schedule", "escalate", "confirm", "followup", "end"
    ] = "intake"
    next_agent: Optional[str] = None
    end_session: bool = False

    # Observability
    trace: list[dict] = []               # append-only agent decisions
```

#### 1. Orchestrator

**1.1 Input**

| Field                  | Source                              |
| ---------------------- | ----------------------------------- |
| `SessionState` (current) | In-memory, from previous step     |
| New user message       | Channel adapter (voice ASR or chat), after the input guardrail |

**1.2 Output**

| Field              | Effect                                                         |
| ------------------ | -------------------------------------------------------------- |
| `next_agent`       | Name of the next agent to invoke (`triage`, `history`, …) or `None` |
| `current_step`     | New state in the state machine                                 |
| `messages` (append) | Adds system / clarifying question to user                     |
| `end_session`      | `True` if the session should close                             |
| `trace` (append)   | One entry per routing decision                                 |

**Tools Available**
- `route_to_agent(agent_name: str, reason: str)`
- `ask_user(question: str, language: str)`
- `end_session(reason: str)`

**Example.** Clinical history is loaded only *after* consent:

```python
# Input state
state.current_step == "identify"
state.patient.phone == "01012345678"
state.messages[-1].content == "عندي وجع في صدري"   # "I have chest pain"

# 1. Input guardrail already matched a red-flag phrase -> skip straight to escalation
state.next_agent = "escalation"
state.current_step = "escalate"
state.trace.append({"agent": "orch", "decision": "route_to_escalation",
                    "reason": "red_flag:chest_pain (hard override)"})

# 2. Non-urgent message instead: identify -> consent -> history -> triage
state.next_agent = "history"            # only once patient.consent_granted is True
state.current_step = "history"
state.trace.append({"agent": "orch", "decision": "route_to_history",
                    "reason": "consent granted, load profile before triage"})
```

#### 2. History Agent

**2.1 Input**

| Field              | Type   | Required          | Notes                                    |
| ------------------ | ------ | ----------------- | ---------------------------------------- |
| `patient.phone`    | string | one of three      | Used to look up a returning patient      |
| `patient.name`     | string | no                | Helpful if phone is not on file          |
| `patient.patient_id` | string | no              | Direct lookup if known                   |
| `action`           | enum   | yes               | `get_profile`, `update_profile`, `search_episodes`, `add_episode` |
| `update_payload`   | object | conditional       | Required if `action == update_profile`   |
| `search_query`     | string | conditional       | Required if `action == search_episodes`  |
| `episode_summary`  | string | conditional       | Required if `action == add_episode`      |

**2.2 Output**

```python
class HistoryOutput(BaseModel):
    found: bool
    patient_id: Optional[str] = None
    name: Optional[str] = None
    age: Optional[int] = None
    sex: Optional[Literal["M", "F"]] = None
    language: Language = "ar-EG"

    # Clinical summary
    conditions: list[str] = []           # ["hypertension", "type-2 diabetes"]
    allergies: list[str] = []
    medications: list[str] = []
    prior_visits: int = 0
    last_visit_date: Optional[datetime] = None

    # Episodic memory (from vector search)
    similar_episodes: list[dict] = []    # [{episode_id, date, summary, score}]
    is_returning: bool = False

    # For audit
    sources: list[str] = []              # chunk_ids retrieved
    confidence: float = 1.0
```

**Tools Available**
- `lookup_patient(phone | name | patient_id) -> PatientRecord`
- `search_episodes(patient_id, query, top_k=5) -> list[Episode]`
- `update_profile(patient_id, fields) -> PatientRecord`
- `add_episode(patient_id, summary, embedding) -> Episode`

**Side Effects**
- Read: `patient_db`, `patient_episodes` vector store
- Write: `patient_db` (only if `update_profile`), `audit_log`
- Append to: `state.history`, `state.patient`, `state.trace`

**Validation Rules**
- The identify step may resolve `patient_id` from the phone number (non-clinical). `consent_granted == True` is required before **any read of clinical data**.
- Phone format: Egyptian mobile (`^01[0125]\d{8}$`) or E.164 international.
- `update_profile` allowed fields (whitelist): name, language, contact preferences only. No clinical fields.

**Error Cases**

| Condition                          | Behavior                                                              |
| ---------------------------------- | --------------------------------------------------------------------- |
| Patient not found                  | `found=False`, `is_returning=False`; orchestrator starts quick registration |
| Multiple matches (e.g. name only)  | `found=False`, `confidence < 0.5`; ask for phone or date of birth     |
| Consent not granted                | Refuse clinical read; return identity fields only; log the attempt    |
| EHR / DB timeout                   | Retry with backoff (max 2); then continue triage without history, `confidence=0.5` |
| Disallowed field in `update_payload` | Reject the whole update; log to audit                               |

#### 3. Triage Agent

**3.1 Input**

| Field                   | Type            | Required | Notes                                  |
| ----------------------- | --------------- | -------- | -------------------------------------- |
| `patient` (full profile) | `HistoryOutput` | yes*     | From History Agent (*may be empty for new patients) |
| `messages`              | `list[Message]` | yes      | Most recent N turns                    |
| `current_symptoms`      | object          | yes      | Extracted by Triage during dialogue    |
| `vitals`                | object          | no       | Wearable or self-reported              |
| `chief_complaint`       | string          | yes      | First reported symptom                 |

**3.2 Output**

```python
class TriageOutput(BaseModel):
    # Core output
    risk_score: float = Field(ge=0.0, le=1.0)
    band: Band
    red_flags: list[str] = []            # ["chest_pain", "stroke_symptoms", ...]

    # Routing
    next_action: Literal[
        "self_care", "schedule_routine", "schedule_urgent",
        "escalate_emergency", "need_more_info", "handoff_human",
    ]

    # Patient-facing explanation
    explanation_ar: str                  # Arabic
    explanation_en: str                  # English (always generated, shown per channel)

    # Clinical provenance
    asked_questions: list[str] = []      # ["onset", "severity", "associated_symptoms"]
    cited_chunks: list[str] = []         # KB chunk IDs used to score

    # Quality flags
    confidence: float = 1.0              # drops if RAG retrieval was weak
    requires_clinician_review: bool = False   # true if band in [orange, red]

    # Tracing
    reasoning_trace: str = ""            # short LLM reasoning summary for audit
    suggested_specialty: Optional[str] = None  # clinic for Scheduling: protocol specialty,
                                               # pediatrics if < 16, OB/GYN if pregnant + abdominal pain
```

**How the score is produced.** The LLM **does not** pick the score. Its only job is to extract structured symptoms (`SymptomSet`) from the dialogue. `score_risk` ([`scoring.py`](../apps/agents/shared/scoring.py)) is a **deterministic weighted formula** over the extracted symptoms, the profile (age, conditions) and the protocol weights retrieved by RAG. This makes the score reproducible and unit-testable:

```text
per symptom  s_i = base_weight_i * (0.4 + 0.6 * severity_i / 10)   (severity default 5)
                   + 0.05 if lasted >= 72 h
score = max(s_i)
      + 0.05 per additional symptom (max +0.10)
      + 0.10 if age >= 65 or age < 5
      + 0.05 per high-risk chronic condition (max +0.10)
minimum orange if: any symptom severity >= 8 | infant (< 1 y) with fever | pregnancy + abdominal pain
red before scoring: a baby under 3 months with fever (rule_red_flags)
```

**Medicines in the advice.** A protocol may suggest an over-the-counter medicine (`medication` on the chunk, e.g.
paracetamol). [`medication.py`](../apps/agents/shared/medication.py) leaves it out, telling the patient to ask a
pharmacist or doctor, when the History record shows an allergy to it, a condition that needs a doctor's advice
(liver disease for paracetamol) or that it is already taken. Without a record (not identified or no consent) it
comes with a short caution. Rules: `data/knowledge/medication_safety.json`, illustrative, for clinician review.

The patient-facing explanation comes from fixed bilingual templates plus the advice text stored on the cited KB chunk ([`prompts.py`](../apps/agents/shared/prompts.py)). No free LLM text reaches the patient in Phase 1, so it can never contain a diagnosis. Weights are illustrative and must be calibrated with a clinician.

**Clarifying questions.** When a green/yellow case is missing severity or onset, Triage asks (`need_more_info`). Orange cases are never delayed to ask more. After `TRIAGE_MAX_CLARIFY_LOOPS` (3) turns it stops asking and books urgently with clinician review.

**Tools Available**
- `retrieve_protocol(symptom: str) -> list[Chunk]`: RAG from the clinical KB
- `extract_symptoms(messages) -> SymptomSet`: LLM, structured output
- `score_risk(symptoms, profile, protocols) -> ScoreResult`: deterministic weighted formula
- `map_score_to_band(score) -> Band`
- `generate_explanation(band, red_flags, lang) -> str`: bilingual templates + KB advice
- `flag_red_flag(text) -> list[str]`: deterministic hard-override check

**Side Effects**
- Read: `clinical_protocols` vector store, `state.history`, `state.patient`
- Write: `audit_log` (score, band, citations, trace)
- Append to: `state.triage`, `state.messages` (clarifying questions), `state.trace`

**Validation Rules** (enforced in `TriageOutput`'s validator)
- If any `red_flag` is set, `band` MUST be `red` (hard rule, no override).
- `risk_score` MUST agree with `band`:

  | Score range | Band   |
  | ----------- | ------ |
  | 0.00 – 0.20 | green  |
  | 0.21 – 0.50 | yellow |
  | 0.51 – 0.80 | orange |
  | 0.81 – 1.00 | red    |

- `cited_chunks` MUST be non-empty (RAG-only enforcement). If it is empty, force `confidence = 0.0` and `next_action = need_more_info`. Exception: a red-flag escalation never waits for RAG.
- `requires_clinician_review = True` whenever `band` is `orange` or `red`.

#### 5.2.3 Hard Overrides (No LLM Judgment)

These run in the **input guardrail**, before any LLM call, and again inside Triage.

| Trigger (EN / Egyptian Arabic examples)                                                       | Forced Output                                   |
| --------------------------------------------------------------------------------------------- | ----------------------------------------------- |
| "can't breathe" / "مش قادر أتنفس", "نفسي مقطوع"                                                | `band = red`, `next_action = escalate_emergency` |
| "chest pain" / "وجع في صدري", "ألم في الصدر"                                                   | `band = red`, `next_action = escalate_emergency` |
| "unconscious", "fainted" / "أغمى عليه", "فاقد الوعي"                                            | `band = red`, `next_action = escalate_emergency` |
| "suicide", "kill myself" / "عايز أموت", "هنتحر", "انتحار"                                       | `band = red`, `next_action = escalate_emergency` (+ crisis line message) |
| Baby under 3 months with fever (age in months from the LLM, or "newborn" / "عمره شهرين" + fever) | `band = red`, `next_action = escalate_emergency` (NICE NG143 high risk) |
| Fever + stiff neck, or a rash that does not fade / "سخونية" + "رقبته متخشبة"                     | `band = red`, `next_action = escalate_emergency` |
| "worst headache of my life" / "أسوأ صداع في حياتي"; head injury + vomiting or confusion          | `band = red`, `next_action = escalate_emergency` |
| Pregnant + bleeding, baby moving less / "حامل ونازل دم", "البيبي مش بيتحرك"                       | `band = red`, `next_action = escalate_emergency` |
| Floppy or not-feeding baby, black stools, diabetic + confused, serious burn or electric shock   | `band = red`, `next_action = escalate_emergency` |
| Age < 1 with fever                                                                            | `band = orange` (minimum)                        |
| Pregnancy + abdominal pain                                                                    | `band = orange` (minimum)                        |
| "human", "real person" / "عايز أكلم حد", "دكتور حقيقي"                                          | Stop triage, `next_action = handoff_human` → Escalation (non-emergency handoff) |

> Some flags are only an emergency in combination (fever **and** a stiff neck): `red_flag_combinations` in the
> same file lists groups of phrases, and the flag fires when every group matches somewhere in what the patient said.
>
> The phrase lists live in `data/knowledge/red_flags.json`, are matched after Arabic normalization (alef/ya/ta-marbuta folding, diacritics stripped), and **must be reviewed by a clinician** before the pilot.

**Error Cases**

| Condition                     | Behavior                                                        |
| ----------------------------- | --------------------------------------------------------------- |
| RAG returns no chunks         | `confidence = 0.0`, ask clarifying questions (`need_more_info`) |
| Patient refuses to give info  | `band = yellow` (cautious default), `next_action = schedule_urgent` |
| Symptoms clearly beyond scope | Force `escalate_emergency` regardless of score                  |
| LLM output fails schema       | Retry once; then `need_more_info` and log                       |
| 3 `need_more_info` loops      | Stop looping, `schedule_urgent` + `requires_clinician_review`   |

#### 4. Scheduling Agent

**4.1 Input**

| Field               | Type             | Required | Notes                                       |
| ------------------- | ---------------- | -------- | ------------------------------------------- |
| `patient.patient_id` | string          | yes      | Registered (or just-registered) patient     |
| `triage.next_action` | enum            | yes      | `schedule_routine` / `schedule_urgent`, or `followup` after escalation |
| `triage.band`       | `Band`           | yes      | Drives the time window                      |
| `specialty`         | string           | no       | Inferred from the cited protocol if absent  |
| `preferred_time`    | string / datetime | no      | Free text ("بكرة الصبح") parsed to a window |
| `action`            | enum             | yes      | `find`, `book`, `cancel`, `reschedule`      |
| `appointment_id`    | string           | conditional | Required for `cancel` / `reschedule`     |

**Time windows by band**

| Band   | Window                           |
| ------ | -------------------------------- |
| green  | Next available within 7 days (if the patient wants a visit) |
| yellow | Within 72 hours                  |
| orange | Within 24 h, earliest first (same day when the clinics are open); none → escalate to the on-call urgent-review doctor |
| red    | Not scheduled here; Escalation handles it, follow-up is booked afterwards |

**4.2 Output**

```python
class SchedulingOutput(BaseModel):
    status: Literal["booked", "options_proposed", "no_availability", "needs_escalation"]
    appointment_id: Optional[str] = None
    doctor_id: Optional[str] = None
    doctor_name: Optional[str] = None
    specialty: Optional[str] = None
    slot_start: Optional[datetime] = None
    slot_end: Optional[datetime] = None
    location: Optional[str] = None
    proposed_slots: list[dict] = []      # up to 3 options
    confidence: float = 1.0
    reasoning: str = ""
```

**Tools Available**
- `find_slots(specialty, window_start, window_end) -> list[Slot]`
- `book_slot(patient_id, slot_id) -> Appointment`: idempotent on `(patient_id, slot_id)`
- `cancel_slot(appointment_id) -> bool`

**Side Effects**
- Read / Write: calendar (mock JSON in pilot), `appointments` table, `audit_log`
- Append to: `state.scheduling`, `state.trace`

**Validation Rules**
- Never book outside the band's window.
- Ask for confirmation before `book_slot`: up to 3 options are proposed and the patient replies with a number ("2", "٢", "التاني", "the first one") or "no" (→ reception call-back).
- If the protocol specialty has no slot in the window, fall back to general practice (except pediatrics).
- One active appointment per patient per specialty.

**Error Cases**

| Condition                           | Behavior                                               |
| ----------------------------------- | ------------------------------------------------------ |
| No slot inside window (orange)      | `status = needs_escalation`, so the orchestrator escalates |
| No slot inside window (green/yellow) | `status = no_availability`, offer the next window or a callback |
| Slot taken between find and book    | Re-run `find_slots` once, propose again                |
| Calendar API down                   | Take a callback request; Communication sends SMS later |

#### 5. Communication Agent

**5.1 Input**

| Field              | Type      | Required | Notes                                            |
| ------------------ | --------- | -------- | ------------------------------------------------ |
| `channel`          | `Channel` | yes      | Where to deliver                                 |
| `patient.language` | `Language` | yes     | Choose `explanation_ar` / `_en`, TTS voice       |
| `purpose`          | enum      | yes      | `reply`, `confirmation`, `reminder`, `faq`, `emergency_instructions` |
| `content`          | object    | yes      | Already guardrail-checked text, or structured data (appointment, page status) |
| `phone`            | string    | conditional | Required for SMS / outbound call              |

**5.2 Output**

```python
class CommunicationOutput(BaseModel):
    delivered: bool
    channel: Channel
    message_id: Optional[str] = None
    delivered_at: Optional[datetime] = None
    error: Optional[str] = None
    transcript: Optional[str] = None     # what was actually said / sent
```

**Tools Available**
- `send_sms(phone, text) -> message_id`
- `make_call(phone, script) -> call_sid`
- `tts_speak(text, lang) -> audio_url`
- `retrieve_faq(query) -> list[Chunk]`: RAG over the hospital FAQ (hours, prep, policies)

**Side Effects**
- Write: outbound message log, `audit_log`
- Append to: `state.messages`, `state.communication`, `state.trace`

**Validation Rules**
- Only sends text that has passed the output guardrail.
- Answers in the patient's language. Egyptian Arabic is the default.
- FAQ answers must cite a FAQ chunk; if there is none, say "I'll connect you with reception".
- SMS: max 2 segments, no clinical details beyond the appointment time and place.

**Error Cases**

| Condition           | Behavior                                                |
| ------------------- | ------------------------------------------------------- |
| SMS delivery fails  | Retry once; then fall back to the in-session message    |
| TTS fails           | Fall back to pre-recorded prompt / text in chat         |
| Unknown language    | Default to `ar-EG`, offer English                       |

#### 6. Escalation Agent

**6.1 Input**

| Field              | Type           | Required | Notes                                         |
| ------------------ | -------------- | -------- | --------------------------------------------- |
| `reason`           | enum           | yes      | `red_flag`, `red_band`, `handoff_human`, `no_urgent_slot` |
| `triage`           | `TriageOutput` | no       | Present unless a red-flag fired before triage |
| `history`          | `HistoryOutput` | no      | Present if consent was granted                |
| `patient.phone`    | string         | yes      | For call-back / bridge                        |
| `specialty`        | string         | no       | Picks the on-call roster                      |

**6.2 Output**

```python
class EscalationOutput(BaseModel):
    paged: bool
    page_id: Optional[str] = None
    reason: Optional[Literal["emergency", "no_urgent_slot", "handoff_human"]] = None
    status: Literal["open", "acknowledged", "unacknowledged", "queued", "failed"] = "open"
    attempts: list[dict] = []              # [{contact_id, name, method, sent_at}]
    clinician_id: Optional[str] = None
    clinician_name: Optional[str] = None
    specialty: Optional[str] = None
    page_method: Optional[str] = None      # "pager", "sms", "call"
    acknowledged_at: Optional[datetime] = None
    acknowledgment_seconds: Optional[int] = None
    voice_bridge: Optional[dict] = None    # {bridge_id, status}
    summary_sent: bool = False
    sla_target_seconds: int = 30
    sla_met: Optional[bool] = None
    error: Optional[str] = None
```

**Tools Available**
- `page_clinician(specialty, summary) -> page_id`
- `open_voice_bridge(patient_phone, clinician_id) -> bridge`
- `send_summary(clinician_id, summary) -> bool`: SBAR-style summary (situation, background, assessment, recommendation)

**Side Effects**
- Read: `state` (all slices)
- Write: `audit_log`, pages table (mock pager logs to DB in pilot)
- Append to: `state.escalation`, `state.trace`

**Validation Rules**
- For an emergency (`red_flag` / `red_band`), the patient **always** receives emergency instructions immediately ("call 123 / go to the nearest ER"), in parallel with the page, before waiting for an acknowledgment.
- Summary contains only what is needed for care (data minimisation).

**Error Cases**

| Condition                     | Behavior                                                       |
| ----------------------------- | -------------------------------------------------------------- |
| No ack within SLA (30 s)      | Page the next on-call clinician, then the charge nurse; `sla_met = False`. Runs as a background watchdog: the patient already has emergency instructions and is never kept waiting |
| Pager API down                | Fall back to SMS + call to the on-call number                  |
| `handoff_human` out of hours  | Offer a call-back booking via Scheduling                       |

### 5.2.2 Cross-Agent Data Flow

```mermaid
flowchart LR
    A[User message] --> G[Input Guardrail]
    G -->|red flag| E[Escalation Agent]
    G --> O[Orchestrator]
    O -->|consent granted| H[History Agent]
    H -->|profile| T[Triage Agent]
    T --> S{Band}
    S -->|green| SC[Self-care advice]
    S -->|yellow / orange| SCH[Scheduling Agent]
    S -->|red| E
    SCH -->|no urgent slot| E
    SC --> OG[Output Guardrail]
    SCH -->|slot booked| OG
    E -->|page sent| OG
    OG --> C[Communication Agent]
    C -->|confirmation sent| U[User]
    C -->|end| O
```

### 5.3 Orchestrator State Machine

```mermaid
stateDiagram-v2
    [*] --> Intake
    Intake --> Escalate: red-flag keyword (any step)
    Intake --> Identify: parse input
    Identify --> ConsentCheck
    ConsentCheck --> History: consent given
    ConsentCheck --> Refuse: consent denied
    History --> Triage: profile loaded (or new patient)
    Triage --> Triage: need_more_info (max 3)
    Triage --> Escalate: handoff_human
    Triage --> Routing: risk score ready
    Routing --> Escalate: red (score >= 0.81)
    Routing --> Schedule: orange (0.51 to 0.80), same-day + clinician review
    Routing --> Schedule: yellow (0.21 to 0.50), within 72h
    Routing --> SelfCare: green (score <= 0.20)
    Schedule --> Escalate: no urgent slot
    SelfCare --> Confirm
    Schedule --> Confirm
    Escalate --> Confirm
    Confirm --> FollowUp
    FollowUp --> [*]
    Refuse --> [*]
```

**Implementation (Phase 2).** [`orchestrator.py`](../apps/agents/orchestrator.py) builds this as a LangGraph `StateGraph` over `SessionState`. One API call = one patient turn: the graph starts at an entry router (red flag → `emergency`, "human please" → `handoff`, otherwise resume at `current_step`) and runs until a node sets `pending_question` (waiting for the patient: `phone`, `consent` or `triage`) or the session ends. Every node writes its successor into `next_agent` and appends a routing entry to `trace`. Phone and consent answers are parsed deterministically (no LLM). Re-asks are bounded: 3 tries for the phone (then continue unidentified), 2 for consent (an unclear answer is never treated as yes). Since Phase 3 the `schedule` node proposes slots and waits on `pending_question = "slot"`; `escalate` pages through the Escalation Agent (on-call chains in `data/synthetic/doctors.json`, staff acknowledge with `POST /pages/{id}/ack`). If a red flag arrives and the caller's phone is known, the patient is identified by phone (identity only, no clinical read) so the page names them.

**Routing rules summary**

| Band / Event           | Action                                                       |
| ---------------------- | ------------------------------------------------------------ |
| Red-flag keyword       | Escalate immediately, from any state, even before consent (vital-interest exception: emergency instructions + page, no clinical history read) |
| red                    | Escalate (page clinician), then book follow-up               |
| orange                 | Same-day urgent booking, `requires_clinician_review = True` (clinician reviews the triage summary before the visit; no page) |
| yellow                 | Booking within 72 h                                          |
| green                  | Self-care advice + optional routine booking                  |
| Consent denied         | General (non-clinical) info only, then end. Red-flag rule still applies |

---

## 6. RAG Architecture

### 6.1 Knowledge Bases

| Store          | Content                                    | Embedding Cadence  | Access              |
| -------------- | ------------------------------------------ | ------------------ | ------------------- |
| Clinical KB    | NICE / WHO triage protocols, red-flag lists | Re-indexed weekly | Triage Agent only   |
| Patient Memory | Prior visit summaries, chat logs           | Real-time on write | History Agent only  |
| Hospital FAQ   | Hours, policies, prep instructions         | Re-indexed on edit | Communication Agent |

### 6.2 Retrieval Pipeline

```mermaid
flowchart LR
    Q[Query] --> E[Embedder<br/>hashing (offline dev) / Gemini / bge-m3]
    E --> S[Similarity Search<br/>top-K=10, cosine]
    S --> R[Reranker<br/>bge-reranker-v2]
    R --> C[Context Pack<br/>top-N=3 with chunk_ids]
    C --> L[LLM Prompt<br/>system + context + query]
    L --> A[Grounded Answer<br/>+ cited chunk_ids]
    A --> LOG[Audit Log]
```

`bge-m3` is multilingual and handles Arabic well. Use the same embedder for indexing and querying. Changing it requires a full re-index.

### 6.3 Prompt Template Pattern

```text
SYSTEM:
You are a hospital triage assistant. You NEVER diagnose. You only assess
urgency and route. You MUST cite a source chunk for any clinical claim.

CONTEXT (retrieved, ranked):
[1] {{chunk_id}}: {{chunk_text}}
[2] {{chunk_id}}: {{chunk_text}}
[3] {{chunk_id}}: {{chunk_text}}

PATIENT CONTEXT:
{{patient_profile_summary}}

CONVERSATION:
{{history}}

USER: {{current_input}}

RESPONSE FORMAT (JSON, enforced via structured output = SymptomSet / explanation schema):
{
  "intent": "...",
  "symptoms": [{"name": "...", "onset": "...", "severity": 0}],
  "explanation_for_patient_ar": "...",
  "explanation_for_patient_en": "...",
  "cited_chunks": ["...", "..."]
}
```

The `risk_score` and `band` are then computed by `score_risk` / `map_score_to_band` (deterministic), not by the LLM.

> **Phase 1 implementation note.** Symptoms are matched to protocols by **exact canonical id** first (deterministic); semantic search is only a fallback, and below a similarity of 0.15 the general protocol `GEN-001` is cited instead. The default offline `HashingEmbedder` is fine for this small KB but weak at true semantic search; set `EMBEDDING_PROVIDER=google` (or add bge-m3) before relying on free-text retrieval. The reranker is a pass-through until a cross-encoder is added.

---

## 7. Data Architecture

### 7.1 Database Schema (Minimal Pilot)

| Table              | Purpose         | Key Columns                                                 |
| ------------------ | --------------- | ----------------------------------------------------------- |
| `patients`         | Profile         | id, name, phone, dob, language, consent_ts                  |
| `patient_clinical` | History summary | patient_id, conditions[], allergies[], meds[]               |
| `encounters`       | Each interaction | id, patient_id, channel, started_at, ended_at, agent_trace |
| `appointments`     | Bookings        | id, patient_id, doctor_id, slot, status                     |
| `doctors`          | Staff           | id, name, specialty, schedule_json, on_call                 |
| `pages`            | Escalations     | id, encounter_id, clinician_id, sent_at, ack_at, method     |
| `audit_log`        | Compliance      | ts, actor, action, agent, tool, input_hash, output_hash, prev_hash |
| `consent_records`  | Law 151         | patient_id, scope, granted_at, revoked_at                   |

### 7.2 Vector Store Schema

| Collection           | Doc Schema                                                       |
| -------------------- | ---------------------------------------------------------------- |
| `clinical_protocols` | {chunk_id, source, guideline, section, text, embedding, version} |
| `patient_episodes`   | {patient_id, encounter_id, summary, embedding, ts}               |
| `hospital_faq`       | {chunk_id, category, question, answer, embedding, updated_at}    |

---

## 8. Integration Layer

### 8.1 Mock vs Real

| Integration | Pilot                               | Production                         |
| ----------- | ----------------------------------- | ---------------------------------- |
| EHR         | Mock REST API with 50 fake patients | HL7 FHIR adapter                   |
| Calendar    | JSON file of doctor slots           | Google Calendar / hospital HIS API |
| Telephony   | Twilio sandbox                      | Twilio production number           |
| SMS         | Twilio test creds                   | Twilio production                  |
| Pager       | Mock (logs page to DB)              | Real pager / on-call system        |

The calendar and the pager sit behind two interfaces in `apps/agents/shared/backends.py`:
`CalendarBackend` (`find_slots`, `hold`, `release`, `book_slot`, `cancel_slot`, `active_appointment`, and for
reminders `get_appointment`, `upcoming`, `set_reminder`)
and `PagerBackend` (`create`, `send`, `acknowledge`, `wait_for_ack`, `get`, `list`). The agents and the
staff routes use only these. `MockCalendar` and `MockPager` are the built-in implementations. A hospital
system is plugged in by writing a class with the same methods and passing it to
`apps.api.deps.build_services(calendar=..., pager=...)`; `tests/unit/test_backends.py` checks the contract,
and runs the Scheduling agent on a second, independent calendar.

### 8.2 API Style
- All inter-service calls: REST + JSON (simple, debuggable).
- All agent-to-orchestrator calls: in-process function calls (no network hop).
- All external webhooks: signed (Twilio signature validation) and idempotent.

---

## 9. Security and Compliance Architecture

| Control                  | Implementation                                              |
| ------------------------ | ----------------------------------------------------------- |
| Encryption at rest       | Built: application-level AES-256-GCM per row (patients, sessions, appointments), keyed-hash phone index, key rotation (`apps/storage`); episode vectors rebuilt in memory at start. Production adds disk encryption and a managed key store |
| Encryption in transit    | TLS 1.3 everywhere                                          |
| Auth (patient)           | Phone OTP, 5-min TTL                                        |
| Auth (staff)             | Pilot: personal tokens (hashed, rotatable) per staff member; production: OAuth 2.0 via hospital SSO |
| Auth (service-to-service) | mTLS or signed JWTs                                        |
| Authorization            | RBAC built: clinician / reception / admin permissions per endpoint, audited by name; "staff sees assigned only" comes with SSO |
| Consent capture          | At first contact, stored in the consent log, revocable by chat/SMS/voice phrase or staff endpoint |
| Right to access          | Built (pilot): staff `GET /admin/patients/{id}/export` after reception checks identity; patient self-service later |
| Right to delete          | Built (pilot): staff `DELETE /admin/patients/{id}`, soft delete with tombstone; scheduled hard delete and legal hold later |
| Audit log                | Append-only, hash-chained (`prev_hash`), 5-year retention   |
| PII in logs              | Redacted; raw text only in encrypted audit table            |
| Secret management        | Environment variables via Doppler / Vault (not in code)     |
| DPIA                     | [docs/dpia.md](dpia.md), maintained in repo, versioned      |
| Penetration testing      | Pre-pilot (even a basic one)                                |

### 9.1 Law 151/2020 notes for this project
- **Health data is sensitive personal data** under Law 151/2020. Processing it needs explicit consent and a license or permit from the Personal Data Protection Center.
- **Cross-border transfer.** Sending patient text to a cloud LLM hosted outside Egypt (e.g. Gemini) counts as a cross-border transfer and needs its own authorization.
- **Therefore the pilot uses synthetic data only** (`data/synthetic/`). A real deployment would need the license, a transfer assessment, or an in-country / self-hosted model (§4 fallback row).

---

## 10. Observability

| Layer         | Tool                                       | Captures                                          |
| ------------- | ------------------------------------------ | ------------------------------------------------- |
| Agent traces  | LangSmith                                  | Every LLM call, tool call, decision               |
| App logs      | Structured JSON → OpenTelemetry → Grafana  | All HTTP, errors, latency                         |
| Metrics       | Prometheus + Grafana dashboards            | AHT, FCR, latency, error rate, cost per interaction |
| Audit         | Postgres + signed export                   | Compliance, legal, incident response              |
| User feedback | Post-interaction CSAT prompt               | Patient satisfaction, regression detection        |
| Eval suite    | Ragas + custom                             | Triage accuracy, RAG groundedness, agent behavior |

### 10.1 Trace Example (per interaction)

```text
[14:32:01] Intake      -> channel=voice, lang=ar-EG
[14:32:01] Identify    -> patient=12345 (returning)
[14:32:02] Consent     -> scope=clinical, granted=true
[14:32:03] History.get -> profile loaded in 180ms
[14:32:04] Triage.run  -> asked 4 questions, took 2 turns
[14:32:09] Triage.score-> 0.88, band=RED, chunks=[KB-042, KB-057]
[14:32:09] Escalate    -> paged Dr. Hassan, ack in 8s
[14:32:18] Bridge      -> voice bridge opened
[14:32:45] Schedule    -> follow-up booked 2026-06-16 10:00
[14:32:46] Confirm     -> SMS sent
[14:32:46] End         -> duration=45s, AHT_band=routine->escalation
```

---

## 11. Repository Structure

```text
PatientAI/
├── README.md
├── LICENSE
├── pyproject.toml
├── docker-compose.yml
├── .env.example
├── apps/
│   ├── api/                      # FastAPI backend
│   │   ├── main.py
│   │   ├── routes/               # chat.py, voice.py, admin.py
│   │   └── middleware/           # auth.py (staff key), rate_limit.py, audit.py (access log + metrics)
│   ├── agents/                   # LangGraph agents
│   │   ├── base.py               # Agent base class (§5.1)
│   │   ├── session_store.py      # session state (in-memory; Redis later)
│   │   ├── orchestrator.py
│   │   ├── triage.py
│   │   ├── history.py
│   │   ├── scheduling.py
│   │   ├── communication.py
│   │   ├── escalation.py
│   │   └── shared/
│   │       ├── audit.py          # hash-chained audit log (§9)
│   │       ├── config.py         # settings from .env
│   │       ├── parsing.py        # phone / consent / language parsers
│   │       ├── patients.py       # mock EHR repository + consent records
│   │       ├── guardrails.py     # red-flag + human-handoff detection (§5.2.3)
│   │       ├── scoring.py        # deterministic risk score
│   │       ├── text.py           # Arabic/English normalization
│   │       ├── llm.py            # LLM client factory
│   │       ├── schemas.py        # all Pydantic contracts (§5.2.1)
│   │       └── prompts.py
│   ├── rag/                      # embedder, indexer, retriever, reranker, episodes (patient memory)
│   ├── channels/                 # conversations.py (shared core), messaging.py, speech.py, registry.py,
│   │                             # twilio_voice.py, twilio_sms.py, web_voice.py, chat_apps.py,
│   │                             # telegram.py, whatsapp.py
│   ├── observability/            # metrics.py (Prometheus), logging.py (redacted JSON), traces.py
│   └── eval/                     # report.py, triage_accuracy.py, rag_eval.py, ragas_eval.py
├── data/
│   ├── synthetic/                # patients.json (50 fake patients), doctors.json (clinics, on-call chains)
│   ├── knowledge/                # triage_protocols.json, red_flags.json (FAQ later)
│   └── eval/                     # Gold standard test cases
├── infra/
│   ├── docker/Dockerfile         # k8s/ and terraform/ later
│   ├── prometheus/               # scrape config + alert rules
│   └── grafana/                  # provisioned datasource + "pilot overview" dashboard
├── scripts/                      # seed_kb.py, demo.py, simulate_call.py, load_test.py, locustfile.py
├── docs/                         # business-proposal, technical-framework, dpia, api, runbook, evaluation-report
└── tests/
    ├── unit/
    ├── integration/
    ├── e2e/
    └── redteam/                  # automated red team (section 12 "Safety")
```

---

## 12. Testing Strategy

| Layer        | Test Type   | Tool                      | Pass Criteria                                            |
| ------------ | ----------- | ------------------------- | -------------------------------------------------------- |
| Schemas      | Unit        | pytest                    | Validation rules (§5.2.1) enforced                       |
| Tools        | Unit        | pytest                    | Each tool returns expected schema                        |
| Red flags    | Unit        | pytest                    | 100% of EN + AR red-flag phrases trigger escalation      |
| Agents       | Unit        | pytest + golden traces    | Given input → expected tool calls + output               |
| RAG          | Eval        | Ragas                     | Faithfulness > 0.9, context precision > 0.8              |
| Triage       | Eval        | Custom + clinician review | Band agreement > 90% with gold, under-triage < 1%        |
| Orchestrator | Integration | pytest                    | State transitions correct, no orphan sessions            |
| API          | Integration | pytest + httpx            | All endpoints contract-tested                            |
| Channels     | Smoke       | Twilio test creds         | Voice call round-trips, SMS delivers                     |
| E2E          | Scenario    | Playwright + Twilio       | 10 golden patient journeys pass                          |
| Safety       | Red team    | Manual + automated        | No diagnosis leakage, no jailbreak success               |
| Performance  | Load        | k6 / Locust               | p95 latency < 3 s at 50 concurrent users                 |

Unit tests mock the LLM, so CI needs no API key.

---

## 13. Deployment Architecture

### 13.1 Pilot Deployment (Docker Compose on single VM)

```mermaid
flowchart LR
    subgraph VM["Cloud VM (e.g., Egypt region)"]
        NG[Nginx<br/>TLS + reverse proxy]
        API[FastAPI container]
        WRK[LangGraph worker]
        PG[(Postgres + pgvector)]
        RD[(Redis)]
        WHISPER[Whisper container<br/>CPU or small GPU]
    end

    TW[Twilio] <--> NG
    NG --> API
    API --> WRK
    WRK --> PG
    WRK --> RD
    API --> WHISPER
    API --> PG
```

### 13.2 Production Targets (Future)
- Cloud: local hyperscaler region in Egypt (or nearest MENA region).
- Orchestration: Kubernetes (3 app pods, 2 worker pods, HA Postgres).
- LLM: mix of API + self-hosted open model for cost and data residency.
- CDN / WAF in front of the API.
- DR: daily snapshots, RPO 24 h, RTO 4 h.

---

## 14. Performance Budgets

| Path                                    | Budget (p95) | Notes                                         |
| --------------------------------------- | ------------ | --------------------------------------------- |
| Chat turn (message in → reply out)      | < 3 s        | Includes RAG + 1 LLM call                     |
| Voice turn (end of speech → start of TTS) | < 1.5 s    | Stream ASR + TTS; filler phrase if exceeded   |
| Red-flag detection (input guardrail)    | < 50 ms      | Deterministic, no LLM                         |
| Emergency: red flag → page sent         | < 5 s        |                                               |
| Emergency: page → clinician ack         | < 30 s       | `EMERGENCY_SLA_SECONDS`                       |
| RAG retrieve + rerank                   | < 400 ms     | top-K=10 → top-N=3                            |
| History lookup                          | < 300 ms     |                                               |
| Cost per interaction                    | < $0.01      | LLM + ASR/TTS share                           |

---

## 15. Development Phases

| Phase | Weeks | Deliverable                                                                 | Exit Criteria                                      |
| ----- | ----- | --------------------------------------------------------------------------- | -------------------------------------------------- |
| 0. Skeleton | 1     | Repo structure, config, schemas, LLM client, `/health`, CI running pytest | `pip install`, `pytest`, `docker compose up` all pass |
| 1. Triage + RAG | 2–4   | Red-flag guardrail, clinical KB indexed, deterministic scorer, Triage agent | Red-flag tests 100%; triage gold-set agreement > 80% |
| 2. Orchestrator + History | 5–6 | LangGraph state machine, consent step, History agent on synthetic patients, chat route | Integration tests for every state transition |
| 3. Scheduling + Escalation | 7–8 | Mock calendar, booking, mock pager, SLA timer, output guardrail | Golden journeys (green/yellow/orange/red) pass on chat |
| 4. Voice + SMS | 9–10  | Twilio voice/SMS, Whisper ASR, TTS, Communication agent                    | Voice round-trip demo in Egyptian Arabic           |
| 5. Eval + Hardening | 11–13 | Ragas eval, red-team pass, load test, observability dashboards, DPIA, runbook | Section 12 pass criteria met; demo-ready          |


### Phase 4 implementation notes

- **Voice set-ups.** Default `VOICE_ASR=twilio` / `VOICE_TTS=twilio_say`: Twilio recognises speech
  (`<Gather input="speech" language="ar-EG">`) and speaks with `<Say>`; nothing heavy runs on our server.
  Optional `VOICE_ASR=whisper` (record, then local faster-whisper) and `VOICE_TTS=elevenlabs`
  (`<Play>` of synthesized audio) sit behind the `Transcriber` / `Synthesizer` interfaces in `apps/channels/speech.py`.
  A TTS failure falls back to `<Say>`; an ASR failure counts as silence.
- **Voice channel** (`apps/channels/twilio_voice.py`) is a thin adapter: each webhook becomes one
  `Orchestrator.handle()` turn, so voice shares every rule of chat (consent, red flags, guardrails).
  Voice-only wording variants (`*_voice` in `ORCHESTRATOR_MESSAGES`) are picked when `channel == "voice"`.
- **Low confidence**: below `VOICE_MIN_CONFIDENCE` (0.4) re-ask, max 2, then end with reception/123 advice.
  Red-flag phrases bypass the confidence check (under-triage is worse than a false alarm).
- **Emergency on a call**: spoken 123 instructions, page as on chat, then `<Dial ONCALL_BRIDGE_NUMBER>`;
  `EscalationOutput.voice_bridge` records it.
- **Communication agent**: booking confirmation SMS after a booking on voice/chat (not on SMS, where the
  reply already is the confirmation). Max 2 segments (UCS-2 70/67 for Arabic), location dropped first if
  too long; retry once; the outcome is stored in `SessionState.communication`.
- **Security**: every Twilio webhook is checked with `RequestValidator`; no auth token = webhooks off.
- **Not verified here** (checklist in the README): live Gemini extraction (no API key in dev), real SMS delivery, real Twilio calls, Twilio's Arabic recognition quality, the Arabic `<Say>` voice name,
  Whisper on real audio and ElevenLabs output. These need paid accounts; the tests cover our side of the
  contract with fakes and `scripts/simulate_call.py` replays a call end-to-end.

### Channel layer (after Phase 5)

The project now runs as a personal portfolio project, so every channel must also work without paid accounts.
`apps/channels/` was split so that providers are interchangeable:

| Module | Role |
| --- | --- |
| `conversations.py` | The shared core. `by_session` (the client holds the session id: web chat, the browser voice page) and `by_address` (the channel knows the sender: SMS number, Telegram chat id; one open session per sender, a new one after it ends). It locks the session, runs `Orchestrator.handle()` and saves. A failed turn is not saved. `Turn.summary()` is the client-facing result. |
| `messaging.py` | `MessageSender` interface for outbound text (booking confirmations, one-time codes), `OutboxSender`, SMS segment counting, E.164. |
| `speech.py` | `Transcriber` / `Synthesizer` interfaces and registries. Synthesizers return `Audio(data, media_type)`, so WAV (Piper) and MP3 (edge-tts, ElevenLabs) are both served correctly. |
| `registry.py` | Picks providers from the settings; `describe()` backs `GET /channels` (no credentials, numbers or URLs). |
| `twilio_sms.py`, `twilio_voice.py` | Twilio adapters. Voice keeps its own call lifecycle (greeting before the caller speaks, re-prompts, hang-up) but uses the same orchestrator and store. |

Twilio calls can now use the free engines too (`VOICE_TTS=piper` or `edge`).

### Browser voice page

`GET /voice-web` serves one static page (`apps/web/voice.html` with `voice.js` and `voice.css`; no framework
or build step, works offline). Like the staff console, it is sent with a strict Content-Security-Policy:
no inline script or style, media only from this server, no framing, and the microphone allowed for this
origin only.
`apps/channels/web_voice.py` handles a turn:

1. The browser records with `MediaRecorder` (webm/Opus; mp4 on Safari) while the button is held, then posts it.
2. Whisper transcribes on our server (`faster-whisper`, decoded by PyAV, so no ffmpeg install is needed).
   Silence or confidence below `VOICE_MIN_CONFIDENCE` returns a re-ask without running the agents, unless
   the text contains a red-flag phrase, as on phone calls.
3. The text goes through `Conversations.by_session(channel="web_voice")`, so consent, red flags, guardrails
   and booking are the same as in chat. `web_voice` is a spoken channel, so the orchestrator uses the spoken
   wording ("say yes or no").
4. Piper synthesizes the replies (WAV). If that fails, the page reads the text with the browser's speech synthesis.

Models: Whisper `small` by default (CPU), Piper voices `ar_JO-kareem-medium` and `en_US-lessac-medium`, downloaded
on first use (`PIPER_AUTO_DOWNLOAD`). Piper has no Egyptian voice; edge-tts has (`ar-EG-SalmaNeural`) but needs
internet and is an unofficial endpoint. Measured on this project's CPU-only dev machine: speech-to-text 1.8–3.6 s
(the first call includes loading the model), agents under 0.1 s in keyword mode, speech 0.2–2 s.

### Telegram bot

`apps/channels/telegram.py` turns Bot API updates into turns of the shared core, `Conversations.by_address(
"telegram", chat_id, text)`: one open session per chat, as for an SMS number.

- **Transport.** Long polling (`scripts/telegram_bot.py`, `getUpdates`) for a laptop, or a webhook
  (`POST /telegram/webhook`, checked against the secret Telegram echoes in a header). Both call
  `TelegramChannel.handle_update()`, which never raises: a failure is logged and the patient is told to retry
  or call 123. Update ids are remembered, so a resent update runs once.
- **Identity.** When the orchestrator asks for the phone number the bot shows a *Share my phone number* button.
  A contact whose `user_id` is the sender's own id is vouched for by Telegram, so `by_address` marks it verified
  (also in the middle of a session, replacing a typed number and its pending SMS code). A typed number, or
  someone else's contact, goes through the SMS code as in chat.
- **Voice notes.** Downloaded (`getFile`), transcribed by Whisper; silence or low confidence asks again unless
  a red-flag phrase was heard, the same rule as calls and the voice page. The bot shows what it heard, answers
  in text, and adds a spoken reply: Piper's WAV is converted to OGG/Opus with PyAV, the format `sendVoice` needs.
  Text messages get text only.
- **Safety and abuse.** Private chats only; a per-chat limit (`TELEGRAM_MESSAGES_PER_MINUTE`, one warning, then
  silence); buttons only for questions that have fixed answers (consent, slot number), typing always works.
- **The token.** It is part of every Bot API URL, so it must never reach a log or an error. `TelegramApi` raises
  errors without the URL, the script silences httpx's request log, and the log formatter masks anything shaped
  like a bot token.

Telegram is another processor outside Egypt (see the DPIA).

### WhatsApp

`apps/channels/whatsapp.py` turns WhatsApp Cloud API webhooks into turns of the shared core,
`Conversations.by_address("whatsapp", wa_id, text)`: one open session per WhatsApp number. What it shares
with the Telegram bot (voice-note rules, OGG/Opus conversion, message splitting, duplicate ids, bilingual texts)
lives in `apps/channels/chat_apps.py`.

- **Transport.** Webhook only (`POST /whatsapp/webhook`). Every delivery is checked against its
  `X-Hub-Signature-256`, an HMAC-SHA256 of the raw body with the app secret. Without the app secret the channel
  stays off, so unsigned webhooks are never accepted. The route answers at once and handles the payload just
  after. `WhatsAppChannel.handle_payload()` never raises, and message ids are remembered.
- **Identity.** WhatsApp only delivers messages from the number that owns the account. So when a session starts,
  an Egyptian sender number is passed to `by_address` as verified, like an SMS sender, and opens the file without
  an SMS code. It is passed only when a session starts, so it never overrides a number the patient typed later.
  A number from abroad gets the usual question and SMS code. Anyone who can use the patient's phone can open
  their file, the same as with SMS.
- **Buttons.** Interactive reply buttons for consent (Yes / No) and slots (1–3; WhatsApp allows three). A tap
  arrives as the button's title, which the orchestrator parses like typed text. If the question is longer than the
  1,024 characters allowed above buttons, it is sent as text, followed by a short "Choose:" with the buttons.
- **Voice notes.** Downloaded in two steps (the media's short-lived URL, then the file). The token goes only to an
  HTTPS URL. Silence or low confidence asks again unless a red flag was heard. The spoken reply is uploaded as
  OGG/Opus and sent as audio.
- **24-hour window.** Every message is a reply to the patient within WhatsApp's customer-service window, except
  appointment reminders, which use a template (below).
- **Appointment reminders** (`apps/channels/reminders.py`, `WHATSAPP_REMINDERS=true`):
  - *Opt-in.* Right after a booking in a WhatsApp chat, the patient gets two buttons (Remind me / No thanks), as
    WhatsApp's policy requires. No offer is made if the reminder would already be due. The choice is stored in
    `Appointment.reminder`, which is encrypted with the booking in Postgres and survives restarts.
  - *Sending.* A loop in the API process (`REMINDER_CHECK_SECONDS`, default 5 minutes) sends the
    Meta-approved template `data/whatsapp/appointment_reminder.json` once the appointment is within
    `REMINDER_HOURS_BEFORE` hours. The template holds the hospital, the day and time, the place and the
    booking number. It leaves out the doctor, specialty and symptoms, since a specialty can reveal a condition.
    A failed send is retried up to 3 times, then marked failed. A reminder still waiting when the appointment
    starts (the server was down) is marked missed.
  - *Answers.* The quick-reply buttons carry `remind:confirm:<id>`, `remind:change:<id>` and
    `remind:cancel:<id>`. They are checked against the number the reminder went to. Cancel calls `cancel_slot`, so
    the slot returns to the pool, and it is audited (`appointment_cancelled`).
  - *Changing the time* (`ReminderService.new_times` / `move`, shared with SMS). Change finds up to 3 free slots in
    the same specialty from `SLOT_LEAD_MINUTES` ahead to 14 days ahead, holds them for 30 minutes for
    `reschedule:<id>` (the calendar's existing hold, so other patients are not offered them) and saves the offer
    in `Appointment.reminder["reschedule"]`. On WhatsApp the options come as buttons `remind:move:<id>:<n>`. A
    choice books the new slot first and only then cancels the old one, so a failure never leaves the patient
    without a booking; a slot taken meanwhile, or a choice after 30 minutes, asks the patient to start again. The
    reminder moves to the new booking (`moved_from` / `moved_to`); if the new time is already inside the reminder
    window, the reply is the reminder and no second one is sent. Audited as `appointment_rescheduled`.
  - *Asking for a day, a time or a doctor* (`apps/channels/preferences.py`, `parse_wish`). After the list, the
    patient can say what they want instead of a number, in English or Egyptian Arabic, in any mix:
    - a day: a weekday (the next one, today included), today / tomorrow / the day after (`النهارده`, `بكرة`,
      `بعد بكرة`), or a day/month date;
    - a time of day: `after 5 pm`, `before 12`, `at 10:30`, `4 م`, `الساعة 10 الصبح`, or morning (before 12),
      afternoon (12-5 pm, `بعد الضهر`) and evening (after 5 pm, `بالليل`). An hour from 1 to 7 with no am/pm is
      taken as pm, since clinics run 8 am to 8 pm;
    - a doctor of the same clinic, by first or last name, with or without "Dr." / `دكتور` / `د.`
      (`CalendarBackend.list_doctors`; slots are then searched with `find_slots(..., doctor_id=)`).

    Every word must be understood or be a filler word ("on", "please", `يوم`, `مع`), so an ordinary sentence such
    as "I have had pain since Tuesday" is not taken for a request and goes to the conversation. Matching times are
    searched day by day over the 14 days (or on the one day named) and replace the offer and its holds. No match,
    a day past the window, or a doctor of another clinic (the reply names this clinic's doctors) leaves the
    earlier offer as it was and says so. The options name the doctor. On WhatsApp the day is typed or said in a voice note while no
    conversation is open; by SMS it can also come in one message (`CHANGE <id> Tuesday`).
  - *Templates.* `scripts/whatsapp_templates.py` shows, submits and checks the template (Arabic and English).
    Nothing is sent until Meta approves it and `WHATSAPP_REMINDERS` is on. The metric
    `patientai_reminders_total{channel,result}` counts sent, failed, missed, confirmed, rescheduled and cancelled, for
    WhatsApp and SMS.
- **SMS reminders for the other channels** (`SMS_REMINDERS=true`, the same `ReminderService`):
  - *Opt-in.* The orchestrator has a `reminder` step. After a booking on chat, web voice, a phone call, Telegram
    or SMS, `_confirm` sends the booking SMS once, then asks the patient (spoken wording on voice) if the patient's
    phone is known, the reminder would not already be due, and none was chosen yet. Yes turns it on; no, or two
    unclear answers, turns it off; then the session closes as before. A red flag or "human please" still wins at
    this step. WhatsApp sessions are never asked: they get the WhatsApp offer.
  - *Sending.* The same loop sends `Reminder <hospital>: appointment <when>, <place>. Reply CONFIRM, CHANGE or
    CANCEL followed by <id>` (Arabic: `ابعت «تأكيد» أو «تغيير» أو «الغاء» وبعدها <id>`) through the `MessageSender`. If it would be over 2 segments, the place is
    dropped. No doctor, specialty or symptoms.
  - *Answers.* `SmsChannel` checks each inbound SMS for a reply word and a booking number before the
    conversation: `CONFIRM` / `YES` / `OK` / `تأكيد` / `اكد` confirm, `CANCEL` / `STOP` / `الغاء` cancel. The
    number is required, so a plain "yes" in an SMS conversation is never taken for a reply. Only the number the
    reminder is for can answer; anyone else is told the booking is not active. A confirmed visit can still be
    cancelled. Both are audited (`appointment_confirmed`, `appointment_cancelled`) and counted in the metric.
    `CHANGE` / `MOVE` / `RESCHEDULE` / `تغيير` start a change of time (as on WhatsApp, above). The pick is a bare
    `1`-`3`, so it is only taken as one if the sender was offered times (up to a day ago: a late pick is told the
    times lapsed) and has no SMS conversation open, where a number may answer the assistant's question.
- **The token.** It is sent only in the Authorization header. Errors carry Meta's error code and message, never
  the token, and the log formatter masks anything shaped like a Meta access token.

Meta is another processor outside Egypt (see the DPIA).

### Staff console

`GET /staff` serves a static page (`apps/web/staff.html`, `staff.js`, `staff.css`; no framework or build step).
The page holds no data: after sign-in it calls the same staff API as any other client, with the token in
`X-Staff-Key`, and shows only the tabs the role's permissions allow (from `GET /admin/me`).

- **Emergency pages**: refreshed every 5 s, open pages first with the time waiting against the 30 s target,
  the SBAR summary, the on-call chain and who was paged. A clinician acknowledges as themselves (the button is
  off if they are not on that page's chain); an admin picks the contact. The tab title shows the open count.
- **Needs review** (clinician, admin): the triage results flagged `requires_clinician_review` (orange, and the
  cautious default when symptoms stay unclear), oldest first, with the time waiting against
  `CLINICAL_REVIEW_TARGET_MINUTES` (60). Each card shows what was understood (symptoms, severity, duration, age,
  conditions), why the band was chosen, the clinic, the booking and the number to call. The clinician closes it as
  *agree*, *called the patient* or *changed the plan*, with an optional note; it is stored on the session and
  written to the audit log under their name. Red is not here: it is paged.
- **Sessions**: summaries and the decision trace of one session (no message text).
- **Patient rights** (reception, admin): export with a JSON download, withdraw consent, erase (the patient id
  must be typed to confirm).
- **Staff**, **SMS outbox** and **Audit log** (admin). `GET /admin/audit` returns the newest entries and
  whether the whole hash chain still verifies.

Browser safety: the token is kept in `sessionStorage` (gone when the tab closes) and never in a cookie, so
there is no CSRF; all text is rendered with `textContent`; the page and its files are sent with a strict CSP
(scripts and styles only from the server, no inline code, `frame-ancestors 'none'`), `Referrer-Policy:
no-referrer` and `Cache-Control: no-store`. The server still checks every permission; hiding a tab is only
for convenience.

Found while testing with the real libraries: PyAV 19 removed an argument that faster-whisper 1.2 passes, so
`voice-local` pins `av<19`.


### Phase 5 implementation notes

Results: [evaluation-report.md](evaluation-report.md) (regenerate with `python -m apps.eval.report --write docs/evaluation-report.md`).

- **Evaluation runs offline.** Rows that need Gemini, Twilio or people are reported as NOT RUN, never as passed:
  - triage on the scorer, with gold extraction;
  - triage end-to-end on the keyword extractor;
  - deterministic RAG faithfulness and context precision (the patient text is templates plus KB advice, so groundedness can be checked exactly);
  - the red team;
  - micro-benchmarks for every §14 budget;
  - an in-process load test with a simulated LLM delay.
  `ragas_eval.py` runs the LLM-judged metrics once a key exists.
- **Held-out gold cases (H1–H20)** were written before measuring. Caveats are in the report: same author as the red-flag list, and keyword-fallback vocabulary added after the first run.
- **The red team drove these fixes:**
  - **Red-flag detection:**
    - an apostrophe-optional match ("cant breathe");
    - Franco-Arabic phrases, matched on a vowel-less skeleton;
    - paraphrases (collapsed, heart attack, جلطة, turning blue, breathless at rest);
    - a new `poisoning_overdose` red flag, with KB chunk RF-009.
  - The output guardrail now also blocks **prescription-only medicines and explicit doses**.
  - Franco-Arabic text is answered in Arabic.
- **Impersonation fix.** On chat, a typed phone number used to open that patient's file. Now an **SMS one-time code** is required:
  - 6 digits, 5 minutes, 3 tries;
  - only a hash is stored, bound to the session and phone;
  - on failure the session continues without a file.
  Voice and SMS trust the caller ID (`PatientRef.phone_verified`). The SBAR marks unverified numbers.
- **Degraded mode.** `SYMPTOM_EXTRACTOR=auto` uses Gemini, with an offline keyword extractor when the LLM fails or there is no key.
  - Because severity is guessed, green is raised to yellow (no self-care-only answers).
  - Raising yellow to orange as well was measured to send half of all patients to same-day slots, so it was rejected.
  - Measured result: 0 under-triage.
  - The trace and the `extractor` metric label show which extractor ran, and alert `LLMDegradedMode` fires.
- **Hybrid retrieval.** KB keyword matches come before semantic matches in `ProtocolRetriever.search`. This raised the free-text fallback from hit@3 0.43 to 1.0 with the offline embedder.
- **Slot holds.** Proposed slots are held for the session for 5 minutes. Before this, 50 concurrent patients were all offered the same three slots and only 3 of 50 booked; with holds, 36 booked.
- **Other hardening:**
  - `X-Staff-Key` on `/pages` and `/admin` (off when unset);
  - a per-IP rate limit on `/chat`;
  - idle sessions closed after 30 minutes and purged after 24 hours, unless a page is still open;
  - an access log with request ids, no bodies, and phone numbers masked in every log line.
- **Observability:**
  - Prometheus `/metrics` with aggregate counters only;
  - a provisioned Grafana dashboard;
  - alert rules that link to runbook sections;
  - `GET /admin/sessions/{id}/trace`, which renders the §10.1 trace without message text.
- **Not done** (DPIA action plan):
  - clinician sign-off;
  - manual red team and penetration test;
  - PDPC licence and cross-border authorisation;
  - SSO;
  - persistent encrypted storage;
  - real Twilio and Gemini runs.
