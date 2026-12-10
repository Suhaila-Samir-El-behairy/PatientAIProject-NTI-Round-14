"""Patient episodic memory: vector index of prior-visit summaries (docs section 6.1).

Every query is filtered by patient_id, so one patient's history can never be
retrieved for another. Only the History Agent uses this.
"""
from __future__ import annotations

from chromadb.api import ClientAPI

from apps.rag.embedder import Embedder

EPISODES_COLLECTION = "patient_episodes"


class EpisodeIndex:
    def __init__(self, client: ClientAPI, embedder: Embedder, collection_name: str = EPISODES_COLLECTION):
        self.embedder = embedder
        self.collection = client.get_or_create_collection(
            collection_name, embedding_function=None, configuration={"hnsw": {"space": "cosine"}},
        )

    def add(self, episodes: list[dict]) -> None:
        """Upsert episodes: dicts with episode_id, patient_id, date, summary."""
        if not episodes:
            return
        self.collection.upsert(
            ids=[e["episode_id"] for e in episodes],
            documents=[e["summary"] for e in episodes],
            embeddings=self.embedder.embed_documents([e["summary"] for e in episodes]),
            metadatas=[{"patient_id": e["patient_id"], "date": e["date"]} for e in episodes],
        )

    def delete_patient(self, patient_id: str) -> None:
        """Erasure: drop every episode of one patient from the index."""
        self.collection.delete(where={"patient_id": patient_id})

    def search(self, patient_id: str, query: str, top_k: int = 5) -> list[dict]:
        res = self.collection.query(
            query_embeddings=[self.embedder.embed_query(query or "visit")],
            n_results=top_k,
            where={"patient_id": patient_id},
            include=["documents", "metadatas", "distances"],
        )
        return [
            {"episode_id": eid, "date": meta["date"], "summary": doc, "score": round(1.0 - dist, 4)}
            for eid, doc, meta, dist in zip(res["ids"][0], res["documents"][0],
                                            res["metadatas"][0], res["distances"][0], strict=True)
        ]
