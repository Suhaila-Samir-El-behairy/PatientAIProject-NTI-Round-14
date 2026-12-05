"""Orchestrator: the LangGraph state machine (docs section 5.3).

One ``handle()`` call = one patient turn. The graph runs from the session's
current step until it needs the patient's input (``pending_question``) or the
session ends. Every node writes the name of the next node into
``state.next_agent`` (None = stop and wait), so routing is explicit and traced.

    START -> [red flag?] emergency -> escalate -> confirm
          -> [wants human?] handoff -> escalate -> confirm
          -> intake -> identify -> consent -> history -> triage
                          triage -> self_care | schedule | escalate -> confirm
                          consent -(no)-> refuse
Red flags are checked on every turn, at any step, even before consent
(vital-interest exception: emergency instructions, no clinical history read).
"""
from __future__ import annotations

from datetime import datetime, timezone

from langgraph.graph import END, START, StateGraph

from apps.agents.history import HistoryAgent
from apps.agents.shared import prompts
from apps.agents.shared.config import get_settings
from apps.agents.shared.guardrails import RedFlagDetector, get_detector
from apps.agents.shared.parsing import parse_consent, parse_phone
from apps.agents.shared.patients import PatientRepository
from apps.agents.shared.schemas import EscalationOutput, Message, SessionState, SymptomSet
from apps.agents.triage import TriageAgent

MAX_PHONE_TRIES = 3
MAX_CONSENT_TRIES = 2
PHASE3_STUB = "pending Phase 3 (scheduling / pager integration)"

ACTION_TO_NODE = {
    "self_care": "self_care",
    "schedule_routine": "schedule",
    "schedule_urgent": "schedule",
    "escalate_emergency": "escalate",
    "handoff_human": "escalate",
}


def _lang(state: SessionState) -> str:
    return "en" if state.patient.language == "en" else "ar"


def _last_user_text(state: SessionState) -> str:
    return next((m.content for m in reversed(state.messages) if m.role == "user"), "")


