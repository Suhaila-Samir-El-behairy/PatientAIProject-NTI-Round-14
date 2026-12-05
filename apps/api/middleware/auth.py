"""Staff authentication for the pilot: a shared API key in the X-Staff-Key header.

Production plan (docs section 9) is hospital SSO (OAuth 2.0) with per-user RBAC;
this key only keeps the pilot's staff endpoints (pages, session traces, SMS
outbox) off the public internet. With STAFF_API_KEY unset the staff API is off.
"""
from __future__ import annotations

import hmac

from fastapi import Header, HTTPException

from apps.agents.shared.config import get_settings


async def require_staff(x_staff_key: str | None = Header(default=None)) -> None:
    key = get_settings().staff_api_key
    if not key:
        raise HTTPException(403, "Staff API disabled: set STAFF_API_KEY.")
    if not x_staff_key or not hmac.compare_digest(x_staff_key.encode(), key.encode()):
        raise HTTPException(401, "Missing or wrong X-Staff-Key.", headers={"WWW-Authenticate": "X-Staff-Key"})
