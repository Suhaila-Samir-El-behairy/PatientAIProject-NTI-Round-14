"""All Pydantic models for agents, state, and I/O contracts.

Source of truth: docs/technical-framework.md section 5.2.1. Keep both in sync.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

Channel = Literal["voice", "chat", "sms", "web_voice", "telegram", "whatsapp"]
SPOKEN_CHANNELS = frozenset({"voice", "web_voice"})   # replies are heard, not read
Language = Literal["ar-EG", "ar-MSA", "en"]
Band = Literal["green", "yellow", "orange", "red"]
NextAction = Literal[
    "self_care",
    "schedule_routine",
    "schedule_urgent",
    "escalate_emergency",
    "need_more_info",
    "handoff_human",
]
Step = Literal[
    "intake", "identify", "consent", "history", "triage",
    "self_care", "schedule", "escalate", "confirm", "reminder", "followup", "refuse", "end",
]

# Upper bound (inclusive) of each band's risk score range.
BAND_UPPER_BOUNDS: dict[Band, float] = {
    "green": 0.20,
    "yellow": 0.50,
    "orange": 0.80,
    "red": 1.00,
}
RED_MIN_SCORE = 0.81


def _utcnow() -> datetime:
    return datetime.now(UTC)


def score_to_band(score: float) -> Band:
    """Map a risk score in [0, 1] to its band (section 5.2.1, Triage validation rules)."""
    if not 0.0 <= score <= 1.0:
        raise ValueError(f"risk score must be in [0, 1], got {score}")
    for band, upper in BAND_UPPER_BOUNDS.items():
        if score <= upper:
            return band
    return "red"  # unreachable, keeps type checkers happy


# --------------------------------------------------------------------------- #
# Shared building blocks
# --------------------------------------------------------------------------- #
class Message(BaseModel):
    role: Literal["user", "assistant", "system", "tool"]
    content: str
    ts: datetime = Field(default_factory=_utcnow)
    agent: str | None = None          # which agent produced it
    tool_call_id: str | None = None


class PatientRef(BaseModel):
    patient_id: str | None = None     # null for new patients
    phone: str | None = None
    name: str | None = None
    language: Language = "ar-EG"
    consent_granted: bool = False
    consent_scope: list[str] = []        # ["clinical", "scheduling", ...]
    phone_verified: bool = False         # caller ID (voice/SMS) or SMS one-time code (chat)


# --------------------------------------------------------------------------- #
# Triage building blocks
# --------------------------------------------------------------------------- #
class Symptom(BaseModel):
    """One symptom, using the canonical ids from data/knowledge/triage_protocols.json."""
    name: str = Field(description="Canonical symptom id, e.g. 'fever', 'abdominal_pain'")
    severity: int | None = Field(default=None, ge=0, le=10,
                                    description="Patient-reported severity 0-10, null if not stated")
    duration_hours: float | None = Field(default=None, ge=0,
                                            description="How long it has lasted, null if not stated")


class SymptomSet(BaseModel):
    """What the LLM extracts from the dialogue. It never contains a score."""
    chief_complaint: str = ""
    symptoms: list[Symptom] = []
    age: int | None = Field(default=None, ge=0, le=120,
                               description="Age if stated in the conversation")
    age_months: int | None = Field(default=None, ge=0, le=35,
                                   description="For a child under 3 years: age in months if stated (days or weeks: 0)")
    pregnant: bool | None = None
    red_flags: list[str] = Field(default=[], description="Red-flag ids described indirectly")
    refuses_info: bool = False
    wants_human: bool = False


class Chunk(BaseModel):
    """A retrieved knowledge-base chunk."""
    chunk_id: str
    text: str
    kind: Literal["symptom", "red_flag", "general"] = "symptom"
    symptom: str | None = None
    base_weight: float = 0.0
    specialty: str | None = None
    advice_en: str = ""
    advice_ar: str = ""
    medication: str | None = None    # an over-the-counter medicine the advice may suggest (checked per patient)
    medication_en: str = ""
    medication_ar: str = ""
    source: str = ""
    score: float | None = None        # similarity, when retrieved by search


# --------------------------------------------------------------------------- #
# Agent outputs
# --------------------------------------------------------------------------- #
class HistoryOutput(BaseModel):
    found: bool
    patient_id: str | None = None
    name: str | None = None
    age: int | None = None
    sex: Literal["M", "F"] | None = None
    language: Language = "ar-EG"
    conditions: list[str] = []
    allergies: list[str] = []
    medications: list[str] = []
    prior_visits: int = 0
    last_visit_date: datetime | None = None
    similar_episodes: list[dict] = []    # [{episode_id, date, summary, score}]
    is_returning: bool = False
    sources: list[str] = []              # chunk_ids retrieved (audit)
    confidence: float = 1.0


class TriageOutput(BaseModel):
    risk_score: float = Field(ge=0.0, le=1.0)
    band: Band
    red_flags: list[str] = []
    next_action: NextAction
    explanation_ar: str
    explanation_en: str
    asked_questions: list[str] = []
    cited_chunks: list[str] = []
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    requires_clinician_review: bool = False
    reasoning_trace: str = ""
    suggested_specialty: str | None = None   # used by Scheduling (from the primary protocol)

    @model_validator(mode="after")
    def _enforce_safety_rules(self) -> TriageOutput:
        if self.red_flags:
            # Hard override: any red flag means red + emergency, no LLM judgment.
            self.band = "red"
            self.risk_score = max(self.risk_score, RED_MIN_SCORE)
            self.next_action = "escalate_emergency"
        else:
            expected = score_to_band(self.risk_score)
            if self.band != expected:
                raise ValueError(
                    f"band '{self.band}' does not match risk_score {self.risk_score} "
                    f"(expected '{expected}')"
                )
            # RAG-only enforcement: no citations -> no confident routing.
            if not self.cited_chunks and self.next_action != "handoff_human":
                self.confidence = 0.0
                self.next_action = "need_more_info"

        if self.band in ("orange", "red"):
            self.requires_clinician_review = True
        return self


class SchedulingOutput(BaseModel):
    status: Literal["booked", "options_proposed", "no_availability", "needs_escalation"]
    appointment_id: str | None = None
    doctor_id: str | None = None
    doctor_name: str | None = None
    specialty: str | None = None
    slot_start: datetime | None = None
    slot_end: datetime | None = None
    location: str | None = None
    proposed_slots: list[dict] = []
    confidence: float = 1.0
    reasoning: str = ""


class CommunicationOutput(BaseModel):
    delivered: bool
    channel: Channel
    message_id: str | None = None
    delivered_at: datetime | None = None
    error: str | None = None
    transcript: str | None = None


class EscalationOutput(BaseModel):
    paged: bool
    page_id: str | None = None
    reason: Literal["emergency", "no_urgent_slot", "handoff_human"] | None = None
    status: Literal["open", "acknowledged", "unacknowledged", "queued", "failed"] = "open"
    attempts: list[dict] = []          # [{contact_id, name, method, sent_at}]
    clinician_id: str | None = None
    clinician_name: str | None = None
    specialty: str | None = None
    page_method: str | None = None
    acknowledged_at: datetime | None = None
    acknowledgment_seconds: int | None = None
    voice_bridge: dict | None = None
    summary_sent: bool = False
    sla_target_seconds: int = 30
    sla_met: bool | None = None
    error: str | None = None


# --------------------------------------------------------------------------- #
# Session state (shared by every agent)
# --------------------------------------------------------------------------- #
class SessionState(BaseModel):
    # Identity & session
    session_id: str
    channel: Channel
    started_at: datetime = Field(default_factory=_utcnow)
    patient: PatientRef = Field(default_factory=PatientRef)

    # Conversation
    messages: list[Message] = []

    # Working memory (each agent reads/writes its own slice)
    triage: TriageOutput | None = None
    history: HistoryOutput | None = None
    scheduling: SchedulingOutput | None = None
    communication: CommunicationOutput | None = None
    escalation: EscalationOutput | None = None
    clinical_review: dict | None = None  # {"outcome", "note", "by", "at"} once a clinician has reviewed triage

    # Routing control
    current_step: Step = "intake"
    next_agent: str | None = None
    end_session: bool = False
    pending_question: Literal["phone", "otp", "consent", "triage", "slot", "reminder"] | None = None  # awaiting the user
    otp: dict | None = None           # {"hash", "expires_at"} while a chat phone is being verified
    retries: dict[str, int] = {}         # re-asks per question, e.g. {"consent": 1}
    end_reason: str | None = None

    # Observability
    trace: list[dict] = []               # append-only agent decisions


# --------------------------------------------------------------------------- #
# Channel input
# --------------------------------------------------------------------------- #
class PatientMessage(BaseModel):
    session_id: str
    channel: Channel
    phone: str | None = None
    text: str
    language: Language = "ar-EG"
    audio_transcript: str | None = None
