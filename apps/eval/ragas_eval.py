"""Ragas metrics with an LLM judge (docs section 12: faithfulness > 0.9, context precision > 0.8).

NOT RUN IN THE DEV ENVIRONMENT (no GOOGLE_API_KEY, Ragas not installed). The
offline, deterministic version of the same checks is apps/eval/rag_eval.py and
is what ``python -m apps.eval.report`` uses. Run this once a key is available:

    pip install "ragas>=0.2" langchain-google-genai
    python -m apps.eval.ragas_eval

Ragas' API changes between versions; this targets the 0.2 style
(``EvaluationDataset`` + ``LangchainLLMWrapper``).
"""
from __future__ import annotations

import json
from pathlib import Path


def build_samples() -> list[dict]:
    """One sample per gold case: patient words, cited KB context, patient-facing answer."""
    from apps.agents.shared.schemas import HistoryOutput, SymptomSet
    from apps.agents.triage import TriageAgent
    from apps.eval.triage_accuracy import load_gold
    from apps.rag.embedder import get_embedder
    from apps.rag.indexer import build_index, get_client
    from apps.rag.retriever import ProtocolRetriever

    kb = {c["chunk_id"]: c for c in json.loads(
        Path("data/knowledge/triage_protocols.json").read_text(encoding="utf-8"))["chunks"]}
    emb = get_embedder()
    agent = TriageAgent(ProtocolRetriever(build_index(get_client(ephemeral=True), emb), emb))
    samples = []
    for case in load_gold():
        out = agent.assess(case["text"], SymptomSet(**case["extracted"]),
                           HistoryOutput(found=True, **case.get("profile", {})), loops=agent.max_clarify_loops)
        if not out.cited_chunks:
            continue
        samples.append({
            "user_input": case["text"],
            "retrieved_contexts": [kb[c]["text_en"] + " " + kb[c]["advice_en"] for c in out.cited_chunks if c in kb],
            "response": out.explanation_en,
            "reference": " ".join(kb[c]["advice_en"] for c in out.cited_chunks if c in kb),
        })
    return samples


def main() -> None:
    from apps.agents.shared.config import get_settings
    if not get_settings().google_api_key:
        raise SystemExit("GOOGLE_API_KEY not set: Ragas needs an LLM judge. "
                         "Use `python -m apps.eval.report` for the offline metrics.")
    from langchain_google_genai import ChatGoogleGenerativeAI
    from ragas import EvaluationDataset, evaluate
    from ragas.llms import LangchainLLMWrapper
    from ragas.metrics import Faithfulness, LLMContextPrecisionWithReference

    s = get_settings()
    judge = LangchainLLMWrapper(ChatGoogleGenerativeAI(model=s.llm_model, google_api_key=s.google_api_key))
    result = evaluate(EvaluationDataset.from_list(build_samples()),
                      metrics=[Faithfulness(llm=judge), LLMContextPrecisionWithReference(llm=judge)])
    print(result)


if __name__ == "__main__":
    main()
