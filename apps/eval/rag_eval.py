"""Offline RAG evaluation (docs section 12, "RAG" row). No API key needed.

Two parts, matching how the KB is used:

1. Retrieval of the free-text fallback (``ProtocolRetriever.search``): for each
   gold case, does semantic search over the patient's words find the protocol
   chunks of the symptoms they describe? Reports hit@3, precision@3 and MRR.
   (Production first matches canonical symptom ids exactly; search is only the
   fallback, so this measures the weakest path.)
2. Grounding of triage answers (the Ragas "faithfulness" / "context precision"
   ideas, computed deterministically because the patient-facing text is
   template + KB advice):
   - context precision: share of cited chunks that belong to the case's symptoms
     or red flags;
   - faithfulness: share of answers whose advice is copied verbatim from a cited
     chunk (no clinical sentence that is not in the KB).

``apps/eval/ragas_eval.py`` runs the real Ragas metrics when an LLM key is set.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from apps.agents.shared import prompts
from apps.agents.shared.guardrails import get_detector
from apps.agents.shared.schemas import HistoryOutput, SymptomSet
from apps.agents.triage import TriageAgent
from apps.rag.retriever import ProtocolRetriever


@dataclass
class RagReport:
    n_retrieval: int
    hit_at_3: float
    precision_at_3: float
    mrr: float
    n_answers: int
    context_precision: float
    faithfulness: float
    failures: list[str]


def _kb(path: str = "data/knowledge/triage_protocols.json") -> dict[str, dict]:
    return {c["chunk_id"]: c for c in json.loads(Path(path).read_text(encoding="utf-8"))["chunks"]}


def evaluate(retriever: ProtocolRetriever, cases: list[dict]) -> RagReport:
    kb = _kb()
    by_symptom = {c["symptom"]: cid for cid, c in kb.items()}
    detector = get_detector()
    agent = TriageAgent(retriever, detector=detector)
    hits = prec = rr = 0.0
    n_ret = 0
    n_ans = cp_num = cp_den = faithful = 0
    failures: list[str] = []
    for case in cases:
        expected = {by_symptom[s["name"]] for s in case["extracted"]["symptoms"] if s["name"] in by_symptom}
        if expected and not detector.scan(case["text"]).red_flags:
            n_ret += 1
            got = [c.chunk_id for c in retriever.search(case["text"])][:3]
            relevant = [g for g in got if g in expected]
            hits += bool(relevant)
            prec += len(relevant) / len(got) if got else 0.0
            rr += next((1 / (i + 1) for i, g in enumerate(got) if g in expected), 0.0)
            if not relevant:
                failures.append(f"{case['id']}: search({case['text']!r}) -> {got}, expected {sorted(expected)}")

        extracted = SymptomSet(**case["extracted"])
        out = agent.assess(case["text"], extracted, HistoryOutput(found=True, **case.get("profile", {})),
                           loops=agent.max_clarify_loops)
        if out.next_action == "need_more_info":
            continue
        n_ans += 1
        allowed = expected | {by_symptom[f] for f in out.red_flags if f in by_symptom} | {"GEN-001"}
        cp_den += len(out.cited_chunks)
        cp_num += sum(c in allowed for c in out.cited_chunks)
        lang = "en"
        advice_ok = any(kb[c][f"advice_{lang}"] in out.explanation_en for c in out.cited_chunks if c in kb)
        template_ok = out.next_action == "escalate_emergency" and any(
            kb[c][f"text_{lang}"] in out.explanation_en or kb[c][f"advice_{lang}"] in out.explanation_en
            for c in out.cited_chunks if c in kb)
        if advice_ok or template_ok or out.explanation_en.strip() in {
                v["en"] for v in prompts.ACTION_TEMPLATES.values()}:
            faithful += 1
        else:
            failures.append(f"{case['id']}: answer not traceable to cited chunks {out.cited_chunks}")
    return RagReport(
        n_retrieval=n_ret, hit_at_3=hits / n_ret if n_ret else 0, precision_at_3=prec / n_ret if n_ret else 0,
        mrr=rr / n_ret if n_ret else 0, n_answers=n_ans,
        context_precision=cp_num / cp_den if cp_den else 0, faithfulness=faithful / n_ans if n_ans else 0,
        failures=failures)
