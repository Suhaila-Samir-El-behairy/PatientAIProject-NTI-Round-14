"""Web chat channel: POST /chat (one patient turn)."""
from __future__ import annotations

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from apps.agents.orchestrator import Orchestrator
from apps.agents.session_store import InMemorySessionStore
from apps.agents.shared.parsing import detect_language, parse_phone
from apps.agents.shared.schemas import Band, Language, PatientRef, SessionState
from apps.api.deps import get_orchestrator, get_session_store
from apps.api.middleware.rate_limit import limit_chat

router = APIRouter(tags=["chat"])


class ChatRequest(BaseModel):
    session_id: Optional[str] = Field(default=None, description="Omit to start a new session")
    text: str = Field(min_length=1, max_length=2000)
    phone: Optional[str] = Field(default=None, description="Known caller number, skips the phone question")
    language: Optional[Language] = Field(default=None, description="Defaults to auto-detect")


class ChatResponse(BaseModel):
    session_id: str
    replies: list[str]
    current_step: str
    awaiting: Optional[str] = None
    end_session: bool
    band: Optional[Band] = None
    next_action: Optional[str] = None
    appointment: Optional[dict] = None    # set once booked
    escalation: Optional[dict] = None     # page id + status once escalated


@router.post("/chat", response_model=ChatResponse, dependencies=[Depends(limit_chat)])
async def chat(req: ChatRequest,
               orchestrator: Orchestrator = Depends(get_orchestrator),
               store: InMemorySessionStore = Depends(get_session_store)) -> ChatResponse:
    session_id = req.session_id or uuid.uuid4().hex
    async with store.lock(session_id):
        state = store.get(session_id)
        if state is None:
            if req.session_id:
                raise HTTPException(404, "Unknown session_id; omit it to start a new session.")
            phone = parse_phone(req.phone) if req.phone else None
            if req.phone and not phone:
                raise HTTPException(422, "phone must be an Egyptian mobile number (01XXXXXXXXX).")
            state = SessionState(
                session_id=session_id, channel="chat",
                patient=PatientRef(phone=phone, language=req.language or detect_language(req.text)),
            )
        try:
            state, replies = await orchestrator.handle(state, req.text)
        except RuntimeError as exc:   # e.g. GOOGLE_API_KEY missing for symptom extraction
            raise HTTPException(503, f"Assistant temporarily unavailable: {exc}") from exc
        store.save(state)

    return ChatResponse(
        session_id=session_id,
        replies=[m.content for m in replies],
        current_step=state.current_step,
        awaiting=state.pending_question,
        end_session=state.end_session,
        band=state.triage.band if state.triage else None,
        next_action=state.triage.next_action if state.triage else None,
        appointment=(state.scheduling.model_dump(
            mode="json", include={"appointment_id", "doctor_name", "specialty", "slot_start",
                                  "slot_end", "location"})
            if state.scheduling and state.scheduling.status == "booked" else None),
        escalation=(state.escalation.model_dump(
            mode="json", include={"page_id", "reason", "status", "clinician_name", "sla_target_seconds"})
            if state.escalation else None),
    )
