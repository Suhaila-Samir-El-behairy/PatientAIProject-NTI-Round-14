import pytest

from apps.agents.shared import prompts
from apps.agents.shared.output_guardrail import check_citations, check_text
from apps.agents.shared.schemas import PatientRef, SessionState, TriageOutput


@pytest.mark.parametrize("text", [
    "You probably have the flu.",
    "Sounds like a heart attack, go now",
    "It's likely an infection.",
    "عندك التهاب في الزور",
    "ده غالبا نزلة معوية",
    "التشخيص: جلطة",
])
def test_blocks_diagnosis(text):
    assert not check_text(text).ok


@pytest.mark.parametrize("text", [
    "This is not a diagnosis.",
    "ده مش تشخيص.",
    "الأعراض اللي عندك ينفع تتعامل معاها في البيت دلوقتي.",
    "Do you have a fever?",
    "If you have chest pain, call 123.",   # phrase without a disease term in the sentence
])
def test_allows_safe_text(text):
    assert check_text(text).ok


def test_every_template_with_every_kb_advice_passes(kb):
    """No false positives on anything the system itself can say."""
    for chunk in kb["chunks"]:
        for action, langs in prompts.ACTION_TEMPLATES.items():
            for lang, tpl in langs.items():
                text = tpl.format(advice=chunk[f"advice_{lang}"], question="?")
                assert check_text(text).ok, (chunk["chunk_id"], action, lang, check_text(text).reasons)
    for key, langs in prompts.ORCHESTRATOR_MESSAGES.items():
        for lang, tpl in langs.items():
            text = tpl.format(name="", phone="", minutes=15, hospital="H", options="1. x", doctor="d",
                              specialty="s", when="w", location="l", appointment_id="A1", masked="010*****001", hours="24")
            assert check_text(text).ok, (key, lang)


def test_citation_rule():
    t = TriageOutput(risk_score=0.1, band="green", next_action="self_care", explanation_ar=".",
                     explanation_en=".", cited_chunks=["KB-004"])
    assert check_citations(t).ok
    t.cited_chunks = []   # bypass validator, as a buggy future agent might
    assert not check_citations(t).ok
    assert check_citations(None).ok


async def test_orchestrator_replaces_blocked_message(make_orchestrator, monkeypatch):
    from apps.agents.shared.schemas import Symptom, SymptomSet
    bad = {"en": "You probably have the flu. {advice}", "ar": "عندك انفلونزا. {advice}"}
    monkeypatch.setitem(prompts.ACTION_TEMPLATES, "self_care", bad)
    orch = make_orchestrator(SymptomSet(symptoms=[Symptom(name="runny_nose", severity=2, duration_hours=24)]))
    state = SessionState(session_id="g", channel="chat",
                         patient=PatientRef(phone="01200000003", language="en"))
    state, replies = await orch.handle(state, "runny nose")
    assert not any("flu" in m.content for m in replies)
    assert any("I can't give a diagnosis" in m.content for m in replies)
    blocked = [t for t in state.trace if t.get("agent") == "output_guardrail"]
    assert blocked and blocked[0]["from_agent"] == "triage"
