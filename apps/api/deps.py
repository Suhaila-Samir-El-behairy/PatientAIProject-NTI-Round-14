"""Dependency wiring for the API. Tests override these with app.dependency_overrides."""
from __future__ import annotations

from functools import lru_cache

from apps.agents.history import HistoryAgent
from apps.agents.orchestrator import Orchestrator
from apps.agents.session_store import InMemorySessionStore
from apps.agents.shared.patients import PatientRepository
from apps.agents.triage import TriageAgent
from apps.rag.embedder import get_embedder
from apps.rag.episodes import EpisodeIndex
from apps.rag.indexer import build_index, get_client
from apps.rag.retriever import ProtocolRetriever


@lru_cache(maxsize=1)
def get_orchestrator() -> Orchestrator:
    embedder = get_embedder()
    client = get_client()
    repo = PatientRepository.from_file()
    episodes = EpisodeIndex(client, embedder)
    episodes.add(repo.all_episodes())
    retriever = ProtocolRetriever(build_index(client, embedder), embedder)
    return Orchestrator(repo, HistoryAgent(repo, episodes), TriageAgent(retriever))


@lru_cache(maxsize=1)
def get_session_store() -> InMemorySessionStore:
    return InMemorySessionStore()
