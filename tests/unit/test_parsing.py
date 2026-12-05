import pytest

from apps.agents.shared.parsing import detect_language, parse_consent, parse_phone


@pytest.mark.parametrize(("text", "phone"), [
    ("01012345678", "01012345678"),
    ("رقمي ٠١١٢٣٤٥٦٧٨٩", "01123456789"),          # Arabic-Indic digits
    ("+20 122 345 6789", "01223456789"),
    ("0020-155-123-4567", "01551234567"),
    ("my number is 015 5123 4567 thanks", "01551234567"),
])
def test_parse_phone(text, phone):
    assert parse_phone(text) == phone


@pytest.mark.parametrize("text", ["0123", "01312345678", "hello", "02 2345 6789"])
def test_parse_phone_invalid(text):
    assert parse_phone(text) is None


@pytest.mark.parametrize(("text", "answer"), [
    ("ايوه", "yes"), ("أيوة موافق", "yes"), ("اه", "yes"), ("Yes", "yes"), ("ok sure", "yes"),
    ("لأ", "no"), ("لا", "no"), ("مش موافق", "no"), ("no thanks", "no"), ("I don't agree", "no"),
    ("ايه؟", "unclear"),          # Egyptian "what?", not yes
    ("لازم اسأل جوزي", "unclear"),  # contains "لا" inside a word
    ("what does that mean", "unclear"),
])
def test_parse_consent(text, answer):
    assert parse_consent(text) == answer


@pytest.mark.parametrize(("text", "lang"), [
    ("عندي سخونية", "ar-EG"), ("I have a fever", "en"), ("عندي fever من امبارح", "ar-EG"), ("123", "ar-EG"),
])
def test_detect_language(text, lang):
    assert detect_language(text) == lang


# Phase 5: Franco-Arabic (Arabizi) is Egyptian Arabic, reply in Arabic
import pytest as _pytest  # noqa: E402

from apps.agents.shared.parsing import detect_language as _detect  # noqa: E402


@_pytest.mark.parametrize("text,lang", [
    ("abouya oghma 3aleh w msh beyrod", "ar-EG"), ("msh 2ader atnafas", "ar-EG"),
    ("3andy sokhoneya men embare7", "ar-EG"), ("ana ta3ban shwaya", "ar-EG"),
    ("I have a headache since this morning", "en"), ("my 2 kids have fever", "en"),
    ("I am 25 and pregnant", "en"), ("Room 3B, see you at 10", "en"), ("ok", "en"),
])
def test_detect_language_franco(text, lang):
    assert _detect(text) == lang
