"""Staff authentication and role-based access for the pilot.

Each staff member has their own token (sent in the ``X-Staff-Key`` header) and a
role. Tokens are stored only as SHA-256 hashes in the staff users file
(``STAFF_USERS_PATH``), managed with ``python scripts/staff_users.py``. Every staff
call is written to the hash-chained audit log with the person's name.

``STAFF_API_KEY`` still works as a single break-glass *admin* key, so the pilot can
start before users exist; leave it empty once users are set up.
Production plan (docs section 9): hospital SSO (OAuth 2.0) mapped to these roles.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, Header, HTTPException, Request

from apps.agents.shared.config import get_settings
from apps.api.middleware.rate_limit import RateLimiter

log = logging.getLogger("patientai.auth")

PERMISSIONS = {
    "pages:read",       # list / view pages (SBAR summary, patient phone for call-back)
    "pages:ack",        # acknowledge a page
    "sessions:read",    # session summaries and decision traces (no message text)
    "patients:rights",  # export, withdraw consent, erase (Law 151 requests)
    "sms:read",         # development SMS outbox (contains verification codes)
    "staff:read",       # list staff users
    "reviews:manage",   # clinician review queue: triage results flagged for review, and closing them
    "audit:read",       # audit chain (hashes, actors, actions; no PII) and its integrity check
}
ROLES: dict[str, frozenset[str]] = {
    "clinician": frozenset({"pages:read", "pages:ack", "sessions:read", "reviews:manage"}),
    "reception": frozenset({"pages:read", "sessions:read", "patients:rights"}),
    "admin": frozenset(PERMISSIONS),
}
MAX_FAILURES_PER_MINUTE = 10       # wrong tokens per client IP before 429
auth_failures = RateLimiter()


def hash_token(token: str) -> str:
    """Tokens are long random strings, so a plain SHA-256 is enough (no password stretching)."""
    return "sha256:" + hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class StaffUser:
    name: str
    role: str
    contact_id: str | None = None   # roster id (doctors.json) for clinicians: whose pages they can ack

    def can(self, permission: str) -> bool:
        return permission in ROLES.get(self.role, frozenset())

    @property
    def actor(self) -> str:
        return f"staff:{self.name}"

    def public(self) -> dict:
        return {"name": self.name, "role": self.role, "contact_id": self.contact_id,
                "permissions": sorted(ROLES.get(self.role, ()))}


class StaffDirectory:
    def __init__(self, users: list[dict]):
        self._users: list[tuple[str, StaffUser]] = []
        names = set()
        for u in users:
            if u["role"] not in ROLES:
                raise ValueError(f"unknown role {u['role']!r} for {u['name']!r}; use one of {sorted(ROLES)}")
            if u["name"] in names:
                raise ValueError(f"duplicate staff user {u['name']!r}")
            if not str(u.get("token_hash", "")).startswith("sha256:"):
                raise ValueError(f"staff user {u['name']!r} has no token_hash")
            names.add(u["name"])
            if u.get("disabled"):
                continue
            self._users.append((u["token_hash"], StaffUser(u["name"], u["role"], u.get("contact_id"))))

    @classmethod
    def from_file(cls, path: str | Path) -> StaffDirectory:
        p = Path(path)
        if not p.exists():
            return cls([])
        return cls(json.loads(p.read_text(encoding="utf-8")).get("users", []))

    def __len__(self) -> int:
        return len(self._users)

    def users(self) -> list[StaffUser]:
        return [u for _, u in self._users]

    def authenticate(self, token: str) -> StaffUser | None:
        digest = hash_token(token).encode()
        found = None
        for stored, user in self._users:            # check them all: no early exit timing
            if hmac.compare_digest(digest, stored.encode()):
                found = user
        return found


_cache: dict[str, tuple[float, StaffDirectory]] = {}


def get_directory() -> StaffDirectory:
    """The staff users file, re-read when it changes (adding a user needs no restart)."""
    path = get_settings().staff_users_path
    try:
        mtime = Path(path).stat().st_mtime
    except FileNotFoundError:
        mtime = -1.0
    cached = _cache.get(path)
    if cached is None or cached[0] != mtime:
        cached = (mtime, StaffDirectory.from_file(path))
        _cache[path] = cached
    return cached[1]


def _audit(user: StaffUser, request: Request, action: str = "staff_access") -> None:
    from apps.api.deps import get_orchestrator  # late import: deps builds the whole app
    route = getattr(request.scope.get("route"), "path", request.url.path)
    try:
        audit = request.app.dependency_overrides.get(get_orchestrator, get_orchestrator)().repo.audit
    except Exception:   # never block staff on an audit wiring problem; the access log still has it
        log.exception("staff audit failed")
        return
    audit.record(user.actor, action, input={"method": request.method, "route": route,
                                            "params": dict(request.path_params)})


async def require_staff(request: Request, x_staff_key: str | None = Header(default=None)) -> StaffUser:
    settings = get_settings()
    directory = get_directory()
    if not settings.staff_api_key and not len(directory):
        raise HTTPException(403, "Staff API disabled: add staff users (scripts/staff_users.py) or set STAFF_API_KEY.")
    client = request.client.host if request.client else "unknown"
    if auth_failures.count(client) >= MAX_FAILURES_PER_MINUTE:
        raise HTTPException(429, "Too many failed staff logins; wait a minute.", headers={"Retry-After": "60"})

    user = directory.authenticate(x_staff_key) if x_staff_key else None
    if user is None and x_staff_key and settings.staff_api_key and hmac.compare_digest(
            x_staff_key.encode(), settings.staff_api_key.encode()):
        user = StaffUser("break-glass", "admin")
    if user is None:
        auth_failures.check(client, MAX_FAILURES_PER_MINUTE)
        log.warning("staff auth failed", extra={"path": request.url.path})
        raise HTTPException(401, "Missing or wrong X-Staff-Key.", headers={"WWW-Authenticate": "X-Staff-Key"})

    request.state.staff_user = user
    _audit(user, request)
    return user


def require(permission: str):
    """Dependency: the caller must be staff AND have ``permission``. Returns the user."""
    if permission not in PERMISSIONS:
        raise ValueError(f"unknown permission {permission!r}")

    async def _check(request: Request, user: StaffUser = Depends(require_staff)) -> StaffUser:
        if not user.can(permission):
            _audit(user, request, "staff_access_denied")
            raise HTTPException(403, f"Role '{user.role}' may not do this ({permission}).")
        return user

    return _check
