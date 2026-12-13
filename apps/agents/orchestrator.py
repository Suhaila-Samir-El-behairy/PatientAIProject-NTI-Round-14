"""Orchestrator: the LangGraph state machine (docs section 5.3).

One ``handle()`` call = one patient turn. The graph runs from the session's
current step until it needs the patient's input (``pending_question``) or the
session ends. Every node writes the name of the next node into
``state.next_agent`` (None = stop and wait), so routing is explicit and traced.

    START -> [red flag?] emergency -> escalate -> confirm
          -> [wants human?] handoff -> escalate -> confirm
          -> intake -> identify -> consent -> history -> triage
                          triage -> self_care | schedule | escalate -> confirm
                          schedule -(patient picks a slot)-> confirm
                          schedule -(orange, no slot in time)-> escalate
                          consent -(no)-> refuse
Red flags are checked on every turn, at any step, even before consent
(vital-interest exception: emergency instructions, no clinical history read).
Every outgoing message passes the output guardrail before it is returned.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from datetime import UTC, datetime, timedelta

from langgraph.graph import END, START, StateGraph

from apps.agents.communication import CommunicationAgent
from apps.agents.escalation import EscalationAgent
from apps.agents.history import HistoryAgent
from apps.agents.scheduling import SchedulingAgent, SlotUnavailableError
from apps.agents.shared import output_guardrail, prompts
from apps.agents.shared.config import get_settings
from apps.agents.shared.guardrails import RedFlagDetector, get_detector
from apps.agents.shared.parsing import parse_choice, parse_consent, parse_phone
from apps.agents.shared.patients import PatientRepository
from apps.agents.shared.schemas import SPOKEN_CHANNELS, Message, SessionState, SymptomSet
from apps.agents.triage import TriageAgent
from apps.channels.reminders import ReminderService
from apps.observability import metrics

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
MAX_PHONE_TRIES = 3
MAX_CONSENT_TRIES = 2
MAX_SLOT_TRIES = 2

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
                 scheduling: SchedulingAgent, escalation: EscalationAgent,
                 detector: RedFlagDetector | None = None, hospital_name: str | None = None,
                 communication: CommunicationAgent | None = None, verify_phone: bool | None = None,
                 reminders: ReminderService | None = None):
        self.repo = repo
        self.history = history
        self.triage = triage
        self.scheduling = scheduling
        self.escalation = escalation
        self.communication = communication
        self.reminders = reminders        # SMS appointment reminders (offered after a booking)
        self.verify_phone = (verify_phone if verify_phone is not None
                             else get_settings().chat_phone_verification)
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
        started = time.perf_counter()
        before = state
        state = state.model_copy(deep=True)
        n_before = len(state.messages)
        state.messages.append(Message(role="user", content=text))
        state.next_agent = None
        try:
            result = SessionState.model_validate(await self.graph.ainvoke(state))
        except Exception:
            metrics.TURN_ERRORS.labels(before.channel).inc()
            raise
        replies = [m for m in result.messages[n_before:] if m.role == "assistant"]
        self._apply_output_guardrail(result, replies)
        metrics.record_turn(before, result, time.perf_counter() - started)
        return result, replies

    def _apply_output_guardrail(self, state: SessionState, replies: list[Message]) -> None:
        citations = output_guardrail.check_citations(state.triage)
        for m in replies:
            verdict = output_guardrail.check_text(m.content)
            reasons = verdict.reasons + (citations.reasons if m.agent == "triage" else [])
            if reasons:
                m.content = output_guardrail.SAFE_FALLBACK[_lang(state)]
                state.trace.append({"agent": "output_guardrail",
                                    "ts": datetime.now(UTC).isoformat(),
                                    "decision": "blocked", "from_agent": m.agent, "reasons": reasons})

    # ------------------------------------------------------------------ #
    # Graph
    # ------------------------------------------------------------------ #
    def _build(self):
        nodes = {
            "intake": self._intake, "identify": self._identify, "consent": self._consent,
            "history": self._history, "triage": self._triage, "self_care": self._self_care,
            "schedule": self._schedule, "escalate": self._escalate, "emergency": self._emergency,
            "handoff": self._handoff, "refuse": self._refuse, "confirm": self._confirm,
            "ended": self._ended, "withdraw": self._withdraw, "reminder": self._reminder,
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
        scan = self.detector.scan(_last_user_text(state))
        if scan.withdraws_consent and not scan.is_emergency:
            return "withdraw"             # honoured at any step, even after the session ended
        if state.end_session:
            return "ended"
        if scan.is_emergency:
            return "emergency"
        if scan.wants_human:
            return "handoff"
        return {"intake": "intake", "identify": "identify", "consent": "consent",
                "triage": "triage", "schedule": "schedule", "reminder": "reminder"}.get(state.current_step, "triage")

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _say(self, state: SessionState, key: str, **fmt) -> None:
        if state.channel in SPOKEN_CHANNELS and f"{key}_voice" in prompts.ORCHESTRATOR_MESSAGES:
            key = f"{key}_voice"          # spoken wording ("say the number" vs "send the number")
        text = prompts.ORCHESTRATOR_MESSAGES[key][_lang(state)].format(**fmt)
        state.messages.append(Message(role="assistant", content=text, agent=self.name))

    def _say_text(self, state: SessionState, text: str, agent: str) -> None:
        state.messages.append(Message(role="assistant", content=text, agent=agent))

    def _goto(self, state: SessionState, node: str | None, reason: str = "") -> dict:
        state.next_agent = node
        state.trace.append({
            "agent": "orch", "ts": datetime.now(UTC).isoformat(),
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

        state.patient.phone = phone
        if self.verify_phone and not state.patient.phone_verified:
            return await self._verify_phone(state)
        state.pending_question = None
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

    def _otp_hash(self, state: SessionState, code: str) -> str:
        return hashlib.sha256(f"{state.session_id}:{state.patient.phone}:{code}".encode()).hexdigest()

    async def _verify_phone(self, state: SessionState) -> dict:
        """Chat: a typed phone number is unverified. Send an SMS code before opening the file."""
        s = get_settings()
        if state.pending_question != "otp":
            code = f"{secrets.randbelow(10**6):06d}"
            sent = self.communication is not None and await self.communication.send_otp(
                state, code, s.otp_ttl_minutes)
            if not sent:
                return self._otp_give_up(state, "could not send verification SMS")
            state.otp = {"hash": self._otp_hash(state, code),
                         "expires_at": (datetime.now(UTC)
                                        + timedelta(minutes=s.otp_ttl_minutes)).isoformat()}
            p = state.patient.phone
            self._say(state, "otp_sent", masked=f"{p[:3]}*****{p[-3:]}")
            return self._wait(state, "otp", "verification code sent")

        digits = re.sub(r"\D", "", _last_user_text(state).translate(_ARABIC_DIGITS))
        expired = (not state.otp or
                   datetime.fromisoformat(state.otp["expires_at"]) < datetime.now(UTC))
        if not expired and len(digits) == 6 and hmac.compare_digest(
                self._otp_hash(state, digits), state.otp["hash"]):
            state.patient.phone_verified, state.otp = True, None
            state.retries.pop("otp", None)
            state.trace.append({"agent": "orch", "ts": datetime.now(UTC).isoformat(),
                                "step": "identify", "decision": "phone_verified", "reason": "otp ok"})
            return await self._identify(state)
        tries = state.retries.get("otp", 0) + 1
        state.retries["otp"] = tries
        if expired or tries >= s.otp_max_tries:
            return self._otp_give_up(state, "code expired" if expired else "too many wrong codes")
        self._say(state, "otp_wrong")
        return self._wait(state, "otp", "wrong verification code")

    def _otp_give_up(self, state: SessionState, reason: str) -> dict:
        state.otp, state.pending_question = None, None
        state.patient.phone = None            # unverified: no file, no SMS to this number
        self._say(state, "otp_failed")
        state.current_step = "consent"
        return self._goto(state, "consent", f"phone not verified ({reason}); continue unidentified")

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
        if state.patient.phone and not state.patient.patient_id:
            # Identity lookup only (allowed before consent) so the clinician knows who to call.
            found = self.repo.lookup(phone=state.patient.phone)
            if found:
                state.patient.patient_id, state.patient.name = found[0]["patient_id"], found[0]["name"]
        state.triage = t = self.triage.assess(text, SymptomSet(), state.history)
        state.trace.append({"agent": "triage", "ts": datetime.now(UTC).isoformat(),
                            "next_action": t.next_action, "band": t.band, "risk_score": t.risk_score,
                            "red_flags": t.red_flags, "cited_chunks": t.cited_chunks,
                            "reason": t.reasoning_trace, "extractor": None})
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
        state.current_step = "schedule"
        if state.pending_question != "slot":
            self._say_text(state, self._triage_text(state), "triage")
            return self._propose(state)

        options = state.scheduling.proposed_slots
        choice = parse_choice(_last_user_text(state), len(options))
        if choice == "no":
            return self._callback(state, "patient declined the proposed slots")
        if choice is None:
            tries = state.retries.get("slot", 0) + 1
            state.retries["slot"] = tries
            if tries >= MAX_SLOT_TRIES:
                return self._callback(state, "no clear slot choice")
            self._say(state, "slot_choice_unclear")
            return self._wait(state, "slot", "slot choice unclear")
        try:
            state.scheduling = self.scheduling.book(state, choice)
        except SlotUnavailableError:
            if state.retries.get("slot_taken", 0) >= 1:
                return self._callback(state, "chosen slots kept being taken")
            state.retries["slot_taken"] = 1
            self._say(state, "slot_taken")
            return self._propose(state)
        self._say_booked(state)
        state.pending_question = None
        state.current_step = "confirm"
        return self._goto(state, "confirm", f"booked {state.scheduling.appointment_id}")

    def _propose(self, state: SessionState) -> dict:
        out = self.scheduling.propose(state)
        state.scheduling = out
        if out.status == "options_proposed":
            lang = _lang(state)
            tz = self.scheduling.calendar.tz
            options = "\n".join(
                prompts.format_slot_option(i + 1, s, datetime.fromisoformat(s["start"]).astimezone(tz), lang)
                for i, s in enumerate(out.proposed_slots))
            self._say(state, "propose_slots", options=options)
            return self._wait(state, "slot", out.reasoning)
        state.pending_question = None
        if out.status == "booked":
            self._say_booked(state)
            state.current_step = "confirm"
            return self._goto(state, "confirm", out.reasoning)
        if out.status == "needs_escalation":
            state.end_reason = "no_urgent_slot"
            state.current_step = "escalate"
            return self._goto(state, "escalate", out.reasoning)
        self._say(state, "no_availability", phone=self._phone_suffix(state))
        state.current_step = "confirm"
        state.end_reason = "no_availability"
        return self._goto(state, "confirm", out.reasoning)

    def _callback(self, state: SessionState, reason: str) -> dict:
        self.scheduling.calendar.release(state.session_id)     # free the held options
        self._say(state, "callback", phone=self._phone_suffix(state))
        state.pending_question = None
        state.end_reason = "callback_requested"
        state.current_step = "confirm"
        return self._goto(state, "confirm", reason)

    def _say_booked(self, state: SessionState) -> None:
        s, lang = state.scheduling, _lang(state)
        slot = next((o for o in s.proposed_slots if o["doctor_id"] == s.doctor_id), {})
        doctor = slot.get("doctor_name_ar", s.doctor_name) if lang == "ar" else s.doctor_name
        self._say(state, "booked", doctor=doctor,
                  specialty=prompts.SPECIALTY_NAMES.get(s.specialty, {}).get(lang, s.specialty),
                  when=prompts.format_when(s.slot_start.astimezone(self.scheduling.calendar.tz), lang),
                  location=s.location, appointment_id=s.appointment_id)

    def _phone_suffix(self, state: SessionState) -> str:
        phone = state.patient.phone
        if not phone:
            return ""
        return f" on {phone}" if _lang(state) == "en" else f" على {phone}"

    async def _escalate(self, state: SessionState) -> dict:
        triage = state.triage
        if triage and triage.next_action == "escalate_emergency":
            reason = "emergency"
        elif state.end_reason == "no_urgent_slot":
            reason = "no_urgent_slot"
        else:
            reason = "handoff_human"
        state = await self.escalation.run(state, reason)

        if reason == "emergency":
            self._say_text(state, self._triage_text(state), "escalation")
        elif reason == "no_urgent_slot":
            self._say(state, "no_urgent_slot")
        elif state.patient.phone:
            self._say(state, "handoff_callback", phone=self._phone_suffix(state),
                      minutes=get_settings().reception_callback_minutes)
        else:
            self._say(state, "handoff_no_phone")
        state.end_reason = reason
        state.pending_question = None
        state.current_step = "confirm"
        return self._goto(state, "confirm", f"{reason}: page {state.escalation.page_id}")

    async def _refuse(self, state: SessionState) -> dict:
        self._say(state, "refuse")
        state.current_step = "refuse"
        state.end_session = True
        state.end_reason = "consent_denied"
        return self._goto(state, None, "consent denied: end session")

    async def _withdraw(self, state: SessionState) -> dict:
        """Law 151: the patient can withdraw consent at any time, by chat, SMS or voice."""
        pid = state.patient.patient_id
        revoked = self.repo.withdraw_consent(pid) if pid else False
        state.patient.consent_granted = False
        state.patient.consent_scope = []
        state.history = None              # stop using the clinical profile already loaded
        self._say(state, "consent_withdrawn")
        state.pending_question = None
        state.current_step = "end"
        state.end_session = True
        state.end_reason = "consent_withdrawn"
        return self._goto(state, None, f"consent withdrawn ({'revoked' if revoked else 'none on record'})")

    async def _confirm(self, state: SessionState) -> dict:
        booked = state.scheduling is not None and state.scheduling.status == "booked"
        if (booked and self.communication and state.patient.phone and state.channel != "sms"
                and not state.retries.get("booking_sms")):
            state = await self.communication.send_booking_confirmation(state)   # SMS copy
            state.retries["booking_sms"] = 1
        if booked and self._offer_sms_reminder(state):
            state.retries["reminder_asked"] = 1
            self._say(state, "reminder_offer", hours=f"{self.reminders.hours_before:g}")
            state.current_step = "reminder"
            return self._wait(state, "reminder", "offer an SMS reminder")
        self._say(state, "closing", hospital=self.hospital_name)
        state.current_step = "end"
        state.end_session = True
        state.pending_question = None
        state.end_reason = state.end_reason or (state.triage.next_action if state.triage else "done")
        return self._goto(state, None, "session complete")

    def _offer_sms_reminder(self, state: SessionState) -> bool:
        """SMS reminders for bookings made off WhatsApp (WhatsApp sessions get WhatsApp's own offer)."""
        r = self.reminders
        if (r is None or "sms" not in r.channels or state.channel == "whatsapp"
                or not state.patient.phone or state.retries.get("reminder_asked")):
            return False
        appt = r.calendar.get_appointment(state.scheduling.appointment_id)
        return appt is not None and appt.reminder is None and r.can_offer(appt)

    async def _reminder(self, state: SessionState) -> dict:
        answer = parse_consent(_last_user_text(state))
        if answer == "unclear" and not state.retries.get("reminder_unclear"):
            state.retries["reminder_unclear"] = 1
            self._say(state, "reminder_unclear")
            return self._wait(state, "reminder", "reminder answer unclear")
        want = answer == "yes"
        text = self.reminders.choose(state.scheduling.appointment_id, state.patient.phone,
                                     _lang(state), want, channel="sms")
        self._say_text(state, text, "communication")
        state.pending_question = None
        state.current_step = "confirm"
        return self._goto(state, "confirm", f"sms reminder {'on' if want else 'off'}")

    async def _ended(self, state: SessionState) -> dict:
        self._say(state, "session_ended")
        return self._goto(state, None, "message after session end")

    @staticmethod
    def _triage_text(state: SessionState) -> str:
        t = state.triage
        return t.explanation_en if state.patient.language == "en" else t.explanation_ar
