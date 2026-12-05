"""Phase 5 hardening: phone verification, staff API, session expiry, observability."""
import re
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from apps.agents.keyword_extractor import FallbackExtractor, KeywordSymptomExtractor
from apps.agents.shared.schemas import PatientRef, SessionState, Symptom, SymptomSet
from apps.api.deps import get_orchestrator, get_session_store
from apps.api.main import app
from apps.observability.logging import redact
from apps.observability.traces import format_trace
from tests.conftest import STAFF_HEADERS


def code_from(outbox):
    return re.search(r"\b(\d{6})\b", outbox.messages[-1]["body"]).group(1)


def ss(*symptoms):
    return SymptomSet(symptoms=[Symptom(name=n, severity=s, duration_hours=d) for n, s, d in symptoms])


@pytest.fixture
def client_for(make_orchestrator, store):
    clients = []

    def _make(orch):
        app.dependency_overrides.update({get_orchestrator: lambda: orch, get_session_store: lambda: store})
        c = TestClient(app, headers=STAFF_HEADERS)
        c.__enter__()
        clients.append(c)
        return c

    yield _make
    for c in clients:
        c.__exit__(None, None, None)
    app.dependency_overrides.clear()


# --------------------------------------------------------------------------- #
# Phone verification (chat)
# --------------------------------------------------------------------------- #
async def test_otp_happy_path_opens_file(make_orchestrator, sms_outbox):
    orch = make_orchestrator(ss(("headache", 4, 5)), verify_phone=True)
    st = SessionState(session_id="o1", channel="chat", patient=PatientRef(language="en"))
    st, r = await orch.handle(st, "I have a headache, my number is 01000000001")
    assert st.pending_question == "otp" and "010*****001" in r[-1].content and "Ahmed" not in r[-1].content
    sms = sms_outbox.messages[-1]
    assert sms["to"] == "+201000000001" and "Never share" in sms["body"]
    st, r = await orch.handle(st, f"code is {code_from(sms_outbox)}")
    assert st.patient.phone_verified and r[0].content == "Welcome back, Ahmed."
    assert st.history is not None and st.history.found
    assert all(code_from(sms_outbox) not in str(t) for t in st.trace)        # the code is never stored


async def test_otp_arabic_digits_and_one_wrong_try(make_orchestrator, sms_outbox):
    orch = make_orchestrator(ss(("headache", 4, 5)), verify_phone=True)
    st = SessionState(session_id="o2", channel="chat", patient=PatientRef(phone="01000000001"))
    st, _ = await orch.handle(st, "عندي صداع")
    st, r = await orch.handle(st, "000000")
    assert "مش صح" in r[0].content and st.pending_question == "otp"
    arabic = code_from(sms_outbox).translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩"))
    st, r = await orch.handle(st, arabic)
    assert st.patient.phone_verified and "Ahmed" in r[0].content


async def test_otp_expired_code_is_refused(make_orchestrator, sms_outbox):
    orch = make_orchestrator(ss(("headache", 4, 5)), verify_phone=True)
    st = SessionState(session_id="o3", channel="chat", patient=PatientRef(phone="01000000001"))
    st, _ = await orch.handle(st, "عندي صداع")
    st.otp["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    st, r = await orch.handle(st, code_from(sms_outbox))
    assert not st.patient.phone_verified and st.patient.patient_id is None and "مقدرتش" in r[0].content


async def test_otp_sms_failure_continues_unidentified(make_orchestrator):
    orch = make_orchestrator(ss(("headache", 4, 5)), verify_phone=True)

    class Down:
        async def send(self, to, body):
            raise ConnectionError("twilio down")

    orch.communication.sender = Down()
    st = SessionState(session_id="o4", channel="chat", patient=PatientRef(phone="01000000001"))
    st, r = await orch.handle(st, "عندي صداع")
    assert st.patient.phone is None and st.pending_question == "consent"


async def test_voice_caller_id_needs_no_otp(make_orchestrator, sms_outbox):
    orch = make_orchestrator(ss(("headache", 4, 5)), verify_phone=True)
    st = SessionState(session_id="o5", channel="voice",
                      patient=PatientRef(phone="01000000001", phone_verified=True))
    st, r = await orch.handle(st, "عندي صداع")
    assert sms_outbox.messages == [] and "Ahmed" in r[0].content


async def test_emergency_during_otp_is_still_immediate(make_orchestrator):
    orch = make_orchestrator(verify_phone=True)
    st = SessionState(session_id="o6", channel="chat", patient=PatientRef(phone="01000000001"))
    st, _ = await orch.handle(st, "عندي صداع")
    st, r = await orch.handle(st, "مش قادر اتنفس")
    assert st.triage.band == "red" and "(unverified)" in orch.escalation.pager.get(st.escalation.page_id).summary


# --------------------------------------------------------------------------- #
# Keyword extractor / fallback
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text,names,severity,duration", [
    ("عندي سخونية وكحة من يومين", {"fever", "cough"}, 5, 48),
    ("very bad stomach pain since this morning", {"abdominal_pain"}, 8, 6),
    ("صداع خفيف من ٣ أيام", {"headache"}, 3, 72),
    ("I feel strange", set(), None, None),
])
def test_keyword_extractor(text, names, severity, duration):
    out = KeywordSymptomExtractor().extract(text)
    assert {s.name for s in out.symptoms} == names
    if names:
        assert out.symptoms[0].severity == severity and out.symptoms[0].duration_hours == duration


