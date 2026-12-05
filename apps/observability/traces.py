"""Readable conversation trace (docs section 10.1) for staff and debugging.

Shows the agent decisions of one session without message contents: only the
structured trace that agents append (ids, bands, chunk ids, page ids).
"""
from __future__ import annotations

from datetime import datetime

from apps.agents.shared.schemas import SessionState


def _hhmmss(ts: str | None) -> str:
    try:
        return datetime.fromisoformat(ts).strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return "--:--:--"


def _describe(t: dict) -> tuple[str, str]:
    agent, decision = t.get("agent", "?"), t.get("decision")
    if agent == "triage":
        return "Triage", (f"band={t.get('band')} score={t.get('risk_score')} action={t.get('next_action')} "
                          f"chunks={t.get('cited_chunks')} red_flags={t.get('red_flags') or []} "
                          f"extractor={t.get('extractor')}")
    if agent == "escalation":
        return "Escalate", f"{decision} page={t.get('page_id')} reason={t.get('reason')} to={t.get('contact')}"
    if agent == "communication":
        return "Communicate", f"{decision} id={t.get('message_id')}" + (f" error={t['error']}" if t.get("error") else "")
    if agent == "voice":
        return "Voice", f"{decision}" + "".join(f" {k}={v}" for k, v in t.items()
                                                if k not in ("agent", "ts", "decision"))
    if agent == "output_guardrail":
        return "Guardrail", f"blocked reply from {t.get('from_agent')}: {t.get('reasons')}"
    if agent == "orch":
        return f"Orch/{t.get('step')}", f"{decision} ({t.get('reason')})"
    return agent, str(decision or t)


def format_trace(state: SessionState) -> list[str]:
    p = state.patient
    lines = [f"[{state.started_at.strftime('%H:%M:%S')}] Session     -> id={state.session_id} "
             f"channel={state.channel} lang={p.language} patient={p.patient_id or 'unidentified'} "
             f"verified={p.phone_verified} consent={p.consent_granted}"]
    for t in state.trace:
        label, text = _describe(t)
        lines.append(f"[{_hhmmss(t.get('ts'))}] {label:<11} -> {text}")
    if state.end_session:
        lines.append(f"[{_hhmmss(state.trace[-1].get('ts') if state.trace else None)}] End         -> "
                     f"reason={state.end_reason}")
    return lines


def summarize(state: SessionState) -> dict:
    """Session summary for staff (no message text)."""
    return {
        "session_id": state.session_id, "channel": state.channel, "started_at": state.started_at,
        "patient_id": state.patient.patient_id, "phone_verified": state.patient.phone_verified,
        "consent": state.patient.consent_granted, "current_step": state.current_step,
        "end_session": state.end_session, "end_reason": state.end_reason,
        "band": state.triage.band if state.triage else None,
        "appointment_id": state.scheduling.appointment_id if state.scheduling else None,
        "page_id": state.escalation.page_id if state.escalation else None,
        "turns": sum(1 for m in state.messages if m.role == "user"),
        "trace": format_trace(state),
    }
