"""Text normalization shared by the guardrails and the embedder.

Egyptian-Arabic users write the same word many ways (أ/ا/إ, ى/ي, ة/ه, with or
without diacritics or elongation). We fold all of those so that matching is
robust.
"""
import re
import unicodedata

_ARABIC_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭ]")
_TATWEEL = "ـ"
_FOLD = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
    "ى": "ي", "ئ": "ي",
    "ة": "ه",
    "ؤ": "و",
    "’": "'", "‘": "'", "`": "'",
})
_SPACES = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """Lowercase, strip Arabic diacritics/tatweel, fold letter variants, squash spaces."""
    text = unicodedata.normalize("NFKC", text)
    text = _ARABIC_DIACRITICS.sub("", text).replace(_TATWEEL, "")
    text = text.translate(_FOLD).lower()
    return _SPACES.sub(" ", text).strip()
