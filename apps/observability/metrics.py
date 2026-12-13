"""Prometheus metrics (docs section 10). Aggregates only: no patient data in labels.

Turn-level metrics are derived from what a turn added to ``SessionState.trace``,
so every channel (chat, voice, SMS) is counted the same way.
"""
from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Histogram

from apps.agents.shared.schemas import EscalationOutput, SessionState

REGISTRY = CollectorRegistry()
_LATENCY_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 1.5, 2, 3, 5, 8, 13)

TURNS = Counter("patientai_turns_total", "Patient turns handled", ["channel"], registry=REGISTRY)
TURN_SECONDS = Histogram("patientai_turn_seconds", "Orchestrator time per patient turn",
                         ["channel"], buckets=_LATENCY_BUCKETS, registry=REGISTRY)
TURN_ERRORS = Counter("patientai_turn_errors_total", "Turns that raised", ["channel"], registry=REGISTRY)
TRIAGE = Counter("patientai_triage_total", "Triage decisions", ["band", "next_action", "extractor"],
                 registry=REGISTRY)
RED_FLAGS = Counter("patientai_red_flags_total", "Red flags detected", ["flag"], registry=REGISTRY)
ESCALATIONS = Counter("patientai_escalations_total", "Pages / call-backs created", ["reason"],
                      registry=REGISTRY)
PAGE_ACK_SECONDS = Histogram("patientai_page_ack_seconds", "Page -> clinician acknowledgment",
                             ["reason"], buckets=(5, 10, 20, 30, 45, 60, 90, 120), registry=REGISTRY)
PAGES_UNACKED = Counter("patientai_pages_unacknowledged_total", "Pages nobody on the chain acknowledged",
                        ["reason"], registry=REGISTRY)
BOOKINGS = Counter("patientai_bookings_total", "Appointments booked", ["band", "specialty"],
                   registry=REGISTRY)
GUARDRAIL_BLOCKS = Counter("patientai_output_guardrail_blocks_total", "Replies replaced by the output guardrail",
                           ["from_agent"], registry=REGISTRY)
SMS = Counter("patientai_sms_total", "Outbound SMS", ["kind", "result"], registry=REGISTRY)
WHATSAPP_REMINDERS = Counter("patientai_whatsapp_reminders_total",
                             "WhatsApp appointment reminders: sent, failed, missed, confirmed, cancelled",
                             ["result"], registry=REGISTRY)
SESSIONS_ENDED = Counter("patientai_sessions_ended_total", "Sessions ended", ["channel", "reason"],
                         registry=REGISTRY)
HTTP_REQUESTS = Counter("patientai_http_requests_total", "HTTP requests", ["method", "route", "status"],
                        registry=REGISTRY)
HTTP_SECONDS = Histogram("patientai_http_request_seconds", "HTTP request latency", ["route"],
                         buckets=_LATENCY_BUCKETS, registry=REGISTRY)

_SMS_DECISIONS = {"sms_sent": ("booking", "sent"), "sms_failed": ("booking", "failed"),
                  "otp_sent": ("otp", "sent"), "otp_failed": ("otp", "failed")}


def record_turn(before: SessionState, after: SessionState, seconds: float) -> None:
    ch = after.channel
    TURNS.labels(ch).inc()
    TURN_SECONDS.labels(ch).observe(seconds)
    for t in after.trace[len(before.trace):]:
        agent, decision = t.get("agent"), t.get("decision")
        if agent == "triage":
            TRIAGE.labels(t.get("band"), t.get("next_action"), t.get("extractor") or "none").inc()
            for flag in t.get("red_flags") or []:
                RED_FLAGS.labels(flag).inc()
        elif agent == "escalation":
            ESCALATIONS.labels(t.get("reason")).inc()
        elif agent == "output_guardrail":
            GUARDRAIL_BLOCKS.labels(t.get("from_agent") or "unknown").inc()
        elif agent == "communication" and decision in _SMS_DECISIONS:
            SMS.labels(*_SMS_DECISIONS[decision]).inc()
    s_before, s_after = before.scheduling, after.scheduling
    if s_after and s_after.status == "booked" and not (s_before and s_before.status == "booked"):
        BOOKINGS.labels(after.triage.band if after.triage else "none", s_after.specialty or "none").inc()
    if after.end_session and not before.end_session:
        SESSIONS_ENDED.labels(ch, after.end_reason or "done").inc()


def record_session_end(state: SessionState) -> None:
    SESSIONS_ENDED.labels(state.channel, state.end_reason or "done").inc()


def record_escalation_update(escalation: EscalationOutput) -> None:
    """Called when a watchdog reports a final status for a page."""
    reason = escalation.reason or "unknown"
    if escalation.status == "acknowledged" and escalation.acknowledgment_seconds is not None:
        PAGE_ACK_SECONDS.labels(reason).observe(escalation.acknowledgment_seconds)
    elif escalation.status == "unacknowledged":
        PAGES_UNACKED.labels(reason).inc()
