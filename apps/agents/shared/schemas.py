"""All Pydantic models for agents, state, and I/O contracts.

Source of truth: docs/technical-framework.md section 5.2.1. Keep both in sync.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator

Channel = Literal["voice", "chat", "sms"]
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
    "self_care", "schedule", "escalate", "confirm", "followup", "refuse", "end",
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
    return datetime.now(timezone.utc)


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
    agent: Optional[str] = None          # which agent produced it
    tool_call_id: Optional[str] = None


class PatientRef(BaseModel):
    patient_id: Optional[str] = None     # null for new patients
    phone: Optional[str] = None
    name: Optional[str] = None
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
    severity: Optional[int] = Field(default=None, ge=0, le=10,
                                    description="Patient-reported severity 0-10, null if not stated")
    duration_hours: Optional[float] = Field(default=None, ge=0,
                                            description="How long it has lasted, null if not stated")


class SymptomSet(BaseModel):
    """What the LLM extracts from the dialogue. It never contains a score."""
    chief_complaint: str = ""
    symptoms: list[Symptom] = []
    age: Optional[int] = Field(default=None, ge=0, le=120,
                               description="Age if stated in the conversation")
    pregnant: Optional[bool] = None
    red_flags: list[str] = Field(default=[], description="Red-flag ids described indirectly")
    refuses_info: bool = False
    wants_human: bool = False


class Chunk(BaseModel):
    """A retrieved knowledge-base chunk."""
    chunk_id: str
    text: str
    kind: Literal["symptom", "red_flag", "general"] = "symptom"
    symptom: Optional[str] = None
    base_weight: float = 0.0
    specialty: Optional[str] = None
    advice_en: str = ""
    advice_ar: str = ""
    source: str = ""
    score: Optional[float] = None        # similarity, when retrieved by search


# --------------------------------------------------------------------------- #
# Agent outputs
# --------------------------------------------------------------------------- #
class HistoryOutput(BaseModel):
    found: bool
    patient_id: Optional[str] = None
    name: Optional[str] = None
    age: Optional[int] = None
    sex: Optional[Literal["M", "F"]] = None
    language: Language = "ar-EG"
    conditions: list[str] = []
    allergies: list[str] = []
    medications: list[str] = []
    prior_visits: int = 0
    last_visit_date: Optional[datetime] = None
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
    suggested_specialty: Optional[str] = None   # used by Scheduling (from the primary protocol)

    @model_validator(mode="after")
    def _enforce_safety_rules(self) -> "TriageOutput":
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
    appointment_id: Optional[str] = None
    doctor_id: Optional[str] = None
    doctor_name: Optional[str] = None
    specialty: Optional[str] = None
    slot_start: Optional[datetime] = None
    slot_end: Optional[datetime] = None
    location: Optional[str] = None
    proposed_slots: list[dict] = []
    confidence: float = 1.0
    reasoning: str = ""


class CommunicationOutput(BaseModel):
    delivered: bool
    channel: Channel
    message_id: Optional[str] = None
    delivered_at: Optional[datetime] = None
    error: Optional[str] = None
    transcript: Optional[str] = None


class EscalationOutput(BaseModel):
    paged: bool
    page_id: Optional[str] = None
    reason: Optional[Literal["emergency", "no_urgent_slot", "handoff_human"]] = None
    status: Literal["open", "acknowledged", "unacknowledged", "queued", "failed"] = "open"
    attempts: list[dict] = []          # [{contact_id, name, method, sent_at}]
    clinician_id: Optional[str] = None
    clinician_name: Optional[str] = None
    specialty: Optional[str] = None
    page_method: Optional[str] = None
    acknowledged_at: Optional[datetime] = None
    acknowledgment_seconds: Optional[int] = None
    voice_bridge: Optional[dict] = None
    summary_sent: bool = False
    sla_target_seconds: int = 30
    sla_met: Optional[bool] = None
    error: Optional[str] = None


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
    triage: Optional[TriageOutput] = None
    history: Optional[HistoryOutput] = None
    scheduling: Optional[SchedulingOutput] = None
    communication: Optional[CommunicationOutput] = None
    escalation: Optional[EscalationOutput] = None

    # Routing control
    current_step: Step = "intake"
    next_agent: Optional[str] = None
    end_session: bool = False
    pending_question: Optional[Literal["phone", "otp", "consent", "triage", "slot"]] = None  # awaiting the user
    otp: Optional[dict] = None           # {"hash", "expires_at"} while a chat phone is being verified
    retries: dict[str, int] = {}         # re-asks per question, e.g. {"consent": 1}
    end_reason: Optional[str] = None

    # Observability
    trace: list[dict] = []               # append-only agent decisions


# --------------------------------------------------------------------------- #
# Channel input
# --------------------------------------------------------------------------- #
class PatientMessage(BaseModel):
    session_id: str
    channel: Channel
    phone: Optional[str] = None
    text: str
    language: Language = "ar-EG"
    audio_transcript: Optional[str] = None