class Orchestrator:
    name = "orchestrator"

    def __init__(self, repo: PatientRepository, history: HistoryAgent, triage: TriageAgent,
                 detector: RedFlagDetector | None = None, hospital_name: str | None = None):
        self.repo = repo
        self.history = history
        self.triage = triage
        self.detector = detector or get_detector()
        self.hospital_name = hospital_name or get_settings().pilot_hospital_name
        self.graph = self._build()

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #
    async def handle(self, state: SessionState, text: str) -> tuple[SessionState, list[Message]]:
        """Process one user message. Returns the new state and the assistant replies.

        Works on a copy: if anything fails, the caller's state is unchanged.
        """
        state = state.model_copy(deep=True)
        n_before = len(state.messages)
        state.messages.append(Message(role="user", content=text))
        state.next_agent = None
        result = SessionState.model_validate(await self.graph.ainvoke(state))
        replies = [m for m in result.messages[n_before:] if m.role == "assistant"]
        return result, replies

    # ------------------------------------------------------------------ #
    # Graph
    # ------------------------------------------------------------------ #
    def _build(self):
        nodes = {
            "intake": self._intake, "identify": self._identify, "consent": self._consent,
            "history": self._history, "triage": self._triage, "self_care": self._self_care,
            "schedule": self._schedule, "escalate": self._escalate, "emergency": self._emergency,
            "handoff": self._handoff, "refuse": self._refuse, "confirm": self._confirm,
            "ended": self._ended,
        }
        g = StateGraph(SessionState)
        for name, fn in nodes.items():
            g.add_node(name, fn)
        targets = {n: n for n in nodes} | {END: END}
        g.add_conditional_edges(START, self._route_turn, targets)
        for name in nodes:
            g.add_conditional_edges(name, lambda s: s.next_agent or END, targets)
        return g.compile()

    def _route_turn(self, state: SessionState) -> str:
        """Entry router: safety checks first, then resume at the current step."""
        if state.end_session:
            return "ended"
        scan = self.detector.scan(_last_user_text(state))
        if scan.is_emergency:
            return "emergency"
        if scan.wants_human:
            return "handoff"
        return {"intake": "intake", "identify": "identify", "consent": "consent",
                "triage": "triage"}.get(state.current_step, "triage")

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _say(self, state: SessionState, key: str, **fmt) -> None:
        text = prompts.ORCHESTRATOR_MESSAGES[key][_lang(state)].format(**fmt)
        state.messages.append(Message(role="assistant", content=text, agent=self.name))

    def _say_text(self, state: SessionState, text: str, agent: str) -> None:
        state.messages.append(Message(role="assistant", content=text, agent=agent))

    def _goto(self, state: SessionState, node: str | None, reason: str = "") -> dict:
        state.next_agent = node
        state.trace.append({
            "agent": "orch", "ts": datetime.now(timezone.utc).isoformat(),
            "step": state.current_step,
            "decision": (f"route_to_{node}" if node else
                         "end_session" if state.end_session else f"await_{state.pending_question}"),
            "reason": reason,
        })
        return dict(state)

    def _wait(self, state: SessionState, question: str, reason: str = "") -> dict:
        state.pending_question = question
        return self._goto(state, None, reason)

    # ------------------------------------------------------------------ #
    # Nodes
    # ------------------------------------------------------------------ #
    async def _intake(self, state: SessionState) -> dict:
        state.current_step = "identify"
        return self._goto(state, "identify", f"channel={state.channel}, lang={state.patient.language}")

    async def _identify(self, state: SessionState) -> dict:
        state.current_step = "identify"
        phone = state.patient.phone or parse_phone(_last_user_text(state))
        if not phone:
            if state.pending_question == "phone":
                tries = state.retries.get("phone", 0) + 1
                state.retries["phone"] = tries
                if tries >= MAX_PHONE_TRIES:
                    state.pending_question = None
                    self._say(state, "no_phone_continue")
                    state.current_step = "consent"
                    return self._goto(state, "consent", "no phone after retries; continue unidentified")
                self._say(state, "invalid_phone")
            else:
                self._say(state, "ask_phone")
            return self._wait(state, "phone", "need phone to identify patient")

        state.pending_question = None
        state.patient.phone = phone
        found = self.repo.lookup(phone=phone)      # identity only: allowed before consent
        if found:
            rec = found[0]
            state.patient.patient_id, state.patient.name = rec["patient_id"], rec["name"]
            first = rec["name"].split()[0] if rec.get("name") else ""
            sep = ", " if _lang(state) == "en" else " يا "
            self._say(state, "greet_returning", name=f"{sep}{first}" if first else "")
            reason = f"returning patient {rec['patient_id']}"
        else:
            rec = self.repo.register(phone, language=state.patient.language)
            state.patient.patient_id = rec["patient_id"]
            self._say(state, "greet_new")
            reason = f"registered new patient {rec['patient_id']}"
        if self.repo.has_consent(state.patient.patient_id):
            state.patient.consent_granted = True
            state.patient.consent_scope = ["clinical"]
        state.current_step = "consent"
        return self._goto(state, "consent", reason)

    async def _consent(self, state: SessionState) -> dict:
        state.current_step = "consent"
        if state.patient.consent_granted:
            state.pending_question = None
            state.current_step = "history"
            return self._goto(state, "history", "consent on record")

        if state.pending_question != "consent":
            self._say(state, "ask_consent")
            return self._wait(state, "consent", "ask for clinical consent")

        answer = parse_consent(_last_user_text(state))
        pid = state.patient.patient_id
        if answer == "yes":
            if pid:
                self.repo.record_consent(pid, "clinical", granted=True)
            state.patient.consent_granted = True
            state.patient.consent_scope = ["clinical"]
            state.pending_question = None
            self._say(state, "consent_thanks")
            state.current_step = "history"
            return self._goto(state, "history", "consent granted")

        tries = state.retries.get("consent", 0) + 1
        state.retries["consent"] = tries
        if answer == "no" or tries >= MAX_CONSENT_TRIES:
            if pid:
                self.repo.record_consent(pid, "clinical", granted=False)
            state.pending_question = None
            return self._goto(state, "refuse",
                              "consent denied" if answer == "no" else "no clear consent answer")
        self._say(state, "consent_unclear")
        return self._wait(state, "consent", "consent answer unclear")

    async def _history(self, state: SessionState) -> dict:
        state = await self.history.run(state)
        state.current_step = "triage"
        return self._goto(state, "triage", "profile loaded before triage")

    async def _triage(self, state: SessionState) -> dict:
        state.pending_question = None
        state = await self.triage.run(state)
        out = state.triage
        if out.next_action == "need_more_info":
            return self._wait(state, "triage", "triage needs more information")
        node = ACTION_TO_NODE[out.next_action]
        state.current_step = {"self_care": "self_care", "schedule": "schedule",
                              "escalate": "escalate"}[node]
        return self._goto(state, node, f"band={out.band} action={out.next_action}")

    async def _emergency(self, state: SessionState) -> dict:
        """Red flag at any step: deterministic triage (no LLM, no history read needed)."""
        text = "\n".join(m.content for m in state.messages if m.role == "user")
        state.triage = self.triage.assess(text, SymptomSet(), state.history)
        state.pending_question = None
        state.current_step = "escalate"
        return self._goto(state, "escalate", f"red flags {state.triage.red_flags}")

    async def _handoff(self, state: SessionState) -> dict:
        state.pending_question = None
        state.current_step = "escalate"
        state.end_reason = "handoff_human"
        return self._goto(state, "escalate", "patient asked for a human")

    async def _self_care(self, state: SessionState) -> dict:
        self._say_text(state, self._triage_text(state), "triage")
        state.current_step = "confirm"
        return self._goto(state, "confirm", "self-care advice given")

    async def _schedule(self, state: SessionState) -> dict:
        # Phase 3 replaces this with the Scheduling Agent (find_slots / book_slot).
        self._say_text(state, self._triage_text(state), "triage")
        self._say(state, "schedule_pending")
        state.trace.append({"agent": "scheduling", "decision": "stub", "note": PHASE3_STUB,
                            "urgency": state.triage.next_action if state.triage else None})
        state.current_step = "confirm"
        return self._goto(state, "confirm", "booking requested")

    async def _escalate(self, state: SessionState) -> dict:
        # Phase 3 replaces this with the Escalation Agent (page_clinician + SLA timer).
        triage = state.triage
        if triage and triage.next_action == "escalate_emergency":
            self._say_text(state, self._triage_text(state), "escalation")
            state.end_reason = "emergency"
        else:
            text = prompts.ACTION_TEMPLATES["handoff_human"][_lang(state)]
            self._say_text(state, text, "escalation")
            state.end_reason = state.end_reason or "handoff_human"
        state.escalation = EscalationOutput(paged=False, error=PHASE3_STUB,
                                            sla_target_seconds=get_settings().emergency_sla_seconds)
        state.current_step = "confirm"
        return self._goto(state, "confirm", state.end_reason)

    async def _refuse(self, state: SessionState) -> dict:
        self._say(state, "refuse")
        state.current_step = "refuse"
        state.end_session = True
        state.end_reason = "consent_denied"
        return self._goto(state, None, "consent denied: end session")

    async def _confirm(self, state: SessionState) -> dict:
        self._say(state, "closing", hospital=self.hospital_name)
        state.current_step = "end"
        state.end_session = True
        state.pending_question = None
        state.end_reason = state.end_reason or (state.triage.next_action if state.triage else "done")
        return self._goto(state, None, "session complete")

    async def _ended(self, state: SessionState) -> dict:
        self._say(state, "session_ended")
        return self._goto(state, None, "message after session end")

    @staticmethod
    def _triage_text(state: SessionState) -> str:
        t = state.triage
        return t.explanation_en if state.patient.language == "en" else t.explanation_ar
