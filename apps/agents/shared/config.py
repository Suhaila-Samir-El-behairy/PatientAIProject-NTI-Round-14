"""Centralized settings, loaded from .env.

Use ``get_settings()`` instead of a module-level instance, so that importing
this module (e.g. in tests) never fails when no ``.env`` / API key exists.
"""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    google_api_key: str = ""
    llm_model: str = "gemini-2.5-flash"
    llm_temperature: float = 0.0
    chroma_persist_dir: str = "./.chroma"
    kb_collection: str = "clinical_protocols"
    # "hashing" = offline, no key, good enough for dev/tests; "google" = Gemini embeddings
    embedding_provider: str = "hashing"
    embedding_model: str = "models/gemini-embedding-001"
    protocols_path: str = "data/knowledge/triage_protocols.json"
    red_flags_path: str = "data/knowledge/red_flags.json"
    triage_max_clarify_loops: int = 3
    log_level: str = "INFO"
    app_lang_default: str = "ar-EG"
    pilot_hospital_name: str = "Pilot Hospital"
    emergency_sla_seconds: int = 30
    # Phase 3: scheduling + escalation
    timezone: str = "Africa/Cairo"
    doctors_path: str = "data/synthetic/doctors.json"
    slot_lead_minutes: int = 30          # earliest bookable slot from now
    reception_callback_minutes: int = 15
    # Demo only: the mock pager "acknowledges" after N seconds. Unset = wait for /pages/{id}/ack.
    mock_pager_auto_ack_seconds: float | None = None

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
