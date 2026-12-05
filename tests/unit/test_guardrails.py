import pytest

from apps.agents.shared.guardrails import flag_red_flag, load_red_flag_config
from apps.agents.shared.text import normalize_text

CONFIG = load_red_flag_config()
ALL_PHRASES = [
    (flag, phrase)
    for flag, langs in CONFIG["red_flags"].items()
    for phrases in langs.values()
    for phrase in phrases
]


@pytest.mark.parametrize(("flag", "phrase"), ALL_PHRASES)
def test_every_red_flag_phrase_triggers(detector, flag, phrase):
    """Exit criterion for Phase 1: 100% of EN + AR red-flag phrases escalate."""
    result = detector.scan(f"please help, {phrase} since an hour")
    assert flag in result.red_flags
    assert result.is_emergency


@pytest.mark.parametrize(("text", "flag"), [
    ("أغمى عليه فجأة", "unconscious"),          # hamza + alef maqsura
    ("وجع فى صدرى", "chest_pain"),              # ى instead of ي
    ("مِش قَادِر أتنفّس", "breathing_difficulty"),  # diacritics
    ("عايـــز اموت", "suicidal"),               # tatweel
    ("I CAN'T BREATHE", "breathing_difficulty"),
    ("I can’t breathe", "breathing_difficulty"),   # curly apostrophe
])
def test_normalization_variants(detector, text, flag):
    assert flag in detector.scan(text).red_flags


@pytest.mark.parametrize("text", [
    "عندي برد ورشح",
    "I have a cough and a sore throat",
    "my back hurts after the gym",
    "عايز احجز ميعاد مع دكتور عيون",
    "humanitarian aid question",
])
def test_benign_text_has_no_red_flags(detector, text):
    result = detector.scan(text)
    assert result.red_flags == []
    assert not result.wants_human


@pytest.mark.parametrize("text", ["I want to talk to a human", "عايز اكلم حد لو سمحت",
                                  "can I speak to a real person?"])
def test_handoff_detected(detector, text):
    result = detector.scan(text)
    assert result.wants_human
    assert not result.is_emergency


def test_flag_red_flag_tool():
    assert flag_red_flag("chest pain and sweating") == ["chest_pain"]


def test_every_red_flag_has_kb_chunk(kb):
    rf_symptoms = {c["symptom"] for c in kb["chunks"] if c["kind"] == "red_flag"}
    assert set(CONFIG["red_flags"]) <= rf_symptoms


def test_normalize_text():
    assert normalize_text("  أَهلاً   بِك  ") == "اهلا بك"
