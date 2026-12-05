"""Dependency wiring for the API. Tests override these with app.dependency_overrides."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from apps.agents.escalation import EscalationAgent
from apps.agents.history import HistoryAgent
from apps.agents.orchestrator import Orchestrator
from apps.agents.scheduling import SchedulingAgent
from apps.agents.session_store import InMemorySessionStore
from apps.agents.shared.calendar import MockCalendar
from apps.agents.shared.config import get_settings
from apps.agents.shared.pager import MockPager
from apps.agents.shared.patients import PatientRepository
from apps.agents.triage import TriageAgent
from apps.rag.embedder import get_embedder
from apps.rag.episodes import EpisodeIndex
from apps.rag.indexer import build_index, get_client
from apps.rag.retriever import ProtocolRetriever


@dataclass
class Services:
    orchestrator: Orchestrator
    store: InMemorySessionStore
    pager: MockPager
    calendar: MockCalendar


def build_services(calendar: MockCalendar | None = None, store: InMemorySessionStore | None = None,
                   sla_seconds: float | None = None, triage: TriageAgent | None = None,
                   auto_ack_seconds: float | None = None) -> Services:
    import json
    from pathlib import Path

    settings = get_settings()
    embedder = get_embedder()
    client = get_client()
    repo = PatientRepository.from_file()
    episodes = EpisodeIndex(client, embedder)
    episodes.add(repo.all_episodes())
    store = store or InMemorySessionStore()
    calendar = calendar or MockCalendar.from_file()
    roster = json.loads(Path(settings.doctors_path).read_text(encoding="utf-8"))
    pager = MockPager(roster["contacts"], roster["escalation_chains"], repo.audit, calendar.clock,
                      auto_ack_seconds=auto_ack_seconds if auto_ack_seconds is not None
                      else settings.mock_pager_auto_ack_seconds)
    triage = triage or TriageAgent(ProtocolRetriever(build_index(client, embedder), embedder))
    orchestrator = Orchestrator(
        repo, HistoryAgent(repo, episodes), triage, SchedulingAgent(calendar),
        EscalationAgent(pager, sla_seconds, on_update=store.update_escalation),
    )
    return Services(orchestrator, store, pager, calendar)


@lru_cache(maxsize=1)
def get_services() -> Services:
    return build_services()


def get_orchestrator() -> Orchestrator:
    return get_services().orchestrator


def get_session_store() -> InMemorySessionStore:
    return get_services().store


def get_pager() -> MockPager:
    return get_services().pager
