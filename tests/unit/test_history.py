import dataclasses
import json
from pathlib import Path

import pytest

from apps.agents.history import HistoryAgent
from apps.agents.shared.audit import AuditLog
from apps.agents.shared.patients import ConsentRequiredError, age_from_dob
from apps.agents.shared.schemas import Message, PatientRef, SessionState


def _state(pid: str | None, consent: bool, text: str = "fever and cough") -> SessionState:
    return SessionState(session_id="s", channel="chat",
                        patient=PatientRef(patient_id=pid, consent_granted=consent),
                        messages=[Message(role="user", content=text)])


def test_synthetic_file_is_valid():
    data = json.loads(Path("data/synthetic/patients.json").read_text(encoding="utf-8"))
    patients = data["patients"]
    assert len(patients) == 50
    assert len({p["patient_id"] for p in patients}) == 50
    assert len({p["phone"] for p in patients}) == 50


# -- repository ------------------------------------------------------------- #
def test_lookup_is_identity_only(repo):
    [rec] = repo.lookup(phone="01000000001")
    assert set(rec) == {"patient_id", "name", "phone", "language"}


def test_clinical_read_requires_consent(repo):
    with pytest.raises(ConsentRequiredError):
        repo.get_clinical("P0002")
    assert repo.audit.entries[-1].action == "read_clinical_denied"
    repo.record_consent("P0002")
    assert repo.get_clinical("P0002")["patient_id"] == "P0002"


def test_consent_revocation(repo):
    assert repo.has_consent("P0001")
    repo.record_consent("P0001", granted=False)
    assert not repo.has_consent("P0001")


def test_update_profile_whitelist(repo):
    repo.update_profile("P0001", {"language": "en"})
    with pytest.raises(ValueError):
        repo.update_profile("P0001", {"conditions": ["none"]})


def test_register_new_patient(repo):
    rec = repo.register("01099999999")
    assert rec["patient_id"] == "P0051"
    assert not repo.has_consent(rec["patient_id"])


def test_add_episode_requires_consent(repo):
    with pytest.raises(ConsentRequiredError):
        repo.add_episode("P0002", "test")
    assert repo.add_episode("P0001", "test")["episode_id"] == "E0001-3"


def test_age_from_dob():
    from datetime import date
    assert age_from_dob("2000-06-15", today=date(2026, 6, 14)) == 25
    assert age_from_dob("2000-06-15", today=date(2026, 6, 15)) == 26
    assert age_from_dob(None) is None


# -- audit ------------------------------------------------------------------ #
def test_audit_chain_detects_tampering():
    log = AuditLog()
    for i in range(3):
        log.record("system", f"action{i}", input={"i": i})
    assert log.verify()
    log._entries[1] = dataclasses.replace(log._entries[1], action="edited")
    assert not log.verify()


def test_audit_holds_no_raw_text(repo):
    repo.get_clinical("P0001")
    dumped = json.dumps([dataclasses.asdict(e) for e in repo.audit.entries])
    assert "Ahmed" not in dumped and "hypertension" not in dumped


# -- agent ------------------------------------------------------------------ #
async def test_history_without_consent_is_identity_only(repo, episode_index):
    state = await HistoryAgent(repo, episode_index).run(_state("P0002", consent=False))
    assert state.history.found and state.history.conditions == []
    assert not any(e.action == "read_clinical" for e in repo.audit.entries)


async def test_history_flag_true_but_no_record_on_file(repo, episode_index):
    # Session says consent, repository disagrees -> repository wins.
    state = await HistoryAgent(repo, episode_index).run(_state("P0002", consent=True))
    assert state.history.conditions == [] and state.history.confidence == 0.5


async def test_history_loads_profile_and_own_episodes(repo, episode_index):
    state = await HistoryAgent(repo, episode_index).run(_state("P0001", True, "chest discomfort"))
    h = state.history
    assert h.age >= 65 and "hypertension" in h.conditions
    assert h.prior_visits == 2 and h.is_returning
    assert h.sources and all(s.startswith("E0001-") for s in h.sources)
    assert h.similar_episodes[0]["episode_id"] == "E0001-2"


async def test_history_no_patient(repo, episode_index):
    state = await HistoryAgent(repo, episode_index).run(_state(None, True))
    assert state.history.found is False