def test_keyword_extractor_age_and_pregnancy():
    k = KeywordSymptomExtractor()
    assert k.extract("my 2 year old son has a fever").age == 2
    assert k.extract("ابني الرضيع سخن").age == 0
    assert k.extract("أنا حامل وعندي مغص").pregnant is True


async def test_fallback_extractor_uses_keywords_when_llm_fails():
    class Broken:
        async def __call__(self, messages):
            raise RuntimeError("quota exceeded")

    from apps.agents.shared.schemas import Message
    fb = FallbackExtractor(Broken(), KeywordSymptomExtractor())
    out = await fb([Message(role="user", content="عندي كحة")])
    assert [s.name for s in out.symptoms] == ["cough"] and fb.last_used == "keyword" and fb.failures == 1


async def test_trace_records_extractor(make_orchestrator):
    orch = make_orchestrator(extractor=KeywordSymptomExtractor())
    st = SessionState(session_id="k1", channel="chat", patient=PatientRef(phone="01000000001",
                                                                           phone_verified=True))
    st, _ = await orch.handle(st, "عندي كحة خفيفة من امبارح")
    assert [t["extractor"] for t in st.trace if t.get("agent") == "triage"] == ["keyword"]


# --------------------------------------------------------------------------- #
# Session expiry (no orphan sessions)
# --------------------------------------------------------------------------- #
def test_idle_sessions_are_closed_then_purged(store):
    st = SessionState(session_id="idle", channel="chat")
    store.save(st)
    store.set_alias("sms:010", "idle")
    now = time.monotonic()
    assert store.expire_idle(1800, 86400, now=now + 10) == {"closed": [], "purged": []}
    assert store.expire_idle(1800, 86400, now=now + 1801)["closed"] == ["idle"]
    assert store.get("idle").end_reason == "timeout"
    assert store.expire_idle(1800, 86400, now=now + 86401)["purged"] == ["idle"]
    assert store.get("idle") is None and store.get_alias("sms:010") is None


async def test_session_with_open_page_is_not_purged(make_orchestrator, store):
    orch = make_orchestrator(sla_seconds=60)
    st, _ = await orch.handle(SessionState(session_id="em", channel="chat"), "مش قادر اتنفس")
    store.save(st)
    assert store.expire_idle(0, 0, now=time.monotonic() + 10**6)["purged"] == []


# --------------------------------------------------------------------------- #
# Staff API + observability
# --------------------------------------------------------------------------- #
def test_staff_api_disabled_without_key(monkeypatch):
    from apps.agents.shared.config import get_settings
    monkeypatch.setattr(get_settings(), "staff_api_key", "")
    with TestClient(app) as c:
        assert c.get("/pages", headers=STAFF_HEADERS).status_code == 403


def test_session_trace_and_list(client_for, make_orchestrator):
    c = client_for(make_orchestrator(ss(("fever", 6, 48), ("cough", 4, 48))))
    sid = c.post("/chat", json={"text": "عندي سخونية وكحة", "phone": "01100000002"}).json()["session_id"]
    c.post("/chat", json={"session_id": sid, "text": "ايوه"})
    t = c.get(f"/admin/sessions/{sid}/trace").json()
    assert t["band"] == "yellow" and t["consent"] is True
    assert any("Triage" in line and "band=yellow" in line for line in t["trace"])
    assert not any("سخونية" in line for line in t["trace"])          # no message text
    assert [s["session_id"] for s in c.get("/admin/sessions?active=true").json()] == [sid]
    assert c.get("/admin/sessions/nope/trace").status_code == 404


def test_metrics_endpoint_counts_turns_and_bands(client_for, make_orchestrator):
    from apps.observability.metrics import REGISTRY
    before = REGISTRY.get_sample_value("patientai_triage_total",
                                       {"band": "red", "next_action": "escalate_emergency", "extractor": "none"}) or 0
    c = client_for(make_orchestrator())
    r = c.post("/chat", json={"text": "my father passed out", "language": "en"})
    assert r.headers["X-Request-ID"]
    body = c.get("/metrics").text
    assert "patientai_turn_seconds_bucket" in body and 'route="/chat"' in body
    after = REGISTRY.get_sample_value("patientai_triage_total",
                                      {"band": "red", "next_action": "escalate_emergency", "extractor": "none"})
    assert after == before + 1


def test_redact():
    assert redact("call 01000000001 or +201112345678") == "call 010*****001 or +2011*****678"


def test_format_trace_reads_like_docs():
    st = SessionState(session_id="t", channel="voice")
    st.trace.append({"agent": "triage", "ts": "2026-06-14T10:00:00+00:00", "band": "red", "risk_score": 1.0,
                     "next_action": "escalate_emergency", "cited_chunks": ["RF-001"], "red_flags": ["x"]})
    lines = format_trace(st)
    assert lines[0].startswith("[") and "channel=voice" in lines[0] and "band=red" in lines[1]
