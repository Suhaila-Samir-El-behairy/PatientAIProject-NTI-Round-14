import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from apps.agents.communication import CommunicationAgent
from apps.agents.escalation import EscalationAgent
from apps.agents.history import HistoryAgent
from apps.agents.orchestrator import Orchestrator
from apps.agents.scheduling import SchedulingAgent
from apps.agents.session_store import InMemorySessionStore
from apps.agents.shared.calendar import MockCalendar
from apps.agents.shared.guardrails import get_detector
from apps.agents.shared.pager import MockPager
from apps.agents.shared.patients import PatientRepository
from apps.agents.shared.schemas import SymptomSet
from apps.agents.triage import TriageAgent
from apps.channels.messaging import OutboxSender
from apps.rag.embedder import HashingEmbedder
from apps.rag.episodes import EpisodeIndex
from apps.rag.indexer import build_index, get_client, load_protocols
from apps.rag.retriever import ProtocolRetriever


@pytest.fixture(scope="session")
def kb():
    return load_protocols()


@pytest.fixture(scope="session")
def embedder():
    return HashingEmbedder()


@pytest.fixture(scope="session")
def collection(kb, embedder):
    return build_index(get_client(ephemeral=True), embedder, kb,
                       collection_name=f"test-{uuid.uuid4().hex[:8]}")


@pytest.fixture(scope="session")
def retriever(collection, embedder):
    return ProtocolRetriever(collection, embedder)


@pytest.fixture(scope="session")
def detector():
    return get_detector()


@pytest.fixture
def agent(retriever, detector):
    return TriageAgent(retriever, extractor=None, detector=detector, max_clarify_loops=3)


# --------------------------------------------------------------------------- #
# Phase 2: patients, history, orchestrator
# --------------------------------------------------------------------------- #
class ScriptedExtractor:
    """Fake LLM extractor: returns the scripted SymptomSets in order (last one repeats)."""

    def __init__(self, *results: SymptomSet):
        self.results = list(results) or [SymptomSet()]
        self.calls = 0

    async def __call__(self, messages):
        result = self.results[min(self.calls, len(self.results) - 1)]
        self.calls += 1
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def repo():
    return PatientRepository.from_file()   # fresh per test: tests mutate consent


@pytest.fixture(scope="session")
def episode_index(embedder):
    idx = EpisodeIndex(get_client(ephemeral=True), embedder,
                       collection_name=f"episodes-{uuid.uuid4().hex[:8]}")
    idx.add(PatientRepository.from_file().all_episodes())
    return idx


CAIRO = ZoneInfo("Africa/Cairo")


class FakeClock:
    """Settable clock. Default: Sunday 14 June 2026, 10:05 Cairo time (clinics open)."""

    def __init__(self, now: datetime | None = None):
        self.now = now or datetime(2026, 6, 14, 10, 5, tzinfo=CAIRO)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def calendar(clock):
    return MockCalendar.from_file(clock=clock)


@pytest.fixture
def store():
    return InMemorySessionStore()


@pytest.fixture
def pager(repo, clock):
    import json
    from pathlib import Path
    roster = json.loads(Path("data/synthetic/doctors.json").read_text(encoding="utf-8"))
    return MockPager(roster["contacts"], roster["escalation_chains"], repo.audit, clock)


STAFF_KEY = "test-staff-key"
STAFF_HEADERS = {"X-Staff-Key": STAFF_KEY}


@pytest.fixture(autouse=True)
def _hardening_defaults(monkeypatch, tmp_path):
    """Staff API on with a test break-glass key and no staff users file (tests that need
    per-user tokens write one); chat rate limit off unless a test turns it on."""
    from apps.agents.shared.config import get_settings
    from apps.api.middleware.auth import auth_failures
    from apps.api.middleware.rate_limit import chat_limiter
    monkeypatch.setattr(get_settings(), "staff_api_key", STAFF_KEY)
    monkeypatch.setattr(get_settings(), "staff_users_path", str(tmp_path / "staff_users.json"))
    monkeypatch.setattr(get_settings(), "rate_limit_per_minute", 0)
    chat_limiter.reset()
    auth_failures.reset()
    yield
    chat_limiter.reset()
    auth_failures.reset()


@pytest.fixture
def sms_outbox():
    return OutboxSender()


@pytest.fixture
def make_orchestrator(repo, retriever, detector, episode_index, calendar, pager, store, sms_outbox):
    def _make(*extracted: SymptomSet, sla_seconds: float = 0.05, verify_phone: bool = False,
              extractor=None, reminders=None) -> Orchestrator:
        triage = TriageAgent(retriever, extractor or ScriptedExtractor(*extracted), detector, max_clarify_loops=3)
        escalation = EscalationAgent(pager, sla_seconds, on_update=store.update_escalation)
        return Orchestrator(repo, HistoryAgent(repo, episode_index), triage,
                            SchedulingAgent(calendar), escalation, detector,
                            hospital_name="Test Hospital",
                            communication=CommunicationAgent(sms_outbox, "Test Hospital", tz=calendar.tz),
                            verify_phone=verify_phone, reminders=reminders)
    return _make
