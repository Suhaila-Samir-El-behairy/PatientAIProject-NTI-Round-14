"""Encrypted persistent storage: patients, sessions and audit log survive a restart.

Runs on SQLite always, and also on Postgres when PATIENTAI_TEST_DATABASE_URL is set, e.g.
    PATIENTAI_TEST_DATABASE_URL=postgresql+psycopg://postgres@/patientai_test?host=/tmp&port=5433
"""
import json
import os
import uuid

import pytest
from sqlalchemy import create_engine, select, text, update

from apps.agents.session_store import InMemorySessionStore
from apps.agents.shared.audit import AuditLog
from apps.agents.shared.config import get_settings
from apps.agents.shared.patients import PatientRepository
from apps.agents.shared.schemas import EscalationOutput, Message, PatientRef, SessionState
from apps.storage import db as dbmod
from apps.storage.crypto import DecryptionError, FieldCipher, KeyConfigError, new_key_spec, parse_key
from apps.storage.db import Database

KEY = new_key_spec()
BACKENDS = ["sqlite"] + (["postgres"] if os.environ.get("PATIENTAI_TEST_DATABASE_URL") else [])


@pytest.fixture(params=BACKENDS)
def url(request, tmp_path):
    if request.param == "sqlite":
        yield f"sqlite:///{tmp_path / 'patientai.db'}"
        return
    base = os.environ["PATIENTAI_TEST_DATABASE_URL"]
    schema = f"t_{uuid.uuid4().hex[:10]}"             # isolated schema per test
    admin = create_engine(base)
    with admin.begin() as c:
        c.execute(text(f"CREATE SCHEMA {schema}"))
    sep = "&" if "?" in base else "?"
    yield f"{base}{sep}options=-csearch_path%3D{schema}"
    with admin.begin() as c:
        c.execute(text(f"DROP SCHEMA {schema} CASCADE"))
    admin.dispose()


def open_db(url, key=KEY, old=()):
    return Database(url, FieldCipher(key, list(old)))


def start(url, key=KEY, old=()):
    """What build_services does at startup."""
    db = open_db(url, key, old)
    audit = AuditLog(db.load_audit(), sink=db.append_audit)
    return db, PatientRepository.from_database(db, audit), InMemorySessionStore(db=db)


def raw_rows(db, table):
    with db.engine.connect() as c:
        return [dict(r._mapping) for r in c.execute(select(table)).all()]


# --------------------------------------------------------------------------- #
# Cipher
# --------------------------------------------------------------------------- #
def test_cipher_roundtrip_and_binding():
    c = FieldCipher(KEY)
    token = c.encrypt_json({"name": "أحمد"}, "patients:P0001")
    assert "أحمد" not in token and c.decrypt_json(token, "patients:P0001") == {"name": "أحمد"}
    with pytest.raises(DecryptionError):
        c.decrypt(token, "patients:P0002")                 # copied to another row
    kid, nonce, ct = token.split(".")
    with pytest.raises(DecryptionError):
        c.decrypt(f"{kid}.{nonce}.{ct[:-2]}AA", "patients:P0001")   # tampered
    with pytest.raises(DecryptionError):
        FieldCipher(f"{KEY.split(':')[0]}:{new_key_spec().split(':')[1]}").decrypt(token, "patients:P0001")
    assert c.encrypt(b"x", "a") != c.encrypt(b"x", "a")      # fresh nonce every time


def test_blind_index():
    c = FieldCipher(KEY)
    assert c.blind_index("01000000001", "phone") == c.blind_index(" 01000000001 ", "phone")
    assert c.blind_index("01000000001", "phone") != c.blind_index("01000000001", "alias")
    assert c.blind_index("01000000001", "phone") != FieldCipher(new_key_spec()).blind_index("01000000001", "phone")


@pytest.mark.parametrize("spec", ["nokey", "k1:short", "K-1:" + KEY.split(":")[1], "k1:!!!"])
def test_bad_keys_rejected(spec):
    with pytest.raises(KeyConfigError):
        parse_key(spec)


def test_database_url_without_key_refuses_to_start(monkeypatch):
    monkeypatch.setattr(get_settings(), "data_encryption_key", "")
    with pytest.raises(KeyConfigError, match="DATA_ENCRYPTION_KEY"):
        FieldCipher.from_settings()


