"""Phase 2 exit criterion: every orchestrator state transition is covered."""
import pytest

from apps.agents.shared.schemas import PatientRef, SessionState, Symptom, SymptomSet

FEVER_COUGH = SymptomSet(symptoms=[Symptom(name="fever", severity=6, duration_hours=48),
                                   Symptom(name="cough", severity=4, duration_hours=48)])   # yellow
MILD_COLD = SymptomSet(symptoms=[Symptom(name="runny_nose", severity=3, duration_hours=24)])  # green
SEVERE_ABDO = SymptomSet(symptoms=[Symptom(name="abdominal_pain", severity=8, duration_hours=12)])  # orange
NO_DETAILS = SymptomSet(symptoms=[Symptom(name="cough", severity=None, duration_hours=None)])


def new_state(phone=None, lang="ar-EG") -> SessionState:
    return SessionState(session_id="t", channel="chat", patient=PatientRef(phone=phone, language=lang))


async def converse(orch, state, *turns):
    """Run several user turns; return final state and all replies (flattened)."""
    replies = []
    for text in turns:
        state, r = await orch.handle(state, text)
        replies.extend(m.content for m in r)
    return state, replies


def decisions(state):
    return [t["decision"] for t in state.trace if t.get("agent") == "orch"]


def no_orphan(state):
    """Every session is either finished or explicitly waiting for the patient."""
    return state.end_session or state.pending_question is not None


# --------------------------------------------------------------------------- #
# Intake -> Identify
# --------------------------------------------------------------------------- #
async def test_intake_asks_for_phone(make_orchestrator):
    state, replies = await converse(make_orchestrator(), new_state(), "عندي سخونية")
    assert state.current_step == "identify" and state.pending_question == "phone"
    assert "رقم موبايلك" in replies[0]
    assert decisions(state) == ["route_to_identify", "await_phone"]


async def test_invalid_phone_reasks_then_continues_unidentified(make_orchestrator):
    state, replies = await converse(make_orchestrator(), new_state(lang="en"),
                                    "I have a fever", "123", "abc", "no idea")
    assert sum("couldn't read" in r for r in replies) == 2
    assert "continue without opening your file" in replies[-2]
    assert state.patient.patient_id is None
    assert state.pending_question == "consent"


async def test_phone_from_channel_skips_question(make_orchestrator):
    state, replies = await converse(make_orchestrator(), new_state(phone="01100000002"), "سخونية")
    assert "يا Mona" in replies[0]
    assert state.pending_question == "consent"


async def test_new_phone_registers_patient(make_orchestrator, repo):
    state, replies = await converse(make_orchestrator(), new_state(lang="en"), "fever", "01099999999")
    assert state.patient.patient_id == "P0051"
    assert "new file" in replies[1]
    assert state.pending_question == "consent"


# --------------------------------------------------------------------------- #
# Consent
# --------------------------------------------------------------------------- #
async def test_consent_on_record_skips_question(make_orchestrator):
    state, replies = await converse(make_orchestrator(FEVER_COUGH), new_state(phone="01000000001"),
                                    "عندي سخونية وكحة")
    assert not any("موافق؟" in r for r in replies)
    assert "route_to_history" in decisions(state)
    assert state.history.conditions          # clinical profile loaded


async def test_consent_yes_full_journey(make_orchestrator, repo):
    state, replies = await converse(make_orchestrator(FEVER_COUGH), new_state(),
                                    "عندي سخونية وكحة من يومين", "01100000002", "ايوه", "١")
    assert decisions(state) == [
        "route_to_identify", "await_phone", "route_to_consent", "await_consent",
        "route_to_history", "route_to_triage", "route_to_schedule", "await_slot",
        "route_to_confirm", "end_session",
    ]
    assert state.scheduling.status == "booked" and "تم الحجز" in replies[-2]
    assert state.end_session and state.current_step == "end"
    assert state.triage.band == "yellow"
    assert repo.has_consent("P0002")
    assert [e.action for e in repo.audit.entries] == ["consent_granted", "read_clinical"]
    assert repo.audit.verify()


async def test_consent_no_refuses(make_orchestrator, repo):
    state, replies = await converse(make_orchestrator(), new_state(phone="01100000002"), "سخونية", "لأ")
    assert state.end_session and state.current_step == "refuse"
    assert state.end_reason == "consent_denied"
    assert "١٢٣" in replies[-1]
    assert state.history is None and state.triage is None
    assert not any(e.action == "read_clinical" for e in repo.audit.entries)


async def test_consent_unclear_reasks_then_refuses(make_orchestrator):
    orch = make_orchestrator()
    state, replies = await converse(orch, new_state(phone="01100000002"), "سخونية", "ايه؟")
    assert state.pending_question == "consent" and "أيوه أو لأ" in replies[-1]
    state, _ = await converse(orch, state, "مش فاهم")
    assert state.end_session and state.end_reason == "consent_denied"


