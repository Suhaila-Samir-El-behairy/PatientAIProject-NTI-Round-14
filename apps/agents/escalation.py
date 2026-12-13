"""Escalation Agent (docs section 5.2.1, contract 6).

- emergency (red flag / red band): page the on-call chain. The patient gets
  emergency instructions immediately; an SLA watchdog runs in the background
  and pages the next contact whenever one does not acknowledge within the SLA
  (on-call doctor -> backup -> charge nurse).
- no_urgent_slot (orange, no slot in time): same, with the urgent-review chain.
- handoff_human: queued for a reception call-back (no pager, no watchdog).
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from apps.agents.base import Agent
from apps.agents.shared.backends import PagerBackend
from apps.agents.shared.config import get_settings
from apps.agents.shared.pager import Page
from apps.agents.shared.schemas import EscalationOutput, SessionState

log = logging.getLogger(__name__)
Reason = Literal["emergency", "no_urgent_slot", "handoff_human"]
UpdateCallback = Callable[[str, EscalationOutput], None]


class EscalationAgent(Agent):
    name = "escalation"
    description = "Pages the on-call clinician with an SBAR summary and enforces the acknowledgment SLA."
    tools = ["page_clinician", "send_summary", "open_voice_bridge"]
    memory_scopes = ["session:read", "audit:write"]

    def __init__(self, pager: PagerBackend, sla_seconds: float | None = None,
                 on_update: UpdateCallback | None = None):
        self.pager = pager
        self.sla_seconds = sla_seconds if sla_seconds is not None else get_settings().emergency_sla_seconds
        self.on_update = on_update
        self._tasks: set[asyncio.Task] = set()

    async def run(self, state: SessionState, reason: Reason = "emergency") -> SessionState:
        state.current_step = "escalate"
        priority = {"emergency": "emergency", "no_urgent_slot": "urgent", "handoff_human": "routine"}[reason]
        page = self.pager.create(state.session_id, reason, priority, self.sbar(state, reason),
                                 state.patient.phone)
        first = page.chain[0]
        if reason == "handoff_human":
            self.pager.send(page, first, method="reception_queue")
            page.status = "queued"
        else:
            self.pager.send(page, first, method="pager")
            task = asyncio.create_task(self._watchdog(page))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        state.escalation = self.output_for(page)
        state.trace.append({"agent": self.name, "ts": datetime.now(UTC).isoformat(),
                            "decision": "paged" if reason != "handoff_human" else "queued_callback",
                            "page_id": page.page_id, "reason": reason, "contact": first.contact_id})
        return state

    # ------------------------------------------------------------------ #
    async def _watchdog(self, page: Page) -> None:
        try:
            for i, contact in enumerate(page.chain):
                if i > 0:
                    log.warning("page %s not acknowledged in %ss, escalating to %s",
                                page.page_id, self.sla_seconds, contact.contact_id)
                    self.pager.send(page, contact, method="pager+call")
                    self._notify(page)
                if await self.pager.wait_for_ack(page, self.sla_seconds):
                    break
            else:
                page.status = "unacknowledged"
                log.critical("page %s unacknowledged by the whole chain", page.page_id)
            self._notify(page)
        except Exception:   # never let a watchdog crash silently
            log.exception("escalation watchdog failed for %s", page.page_id)

    def _notify(self, page: Page) -> None:
        if self.on_update is not None:
            self.on_update(page.session_id, self.output_for(page))

    def output_for(self, page: Page) -> EscalationOutput:
        last = page.attempts[-1] if page.attempts else {}
        ack_s = ((page.acknowledged_at - page.created_at).total_seconds()
                 if page.acknowledged_at else None)
        sla = self.sla_seconds if page.reason != "handoff_human" else \
            get_settings().reception_callback_minutes * 60
        return EscalationOutput(
            paged=True, page_id=page.page_id, reason=page.reason, status=page.status,
            attempts=list(page.attempts),
            clinician_id=page.acknowledged_by or last.get("contact_id"),
            clinician_name=next((c.name for c in page.chain
                                 if c.contact_id == (page.acknowledged_by or last.get("contact_id"))), None),
            specialty="emergency" if page.reason == "emergency" else None,
            page_method=last.get("method"), acknowledged_at=page.acknowledged_at,
            acknowledgment_seconds=int(ack_s) if ack_s is not None else None,
            summary_sent=True, sla_target_seconds=int(sla),
            sla_met=(ack_s <= sla) if ack_s is not None else
                    (False if page.status == "unacknowledged" else None),
        )

    async def drain(self) -> None:
        """Wait for running watchdogs (tests / shutdown)."""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    # ------------------------------------------------------------------ #
    @staticmethod
    def sbar(state: SessionState, reason: str) -> str:
        """Situation-Background-Assessment-Recommendation summary (data-minimised)."""
        t, h, p = state.triage, state.history, state.patient
        who = ", ".join(x for x in [
            p.name or "unidentified patient",
            f"{h.age}y" if h and h.age is not None else None,
            {"M": "male", "F": "female"}.get(h.sex) if h and h.sex else None,
        ] if x)
        situation = (f"{reason.replace('_', ' ')}: band={t.band} score={t.risk_score:.2f}"
                     + (f" red_flags={t.red_flags}" if t.red_flags else "")) if t else reason
        if h and h.conditions is not None and p.consent_granted:
            background = (f"conditions={h.conditions or 'none'}; meds={h.medications or 'none'}; "
                          f"allergies={h.allergies or 'none'}")
        else:
            background = "history not available (no consent / not identified)"
        assessment = f"{t.reasoning_trace}; cites={t.cited_chunks}" if t else "patient asked for a person"
        recommendation = {
            "emergency": "Immediate call-back. Patient told to call 123 / go to nearest ER.",
            "no_urgent_slot": "Urgent clinician call-back today; no slot within 24 h.",
            "handoff_human": "Reception call-back.",
        }[reason]
        return (f"S: {who}; {situation} | B: {background} | A: {assessment} | "
                f"R: {recommendation} | phone={p.phone or 'unknown'}"
                f"{'' if p.phone_verified or not p.phone else ' (unverified)'} | lang={p.language}")