# --------------------------------------------------------------------------- #
# Patients
# --------------------------------------------------------------------------- #
def test_seeded_rows_hold_no_clear_personal_data(url):
    db, repo, _ = start(url)
    rows = raw_rows(db, dbmod.patients)
    assert len(rows) > 10 and repo.lookup(phone="01000000001")
    dump = json.dumps(rows, default=str, ensure_ascii=False)
    for clear in ("01000000001", "Ahmed", "أحمد", "diabetes", "hypertension", "Metformin"):
        assert clear not in dump, clear
    p1 = next(r for r in rows if r["patient_id"] == "P0001")
    assert p1["phone_index"] == db.phone_index("01000000001")


def test_patient_changes_survive_restart(url):
    _, repo, _ = start(url)
    repo.withdraw_consent("P0001")
    new = repo.register("01299999999", "Mona", "ar-EG")
    repo.record_consent(new["patient_id"])
    repo.add_episode(new["patient_id"], "follow-up for cough")
    repo.erase("P0002", by="staff:sara")

    _, repo2, _ = start(url)                       # "restart": fresh objects, same database
    assert not repo2.has_consent("P0001")
    assert repo2.lookup(phone="01299999999")[0]["name"] == "Mona"
    assert repo2.get_clinical(new["patient_id"])["episodes"][0]["summary"] == "follow-up for cough"
    assert not repo2.exists("P0002") and repo2.lookup(patient_id="P0002") == []


def test_seed_only_once(url):
    _, repo, _ = start(url)
    repo.register("01288888888", "Nour")
    _, repo2, _ = start(url)
    assert repo2.lookup(phone="01288888888")             # not wiped by a second seed


def test_wrong_key_cannot_read(url):
    start(url)
    with pytest.raises(DecryptionError):
        open_db(url, new_key_spec()).load_patients()


# --------------------------------------------------------------------------- #
# Audit log
# --------------------------------------------------------------------------- #
def test_audit_chain_continues_across_restart(url):
    _, repo, _ = start(url)
    repo.withdraw_consent("P0001", by="staff:sara")
    n = len(repo.audit.entries)
    _, repo2, _ = start(url)
    assert len(repo2.audit.entries) == n and repo2.audit.verify()
    repo2.export("P0001", by="staff:sara")
    _, repo3, _ = start(url)
    assert len(repo3.audit.entries) == n + 1 and repo3.audit.verify()
    assert repo3.audit.entries[-1].actor == "staff:sara"


def test_audit_tampering_in_database_is_detected(url):
    db, repo, _ = start(url)
    repo.withdraw_consent("P0001", by="staff:sara")
    with db.engine.begin() as c:
        c.execute(update(dbmod.audit_log).where(dbmod.audit_log.c.action == "consent_withdrawn")
                  .values(actor="staff:someone-else"))
    _, repo2, _ = start(url)
    assert not repo2.audit.verify()


# --------------------------------------------------------------------------- #
# Sessions
# --------------------------------------------------------------------------- #
def session(sid, pid="P0001", **kw):
    st = SessionState(session_id=sid, channel="sms", patient=PatientRef(phone="01000000001", patient_id=pid), **kw)
    st.messages.append(Message(role="user", content="عندي صداع جامد من امبارح"))
    return st


def test_sessions_and_aliases_survive_restart_encrypted(url):
    db, _, store = start(url)
    store.save(session("s1"))
    store.set_alias("sms:01000000001", "s1")
    dump = json.dumps(raw_rows(db, dbmod.sessions) + raw_rows(db, dbmod.session_aliases), default=str,
                      ensure_ascii=False)
    assert "صداع" not in dump and "01000000001" not in dump

    _, _, store2 = start(url)
    assert store2.get("s1").messages[0].content == "عندي صداع جامد من امبارح"
    assert store2.get_alias("sms:01000000001") == "s1"


def test_forget_and_purge_delete_rows(url):
    db, _, store = start(url)
    store.save(session("s1"))
    store.save(session("s2", pid="P0003"))
    store.set_alias("sms:01000000001", "s1")
    store.forget_patient("P0001")
    store.expire_idle(idle_seconds=0, purge_seconds=0)
    assert raw_rows(db, dbmod.sessions) == [] and raw_rows(db, dbmod.session_aliases) == []


