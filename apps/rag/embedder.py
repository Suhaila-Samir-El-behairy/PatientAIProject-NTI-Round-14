"""Text embedders.

- ``HashingEmbedder``: offline, deterministic character n-gram hashing. Needs no
  key or model download, works on Arabic and English, and is what tests use.
  Good enough for a small KB; swap for a neural model for real semantic search.
- ``GoogleEmbedder``: Gemini embeddings via AI Studio (needs GOOGLE_API_KEY).

Index and query MUST use the same embedder; changing it means re-indexing.
"""
from __future__ import annotations

import hashlib
import math
from typing import Protocol

from apps.agents.shared.config import get_settings
from apps.agents.shared.text import normalize_text


class Embedder(Protocol):
    name: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class HashingEmbedder:
    def __init__(self, dim: int = 1024, ngram_range: tuple[int, int] = (3, 5)):
        self.dim = dim
        self.ngram_range = ngram_range
        self.name = f"hashing-{dim}-{ngram_range[0]}{ngram_range[1]}"

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        lo, hi = self.ngram_range
        for word in normalize_text(text).split():
            padded = f" {word} "
            for n in range(lo, hi + 1):
                for i in range(max(1, len(padded) - n + 1)):
                    gram = padded[i:i + n]
                    h = int.from_bytes(hashlib.blake2b(gram.encode(), digest_size=8).digest(), "big")
                    vec[h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class GoogleEmbedder:
    def __init__(self, model: str | None = None):
        from langchain_google_genai import GoogleGenerativeAIEmbeddings

        settings = get_settings()
        if not settings.google_api_key:
            raise RuntimeError("GOOGLE_API_KEY is required for EMBEDDING_PROVIDER=google")
        self.name = model or settings.embedding_model
        self._client = GoogleGenerativeAIEmbeddings(
            model=self.name, google_api_key=settings.google_api_key
        )

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._client.embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._client.embed_query(text)


def get_embedder(provider: str | None = None) -> Embedder:
    provider = provider or get_settings().embedding_provider
    if provider == "hashing":
        return HashingEmbedder()
    if provider == "google":
        return GoogleEmbedder()
    raise ValueError(f"Unknown EMBEDDING_PROVIDER '{provider}' (use 'hashing' or 'google')")
