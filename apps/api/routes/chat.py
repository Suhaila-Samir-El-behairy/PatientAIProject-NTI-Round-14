"""Web chat channel: POST /chat (one patient turn)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from apps.agents.shared.parsing import parse_phone
from apps.agents.shared.schemas import Band, Language
from apps.api.deps import get_conversations
from apps.api.middleware.rate_limit import limit_chat
from apps.channels.conversations import Conversations, UnknownSession

router = APIRouter(tags=["chat"])


class ChatRequest(BaseModel):
    session_id: str | None = Field(default=None, description="Omit to start a new session")
    text: str = Field(min_length=1, max_length=2000)
    phone: str | None = Field(default=None, description="Known caller number, skips the phone question")
    language: Language | None = Field(default=None, description="Defaults to auto-detect")


class ChatResponse(BaseModel):
    session_id: str
    replies: list[str]
    current_step: str
    awaiting: str | None = None
    end_session: bool
    band: Band | None = None
    next_action: str | None = None
    appointment: dict | None = None    # set once booked
    escalation: dict | None = None     # page id + status once escalated


@router.post("/chat", response_model=ChatResponse, dependencies=[Depends(limit_chat)])
async def chat(req: ChatRequest, conversations: Conversations = Depends(get_conversations)) -> ChatResponse:
    phone = parse_phone(req.phone) if req.phone else None
    if req.phone and not phone:
        raise HTTPException(422, "phone must be an Egyptian mobile number (01XXXXXXXXX).")
    try:
        turn = await conversations.by_session(req.session_id, req.text, channel="chat",
                                              phone=phone, language=req.language)
    except UnknownSession:
        raise HTTPException(404, "Unknown session_id; omit it to start a new session.") from None
    except RuntimeError as exc:   # e.g. GOOGLE_API_KEY missing for symptom extraction
        raise HTTPException(503, f"Assistant temporarily unavailable: {exc}") from exc
    return ChatResponse(replies=turn.texts, **turn.summary())
