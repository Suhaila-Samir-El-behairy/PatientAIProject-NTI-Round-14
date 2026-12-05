"""Access log + HTTP metrics + request id, for every request.

Logs method, route, status and duration only: never bodies, query strings or
headers (they can hold patient text, phone numbers or signatures). Clinical
actions are recorded separately in the hash-chained audit log
(apps/agents/shared/audit.py).
"""
from __future__ import annotations

import logging
import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from apps.observability import metrics
from apps.observability.logging import request_id

log = logging.getLogger("patientai.access")


class AccessLogMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
        token = request_id.set(rid)
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = rid
            return response
        finally:
            seconds = time.perf_counter() - start
            route = request.scope.get("route")
            path = getattr(route, "path", "unmatched")       # template, e.g. /pages/{page_id}
            metrics.HTTP_REQUESTS.labels(request.method, path, str(status)).inc()
            metrics.HTTP_SECONDS.labels(path).observe(seconds)
            log.info("%s %s %s %.0fms", request.method, path, status, seconds * 1000,
                     extra={"method": request.method, "path": path, "status": status,
                            "duration_ms": round(seconds * 1000, 1)})
            request_id.reset(token)
