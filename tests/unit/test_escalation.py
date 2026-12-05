import asyncio

import pytest

from apps.agents.escalation import EscalationAgent
from apps.agents.shared.schemas import HistoryOutput, PatientRef, SessionState, TriageOutput


def _state(consent=True) -> SessionState:
    triage = TriageOutput(risk_score=1.0, band="red", red_flags=["chest_pain"], next_action="escalate_emergency",
                          explanation_ar=".", explanation_en=".", cited_chunks=["RF-002"])
    history = HistoryOutput(found=True, patient_id="P0001", age=69, sex="M",
                            conditions=["hypertension"], medications=["amlodipine 5mg"])
    return SessionState(session_id="sess-1", channel="chat", triage=triage, history=history if consent else None,
                        patient=PatientRef(patient_id="P0001", name="Ahmed Hassan", phone="01000000001",
                                           consent_granted=consent))


class Updates(list):
    def __call__(self, session_id, out):
        self.append((session_id, out))


async def test_ack_within_sla(pager):
    updates = Updates()
    agent = EscalationAgent(pager, sla_seconds=1.0, on_update=updates)
    state = await agent.run(_state(), "emergency")
    esc = state.escalation
    assert esc.paged and esc.status == "open" and esc.clinician_id == "D011" and esc.page_method == "pager"
    pager.acknowledge(esc.page_id, "D011")
    await agent.drain()
    final = updates[-1][1]
    assert updates[-1][0] == "sess-1"
    assert final.status == "acknowledged" and final.sla_met is True and len(final.attempts) == 1


async def test_no_ack_walks_the_chain(pager):
    updates = Updates()
    agent = EscalationAgent(pager, sla_seconds=0.02, on_update=updates)
    state = await agent.run(_state(), "emergency")
    await agent.drain()
    final = updates[-1][1]
    assert [a["contact_id"] for a in final.attempts] == ["D011", "D012", "N001"]
    assert final.status == "unacknowledged" and final.sla_met is False


async def test_backup_acknowledges(pager):
    updates = Updates()
    agent = EscalationAgent(pager, sla_seconds=0.05, on_update=updates)
    state = await agent.run(_state(), "emergency")
    while len(pager.get(state.escalation.page_id).attempts) < 2:
        await asyncio.sleep(0.01)
    pager.acknowledge(state.escalation.page_id, "D012")
    await agent.drain()
    final = updates[-1][1]
    assert final.status == "acknowledged" and final.clinician_id == "D012"
    assert [a["contact_id"] for a in final.attempts] == ["D011", "D012"]


async def test_auto_ack_demo_mode(pager):
    pager.auto_ack_seconds = 0.01
    agent = EscalationAgent(pager, sla_seconds=1.0)
    state = await agent.run(_state(), "emergency")
    await agent.drain()
    assert pager.get(state.escalation.page_id).status == "acknowledged"


async def test_handoff_is_queued_without_watchdog(pager):
    agent = EscalationAgent(pager, sla_seconds=0.01)
    state = await agent.run(_state(), "handoff_human")
    assert state.escalation.status == "queued" and state.escalation.page_method == "reception_queue"
    assert not agent._tasks
    assert state.escalation.sla_target_seconds == 15 * 60


async def test_no_urgent_slot_uses_review_chain(pager):
    agent = EscalationAgent(pager, sla_seconds=1.0)
    state = await agent.run(_state(), "no_urgent_slot")
    page = pager.get(state.escalation.page_id)
    assert page.priority == "urgent" and page.attempts[0]["contact_id"] == "D003"
    pager.acknowledge(page.page_id, "D003")
    await agent.drain()


def test_sbar_respects_consent():
    with_consent = EscalationAgent.sbar(_state(consent=True), "emergency")
    without = EscalationAgent.sbar(_state(consent=False), "emergency")
    assert "hypertension" in with_consent and "69y" in with_consent
    assert "hypertension" not in without and "history not available" in without
    assert "red_flags=['chest_pain']" in without and "phone=01000000001" in without


async def test_page_is_audited(pager, repo):
    agent = EscalationAgent(pager, sla_seconds=1.0)
    state = await agent.run(_state(), "emergency")
    pager.acknowledge(state.escalation.page_id, "D011")
    await agent.drain()
    actions = [e.action for e in repo.audit.entries]
    assert actions[-2:] == ["page_sent", "page_acknowledged"] and repo.audit.verify()


def test_unknown_page(pager):
    from apps.agents.shared.pager import UnknownPageError
    with pytest.raises(UnknownPageError):
        pager.get("nope")