def test_restored_open_page_is_flagged_and_purgeable(url, caplog):
    _, _, store = start(url)
    st = session("s1")
    st.escalation = EscalationOutput(paged=True, page_id="PG1", status="open", reason="emergency", sla_target_seconds=30)
    store.save(st)
    _, _, store2 = start(url)
    assert store2.restored_open_pages == {"s1"}
    assert "no longer tracked" in caplog.text
    assert store2.expire_idle(idle_seconds=0, purge_seconds=0)["purged"] == ["s1"]


# --------------------------------------------------------------------------- #
# Key rotation
# --------------------------------------------------------------------------- #
def test_key_rotation(url):
    db, repo, store = start(url)
    store.save(session("s1"))
    new = "knew:" + new_key_spec().split(":")[1]

    db2 = open_db(url, new, old=[KEY])                # new key current, old one decrypt-only
    counts = db2.rotate()
    assert counts["patients"] > 10 and counts["sessions"] == 1
    assert set(db2.key_usage()) == {"knew"}

    _, repo3, store3 = start(url, key=new)            # old key gone: still readable
    assert repo3.lookup(phone="01000000001") and store3.get("s1") is not None
    with pytest.raises(DecryptionError):
        open_db(url, KEY).load_patients()


def test_two_keys_same_id_rejected():
    kid = KEY.split(":")[0]
    with pytest.raises(KeyConfigError, match="share the id"):
        FieldCipher(KEY, [f"{kid}:{new_key_spec().split(':')[1]}"])


# --------------------------------------------------------------------------- #
# Appointments
# --------------------------------------------------------------------------- #
def test_bookings_survive_restart_and_block_double_booking(url, clock):
    from datetime import timedelta

    from apps.agents.shared.calendar import MockCalendar, SlotUnavailableError
    db = open_db(url)
    cal = MockCalendar.from_file(clock=clock, appointments=db.load_appointments(), persist=db.save_appointment)
    slot = cal.find_slots("general_practice", clock(), clock() + timedelta(days=3))[0]
    appt = cal.book_slot("P0001", slot.slot_id)
    other = cal.book_slot("P0003", cal.find_slots("general_practice", clock(), clock() + timedelta(days=3))[0].slot_id)
    cal.cancel_slot(other.appointment_id)
    dump = json.dumps(raw_rows(db, dbmod.appointments), default=str, ensure_ascii=False)
    assert slot.doctor_name not in dump

    db2 = open_db(url)
    cal2 = MockCalendar.from_file(clock=clock, appointments=db2.load_appointments(), persist=db2.save_appointment)
    with pytest.raises(SlotUnavailableError):
        cal2.book_slot("P0003", slot.slot_id)            # still taken after the restart
    assert cal2.book_slot("P0001", slot.slot_id).appointment_id == appt.appointment_id   # idempotent
    assert cal2.active_appointment("P0001", "general_practice").appointment_id == appt.appointment_id
    new = cal2.book_slot("P0003", other.slot.slot_id)    # the cancelled slot is free again
    assert new.appointment_id not in (appt.appointment_id, other.appointment_id)


# --------------------------------------------------------------------------- #
# The whole app, restarted
# --------------------------------------------------------------------------- #
def test_app_restart_keeps_conversation_booking_and_audit(url, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from apps.api import deps
    from apps.api.main import app
    s = get_settings()
    for k, v in {"database_url": url, "data_encryption_key": KEY, "chroma_persist_dir": str(tmp_path / "chroma"),
                 "chat_phone_verification": False, "symptom_extractor": "keyword"}.items():
        monkeypatch.setattr(s, k, v)

    def boot():
        deps.get_services.cache_clear()
        return TestClient(app, headers={"X-Staff-Key": s.staff_api_key})

    try:
        with boot() as c:
            r = c.post("/chat", json={"text": "my back has been hurting for a week, moderate pain",
                                      "phone": "01000000001", "language": "en"}).json()
            sid = r["session_id"]
            assert r["awaiting"] == "slot", r
        with boot() as c:                                # new process state, same database
            r = c.post("/chat", json={"session_id": sid, "text": "1"}).json()
            assert r["appointment"]["appointment_id"] and r["end_session"]
            appt_id = r["appointment"]["appointment_id"]
        with boot() as c:
            services = deps.get_services()
            assert services.calendar._appointments[appt_id].status == "booked"
            assert c.get(f"/admin/sessions/{sid}/trace").status_code == 200
            assert services.orchestrator.repo.audit.verify()
    finally:
        deps.get_services.cache_clear()
