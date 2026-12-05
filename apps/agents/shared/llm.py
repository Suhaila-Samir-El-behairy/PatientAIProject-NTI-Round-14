"""Shared LLM client (Google Gemini via AI Studio).

The model name comes from ``LLM_MODEL`` in ``.env``; no code change is needed
to switch models.
"""
from functools import lru_cache
from typing import TypeVar

from langchain_core.runnables import Runnable
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel

from apps.agents.shared.config import get_settings

T = TypeVar("T", bound=BaseModel)


@lru_cache(maxsize=1)
def get_llm() -> ChatGoogleGenerativeAI:
    settings = get_settings()
    if not settings.google_api_key:
        raise RuntimeError("GOOGLE_API_KEY is not set. Copy .env.example to .env and add your key.")
    return ChatGoogleGenerativeAI(
        model=settings.llm_model,
        temperature=settings.llm_temperature,
        google_api_key=settings.google_api_key,
    )


def get_structured_llm(schema: type[T]) -> Runnable:
    """LLM whose output is parsed and validated into ``schema``.

    Used for symptom extraction and explanations (the risk score itself is
    computed deterministically, see docs/technical-framework.md section 5.2.1).
    """
    return get_llm().with_structured_output(schema)
