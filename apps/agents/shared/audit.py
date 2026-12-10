"""Append-only, hash-chained audit log (docs section 9).

In memory, or written through to the Postgres ``audit_log`` table when a
``sink`` is given (apps/storage). Inputs and outputs are stored as SHA-256
hashes, never as raw text, so the log itself holds no PII.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from threading import Lock
from typing import Any

GENESIS = "0" * 64


def _hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


@dataclass(frozen=True)
class AuditEntry:
    ts: str
    actor: str          # "patient:P0001", "agent:history", "system"
    action: str         # "read_clinical", "update_profile", "consent_granted", ...
    agent: str | None
    tool: str | None
    input_hash: str
    output_hash: str
    prev_hash: str
    entry_hash: str


class AuditLog:
    def __init__(self, entries: list[dict] | None = None,
                 sink: Callable[[dict], None] | None = None) -> None:
        """``entries``: a stored chain to continue; ``sink``: called with each new entry
        (inside the lock, so the stored order is the chain order). If the sink fails,
        the entry is not added and the error propagates."""
        self._entries: list[AuditEntry] = [AuditEntry(**e) for e in entries or []]
        self._sink = sink
        self._lock = Lock()

    def record(self, actor: str, action: str, *, agent: str | None = None, tool: str | None = None,
               input: Any = None, output: Any = None) -> AuditEntry:
        with self._lock:
            prev = self._entries[-1].entry_hash if self._entries else GENESIS
            body = {
                "ts": datetime.now(UTC).isoformat(), "actor": actor, "action": action,
                "agent": agent, "tool": tool, "input_hash": _hash(input),
                "output_hash": _hash(output), "prev_hash": prev,
            }
            entry = AuditEntry(**body, entry_hash=_hash(body))
            if self._sink:
                self._sink(asdict(entry))
            self._entries.append(entry)
            return entry

    @property
    def entries(self) -> list[AuditEntry]:
        return list(self._entries)

    def verify(self) -> bool:
        """True if no entry has been altered, removed or reordered."""
        prev = GENESIS
        for e in self._entries:
            body = {k: v for k, v in asdict(e).items() if k != "entry_hash"}
            if e.prev_hash != prev or _hash(body) != e.entry_hash:
                return False
            prev = e.entry_hash
        return True
