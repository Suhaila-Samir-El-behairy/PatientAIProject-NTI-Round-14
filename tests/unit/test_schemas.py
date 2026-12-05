import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from apps.agents.shared.schemas import SessionState, TriageOutput, score_to_band
from apps.api.main import app


def _triage(**overrides) -> TriageOutput:
    data = dict(
        risk_score=0.3,
        band="yellow",
        next_action="schedule_routine",
        explanation_ar="...",
        explanation_en="...",
        cited_chunks=["KB-001"],
    )
    data.update(overrides)
    return TriageOutput(**data)


@pytest.mark.parametrize(
    ("score", "band"),
    [(0.0, "green"), (0.20, "green"), (0.205, "yellow"), (0.50, "yellow"),
     (0.51, "orange"), (0.80, "orange"), (0.81, "red"), (1.0, "red")],
)
def test_score_to_band(score, band):
    assert score_to_band(score) == band


def test_score_out_of_range():
    with pytest.raises(ValueError):
        score_to_band(1.5)


def test_red_flag_forces_red_and_emergency():
    t = _triage(red_flags=["chest_pain"], risk_score=0.1, band="green", cited_chunks=[])
    assert t.band == "red"
    assert t.risk_score >= 0.81
    assert t.next_action == "escalate_emergency"
    assert t.requires_clinician_review


def test_band_score_mismatch_rejected():
    with pytest.raises(ValidationError):
        _triage(risk_score=0.9, band="green")


def test_no_citations_forces_need_more_info():
    t = _triage(cited_chunks=[])
    assert t.confidence == 0.0
    assert t.next_action == "need_more_info"


def test_handoff_human_kept_without_citations():
    t = _triage(cited_chunks=[], next_action="handoff_human")
    assert t.next_action == "handoff_human"


def test_orange_requires_clinician_review():
    t = _triage(risk_score=0.6, band="orange", next_action="schedule_urgent")
    assert t.requires_clinician_review


def test_session_state_defaults():
    s = SessionState(session_id="s1", channel="chat")
    assert s.current_step == "intake"
    assert s.patient.consent_granted is False
    assert s.started_at.tzinfo is not None


def test_health():
    assert TestClient(app).get("/health").json() == {"status": "ok"}
