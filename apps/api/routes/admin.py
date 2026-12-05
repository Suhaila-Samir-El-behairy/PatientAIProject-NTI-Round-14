"""Staff endpoints for the mock pager: list pages and acknowledge them.

Protected by the X-Staff-Key header (apps/api/middleware/auth.py); hospital SSO
is the production plan (docs section 9).
Handlers are async on purpose: acknowledging sets an asyncio.Event owned by the
event loop, which must not be touched from a worker thread.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from apps.agents.session_store import InMemorySessionStore
from apps.agents.shared.pager import MockPager, UnknownPageError
from apps.api.deps import get_pager, get_services, get_session_store
from apps.api.middleware.auth import require_staff
from apps.observability.traces import summarize

router = APIRouter(prefix="/pages", tags=["staff"], dependencies=[Depends(require_staff)])
admin_router = APIRouter(prefix="/admin", tags=["staff"], dependencies=[Depends(require_staff)])


class AckRequest(BaseModel):
    contact_id: str


@router.get("")
async def list_pages(status: Optional[str] = None, pager: MockPager = Depends(get_pager)) -> list[dict]:
    return [p.public() for p in pager.list(status)]


@router.get("/{page_id}")
async def get_page(page_id: str, pager: MockPager = Depends(get_pager)) -> dict:
    try:
        return pager.get(page_id).public()
    except UnknownPageError:
        raise HTTPException(404, "Unknown page") from None


@router.post("/{page_id}/ack")
async def acknowledge(page_id: str, req: AckRequest, pager: MockPager = Depends(get_pager)) -> dict:
    try:
        page = pager.get(page_id)
    except UnknownPageError:
        raise HTTPException(404, "Unknown page") from None
    if req.contact_id not in {c.contact_id for c in page.chain}:
        raise HTTPException(403, "This contact is not on the page's escalation chain")
    return pager.acknowledge(page_id, req.contact_id).public()


# --------------------------------------------------------------------------- #
@admin_router.get("/sessions")
async def list_sessions(store: InMemorySessionStore = Depends(get_session_store),
                        active: bool = False) -> list[dict]:
    rows = [summarize(st) for st in store.sessions() if not (active and st.end_session)]
    for r in rows:
        r.pop("trace")
    return sorted(rows, key=lambda r: r["started_at"], reverse=True)


@admin_router.get("/sessions/{session_id}/trace")
async def session_trace(session_id: str, store: InMemorySessionStore = Depends(get_session_store)) -> dict:
    """Agent decisions for one session (docs section 10.1). No message text."""
    state = store.get(session_id)
    if state is None:
        raise HTTPException(404, "Unknown session")
    return summarize(state)


@admin_router.get("/sms/outbox")
async def sms_outbox() -> list[dict]:
    """Dev/demo only: SMS 'sent' without Twilio credentials (incl. verification codes)."""
    return list(getattr(get_services().sms_sender, "messages", []))
