"""Medicine suggestions in triage advice are checked against the patient's record."""
import json

import pytest

from apps.agents.shared.medication import ASK_FIRST, NO_RECORD_CAUTION, withheld_reason
from apps.agents.shared.schemas import HistoryOutput, Symptom, SymptomSet

FEVER = SymptomSet(symptoms=[Symptom(name="fever", severity=3, duration_hours=24)], age=30)
SENTENCE = "Paracetamol as directed on the pack"


def record(**kw) -> HistoryOutput:
    return HistoryOutput(found=True, patient_id="P0099", **kw)


def advice(agent, profile, text="I have a mild fever since yesterday"):
    return agent.assess(text, FEVER, profile)


def test_safe_record_gets_the_suggestion(agent):
    out = advice(agent, record(allergies=["penicillin"], conditions=["asthma"]))
    assert SENTENCE in out.explanation_en and "باراسيتامول" in out.explanation_ar
    assert NO_RECORD_CAUTION["en"] not in out.explanation_en


@pytest.mark.parametrize("profile,reason", [
    (record(allergies=["Paracetamol"]), "allergy"),
    (record(allergies=["حساسية من البنادول"]), "allergy"),
    (record(conditions=["fatty liver disease"]), "condition"),
    (record(medications=["Panadol 500mg"]), "already taking"),
])
def test_unsafe_record_withholds_it(agent, profile, reason):
    out = advice(agent, profile)
    assert SENTENCE not in out.explanation_en
    assert ASK_FIRST["en"] in out.explanation_en and ASK_FIRST["ar"] in out.explanation_ar
    assert f"medicine suggestion withheld ({reason})" in out.reasoning_trace


def test_no_record_adds_a_caution(agent):
    out = advice(agent, None)
    assert SENTENCE in out.explanation_en and NO_RECORD_CAUTION["en"] in out.explanation_en
    assert NO_RECORD_CAUTION["ar"] in out.explanation_ar


def test_emergency_never_suggests_medicine(agent):
    out = agent.assess("I have a fever and a stiff neck", FEVER, record())
    assert out.band == "red" and SENTENCE not in out.explanation_en


def test_unknown_medicine_is_never_suggested():
    assert withheld_reason("ibuprofen", record()) == "no safety rule for this medicine"
    assert withheld_reason("paracetamol", record()) is None
    assert withheld_reason("paracetamol", None) is None


def test_protocol_advice_no_longer_names_medicines_inline():
    kb = json.load(open("data/knowledge/triage_protocols.json", encoding="utf-8"))["chunks"]
    rules = json.load(open("data/knowledge/medication_safety.json", encoding="utf-8"))
    for c in kb:
        for lang in ("en", "ar"):
            text = c.get(f"advice_{lang}", "").lower()
            assert not any(w in text for w in ("paracetamol", "pain relief", "باراسيتامول", "مسكن")), c["chunk_id"]
        if c.get("medication"):
            assert c["medication"] in rules and c["medication_en"] and c["medication_ar"], c["chunk_id"]
