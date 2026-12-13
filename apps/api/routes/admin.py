"""Staff endpoints: pager, session traces, data-subject rights, staff directory.

Every call needs a staff token in X-Staff-Key and a role with the endpoint's
permission (apps/api/middleware/auth.py). Hospital SSO is the production plan
(docs section 9).
Handlers are async on purpose: acknowledging sets an asyncio.Event owned by the
event loop, which must not be touched from a worker thread.
"""
from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from apps.agents.orchestrator import Orchestrator
from apps.agents.session_store import InMemorySessionStore
from apps.agents.shared.pager import MockPager, UnknownPageError
from apps.api.deps import get_orchestrator, get_pager, get_services, get_session_store
from apps.api.middleware.auth import StaffUser, get_directory, require, require_staff
from apps.observability.traces import summarize

router = APIRouter(prefix="/pages", tags=["staff"], dependencies=[Depends(require_staff)])
admin_router = APIRouter(prefix="/admin", tags=["staff"], dependencies=[Depends(require_staff)])


class AckRequest(BaseModel):
    contact_id: str | None = None   # defaults to the caller's own roster id


@router.get("")
async def list_pages(status: str | None = None, pager: MockPager = Depends(get_pager),
                     _: StaffUser = Depends(require("pages:read"))) -> list[dict]:
    return [p.public() for p in pager.list(status)]


@router.get("/{page_id}")
async def get_page(page_id: str, pager: MockPager = Depends(get_pager),
                   _: StaffUser = Depends(require("pages:read"))) -> dict:
    try:
        return pager.get(page_id).public()
    except UnknownPageError:
        raise HTTPException(404, "Unknown page") from None


@router.post("/{page_id}/ack")
async def acknowledge(page_id: str, req: AckRequest | None = None, pager: MockPager = Depends(get_pager),
                      user: StaffUser = Depends(require("pages:ack"))) -> dict:
    """A clinician acknowledges as themselves; only an admin may acknowledge for another contact."""
    try:
        page = pager.get(page_id)
    except UnknownPageError:
        raise HTTPException(404, "Unknown page") from None
    contact_id = (req.contact_id if req else None) or user.contact_id
    if not contact_id:
        raise HTTPException(422, "contact_id is required (your staff user has no roster id).")
    if user.role != "admin" and contact_id != user.contact_id:
        raise HTTPException(403, "You can only acknowledge pages as yourself.")
    if contact_id not in {c.contact_id for c in page.chain}:
        raise HTTPException(403, "This contact is not on the page's escalation chain")
    return pager.acknowledge(page_id, contact_id).public()


# --------------------------------------------------------------------------- #
@admin_router.get("/sessions")
async def list_sessions(store: InMemorySessionStore = Depends(get_session_store), active: bool = False,
                        _: StaffUser = Depends(require("sessions:read"))) -> list[dict]:
    rows = [summarize(st) for st in store.sessions() if not (active and st.end_session)]
    for r in rows:
        r.pop("trace")
    return sorted(rows, key=lambda r: r["started_at"], reverse=True)


@admin_router.get("/sessions/{session_id}/trace")
async def session_trace(session_id: str, store: InMemorySessionStore = Depends(get_session_store),
                        _: StaffUser = Depends(require("sessions:read"))) -> dict:
    """Agent decisions for one session (docs section 10.1). No message text."""
    state = store.get(session_id)
    if state is None:
        raise HTTPException(404, "Unknown session")
    return summarize(state)


# --------------------------------------------------------------------------- #
# Data subject rights (Law 151/2020). In the pilot, reception checks the person's
# identity first and then uses these; every call is in the audit log.
# --------------------------------------------------------------------------- #
class WithdrawRequest(BaseModel):
    scope: str = "clinical"


@admin_router.get("/patients/{patient_id}/export")
async def export_patient(patient_id: str, orch: Orchestrator = Depends(get_orchestrator),
                         user: StaffUser = Depends(require("patients:rights"))) -> dict:
    """Subject access request: everything held about the patient."""
    try:
        return orch.repo.export(patient_id, by=user.actor)
    except KeyError:
        raise HTTPException(404, "Unknown patient") from None


@admin_router.post("/patients/{patient_id}/consent/withdraw")
async def withdraw_consent(patient_id: str, req: WithdrawRequest | None = None,
                           orch: Orchestrator = Depends(get_orchestrator),
                           user: StaffUser = Depends(require("patients:rights"))) -> dict:
    repo = orch.repo
    if not repo.exists(patient_id):
        raise HTTPException(404, "Unknown patient")
    scope = (req or WithdrawRequest()).scope
    return {"patient_id": patient_id, "scope": scope,
            "revoked": repo.withdraw_consent(patient_id, scope, by=user.actor)}


@admin_router.delete("/patients/{patient_id}")
async def erase_patient(patient_id: str, orch: Orchestrator = Depends(get_orchestrator),
                        store: InMemorySessionStore = Depends(get_session_store),
                        user: StaffUser = Depends(require("patients:rights"))) -> dict:
    """Erasure: soft-delete the record, its episode memory and its stored sessions.

    Refused while one of the patient's emergencies is still open, so a page is never lost.
    """
    repo = orch.repo
    if not repo.exists(patient_id):
        raise HTTPException(404, "Unknown patient")
    if any(st.patient.patient_id == patient_id and st.escalation and st.escalation.status == "open"
           for st in store.sessions()):
        raise HTTPException(409, "An escalation for this patient is still open; erase after it closes.")
    result = repo.erase(patient_id, by=user.actor)
    episodes = orch.history.episodes
    if episodes is not None:
        episodes.delete_patient(patient_id)
    result["sessions_deleted"] = len(store.forget_patient(patient_id))
    return result


@admin_router.get("/sms/outbox")
async def sms_outbox(_: StaffUser = Depends(require("sms:read"))) -> list[dict]:
    """Dev/demo only: SMS 'sent' without Twilio credentials (incl. verification codes)."""
    return list(getattr(get_services().message_sender, "messages", []))


# --------------------------------------------------------------------------- #
@admin_router.get("/me")
async def whoami(user: StaffUser = Depends(require_staff)) -> dict:
    """Who this token belongs to and what the role allows."""
    return user.public()


@admin_router.get("/audit")
async def audit_log(limit: int = Query(100, ge=1, le=1000), orch: Orchestrator = Depends(get_orchestrator),
                    _: StaffUser = Depends(require("audit:read"))) -> dict:
    """Newest audit entries first, plus whether the whole chain still verifies.

    Entries hold actors, actions and SHA-256 hashes only, never message text or PII."""
    audit = orch.repo.audit
    entries = audit.entries
    return {"verified": audit.verify(), "total": len(entries),
            "entries": [asdict(e) for e in reversed(entries[-limit:])]}


@admin_router.get("/staff")
async def list_staff(_: StaffUser = Depends(require("staff:read"))) -> list[dict]:
    """Staff users (names, roles, roster ids). Never tokens or hashes."""
    return [u.public() for u in get_directory().users()]
