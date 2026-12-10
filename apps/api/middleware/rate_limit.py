"""Per-client sliding-window rate limit for the public chat endpoint (abuse / cost control).

In-memory, per process: fine for the single-VM pilot; use Redis or the reverse
proxy (nginx limit_req) when running several workers.
"""
from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

from apps.agents.shared.config import get_settings


class RateLimiter:
    def __init__(self, window_seconds: float = 60.0):
        self.window = window_seconds
        self._hits: defaultdict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, limit: int, now: float | None = None) -> bool:
        if limit <= 0:
            return True
        now = time.monotonic() if now is None else now
        hits = self._hits[key]
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        if len(hits) >= limit:
            return False
        hits.append(now)
        return True

    def count(self, key: str, now: float | None = None) -> int:
        """Hits for ``key`` in the current window, without adding one."""
        now = time.monotonic() if now is None else now
        hits = self._hits.get(key)
        if not hits:
            return 0
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        return len(hits)

    def reset(self) -> None:
        self._hits.clear()


chat_limiter = RateLimiter()


async def limit_chat(request: Request) -> None:
    client = request.client.host if request.client else "unknown"
    if not chat_limiter.check(client, get_settings().rate_limit_per_minute):
        raise HTTPException(429, "Too many messages; please wait a minute.", headers={"Retry-After": "60"})
