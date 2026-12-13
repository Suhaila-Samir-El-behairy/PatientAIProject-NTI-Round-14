"""Clinician review queue: flagged triage results reach a clinician, and closing one is audited."""
import pytest
from fastapi.testclient import TestClient

from apps.agents.shared.config import get_settings
from apps.agents.shared.schemas import Symptom, SymptomSet
from apps.api.deps import get_orchestrator, get_pager, get_session_store
from apps.api.main import app
from tests.integration.test_staff_rbac import as_, staff  # noqa: F401  (fixture)

SEVERE_PAIN = SymptomSet(symptoms=[Symptom(name="abdominal_pain", severity=9, duration_hours=6)], age=40)
MILD_COLD = SymptomSet(symptoms=[Symptom(name="runny_nose", severity=2, duration_hours=24)], age=30)


@pytest.fixture
def make_client(make_orchestrator, store, pager, monkeypatch):
    monkeypatch.setattr(get_settings(), "staff_api_key", "")

    def _make(*extracted):
        orch = make_orchestrator(*extracted)
        app.dependency_overrides.update({get_orchestrator: lambda: orch, get_session_store: lambda: store,
                                         get_pager: lambda: pager})
        c = TestClient(app)
        c.orch = orch
        return c
    yield _make
    app.dependency_overrides.clear()


def triaged(client, text="I have severe stomach pain since this morning", phone="01100000002") -> str:
    """Run one chat through identification and consent to a triage result; return the session id."""
    sid = client.post("/chat", json={"text": text, "language": "en"}).json()["session_id"]
    client.post("/chat", json={"session_id": sid, "text": phone})
    r = client.post("/chat", json={"session_id": sid, "text": "yes"}).json()
    assert r["band"] is not None, r
    return sid


def test_orange_result_waits_for_a_clinician(make_client, staff):  # noqa: F811
    client = make_client(SEVERE_PAIN)
    sid = triaged(client)
    rows = client.get("/admin/reviews", headers=as_(staff["amira"])).json()
    assert [r["session_id"] for r in rows] == [sid]
    row = rows[0]
    assert row["band"] == "orange" and row["review"] is None and row["late"] is False
    assert row["symptoms"] == [{"name": "abdominal_pain", "severity": 9, "duration_hours": 6.0}]
    assert "abdominal_pain" in row["why"] and row["patient_phone"]
    assert "stomach" not in str(row)                       # structured facts only, no message text


def test_low_risk_result_is_not_queued(make_client, staff):  # noqa: F811
    client = make_client(MILD_COLD)
    triaged(client, "runny nose since yesterday")
    assert client.get("/admin/reviews", headers=as_(staff["amira"])).json() == []


def test_closing_a_review_is_recorded_and_audited(make_client, staff):  # noqa: F811
    client = make_client(SEVERE_PAIN)
    sid = triaged(client)
    r = client.post(f"/admin/reviews/{sid}", json={"outcome": "called_patient", "note": "Advised ER if worse"},
                    headers=as_(staff["amira"]))
    assert r.status_code == 200
    assert r.json()["review"]["by"] == "dr.amira" and r.json()["review"]["outcome"] == "called_patient"
    assert client.get("/admin/reviews", headers=as_(staff["amira"])).json() == []
    done = client.get("/admin/reviews?status=done", headers=as_(staff["amira"])).json()
    assert done[0]["review"]["note"] == "Advised ER if worse"
    entries = [(e.actor, e.action) for e in client.orch.repo.audit.entries]
    assert ("staff:dr.amira", "clinical_review") in entries
    assert client.orch.repo.audit.verify()
    again = client.post(f"/admin/reviews/{sid}", json={"outcome": "agree"}, headers=as_(staff["karim"]))
    assert again.status_code == 409 and "dr.amira" in again.json()["detail"]


def test_review_errors(make_client, staff):  # noqa: F811
    client = make_client(MILD_COLD)
    sid = triaged(client, "runny nose since yesterday")
    h = as_(staff["amira"])
    assert client.post("/admin/reviews/nope", json={"outcome": "agree"}, headers=h).status_code == 404
    assert client.post(f"/admin/reviews/{sid}", json={"outcome": "agree"}, headers=h).status_code == 409
    assert client.post(f"/admin/reviews/{sid}", json={"outcome": "maybe"}, headers=h).status_code == 422
    assert client.post(f"/admin/reviews/{sid}", json={"outcome": "agree", "note": "x" * 501},
                       headers=h).status_code == 422


def test_late_reviews_are_marked(make_client, staff, monkeypatch):  # noqa: F811
    client = make_client(SEVERE_PAIN)
    triaged(client)
    monkeypatch.setattr(get_settings(), "clinical_review_target_minutes", -1)
    assert client.get("/admin/reviews", headers=as_(staff["amira"])).json()[0]["late"] is True


@pytest.mark.parametrize("who,allowed", [("amira", True), ("karim", True), ("sara", False), ("root", True)])
def test_only_clinicians_and_admins(make_client, staff, who, allowed):  # noqa: F811
    client = make_client(SEVERE_PAIN)
    assert (client.get("/admin/reviews", headers=as_(staff[who])).status_code == 200) is allowed
