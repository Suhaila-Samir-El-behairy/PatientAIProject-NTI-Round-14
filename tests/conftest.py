import uuid

import pytest

from apps.agents.shared.guardrails import get_detector
from apps.agents.triage import TriageAgent
from apps.rag.embedder import HashingEmbedder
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
