"""Per-agent contract (docs section 5.1)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from apps.agents.shared.schemas import SessionState


class Agent(ABC):
    name: ClassVar[str]
    description: ClassVar[str]          # used by the orchestrator to decide when to call
    tools: ClassVar[list[str]] = []     # tool names the orchestrator can grant
    memory_scopes: ClassVar[list[str]] = []

    @abstractmethod
    async def run(self, state: SessionState) -> SessionState:
        """State in, updated state out. Writes only to its own slice + messages/trace."""
