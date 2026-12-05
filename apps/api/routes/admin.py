"""Staff endpoints for the mock pager: list pages and acknowledge them.

PILOT ONLY: no authentication yet (staff SSO is planned, docs section 9).
Handlers are async on purpose: acknowledging sets an asyncio.Event owned by the
event loop, which must not be touched from a worker thread.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from apps.agents.shared.pager import MockPager, UnknownPageError
from apps.api.deps import get_pager

router = APIRouter(prefix="/pages", tags=["staff"])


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
