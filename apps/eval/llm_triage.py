"""Triage end to end with Gemini: the patient's words -> Gemini symptom extraction -> score -> band.

The gold-set evaluation (``triage_accuracy``) gives the scorer the expected symptoms, so it never
tests whether the language model understands the patient. This one does: each gold case's text
goes through ``LLMSymptomExtractor`` exactly as in production, with **no keyword fallback**, so
a Gemini error is counted as an error and never hidden by the fallback.

    python -m apps.eval.llm_triage                     # needs GOOGLE_API_KEY (or a network secret)
    python -m apps.eval.llm_triage --rpm 8 --limit 10  # free tier: stay under its requests per minute

It writes ``data/eval/results/llm_triage.json`` (model, date, every case), which
``python -m apps.eval.report`` reads for its "Triage end-to-end with Gemini" row. Exit code 1 if
any case is under-triaged or any extraction failed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from apps.agents.shared.schemas import HistoryOutput, Message, SymptomSet
from apps.eval.triage_accuracy import BAND_ORDER, CaseResult, Report, load_gold

RESULTS_PATH = Path("data/eval/results/llm_triage.json")


@dataclass
class Extraction:
    case_id: str
    expected: list[str]                 # symptom names in the gold case
    got: list[str]                      # what Gemini extracted
    red_flags: list[str]
    severity_gap: int | None            # largest |gold - Gemini| severity over shared symptoms
    seconds: float

    @property
    def same_symptoms(self) -> bool:
        return set(self.expected) == set(self.got)


@dataclass
class Run:
    model: str
    report: Report = field(default_factory=Report)
    extractions: list[Extraction] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)      # case id -> error type (never the key)

    def summary(self) -> dict:
        r, ex = self.report, self.extractions
        return {
            "model": self.model, "date": datetime.now(UTC).date().isoformat(), "n": r.n,
            "errors": len(self.errors), "agreement": round(r.agreement, 4),
            "under_triaged": len(r.under_triaged), "under_triage_rate": round(r.under_triage_rate, 4),
            "under_triage_upper_95": round(r.under_triage_upper_95, 4), "over_triaged": len(r.over_triaged),
            "same_symptoms": round(sum(e.same_symptoms for e in ex) / len(ex), 4) if ex else 0.0,
            "median_seconds": round(sorted(e.seconds for e in ex)[len(ex) // 2], 2) if ex else None,
        }


def _severity_gap(gold: SymptomSet, got: SymptomSet) -> int | None:
    g = {s.name: s.severity for s in gold.symptoms if s.severity is not None}
    o = {s.name: s.severity for s in got.symptoms if s.severity is not None}
    shared = g.keys() & o.keys()
    return max(abs(g[k] - o[k]) for k in shared) if shared else None


async def evaluate(agent, extractor, cases: list[dict], model: str, rpm: float = 8,
                   retries: int = 3, sleep=asyncio.sleep, clock=time.monotonic) -> Run:
    """``extractor``: an ``LLMSymptomExtractor`` (or a stand-in in tests). ``rpm``: requests per
    minute to stay under (Gemini's free tier limits them); a rate-limit error is retried."""
    run, gap, last = Run(model), 60.0 / rpm if rpm else 0.0, None
    for case in cases:
        got, err = None, None
        for attempt in range(retries + 1):
            if last is not None and gap:
                await sleep(max(0.0, gap - (clock() - last)))
            last, started = clock(), clock()
            try:
                got = await extractor([Message(role="user", content=case["text"])])
                break
            except Exception as exc:                      # noqa: BLE001 - recorded, never raised
                err = type(exc).__name__
                if "429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc):
                    await sleep(min(60.0, 10.0 * (attempt + 1)))
                    continue
                break
        if got is None:
            run.errors[case["id"]] = err or "no result"
            continue
        gold = SymptomSet(**case["extracted"])
        run.extractions.append(Extraction(
            case["id"], [s.name for s in gold.symptoms], [s.name for s in got.symptoms], list(got.red_flags),
            _severity_gap(gold, got), round(clock() - started, 2)))
        profile = HistoryOutput(found=True, age=case["extracted"].get("age"), **case.get("profile", {}))
        out = agent.assess(case["text"], got, profile, loops=agent.max_clarify_loops)
        run.report.results.append(CaseResult(case["id"], case["expected_band"], out.band, out.risk_score,
                                             out.next_action, out.reasoning_trace))
    return run


def save(run: Run, path: Path = RESULTS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {**run.summary(),
            "note": "Gold cases (synthetic, one author) through Gemini extraction, no keyword fallback.",
            "cases": [asdict(r) for r in run.report.results],
            "extractions": [{**asdict(e), "same_symptoms": e.same_symptoms} for e in run.extractions],
            "error_cases": run.errors}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def load_saved(path: Path = RESULTS_PATH) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--rpm", type=float, default=8, help="requests per minute (free tier: stay under 10)")
    ap.add_argument("--limit", type=int, default=0, help="only the first N cases (0: all)")
    ap.add_argument("--no-save", action="store_true")
    args = ap.parse_args(argv)

    from apps.agents.shared.config import get_settings
    from apps.agents.triage import LLMSymptomExtractor, TriageAgent
    from apps.rag.embedder import get_embedder
    from apps.rag.indexer import build_index, get_client
    from apps.rag.retriever import ProtocolRetriever

    s = get_settings()
    if not s.google_api_key:
        print("GOOGLE_API_KEY is not set. Put it in .env, or save it as a network secret for "
              "generativelanguage.googleapis.com (header x-goog-api-key) and set GOOGLE_API_KEY to any "
              "placeholder so the SDK starts.")
        return 2
    embedder = get_embedder()
    agent = TriageAgent(ProtocolRetriever(build_index(get_client(ephemeral=True), embedder), embedder))
    symptom_ids = sorted({m["symptom"] for m in agent.retriever.collection.get(
        where={"kind": "symptom"}, include=["metadatas"])["metadatas"]})
    extractor = LLMSymptomExtractor(symptom_ids, agent.detector.red_flag_ids)
    cases = load_gold()[: args.limit or None]
    print(f"{len(cases)} cases through {s.llm_model} at up to {args.rpm:g} requests a minute...")
    run = asyncio.run(evaluate(agent, extractor, cases, s.llm_model, rpm=args.rpm))

    for r in run.report.results:
        mark = "" if r.expected == r.predicted else (
            "  UNDER" if BAND_ORDER[r.predicted] < BAND_ORDER[r.expected] else "  over")
        e = next(x for x in run.extractions if x.case_id == r.case_id)
        print(f"{r.case_id:5} {r.expected:7} -> {r.predicted:7}{mark:7} gold {e.expected} | gemini {e.got}")
    for cid, err in run.errors.items():
        print(f"{cid:5} ERROR {err}")
    print(json.dumps(run.summary(), indent=1))
    if not args.no_save:
        save(run)
        print(f"written to {RESULTS_PATH}")
    return 1 if run.report.under_triaged or run.errors else 0


if __name__ == "__main__":
    sys.exit(main())
