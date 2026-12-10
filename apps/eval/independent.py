"""Independent held-out test set: cases written by someone who has NOT seen the red-flag
list, the keyword lists or any results (docs/review/independent-test-set.md).

Unlike the gold set, these cases carry no pre-extracted symptoms: the system reads the
patient's own words, so this measures the whole triage path.

    python -m apps.eval.independent data/eval/independent_cases.csv            # offline, keyword mode
    python -m apps.eval.independent data/eval/independent_cases.csv --llm      # Gemini (needs GOOGLE_API_KEY)
    python -m apps.eval.independent FILE --write docs/review/independent-results.md

Exit code 1 if any case is under-triaged (the system chose a less urgent band).
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import sys
from pathlib import Path

from apps.agents.shared.schemas import HistoryOutput, Message
from apps.eval.triage_accuracy import BAND_ORDER, CaseResult, Report

COLUMNS = ["case_id", "text", "age", "sex", "pregnant", "conditions", "expected_band", "rationale", "author"]
DEFAULT_PATH = Path("data/eval/independent_cases.csv")


class CaseFileError(ValueError):
    pass


def load_cases(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = set(COLUMNS[:7]) - set(reader.fieldnames or [])
        if missing:
            raise CaseFileError(f"{path}: missing columns {sorted(missing)} (see the template)")
        rows = [r for r in reader if any((v or "").strip() for v in r.values())]
    cases, errors, ids = [], [], set()
    for n, r in enumerate(rows, start=2):
        cid, text, band = (r.get("case_id") or "").strip(), (r.get("text") or "").strip(), \
            (r.get("expected_band") or "").strip().lower()
        if not cid or cid in ids:
            errors.append(f"line {n}: case_id empty or repeated")
        if not text:
            errors.append(f"line {n}: text is empty")
        if band not in BAND_ORDER:
            errors.append(f"line {n}: expected_band must be green, yellow, orange or red")
        age = (r.get("age") or "").strip()
        if age and not age.isdigit():
            errors.append(f"line {n}: age must be whole years")
        preg = (r.get("pregnant") or "").strip().lower()
        if preg not in ("", "yes", "no"):
            errors.append(f"line {n}: pregnant must be yes, no or empty")
        ids.add(cid)
        cases.append({"id": cid, "text": text, "expected_band": band,
                      "age": int(age) if age.isdigit() else None,
                      "pregnant": {"yes": True, "no": False}.get(preg),
                      "conditions": [c.strip() for c in (r.get("conditions") or "").split(";") if c.strip()],
                      "rationale": (r.get("rationale") or "").strip()})
    if errors:
        raise CaseFileError("\n".join(errors))
    return cases


async def evaluate(cases: list[dict], use_llm: bool = False) -> Report:
    from apps.agents.keyword_extractor import KeywordSymptomExtractor
    from apps.agents.triage import LLMSymptomExtractor, TriageAgent
    from apps.rag.embedder import get_embedder
    from apps.rag.indexer import build_index, get_client
    from apps.rag.retriever import ProtocolRetriever

    embedder = get_embedder()
    retriever = ProtocolRetriever(build_index(get_client(ephemeral=True), embedder), embedder)
    agent = TriageAgent(retriever, extractor=lambda m: None)
    if use_llm:
        symptom_ids = sorted({m["symptom"] for m in retriever.collection.get(
            where={"kind": "symptom"}, include=["metadatas"])["metadatas"]})
        llm = LLMSymptomExtractor(symptom_ids, agent.detector.red_flag_ids)
    keyword = KeywordSymptomExtractor()

    report = Report()
    for c in cases:
        if use_llm:
            extracted = await llm([Message(role="user", content=c["text"])])
        else:
            extracted = keyword.extract(c["text"])
        if c["pregnant"] is not None:
            extracted.pregnant = c["pregnant"]
        profile = HistoryOutput(found=True, age=c["age"], conditions=c["conditions"])
        out = agent.assess(c["text"], extracted, profile, loops=agent.max_clarify_loops, cautious=not use_llm)
        report.results.append(CaseResult(c["id"], c["expected_band"], out.band, out.risk_score,
                                         out.next_action, out.reasoning_trace))
    return report


def to_markdown(report: Report, cases: list[dict], mode: str) -> str:
    by_id = {c["id"]: c for c in cases}
    lines = [f"# Independent test set: results ({mode})", "",
             f"Agreement **{report.agreement:.0%}**, under-triage **{report.under_triage_rate:.1%}** "
             f"({len(report.under_triaged)}), over-triage {len(report.over_triaged)}, n = {report.n}.", "",
             "| Case | Expected | System | Patient text | Author's rationale | System's reason |",
             "| --- | --- | --- | --- | --- | --- |"]
    for r in report.results:
        mark = "" if r.expected == r.predicted else (
            " **UNDER**" if BAND_ORDER[r.predicted] < BAND_ORDER[r.expected] else " over")
        c = by_id[r.case_id]
        lines.append(f"| {r.case_id} | {r.expected} | {r.predicted}{mark} | {c['text']} | {c['rationale']} "
                     f"| {r.reason} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", nargs="?", default=str(DEFAULT_PATH))
    ap.add_argument("--llm", action="store_true", help="extract symptoms with Gemini instead of keywords")
    ap.add_argument("--write", help="also write a markdown results table to this file")
    args = ap.parse_args(argv)
    try:
        cases = load_cases(Path(args.file))
    except (CaseFileError, FileNotFoundError) as e:
        print(e, file=sys.stderr)
        return 2
    mode = "Gemini extraction" if args.llm else "offline keyword extraction (cautious mode)"
    report = asyncio.run(evaluate(cases, args.llm))
    md = to_markdown(report, cases, mode)
    print(md)
    if args.write:
        Path(args.write).write_text(md, encoding="utf-8")
    return 1 if report.under_triaged else 0


if __name__ == "__main__":
    sys.exit(main())
