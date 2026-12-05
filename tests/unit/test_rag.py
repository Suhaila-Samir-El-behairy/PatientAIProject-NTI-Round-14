import pytest

from apps.rag.embedder import HashingEmbedder, get_embedder
from apps.rag.indexer import build_index, get_client


def test_kb_chunks_are_complete(kb):
    ids = [c["chunk_id"] for c in kb["chunks"]]
    assert len(ids) == len(set(ids)), "duplicate chunk ids"
    for c in kb["chunks"]:
        assert c["text_en"] and c["text_ar"], c["chunk_id"]
        assert c["advice_en"] and c["advice_ar"], c["chunk_id"]
        assert 0 < c["base_weight"] <= 1, c["chunk_id"]


def test_index_is_idempotent(kb, embedder):
    client = get_client(ephemeral=True)
    build_index(client, embedder, kb, collection_name="idempotent-test")
    col = build_index(client, embedder, kb, collection_name="idempotent-test")
    assert col.count() == len(kb["chunks"])


def test_get_by_symptom(retriever):
    assert retriever.get_by_symptom("fever").chunk_id == "KB-001"
    assert retriever.get_by_symptom("chest_pain").kind == "red_flag"
    assert retriever.get_by_symptom("not-a-symptom") is None


@pytest.mark.parametrize(("query", "expected"), [
    ("sneezing", "KB-004"),
    ("حرقان في البول", "KB-013"),
    ("dizzy and lightheaded", "KB-011"),
])
def test_search_top_hit(retriever, query, expected):
    hits = retriever.search(query)
    assert hits and hits[0].chunk_id == expected
    assert len(hits) <= retriever.top_n


def test_retrieve_protocol_prefers_exact_match(retriever):
    assert retriever.retrieve_protocol("abdominal_pain").chunk_id == "KB-006"


def test_hashing_embedder_is_deterministic_and_normalized():
    e = HashingEmbedder(dim=64)
    a, b = e.embed_query("سخونية"), e.embed_query("سخونيه")   # ة/ه folded
    assert a == b
    assert abs(sum(v * v for v in a) - 1.0) < 1e-9


def test_unknown_provider():
    with pytest.raises(ValueError):
        get_embedder("nope")
