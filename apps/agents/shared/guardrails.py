"""Input guardrail: deterministic red-flag and human-handoff detection.

Runs before any LLM call (docs/technical-framework.md section 5.2.3). No model
judgment is involved, so the result is fast (< 50 ms budget) and testable.
Errs on the side of safety: a negated phrase ("no chest pain") still matches.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from apps.agents.shared.config import get_settings
from apps.agents.shared.text import normalize_text


@dataclass(frozen=True)
class GuardrailResult:
    red_flags: list[str] = field(default_factory=list)   # red-flag ids, e.g. ["chest_pain"]
    matched_phrases: list[str] = field(default_factory=list)
    wants_human: bool = False

    @property
    def is_emergency(self) -> bool:
        return bool(self.red_flags)


class RedFlagDetector:
    def __init__(self, config: dict):
        self._red_flags: dict[str, list[tuple[str, re.Pattern]]] = {
            flag: self._compile(langs) for flag, langs in config["red_flags"].items()
        }
        self._handoff = self._compile(config.get("handoff_human", {}))

    @property
    def red_flag_ids(self) -> list[str]:
        return list(self._red_flags)

    @staticmethod
    def _compile(langs: dict[str, list[str]]) -> list[tuple[str, re.Pattern]]:
        patterns = []
        for lang, phrases in langs.items():
            for phrase in phrases:
                norm = normalize_text(phrase)
                if lang == "en":
                    # word boundaries so "human" does not match "humanitarian"
                    pat = re.compile(rf"(?<![a-z]){re.escape(norm)}(?![a-z])")
                else:
                    pat = re.compile(re.escape(norm))
                patterns.append((phrase, pat))
        return patterns

    def scan(self, text: str) -> GuardrailResult:
        norm = normalize_text(text)
        flags, phrases = [], []
        for flag, patterns in self._red_flags.items():
            for phrase, pat in patterns:
                if pat.search(norm):
                    flags.append(flag)
                    phrases.append(phrase)
                    break
        wants_human = any(pat.search(norm) for _, pat in self._handoff)
        return GuardrailResult(red_flags=flags, matched_phrases=phrases, wants_human=wants_human)


def load_red_flag_config(path: str | Path | None = None) -> dict:
    path = Path(path or get_settings().red_flags_path)
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def get_detector() -> RedFlagDetector:
    return RedFlagDetector(load_red_flag_config())


def flag_red_flag(text: str) -> list[str]:
    """Tool from the Triage contract: return the red-flag ids found in ``text``."""
    return get_detector().scan(text).red_flags
