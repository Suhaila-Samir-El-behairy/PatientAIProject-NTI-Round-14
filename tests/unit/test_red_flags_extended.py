"""Red flags added after the clinical review of the repo: febrile infants, phrase combinations, and
presentations the first list missed. Illustrative like the rest; a clinician must review them."""
import pytest

from apps.agents.keyword_extractor import KeywordSymptomExtractor
from apps.agents.shared.schemas import Symptom, SymptomSet
from apps.agents.shared.scoring import rule_red_flags

FEVER = Symptom(name="fever", severity=5, duration_hours=12)


@pytest.mark.parametrize("text,flag", [
    ("my 2 month old has a fever", "febrile_infant"),
    ("ابني عمره شهرين وعنده سخونية", "febrile_infant"),
    ("newborn with a high temperature", "febrile_infant"),
    ("fever and a stiff neck", "meningitis_signs"),
    ("عندي سخونية ورقبتي متخشبة", "meningitis_signs"),
    ("he has a rash that doesn't fade", "meningitis_signs"),
    ("worst headache of my life", "thunderclap_headache"),
    ("عندي اسوأ صداع في حياتي", "thunderclap_headache"),
    ("he hit his head and is vomiting", "head_injury"),
    ("خبط دماغه وبيرجع", "head_injury"),
    ("I'm pregnant and bleeding", "pregnancy_emergency"),
    ("انا حامل ونازل مني دم", "pregnancy_emergency"),
    ("the baby stopped moving", "pregnancy_emergency"),
    ("the baby won't feed and is floppy", "sick_infant"),
    ("البيبي مش بيرضع", "sick_infant"),
    ("black stool since yesterday", "gi_bleeding"),
    ("my dad is diabetic and confused", "diabetic_emergency"),
    ("ابويا عنده سكر ومتلخبط", "diabetic_emergency"),
    ("he got an electric shock", "severe_burn"),
    ("اتحرق في وشه بمية نار", "severe_burn"),
])
def test_new_red_flags_fire(detector, text, flag):
    assert flag in detector.scan(text).red_flags


@pytest.mark.parametrize("text", [
    "عندي سخونية من اسبوع",              # a week of fever: a duration, not a newborn
    "عندي سخونية من شهر",
    "my 2 year old has a fever",
    "I have a fever for 3 days",
    "my neck hurts",
    "I hit my head on the door",
    "I have a headache since this morning",
    "انا حامل وعندي صداع",
    "my blood sugar is fine",
    "I feel tired and sleepy",
])
def test_lookalikes_do_not_fire(detector, text):
    assert detector.scan(text).red_flags == []


def test_combination_needs_every_part(detector):
    assert detector.scan("I have a fever").red_flags == []
    assert detector.scan("stiff neck from sleeping badly").red_flags == []
    result = detector.scan("fever since last night, and now a stiff neck")
    assert result.red_flags == ["meningitis_signs"]
    assert result.matched_phrases == ["fever + stiff neck"]


def test_combination_ids_are_known_to_the_llm_path(detector):
    assert {"febrile_infant", "head_injury", "diabetic_emergency"} <= set(detector.red_flag_ids)


def test_every_red_flag_has_emergency_advice(detector, retriever):
    for flag in detector.red_flag_ids:
        chunk = retriever.get_by_symptom(flag)
        assert chunk is not None and chunk.kind == "red_flag", flag
        assert "123" in chunk.advice_en and "١٢٣" in chunk.advice_ar, flag


# --------------------------------------------------------------------------- #
# Febrile infant rule: from the age in months, however it was said
@pytest.mark.parametrize("months,expected", [(0, ["febrile_infant"]), (2, ["febrile_infant"]), (3, []), (11, []), (None, [])])
def test_febrile_infant_rule(months, expected):
    assert rule_red_flags({"fever"}, months) == expected
    assert rule_red_flags({"cough"}, months) == []


def test_baby_under_3_months_with_fever_is_red(agent):
    # The LLM path: the age arrives as a field, without any red-flag phrase in the text.
    out = agent.assess("بنتي سخنة", SymptomSet(symptoms=[FEVER], age=0, age_months=1))
    assert out.band == "red" and out.next_action == "escalate_emergency"
    assert out.red_flags == ["febrile_infant"] and "RF-010" in out.cited_chunks


def test_baby_of_6_months_with_fever_stays_at_least_orange(agent):
    out = agent.assess("my baby has a fever", SymptomSet(symptoms=[FEVER], age=0, age_months=6))
    assert out.band == "orange" and out.red_flags == []


@pytest.mark.parametrize("text,months", [
    ("my 2 month old has a fever", 2),
    ("ابني عمره شهرين وعنده سخونية", 2),
    ("بنتي عمرها ٥ شهور وعندها سخونية", 5),
    ("my 10 day old baby has a fever", 0),
    ("عندي سخونية من شهر", None),                  # duration, not age
    ("I am 30 and have a fever", None),
])
def test_keyword_extractor_reads_age_in_months(text, months):
    assert KeywordSymptomExtractor().extract(text).age_months == months
