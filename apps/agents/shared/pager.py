"""Mock pager (docs section 8.1: "Mock (logs page to DB)").

Records every page and attempt in memory and lets staff acknowledge through
the API (POST /pages/{id}/ack). For demos, ``auto_ack_seconds`` makes the
first contact "acknowledge" automatically after N seconds. It is one implementation of
``PagerBackend`` (apps/agents/shared/backends.py); a real paging service implements the same
interface and is passed to ``build_services``.
"""
from __future__ import annotations

import asyncio
import itertools
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from apps.agents.shared.audit import AuditLog
from apps.agents.shared.calendar import Clock, system_clock

Priority = Literal["emergency", "urgent", "routine"]
PageStatus = Literal["open", "acknowledged", "unacknowledged", "queued"]


@dataclass
class Contact:
    contact_id: str
    name: str
    role: str


@dataclass
class Page:
    page_id: str
    session_id: str
    reason: str
    priority: Priority
    summary: str
    patient_phone: str | None
    chain: list[Contact]
    created_at: datetime
    attempts: list[dict] = field(default_factory=list)
    status: PageStatus = "open"
    acknowledged_by: str | None = None
    acknowledged_at: datetime | None = None
    _event: asyncio.Event | None = field(default=None, repr=False)

    def public(self) -> dict:
        return {k: (v.isoformat() if isinstance(v, datetime) else v)
                for k, v in self.__dict__.items() if not k.startswith("_") and k != "chain"} | {
            "chain": [c.__dict__ for c in self.chain]}


class UnknownPageError(KeyError):
    pass


class MockPager:
    def __init__(self, contacts: dict[str, dict], chains: dict[str, list[str]],
                 audit: AuditLog | None = None, clock: Clock | None = None,
                 auto_ack_seconds: float | None = None):
        self.contacts = {cid: Contact(cid, c["name"], c["role"]) for cid, c in contacts.items()}
        self.chains = chains
        self.audit = audit or AuditLog()
        self.clock = clock or system_clock()
        self.auto_ack_seconds = auto_ack_seconds
        self._pages: dict[str, Page] = {}
        self._ids = itertools.count(1)

    def chain_for(self, reason: str) -> list[Contact]:
        return [self.contacts[c] for c in self.chains[reason]]

    def create(self, session_id: str, reason: str, priority: Priority, summary: str,
               patient_phone: str | None) -> Page:
        page = Page(page_id=f"PG{next(self._ids):05d}", session_id=session_id, reason=reason,
                    priority=priority, summary=summary, patient_phone=patient_phone,
                    chain=self.chain_for(reason), created_at=self.clock(), _event=asyncio.Event())
        self._pages[page.page_id] = page
        return page

    def send(self, page: Page, contact: Contact, method: str = "pager") -> dict:
        attempt = {"contact_id": contact.contact_id, "name": contact.name, "role": contact.role,
                   "method": method, "sent_at": self.clock().isoformat()}
        page.attempts.append(attempt)
        self.audit.record("system", "page_sent", agent="escalation", tool="page_clinician",
                          input={"page_id": page.page_id, "contact": contact.contact_id},
                          output={"summary": page.summary})
        if self.auto_ack_seconds is not None and len(page.attempts) == 1:
            asyncio.get_running_loop().call_later(
                self.auto_ack_seconds, lambda: self.acknowledge(page.page_id, contact.contact_id))
        return attempt

    def acknowledge(self, page_id: str, contact_id: str) -> Page:
        page = self.get(page_id)
        if page.status in ("open", "unacknowledged"):
            page.status = "acknowledged"
            page.acknowledged_by = contact_id
            page.acknowledged_at = self.clock()
            if page._event:
                page._event.set()
            self.audit.record(f"staff:{contact_id}", "page_acknowledged", agent="escalation",
                              input={"page_id": page_id})
        return page

    async def wait_for_ack(self, page: Page, timeout: float) -> bool:
        if page.status == "acknowledged":
            return True
        try:
            await asyncio.wait_for(page._event.wait(), timeout)
            return True
        except TimeoutError:
            return False

    def get(self, page_id: str) -> Page:
        if page_id not in self._pages:
            raise UnknownPageError(page_id)
        return self._pages[page_id]

    def list(self, status: str | None = None) -> list[Page]:
        return [p for p in self._pages.values() if status is None or p.status == status]
