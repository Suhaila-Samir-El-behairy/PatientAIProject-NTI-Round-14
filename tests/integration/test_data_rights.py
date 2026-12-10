"""Data subject rights (Law 151/2020): withdraw consent, export, erasure."""
import uuid

import pytest
from fastapi.testclient import TestClient

from apps.agents.shared.schemas import PatientRef, SessionState, Symptom, SymptomSet
from apps.api.deps import get_orchestrator, get_session_store
from apps.api.main import app
from apps.rag.episodes import EpisodeIndex
from apps.rag.indexer import get_client
from tests.conftest import STAFF_HEADERS

AHMED = "P0001"   # synthetic patient, phone 01000000001, clinical consent on record, 2 episodes


def headache():
    return SymptomSet(symptoms=[Symptom(name="headache", severity=4, duration_hours=5)])


@pytest.fixture
def api(make_orchestrator, store, repo, embedder):
    orch = make_orchestrator(headache())
    own = EpisodeIndex(get_client(ephemeral=True), embedder, collection_name=f"ep-{uuid.uuid4().hex[:8]}")
    own.add(repo.all_episodes())        # private index: erasure must not touch the shared one
    orch.history.episodes = own
    app.dependency_overrides.update({get_orchestrator: lambda: orch, get_session_store: lambda: store})
    with TestClient(app, headers=STAFF_HEADERS) as c:
        yield c, orch
    app.dependency_overrides.clear()


# --------------------------------------------------------------------------- #
# Withdrawing consent in the conversation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text", [
    "I want to withdraw my consent",
    "please stop using my data",
    "عايز الغي موافقتي",
    "اسحب الموافقة لو سمحت",
    "ana 3ayez alghy mowaf2ty",
])
def test_detector_recognises_withdrawal(detector, text):
    assert detector.scan(text).withdraws_consent


@pytest.mark.parametrize("text", ["موافق", "yes I agree", "I have a headache", "عايز اكلم حد"])
def test_detector_no_false_withdrawal(detector, text):
    assert not detector.scan(text).withdraws_consent


async def test_withdraw_mid_conversation_revokes_and_ends(make_orchestrator, repo):
    orch = make_orchestrator(headache())
    st = SessionState(session_id="w1", channel="chat",
                      patient=PatientRef(phone="01000000001", language="ar-EG"))
    st, _ = await orch.handle(st, "عندي صداع")
    assert repo.has_consent(AHMED)
    st, replies = await orch.handle(st, "لا خلاص، الغي موافقتي")
    assert not repo.has_consent(AHMED)
    assert st.end_session and st.end_reason == "consent_withdrawn"
    assert st.history is None and not st.patient.consent_granted
    assert "الموافقة اتلغت" in replies[-1].content
    assert any(e.action == "consent_withdrawn" for e in repo.audit.entries)


async def test_withdraw_after_session_ended_still_honoured(make_orchestrator, repo):
    orch = make_orchestrator(headache())
    st = SessionState(session_id="w2", channel="chat", end_session=True,
                      patient=PatientRef(phone="01000000001", patient_id=AHMED, language="en"))
    st, replies = await orch.handle(st, "withdraw my consent")
    assert not repo.has_consent(AHMED) and "consent is withdrawn" in replies[-1].content


async def test_emergency_wins_over_withdrawal(make_orchestrator):
    orch = make_orchestrator(headache())
    st = SessionState(session_id="w3", channel="chat", patient=PatientRef(language="en"))
    st, _ = await orch.handle(st, "withdraw my consent, I have crushing chest pain and can't breathe")
    assert st.triage is not None and st.triage.band == "red"
    assert st.end_reason != "consent_withdrawn"


async def test_withdraw_unidentified_patient_is_safe(make_orchestrator):
    orch = make_orchestrator(headache())
    st = SessionState(session_id="w4", channel="sms", patient=PatientRef(language="en"))
    st, replies = await orch.handle(st, "revoke my consent")
    assert st.end_reason == "consent_withdrawn" and replies


# --------------------------------------------------------------------------- #
# Staff endpoints: export, withdraw, erase
# --------------------------------------------------------------------------- #
def test_export_returns_whole_record_and_is_audited(api):
    c, orch = api
    r = c.get(f"/admin/patients/{AHMED}/export")
    assert r.status_code == 200
    body = r.json()
    assert body["patient_id"] == AHMED and body["episodes"] and body["consent"]
    assert any(e.action == "export_patient" and e.actor == "staff:break-glass" for e in orch.repo.audit.entries)


def test_rights_endpoints_need_staff_key(api):
    c, _ = api
    assert c.get(f"/admin/patients/{AHMED}/export", headers={"X-Staff-Key": "wrong"}).status_code == 401
    assert c.delete(f"/admin/patients/{AHMED}", headers={"X-Staff-Key": "wrong"}).status_code == 401


def test_unknown_patient_404(api):
    c, _ = api
    assert c.get("/admin/patients/P9999/export").status_code == 404
    assert c.post("/admin/patients/P9999/consent/withdraw").status_code == 404
    assert c.delete("/admin/patients/P9999").status_code == 404


def test_staff_withdraw(api):
    c, orch = api
    r = c.post(f"/admin/patients/{AHMED}/consent/withdraw")
    assert r.json() == {"patient_id": AHMED, "scope": "clinical", "revoked": True}
    assert not orch.repo.has_consent(AHMED)
    assert c.post(f"/admin/patients/{AHMED}/consent/withdraw").json()["revoked"] is False


async def test_erase_removes_record_episodes_and_sessions(api, store):
    c, orch = api
    st = SessionState(session_id="e1", channel="chat",
                      patient=PatientRef(phone="01000000001", language="en"))
    st, _ = await orch.handle(st, "I have a headache")
    store.save(st)
    store.set_alias("sms:01000000001", "e1")
    assert orch.history.episodes.search(AHMED, "headache")

    r = c.delete(f"/admin/patients/{AHMED}")
    assert r.status_code == 200 and r.json()["sessions_deleted"] == 1

    repo = orch.repo
    assert not repo.exists(AHMED) and repo.lookup(phone="01000000001") == []
    assert not repo.has_consent(AHMED)
    assert orch.history.episodes.search(AHMED, "headache") == []
    assert store.get("e1") is None and store.get_alias("sms:01000000001") is None
    assert c.get(f"/admin/patients/{AHMED}/export").status_code == 404
    assert c.delete(f"/admin/patients/{AHMED}").status_code == 404
    assert any(e.action == "erase_patient" for e in repo.audit.entries)
    assert repo.audit.verify()


async def test_erased_patient_starts_fresh_file(api):
    c, orch = api
    c.delete(f"/admin/patients/{AHMED}")
    st = SessionState(session_id="e2", channel="chat",
                      patient=PatientRef(phone="01000000001", language="en"))
    st, replies = await orch.handle(st, "I have a headache")
    assert st.patient.patient_id != AHMED
    assert all("Ahmed" not in m.content for m in replies)


async def test_erase_refused_while_escalation_open(api, store):
    c, orch = api
    st = SessionState(session_id="e3", channel="chat",
                      patient=PatientRef(phone="01000000001", language="en"))
    st, _ = await orch.handle(st, "crushing chest pain, can't breathe")
    st.escalation.status = "open"
    store.save(st)
    assert c.delete(f"/admin/patients/{AHMED}").status_code == 409
    assert orch.repo.exists(AHMED)
