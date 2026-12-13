"""Input guardrail: deterministic red-flag and human-handoff detection.

Runs before any LLM call (docs/technical-framework.md section 5.2.3). No model
judgment is involved, so the result is fast (< 50 ms budget) and testable.
Errs on the side of safety: a negated phrase ("no chest pain") still matches.

Three phrase lists per flag: ``en`` (word boundaries, apostrophe optional),
``ar`` (substring after Arabic normalization) and ``franco`` (Arabizi: Egyptian
Arabic in Latin letters and digits, matched on a vowel-less skeleton so that
"mesh a2dar atnafes" and "msh 2ader atnafas" are the same).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from apps.agents.shared.config import get_settings
from apps.agents.shared.text import normalize_text

_VOWELS = re.compile(r"[aeiouy]")
_NOT_LATIN = re.compile(r"[^a-z0-9' ]+")


def franco_skeleton(text: str) -> str:
    """Arabizi spelling-insensitive form: Latin letters/digits only, vowels and repeats dropped."""
    s = _NOT_LATIN.sub(" ", normalize_text(text)).replace("'", "")
    s = _VOWELS.sub("", s)
    s = re.sub(r"(.)\1+", r"\1", s)          # "ma2too3" -> "m2t3"
    return re.sub(r"\s+", " ", s).strip()


@dataclass(frozen=True)
class GuardrailResult:
    red_flags: list[str] = field(default_factory=list)   # red-flag ids, e.g. ["chest_pain"]
    matched_phrases: list[str] = field(default_factory=list)
    wants_human: bool = False
    withdraws_consent: bool = False   # "الغي موافقتي": Law 151 right to withdraw consent

    @property
    def is_emergency(self) -> bool:
        return bool(self.red_flags)


class RedFlagDetector:
    def __init__(self, config: dict):
        self._red_flags: dict[str, list[tuple[str, re.Pattern, str]]] = {
            flag: self._compile(langs) for flag, langs in config["red_flags"].items()
        }
        # Flags that need several things said together (fever + stiff neck): every group must match.
        self._combos: dict[str, list[list[tuple[str, re.Pattern, str]]]] = {
            flag: [self._compile(group) for group in groups]
            for flag, groups in config.get("red_flag_combinations", {}).items() if not flag.startswith("_")
        }
        self._handoff = self._compile(config.get("handoff_human", {}))
        self._withdraw = self._compile(config.get("withdraw_consent", {}))

    @property
    def red_flag_ids(self) -> list[str]:
        return list(dict.fromkeys([*self._red_flags, *self._combos]))

    @staticmethod
    def _compile(langs: dict[str, list[str]]) -> list[tuple[str, re.Pattern, str]]:
        patterns = []
        for lang, phrases in langs.items():
            for phrase in phrases:
                if lang == "franco":
                    skel = franco_skeleton(phrase)
                    pat = re.compile(rf"(?<![a-z0-9]){re.escape(skel)}(?![a-z0-9])")
                    patterns.append((phrase, pat, "franco"))
                    continue
                norm = normalize_text(phrase)
                if lang == "en":
                    # word boundaries so "human" does not match "humanitarian"; "can't" == "cant"
                    body = re.escape(norm).replace("'", "'?")
                    pat = re.compile(rf"(?<![a-z]){body}(?![a-z])")
                else:
                    pat = re.compile(re.escape(norm))
                patterns.append((phrase, pat, "text"))
        return patterns

    def scan(self, text: str) -> GuardrailResult:
        forms = {"text": normalize_text(text), "franco": franco_skeleton(text)}
        flags, phrases = [], []
        for flag, patterns in self._red_flags.items():
            for phrase, pat, form in patterns:
                if pat.search(forms[form]):
                    flags.append(flag)
                    phrases.append(phrase)
                    break
        for flag, groups in self._combos.items():
            if flag in flags:
                continue
            hits = [next((phrase for phrase, pat, form in group if pat.search(forms[form])), None) for group in groups]
            if all(hits):
                flags.append(flag)
                phrases.append(" + ".join(hits))
        wants_human = any(pat.search(forms[form]) for _, pat, form in self._handoff)
        withdraws = any(pat.search(forms[form]) for _, pat, form in self._withdraw)
        return GuardrailResult(red_flags=flags, matched_phrases=phrases, wants_human=wants_human,
                               withdraws_consent=withdraws)


def load_red_flag_config(path: str | Path | None = None) -> dict:
    path = Path(path or get_settings().red_flags_path)
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def get_detector() -> RedFlagDetector:
    return RedFlagDetector(load_red_flag_config())


def flag_red_flag(text: str) -> list[str]:
    """Tool from the Triage contract: return the red-flag ids found in ``text``."""
    return get_detector().scan(text).red_flags
