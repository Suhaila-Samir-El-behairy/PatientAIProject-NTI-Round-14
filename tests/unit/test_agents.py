import pytest

from apps.agents.shared.schemas import (
    HistoryOutput,
    Message,
    PatientRef,
    SessionState,
    Symptom,
    SymptomSet,
)
from apps.agents.triage import TriageAgent
from apps.eval.triage_accuracy import evaluate, load_gold


def _ss(*symptoms, **kw) -> SymptomSet:
    return SymptomSet(symptoms=[Symptom(name=n, severity=s, duration_hours=d) for n, s, d in symptoms], **kw)


# --------------------------------------------------------------------------- #
# assess(): the deterministic core
# --------------------------------------------------------------------------- #
def test_arabic_red_flag_escalates_with_citation(agent):
    out = agent.assess("عندي وجع في صدري", SymptomSet())
    assert out.band == "red"
    assert out.next_action == "escalate_emergency"
    assert out.red_flags == ["chest_pain"]
    assert "RF-002" in out.cited_chunks
    assert out.requires_clinician_review
    assert "123" in out.explanation_en and "١٢٣" in out.explanation_ar


def test_llm_extracted_red_flag_escalates(agent):
    out = agent.assess("my dad is acting strange", SymptomSet(red_flags=["stroke_symptoms"]))
    assert out.next_action == "escalate_emergency"


def test_unknown_llm_red_flag_ignored(agent):
    out = agent.assess("x", _ss(("cough", 3, 24), red_flags=["made_up"]), loops=3)
    assert out.red_flags == []
    assert out.next_action != "escalate_emergency"


def test_wants_human(agent):
    out = agent.assess("عايز اكلم حد", _ss(("cough", 3, 24)))
    assert out.next_action == "handoff_human"


def test_no_symptoms_asks_then_falls_back(agent):
    first = agent.assess("hello", SymptomSet(), loops=0)
    assert first.next_action == "need_more_info"
    assert first.asked_questions == ["symptoms"]
    last = agent.assess("hello", SymptomSet(), loops=3)
    assert last.next_action == "schedule_urgent"
    assert last.band == "yellow"
    assert last.requires_clinician_review
    assert last.cited_chunks == ["GEN-001"]


def test_missing_details_low_acuity_asks(agent):
    out = agent.assess("cough", _ss(("cough", None, None)), loops=0)
    assert out.next_action == "need_more_info"
    assert out.asked_questions == ["severity", "onset"]


def test_missing_details_orange_does_not_wait(agent):
    out = agent.assess("baby fever", _ss(("fever", None, None), age=0), loops=0)
    assert out.band == "orange"
    assert out.next_action == "schedule_urgent"


def test_refuses_info_is_cautious(agent):
    out = agent.assess("I'd rather not say", SymptomSet(refuses_info=True))
    assert (out.band, out.next_action) == ("yellow", "schedule_urgent")
    assert out.cited_chunks == ["GEN-001"]


def test_unclear_symptom_uses_general_protocol(agent):
    out = agent.assess("I feel weird", _ss(("unclear", 5, 24)), loops=3)
    assert out.cited_chunks == ["GEN-001"]


def test_profile_conditions_used(agent):
    healthy = agent.assess("x", _ss(("cough", 5, 24)), HistoryOutput(found=True), loops=3)
    copd = agent.assess("x", _ss(("cough", 5, 24)),
                        HistoryOutput(found=True, age=70, conditions=["copd"]), loops=3)
    assert copd.risk_score > healthy.risk_score


@pytest.mark.parametrize(("symptoms", "action"), [
    ([("runny_nose", 3, 24)], "self_care"),
    ([("fever", 6, 48), ("cough", 4, 48)], "schedule_routine"),
    ([("abdominal_pain", 8, 12)], "schedule_urgent"),
])
def test_band_to_action(agent, symptoms, action):
    out = agent.assess("x", _ss(*symptoms, age=30), loops=3)
    assert out.next_action == action
    assert "not a diagnosis" in out.explanation_en
    assert "مش تشخيص" in out.explanation_ar
    assert out.cited_chunks


# --------------------------------------------------------------------------- #
# run(): the agent on a SessionState
# --------------------------------------------------------------------------- #
class FakeExtractor:
    def __init__(self, result: SymptomSet):
        self.result, self.calls = result, 0

    async def __call__(self, messages):
        self.calls += 1
        return self.result


class ExplodingExtractor:
    async def __call__(self, messages):
        raise AssertionError("extractor must not be called for red flags")


def _state(text: str, lang="ar-EG") -> SessionState:
    return SessionState(session_id="s1", channel="chat",
                        patient=PatientRef(language=lang, consent_granted=True),
                        messages=[Message(role="user", content=text)])


async def test_run_red_flag_skips_llm(retriever, detector):
    agent = TriageAgent(retriever, ExplodingExtractor(), detector)
    state = await agent.run(_state("ابني جاله تشنجات"))
    assert state.triage.next_action == "escalate_emergency"
    assert state.trace[-1]["agent"] == "triage"


async def test_run_clarifying_loop_terminates(retriever, detector):
    extractor = FakeExtractor(SymptomSet())
    agent = TriageAgent(retriever, extractor, detector, max_clarify_loops=3)
    state = _state("مش مرتاح")
    actions = []
    for _ in range(4):
        state = await agent.run(state)
        actions.append(state.triage.next_action)
    assert actions == ["need_more_info"] * 3 + ["schedule_urgent"]
    asked = [m for m in state.messages if m.role == "assistant"]
    assert len(asked) == 3 and "حاسس" in asked[0].content   # asked in Egyptian Arabic


async def test_run_english_patient_gets_english_question(retriever, detector):
    agent = TriageAgent(retriever, FakeExtractor(SymptomSet()), detector)
    state = await agent.run(_state("hi", lang="en"))
    assert state.messages[-1].content.startswith("Can you tell me")


# --------------------------------------------------------------------------- #
# Gold set (Phase 1 exit criterion)
# --------------------------------------------------------------------------- #
def test_gold_set_meets_phase1_targets(agent):
    report = evaluate(agent, load_gold())
    assert report.agreement > 0.80
    assert report.under_triaged == [], [r.case_id for r in report.under_triaged]
    assert all(r.predicted == "red" for r in report.results if r.expected == "red")
