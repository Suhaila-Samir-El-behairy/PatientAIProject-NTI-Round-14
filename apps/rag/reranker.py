"""Reranker.

Phase 1 uses a pass-through reranker that keeps the vector-search order. A
cross-encoder (bge-reranker-v2, see docs section 6.2) can implement the same
``rerank`` signature later without touching the retriever.
"""
from typing import Protocol

from apps.agents.shared.schemas import Chunk


class Reranker(Protocol):
    def rerank(self, query: str, chunks: list[Chunk], top_n: int) -> list[Chunk]: ...


class PassThroughReranker:
    def rerank(self, query: str, chunks: list[Chunk], top_n: int) -> list[Chunk]:
        return chunks[:top_n]
