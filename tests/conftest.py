import uuid

import pytest

from apps.agents.history import HistoryAgent
from apps.agents.orchestrator import Orchestrator
from apps.agents.shared.guardrails import get_detector
from apps.agents.shared.patients import PatientRepository
from apps.agents.shared.schemas import SymptomSet
from apps.agents.triage import TriageAgent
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


@pytest.fixture
def make_orchestrator(repo, retriever, detector, episode_index):
    def _make(*extracted: SymptomSet) -> Orchestrator:
        triage = TriageAgent(retriever, ScriptedExtractor(*extracted), detector, max_clarify_loops=3)
        return Orchestrator(repo, HistoryAgent(repo, episode_index), triage, detector,
                            hospital_name="Test Hospital")
    return _make
