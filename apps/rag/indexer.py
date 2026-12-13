"""Load the clinical knowledge base and index it into Chroma."""
from __future__ import annotations

import json
from pathlib import Path

import chromadb
from chromadb.api import ClientAPI
from chromadb.api.models.Collection import Collection

from apps.agents.shared.config import get_settings
from apps.rag.embedder import Embedder

_METADATA_FIELDS = ("kind", "symptom", "base_weight", "specialty", "advice_en", "advice_ar", "source",
                    "medication", "medication_en", "medication_ar")


def load_protocols(path: str | Path | None = None) -> dict:
    path = Path(path or get_settings().protocols_path)
    return json.loads(path.read_text(encoding="utf-8"))


def chunk_text(chunk: dict) -> str:
    """The text that gets embedded: English + Arabic + keywords."""
    return "\n".join([chunk["text_en"], chunk["text_ar"], " ".join(chunk.get("keywords", []))])


def get_client(persist_dir: str | None = None, ephemeral: bool = False) -> ClientAPI:
    settings = chromadb.Settings(anonymized_telemetry=False)
    if ephemeral:
        return chromadb.EphemeralClient(settings=settings)
    return chromadb.PersistentClient(path=persist_dir or get_settings().chroma_persist_dir,
                                     settings=settings)


def get_collection(client: ClientAPI, name: str | None = None) -> Collection:
    # embedding_function=None: we always pass our own embeddings.
    return client.get_or_create_collection(
        name or get_settings().kb_collection,
        embedding_function=None,
        configuration={"hnsw": {"space": "cosine"}},
    )


def build_index(client: ClientAPI, embedder: Embedder, kb: dict | None = None,
                collection_name: str | None = None) -> Collection:
    """(Re)index every chunk. Idempotent: upserts by chunk_id."""
    kb = kb or load_protocols()
    chunks = kb["chunks"]
    collection = get_collection(client, collection_name)
    texts = [chunk_text(c) for c in chunks]
    collection.upsert(
        ids=[c["chunk_id"] for c in chunks],
        documents=texts,
        embeddings=embedder.embed_documents(texts),
        metadatas=[
            {**{k: c[k] for k in _METADATA_FIELDS if c.get(k) not in (None, "")},
             "version": kb.get("version", ""), "embedder": embedder.name}
            for c in chunks
        ],
    )
    return collection
