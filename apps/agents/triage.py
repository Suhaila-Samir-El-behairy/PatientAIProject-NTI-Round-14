"""Triage Agent (docs section 5.2.1, contract 3).

Pipeline for one turn:
  1. Deterministic red-flag scan of everything the patient said. A hit
     escalates immediately, without waiting for the LLM or RAG.
  2. LLM extracts a structured ``SymptomSet`` (no score, no diagnosis).
  3. Each symptom is matched to its protocol chunk (RAG), giving its weight.
  4. ``score_risk`` computes the score deterministically, and the band follows.
  5. Patient-facing text comes from bilingual templates + KB advice.
``TriageOutput``'s validator then enforces the safety rules a second time.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from apps.agents.base import Agent
from apps.agents.shared import prompts
from apps.agents.shared.config import get_settings
from apps.agents.shared.guardrails import RedFlagDetector, get_detector
from apps.agents.shared.medication import medication_text
from apps.agents.shared.schemas import (
    Band,
    Chunk,
    HistoryOutput,
    Message,
    NextAction,
    SessionState,
    Symptom,
    SymptomSet,
    TriageOutput,
    score_to_band,
)
from apps.agents.shared.scoring import rule_red_flags, score_risk
from apps.rag.retriever import GENERAL_CHUNK_ID, ProtocolRetriever

Extractor = Callable[[list[Message]], Awaitable[SymptomSet]]

BAND_TO_ACTION: dict[Band, NextAction] = {
    "green": "self_care",
    "yellow": "schedule_routine",
    "orange": "schedule_urgent",
    "red": "escalate_emergency",
}
UNCLEAR_DEFAULT_SCORE = 0.35   # cautious yellow for refused / unclear presentations
# Degraded mode (keyword extractor instead of the LLM): severity is guessed, so no
# self-care-only answers: green -> yellow (a routine visit). Raising yellow -> orange as
# well was measured to send half of all patients to same-day slots (docs/evaluation-report.md).
CAUTIOUS_FLOOR = {"green": 0.21}


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


class LLMSymptomExtractor:
    """Default extractor: Gemini with structured output into ``SymptomSet``."""

    def __init__(self, symptom_ids: list[str], red_flag_ids: list[str]):
        from langchain_core.prompts import ChatPromptTemplate

        from apps.agents.shared.llm import get_structured_llm

        prompt = ChatPromptTemplate.from_messages([
            ("system", prompts.SYMPTOM_EXTRACTION_SYSTEM),
            ("user", prompts.SYMPTOM_EXTRACTION_USER),
        ]).partial(symptom_ids=", ".join(symptom_ids + ["unclear"]),
                   red_flag_ids=", ".join(red_flag_ids))
        self._chain = prompt | get_structured_llm(SymptomSet)

    async def __call__(self, messages: list[Message]) -> SymptomSet:
        conversation = "\n".join(f"{m.role}: {m.content}" for m in messages if m.role in ("user", "assistant"))
        return await self._chain.ainvoke({"conversation": conversation})


class TriageAgent(Agent):
    name = "triage"
    description = "Collects symptoms, computes a deterministic risk score and band, decides next action."
    tools = ["retrieve_protocol", "extract_symptoms", "score_risk", "map_score_to_band",
             "generate_explanation", "flag_red_flag"]
    memory_scopes = ["patient_history:read", "clinical_protocols:read"]

    def __init__(self, retriever: ProtocolRetriever, extractor: Extractor | None = None,
                 detector: RedFlagDetector | None = None, max_clarify_loops: int | None = None):
        self.retriever = retriever
        self.detector = detector or get_detector()
        self.max_clarify_loops = (max_clarify_loops if max_clarify_loops is not None
                                  else get_settings().triage_max_clarify_loops)
        self._extractor = extractor

    @property
    def extractor(self) -> Extractor:
        if self._extractor is None:   # built lazily so tests never need an API key
            s = get_settings()
            mode = s.symptom_extractor
            if mode == "auto":
                mode = "llm+fallback" if s.google_api_key else "keyword"
            if mode == "keyword":
                from apps.agents.keyword_extractor import KeywordSymptomExtractor
                self._extractor = KeywordSymptomExtractor()
            else:
                symptom_ids = sorted({
                    m["symptom"] for m in self.retriever.collection.get(
                        where={"kind": "symptom"}, include=["metadatas"])["metadatas"]
                })
                llm = LLMSymptomExtractor(symptom_ids, self.detector.red_flag_ids)
                if mode == "llm":
                    self._extractor = llm
                else:
                    from apps.agents.keyword_extractor import FallbackExtractor, KeywordSymptomExtractor
                    self._extractor = FallbackExtractor(llm, KeywordSymptomExtractor())
        return self._extractor

    @property
    def extractor_name(self) -> str:
        ext = self._extractor
        return getattr(ext, "last_used", None) or {
            "KeywordSymptomExtractor": "keyword", "LLMSymptomExtractor": "llm"}.get(
            type(ext).__name__, type(ext).__name__)

    # ------------------------------------------------------------------ #
    async def run(self, state: SessionState) -> SessionState:
        text = "\n".join(m.content for m in state.messages if m.role == "user")
        if self.detector.scan(text).is_emergency:
            extracted = SymptomSet()          # never wait for the LLM in an emergency
        else:
            extracted = await self.extractor(state.messages)

        loops = sum(1 for t in state.trace
                    if t.get("agent") == self.name and t.get("next_action") == "need_more_info")
        out = self.assess(text, extracted, state.history, loops=loops,
                          cautious=self.extractor_name == "keyword")

        state.triage = out
        state.current_step = "triage"
        state.trace.append({
            "agent": self.name, "ts": datetime.now(UTC).isoformat(),
            "next_action": out.next_action, "band": out.band, "risk_score": out.risk_score,
            "red_flags": out.red_flags, "cited_chunks": out.cited_chunks,
            # what was understood (structured, no message text), for the clinician review queue
            "symptoms": [s.model_dump(include={"name", "severity", "duration_hours"}) for s in extracted.symptoms],
            "age": extracted.age, "pregnant": extracted.pregnant,
            "extractor": None if extracted == SymptomSet() and out.red_flags else self.extractor_name,
            "reason": out.reasoning_trace,
        })
        if out.next_action == "need_more_info":
            lang_text = out.explanation_en if state.patient.language == "en" else out.explanation_ar
            state.messages.append(Message(role="assistant", content=lang_text, agent=self.name))
        return state

    # ------------------------------------------------------------------ #
    def assess(self, text: str, extracted: SymptomSet,
               profile: HistoryOutput | None = None, loops: int = 0, cautious: bool = False) -> TriageOutput:
        """Pure, deterministic given ``extracted``: the unit-testable core of triage."""
        guard = self.detector.scan(text)

        # 1. Hard override: red flags -------------------------------------
        red_flags = _unique(guard.red_flags + [f for f in extracted.red_flags
                                               if f in self.detector.red_flag_ids]
                            + rule_red_flags({s.name for s in extracted.symptoms}, extracted.age_months))
        if red_flags:
            chunks = [c for c in (self.retriever.get_by_symptom(f) for f in red_flags) if c]
            return self._build(
                score=1.0, action="escalate_emergency", red_flags=red_flags, chunks=chunks,
                trace=f"red flags {red_flags} (phrases: {guard.matched_phrases})",
                specialty="emergency",
            )

        # 2. Match symptoms to protocols and score --------------------------
        general = self.retriever.get_by_id(GENERAL_CHUNK_ID)
        matched: list[tuple[Symptom, Chunk]] = []
        for s in extracted.symptoms:
            chunk = self.retriever.retrieve_protocol(s.name) if s.name != "unclear" else None
            if chunk is None or chunk.kind != "symptom":
                chunk = general
            if chunk is not None:
                matched.append((s, chunk))

        age = profile.age if profile and profile.age is not None else extracted.age
        conditions = profile.conditions if profile else []
        result = score_risk(matched, age=age, conditions=conditions, pregnant=extracted.pregnant)
        if cautious and matched and result.band in CAUTIOUS_FLOOR:
            bumped = CAUTIOUS_FLOOR[result.band]
            result.factors.append(f"degraded mode: {result.band} -> {score_to_band(bumped)} (keyword extraction)")
            result.score, result.band = bumped, score_to_band(bumped)
        chunks = [c for _, c in sorted(matched, key=lambda m: -m[1].base_weight)]
        trace = "; ".join(result.factors)
        exhausted = loops >= self.max_clarify_loops
        specialty = self._specialty(chunks, age, extracted)

        # 3. Decide next action ---------------------------------------------
        if guard.wants_human or extracted.wants_human:
            return self._build(score=result.score, action="handoff_human", chunks=chunks,
                               trace=f"patient asked for a human; {trace}", specialty=specialty)

        if extracted.refuses_info or (not matched and exhausted):
            score = max(result.score, UNCLEAR_DEFAULT_SCORE)
            action = "schedule_urgent" if score_to_band(score) in ("yellow", "orange") \
                else BAND_TO_ACTION[score_to_band(score)]
            reason = "patient declined details" if extracted.refuses_info \
                else f"no clear symptoms after {loops} clarifying turns"
            return self._build(score=score, action=action, chunks=[general] if general else [],
                               trace=f"{reason}; cautious default", review=True,
                               specialty=self._specialty([], age, extracted))

        if not matched:
            return self._build(score=0.0, action="need_more_info", chunks=[],
                               questions=["symptoms"], trace="no symptoms extracted yet")

        missing = [q for q, needed in (
            ("severity", any(s.severity is None for s, _ in matched)),
            ("onset", any(s.duration_hours is None for s, _ in matched)),
        ) if needed]
        if missing and not exhausted and result.band in ("green", "yellow"):
            # Only delay low-acuity cases to ask more; orange goes straight to booking.
            return self._build(score=result.score, action="need_more_info", chunks=chunks,
                               questions=missing, trace=f"provisional: {trace}", specialty=specialty)

        return self._build(score=result.score, action=BAND_TO_ACTION[result.band],
                           chunks=chunks, trace=trace, specialty=specialty, profile=profile)

    @staticmethod
    def _specialty(chunks: list[Chunk], age: int | None, extracted: SymptomSet) -> str:
        """Which clinic should see the patient: children -> pediatrics, pregnancy + abdomen -> OB/GYN."""
        names = {s.name for s in extracted.symptoms}
        if age is not None and age < 16:
            return "pediatrics"
        if extracted.pregnant and "abdominal_pain" in names:
            return "obstetrics_gynecology"
        return (chunks[0].specialty if chunks and chunks[0].specialty else None) or "general_practice"

    # ------------------------------------------------------------------ #
    @staticmethod
    def _build(*, score: float, action: NextAction, chunks: list[Chunk], trace: str,
               red_flags: list[str] | None = None, questions: list[str] | None = None,
               review: bool = False, specialty: str | None = None,
               profile: HistoryOutput | None = None) -> TriageOutput:
        band = "red" if red_flags else score_to_band(score)
        primary = chunks[0] if chunks else None
        texts = {}
        withheld = None
        for lang in ("en", "ar"):
            if action == "need_more_info":
                body = " ".join(prompts.CLARIFYING_QUESTIONS[q][lang] for q in questions or ["symptoms"])
            else:
                advice = getattr(primary, f"advice_{lang}", "") if primary else ""
                if action in ("self_care", "schedule_routine", "schedule_urgent"):
                    med, withheld = medication_text(primary, profile, lang)
                    advice = f"{advice} {med}".strip()
                if action == "escalate_emergency" and not advice:
                    advice = prompts.EMERGENCY_FALLBACK[lang]
                body = prompts.ACTION_TEMPLATES[action][lang].format(advice=advice).strip()
                if action not in ("escalate_emergency", "handoff_human"):
                    body = f"{body} {prompts.DISCLAIMER[lang]}"
            texts[lang] = " ".join(body.split())

        return TriageOutput(
            risk_score=score, band=band, red_flags=red_flags or [], next_action=action,
            explanation_en=texts["en"], explanation_ar=texts["ar"],
            asked_questions=questions or [],
            cited_chunks=_unique([c.chunk_id for c in chunks]),
            requires_clinician_review=review,
            reasoning_trace=f"{trace}; medicine suggestion withheld ({withheld})" if withheld else trace,
            suggested_specialty=specialty,
        )
