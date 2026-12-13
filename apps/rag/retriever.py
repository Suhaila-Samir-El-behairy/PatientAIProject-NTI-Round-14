"""Retrieve clinical protocol chunks (docs section 6.2: embed -> top-K -> rerank -> top-N)."""
from __future__ import annotations

from chromadb.api.models.Collection import Collection

from apps.agents.shared.schemas import Chunk
from apps.rag.embedder import Embedder
from apps.rag.reranker import PassThroughReranker, Reranker

GENERAL_CHUNK_ID = "GEN-001"


def _to_chunk(chunk_id: str, document: str, meta: dict, score: float | None = None) -> Chunk:
    return Chunk(
        chunk_id=chunk_id,
        text=document,
        kind=meta.get("kind", "symptom"),
        symptom=meta.get("symptom"),
        base_weight=float(meta.get("base_weight", 0.0)),
        specialty=meta.get("specialty"),
        advice_en=meta.get("advice_en", ""),
        advice_ar=meta.get("advice_ar", ""),
        medication=meta.get("medication") or None,
        medication_en=meta.get("medication_en", ""),
        medication_ar=meta.get("medication_ar", ""),
        source=meta.get("source", ""),
        score=score,
    )


class ProtocolRetriever:
    def __init__(self, collection: Collection, embedder: Embedder,
                 reranker: Reranker | None = None, top_k: int = 10, top_n: int = 3,
                 min_score: float = 0.15):
        self.collection = collection
        self.embedder = embedder
        self.reranker = reranker or PassThroughReranker()
        self.top_k = top_k
        self.top_n = top_n
        self.min_score = min_score
        self._lexicon = None

    def get_by_symptom(self, symptom: str) -> Chunk | None:
        """Exact lookup by canonical symptom / red-flag id (deterministic)."""
        res = self.collection.get(where={"symptom": symptom}, include=["documents", "metadatas"])
        if not res["ids"]:
            return None
        return _to_chunk(res["ids"][0], res["documents"][0], res["metadatas"][0])

    def get_by_id(self, chunk_id: str) -> Chunk | None:
        res = self.collection.get(ids=[chunk_id], include=["documents", "metadatas"])
        if not res["ids"]:
            return None
        return _to_chunk(res["ids"][0], res["documents"][0], res["metadatas"][0])

    def search(self, query: str, kind: str | None = "symptom") -> list[Chunk]:
        """Hybrid search: KB keyword matches first (exact, any dialect spelling the KB lists),
        then semantic matches with similarity >= min_score; up to top_n chunks."""
        lexical = self._lexical(query) if kind in (None, "symptom") else []
        semantic = self._semantic(query, kind)
        seen = {c.chunk_id for c in lexical}
        merged = lexical + [c for c in semantic if c.chunk_id not in seen]
        return merged[: self.top_n]

    def _lexical(self, query: str) -> list[Chunk]:
        if self._lexicon is None:
            from apps.agents.keyword_extractor import KeywordSymptomExtractor
            self._lexicon = KeywordSymptomExtractor()
        names = [s.name for s in self._lexicon.extract(query).symptoms]
        chunks = [self.get_by_symptom(n) for n in names]
        return [c.model_copy(update={"score": 1.0}) for c in chunks if c]

    def _semantic(self, query: str, kind: str | None) -> list[Chunk]:
        res = self.collection.query(
            query_embeddings=[self.embedder.embed_query(query)],
            n_results=self.top_k,
            where={"kind": kind} if kind else None,
            include=["documents", "metadatas", "distances"],
        )
        chunks = [
            _to_chunk(cid, doc, meta, score=round(1.0 - dist, 4))
            for cid, doc, meta, dist in zip(res["ids"][0], res["documents"][0],
                                            res["metadatas"][0], res["distances"][0], strict=True)
        ]
        chunks = [c for c in chunks if c.score is not None and c.score >= self.min_score]
        return self.reranker.rerank(query, chunks, self.top_n)

    def retrieve_protocol(self, symptom: str) -> Chunk | None:
        """Triage tool: exact symptom match first, else best semantic match."""
        chunk = self.get_by_symptom(symptom)
        if chunk:
            return chunk
        hits = self.search(symptom.replace("_", " "))
        return hits[0] if hits else None