# --------------------------------------------------------------------------- #
# Triage -> routing
# --------------------------------------------------------------------------- #
async def test_triage_need_more_info_waits_then_routes(make_orchestrator):
    orch = make_orchestrator(NO_DETAILS, FEVER_COUGH)
    state, replies = await converse(orch, new_state(phone="01000000001", lang="en"), "I have a cough")
    assert state.pending_question == "triage" and not state.end_session
    assert "From 0 to 10" in replies[-1]
    state, replies = await converse(orch, state, "about 6, since two days, also fever", "2")
    # Same symptoms are yellow for a healthy adult (test_consent_yes_full_journey); P0001 is
    # 65+ with hypertension + diabetes, so the History profile lifts it to orange.
    assert state.triage.band == "orange" and state.triage.next_action == "schedule_urgent"
    assert "age" in state.triage.reasoning_trace and "conditions" in state.triage.reasoning_trace
    assert state.end_session


async def test_green_routes_to_self_care(make_orchestrator):
    state, replies = await converse(make_orchestrator(MILD_COLD), new_state(phone="01200000003", lang="en"),
                                    "runny nose since yesterday")
    assert "route_to_self_care" in decisions(state)
    assert any("home care" in r and "not a diagnosis" in r for r in replies)
    assert replies[-1].startswith("Thank you for contacting Test Hospital")


async def test_orange_routes_to_urgent_schedule(make_orchestrator):
    state, replies = await converse(make_orchestrator(SEVERE_ABDO), new_state(phone="01200000003", lang="en"),
                                    "very bad stomach pain")
    assert state.triage.band == "orange" and state.triage.requires_clinician_review
    assert "route_to_schedule" in decisions(state)
    assert any("today" in r for r in replies)


async def test_triage_detects_handoff_from_llm(make_orchestrator):
    orch = make_orchestrator(SymptomSet(wants_human=True))
    state, replies = await converse(orch, new_state(phone="01200000003", lang="en"), "can a doctor call me")
    assert state.triage.next_action == "handoff_human"
    assert "route_to_escalate" in decisions(state)
    assert state.end_reason == "handoff_human"


# --------------------------------------------------------------------------- #
# Safety shortcuts (any step)
# --------------------------------------------------------------------------- #
async def test_red_flag_on_first_message_before_consent(make_orchestrator, repo):
    orch = make_orchestrator(SymptomSet(refuses_info=True))   # must never be called
    state, replies = await converse(orch, new_state(), "الحقوني ابويا عنده وجع في صدري جامد")
    assert decisions(state) == ["route_to_escalate", "route_to_confirm", "end_session"]
    assert state.triage.band == "red" and state.triage.red_flags == ["chest_pain"]
    assert state.history is None and not state.patient.consent_granted
    assert "١٢٣" in replies[0]
    assert orch.triage.extractor.calls == 0
    assert not any(e.action == "read_clinical" for e in repo.audit.entries)
    assert state.escalation is not None and state.end_reason == "emergency"


async def test_red_flag_while_waiting_for_consent(make_orchestrator):
    orch = make_orchestrator()
    state, _ = await converse(orch, new_state(phone="01100000002"), "تعبان")
    assert state.pending_question == "consent"
    state, replies = await converse(orch, state, "مش قادر اتنفس")
    assert state.triage.next_action == "escalate_emergency" and state.end_session


async def test_handoff_request_at_identify(make_orchestrator):
    state, replies = await converse(make_orchestrator(), new_state(), "سلام", "عايز اكلم حد")
    assert state.end_reason == "handoff_human" and state.end_session
    assert any("تتصل بالاستقبال" in r for r in replies)     # no phone yet -> call reception
    assert state.escalation.status == "queued"


# --------------------------------------------------------------------------- #
# Session lifecycle and robustness
# --------------------------------------------------------------------------- #
async def test_message_after_end(make_orchestrator):
    orch = make_orchestrator(MILD_COLD)
    state, _ = await converse(orch, new_state(phone="01200000003", lang="en"), "runny nose")
    state, replies = await converse(orch, state, "hello again")
    assert replies == ["This conversation has ended. Please start a new chat if you need anything else."]


async def test_failure_leaves_state_unchanged(make_orchestrator):
    orch = make_orchestrator(RuntimeError("GOOGLE_API_KEY is not set"))
    before = new_state(phone="01000000001")
    with pytest.raises(RuntimeError):
        await orch.handle(before, "عندي كحة")
    assert before.messages == [] and before.trace == []


@pytest.mark.parametrize("turns", [
    ["hi"], ["hi", "01000000001"], ["سخونية", "01100000002"], ["سخونية", "01100000002", "ايوه"],
    ["سخونية", "01100000002", "لا"], ["chest pain"],
])
async def test_no_orphan_sessions(make_orchestrator, turns):
    state, _ = await converse(make_orchestrator(NO_DETAILS), new_state(), *turns)
    assert no_orphan(state)


async def test_emergency_with_known_phone_names_patient_without_clinical_read(make_orchestrator, repo, pager):
    state, _ = await converse(make_orchestrator(), new_state(phone="01100000002"), "بتتشنج")
    assert state.patient.name == "Mona Ali" and not state.patient.consent_granted
    summary = pager.get(state.escalation.page_id).summary
    assert summary.startswith("S: Mona Ali") and "history not available" in summary
    assert not any(e.action == "read_clinical" for e in repo.audit.entries)
