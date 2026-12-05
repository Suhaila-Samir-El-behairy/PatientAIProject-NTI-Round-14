import pytest
from fastapi.testclient import TestClient

from apps.agents.session_store import InMemorySessionStore
from apps.agents.shared.schemas import Symptom, SymptomSet
from apps.api.deps import get_orchestrator, get_session_store
from apps.api.main import app


@pytest.fixture
def client_factory(make_orchestrator):
    def _make(*extracted):
        orch, store = make_orchestrator(*extracted), InMemorySessionStore()
        app.dependency_overrides[get_orchestrator] = lambda: orch
        app.dependency_overrides[get_session_store] = lambda: store
        return TestClient(app)
    yield _make
    app.dependency_overrides.clear()


def test_chat_full_conversation(client_factory):
    client = client_factory(SymptomSet(symptoms=[Symptom(name="fever", severity=6, duration_hours=48)]))
    r = client.post("/chat", json={"text": "I have a fever since 2 days"}).json()
    sid = r["session_id"]
    assert r["awaiting"] == "phone" and r["current_step"] == "identify"

    r = client.post("/chat", json={"session_id": sid, "text": "01100000002"}).json()
    assert r["awaiting"] == "consent"
    assert "Welcome back, Mona." in r["replies"]

    r = client.post("/chat", json={"session_id": sid, "text": "yes"}).json()
    assert r["band"] == "yellow" and r["next_action"] == "schedule_routine"
    assert r["awaiting"] == "slot" and "1. " in r["replies"][-1]

    r = client.post("/chat", json={"session_id": sid, "text": "1"}).json()
    assert r["end_session"] and r["appointment"]["appointment_id"]


def test_chat_with_known_phone_and_language(client_factory):
    r = client_factory().post("/chat", json={"text": "hi", "phone": "+201000000001", "language": "en"}).json()
    assert r["replies"][0] == "Welcome back, Ahmed."


def test_chat_emergency_first_message(client_factory):
    r = client_factory().post("/chat", json={"text": "my son is having a seizure"}).json()
    assert r["band"] == "red" and r["next_action"] == "escalate_emergency" and r["end_session"]
    assert any("123" in x for x in r["replies"])


def test_chat_errors(client_factory):
    client = client_factory(RuntimeError("GOOGLE_API_KEY is not set"))
    assert client.post("/chat", json={"session_id": "nope", "text": "hi"}).status_code == 404
    assert client.post("/chat", json={"text": "hi", "phone": "12345"}).status_code == 422
    assert client.post("/chat", json={"text": ""}).status_code == 422
    r = client.post("/chat", json={"text": "cough", "phone": "01000000001"})
    assert r.status_code == 503 and "GOOGLE_API_KEY" in r.json()["detail"]
