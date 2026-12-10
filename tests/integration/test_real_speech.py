"""Real speech engines, no fakes: Piper speaks a sentence, Whisper must hear it back.

Opt-in, because it needs the models (about 130 MB of Piper voices plus the Whisper model):

    pip install '.[voice-local]'
    python -m piper_tts.download_voices ar_JO-kareem-medium en_US-lessac-medium --download-dir data/voices
    PATIENTAI_TEST_REAL_SPEECH=1 pytest tests/integration/test_real_speech.py
"""
import os

import pytest

from apps.channels.speech import PiperSynthesizer, WhisperTranscriber

pytestmark = pytest.mark.skipif(os.environ.get("PATIENTAI_TEST_REAL_SPEECH") != "1",
                                reason="set PATIENTAI_TEST_REAL_SPEECH=1 (needs the downloaded models)")


@pytest.fixture(scope="module")
def engines():
    tts = PiperSynthesizer()
    if tts.missing_voices():
        pytest.skip(f"Piper voices not downloaded: {tts.missing_voices()}")
    return tts, WhisperTranscriber()


@pytest.mark.parametrize("text, language, must_hear", [
    ("I have a fever and a cough since two days", "en-US", ["fever", "cough"]),
    ("مش قادر أتنفس وعندي ألم جامد في صدري", "ar-EG", ["أتنفس", "صدري"]),
])
async def test_piper_to_whisper_round_trip(engines, text, language, must_hear):
    tts, stt = engines
    audio = await tts.synthesize(text, language)
    assert audio.media_type == "audio/wav" and len(audio.data) > 10_000
    heard = await stt.transcribe(audio.data, language)
    assert all(word in heard.text for word in must_hear), heard.text
