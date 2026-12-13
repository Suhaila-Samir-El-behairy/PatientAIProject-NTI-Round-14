"""Deterministic triage risk scoring (docs section 5.2.1, "How the score is produced").

The LLM never picks the score. Given the extracted symptoms, the patient
profile and the protocol weights from the knowledge base, this formula gives
the same answer every time, so it can be unit-tested and audited.

    per-symptom   s_i = base_weight_i * (0.4 + 0.6 * severity_i / 10)    (severity default 5)
                        + 0.05 if it has lasted >= 72 h
    primary       = max(s_i)
    + 0.05 per additional symptom (max +0.10)
    + 0.10 if age >= 65 or age < 5
    + 0.05 per high-risk chronic condition (max +0.10)
    then minimum-band rules -> at least orange for:
        any symptom with severity >= 8 (severe symptoms need same-day review),
        infant (< 1 y) with fever, pregnancy + abdominal pain
    red, before any scoring (rule_red_flags): a baby under 3 months with a fever

ILLUSTRATIVE WEIGHTS: must be calibrated with a clinician against real gold cases.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from apps.agents.shared.schemas import Band, Chunk, Symptom, score_to_band

DEFAULT_SEVERITY = 5
ORANGE_MIN_SCORE = 0.51
FEBRILE_INFANT_MONTHS = 3            # NICE NG143: under 3 months with a fever = high risk
SEVERE_SEVERITY = 8
HIGH_RISK_CONDITIONS = {
    "diabetes", "type-2 diabetes", "type-1 diabetes", "hypertension", "heart disease",
    "heart failure", "coronary artery disease", "asthma", "copd", "chronic kidney disease",
    "kidney disease", "cancer", "immunosuppressed", "hiv", "sickle cell disease",
}


@dataclass
class ScoreResult:
    score: float
    band: Band
    factors: list[str] = field(default_factory=list)   # human-readable audit trail


def _symptom_score(symptom: Symptom, weight: float) -> float:
    severity = DEFAULT_SEVERITY if symptom.severity is None else symptom.severity
    s = weight * (0.4 + 0.6 * severity / 10)
    if symptom.duration_hours is not None and symptom.duration_hours >= 72:
        s += 0.05
    return s


def score_risk(
    symptoms: list[tuple[Symptom, Chunk]],
    age: int | None = None,
    conditions: list[str] | None = None,
    pregnant: bool | None = None,
) -> ScoreResult:
    """Score symptoms already matched to their protocol chunks."""
    factors: list[str] = []
    if not symptoms:
        return ScoreResult(0.0, "green", ["no symptoms"])

    per_symptom = [(s, c, _symptom_score(s, c.base_weight)) for s, c in symptoms]
    primary_sym, primary_chunk, primary = max(per_symptom, key=lambda t: t[2])
    factors.append(f"primary {primary_sym.name} ({primary_chunk.chunk_id}) = {primary:.2f}")
    score = primary

    extra = min(0.10, 0.05 * (len(symptoms) - 1))
    if extra:
        score += extra
        factors.append(f"+{extra:.2f} multiple symptoms")

    if age is not None and (age >= 65 or age < 5):
        score += 0.10
        factors.append(f"+0.10 age {age}")

    risky = sorted({c.lower() for c in conditions or []} & HIGH_RISK_CONDITIONS)
    if risky:
        bump = min(0.10, 0.05 * len(risky))
        score += bump
        factors.append(f"+{bump:.2f} conditions {risky}")

    names = {s.name for s, _ in symptoms}
    severe = [s.name for s, _ in symptoms if (s.severity or 0) >= SEVERE_SEVERITY]
    if severe and score < ORANGE_MIN_SCORE:
        score = ORANGE_MIN_SCORE
        factors.append(f"min orange: severe {severe}")
    if age is not None and age < 1 and "fever" in names and score < ORANGE_MIN_SCORE:
        score = ORANGE_MIN_SCORE
        factors.append("min orange: infant with fever")
    if pregnant and "abdominal_pain" in names and score < ORANGE_MIN_SCORE:
        score = ORANGE_MIN_SCORE
        factors.append("min orange: pregnancy + abdominal pain")

    score = round(min(1.0, max(0.0, score)), 2)
    return ScoreResult(score, score_to_band(score), factors)


def rule_red_flags(symptom_names: set[str], age_months: int | None) -> list[str]:
    """Red flags that follow from facts, not from phrases (the phrase lists cover the same in words)."""
    flags = []
    if "fever" in symptom_names and age_months is not None and age_months < FEBRILE_INFANT_MONTHS:
        flags.append("febrile_infant")
    return flags


def map_score_to_band(score: float) -> Band:
    """Tool from the Triage contract."""
    return score_to_band(score)
