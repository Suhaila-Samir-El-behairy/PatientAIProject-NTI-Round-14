#!/usr/bin/env python3
"""Index the clinical knowledge base into the persistent Chroma store.

Usage:  python scripts/seed_kb.py            (uses EMBEDDING_PROVIDER from .env)
"""
from apps.agents.shared.config import get_settings
from apps.rag.embedder import get_embedder
from apps.rag.indexer import build_index, get_client, load_protocols


def main() -> None:
    settings = get_settings()
    kb = load_protocols()
    embedder = get_embedder()
    collection = build_index(get_client(), embedder, kb)
    print(f"Indexed {collection.count()} chunks (KB v{kb.get('version')}) into "
          f"'{collection.name}' at {settings.chroma_persist_dir} using {embedder.name}")


if __name__ == "__main__":
    main()
