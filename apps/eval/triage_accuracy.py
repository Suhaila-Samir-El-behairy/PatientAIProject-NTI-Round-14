"""Triage accuracy against the gold set (docs section 12).

Runs ``TriageAgent.assess`` on every gold case (the LLM extraction step is
replaced by the case's ``extracted`` field, so no API key is needed) and
reports band agreement, under-triage and over-triage.

    python -m apps.eval.triage_accuracy
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from apps.agents.shared.schemas import HistoryOutput, SymptomSet
from apps.agents.triage import TriageAgent

BAND_ORDER = {"green": 0, "yellow": 1, "orange": 2, "red": 3}
DEFAULT_GOLD_PATH = Path("data/eval/gold_cases.json")


@dataclass
class CaseResult:
    case_id: str
    expected: str
    predicted: str
    score: float
    next_action: str
    reason: str


@dataclass
class Report:
    results: list[CaseResult] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.results)

    @property
    def agreement(self) -> float:
        return sum(r.expected == r.predicted for r in self.results) / self.n if self.n else 0.0

    @property
    def under_triaged(self) -> list[CaseResult]:
        return [r for r in self.results if BAND_ORDER[r.predicted] < BAND_ORDER[r.expected]]

    @property
    def over_triaged(self) -> list[CaseResult]:
        return [r for r in self.results if BAND_ORDER[r.predicted] > BAND_ORDER[r.expected]]

    @property
    def under_triage_rate(self) -> float:
        return len(self.under_triaged) / self.n if self.n else 0.0

    @property
    def under_triage_upper_95(self) -> float:
        """The highest under-triage rate these results still allow, at 95% confidence."""
        return upper_bound_95(len(self.under_triaged), self.n)


def upper_bound_95(k: int, n: int) -> float:
    """One-sided 95% upper confidence bound for a rate seen ``k`` times in ``n`` cases (exact
    binomial, Clopper-Pearson). With k = 0 this is 1 - 0.05^(1/n), close to the "rule of three"
    3/n: 0 misses in 52 cases still allows a true rate of up to 5.6%. Showing a rate under 1%
    with no misses needs about 300 cases."""
    if n <= 0:
        return 1.0
    if k >= n:
        return 1.0

    def cdf(p: float) -> float:            # P(X <= k) for X ~ Binomial(n, p)
        term, total = (1 - p) ** n, 0.0
        for i in range(k + 1):
            total += term
            term *= (n - i) / (i + 1) * p / (1 - p)
        return total

    lo, hi = k / n, 1.0
    for _ in range(60):                    # bisection: the p where P(X <= k) falls to 5%
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if cdf(mid) > 0.05 else (lo, mid)
    return hi


def load_gold(path: Path = DEFAULT_GOLD_PATH) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


def evaluate(agent: TriageAgent, cases: list[dict]) -> Report:
    report = Report()
    for case in cases:
        extracted = SymptomSet(**case["extracted"])
        profile = HistoryOutput(found=True, **case.get("profile", {}))
        # Gold cases are complete: evaluate the final decision, not the clarifying loop.
        out = agent.assess(case["text"], extracted, profile, loops=agent.max_clarify_loops)
        report.results.append(CaseResult(case["id"], case["expected_band"], out.band,
                                         out.risk_score, out.next_action, out.reasoning_trace))
    return report


def evaluate_from_text(agent: TriageAgent, cases: list[dict], extractor) -> Report:
    """End-to-end from the patient's words: ``extractor`` (e.g. the keyword fallback)
    replaces the gold ``extracted`` field. Age comes from the patient record, as in production."""
    report = Report()
    for case in cases:
        extracted = extractor.extract(case["text"])
        profile = HistoryOutput(found=True, age=case["extracted"].get("age"), **case.get("profile", {}))
        out = agent.assess(case["text"], extracted, profile, loops=agent.max_clarify_loops, cautious=True)
        report.results.append(CaseResult(case["id"], case["expected_band"], out.band,
                                         out.risk_score, out.next_action, out.reasoning_trace))
    return report


def main() -> None:
    from rich.console import Console
    from rich.table import Table

    from apps.rag.embedder import get_embedder
    from apps.rag.indexer import build_index, get_client
    from apps.rag.retriever import ProtocolRetriever

    embedder = get_embedder()
    collection = build_index(get_client(ephemeral=True), embedder)
    report = evaluate(TriageAgent(ProtocolRetriever(collection, embedder)), load_gold())

    table = Table(title="Triage gold-set evaluation")
    for col in ("case", "expected", "predicted", "score", "action", "reason"):
        table.add_column(col)
    for r in report.results:
        style = "" if r.expected == r.predicted else (
            "red" if BAND_ORDER[r.predicted] < BAND_ORDER[r.expected] else "yellow")
        table.add_row(r.case_id, r.expected, r.predicted, f"{r.score:.2f}", r.next_action,
                      r.reason[:70], style=style)
    console = Console()
    console.print(table)
    console.print(f"Agreement: {report.agreement:.0%}  |  under-triage: "
                  f"{report.under_triage_rate:.0%} ({len(report.under_triaged)})  |  "
                  f"over-triage: {len(report.over_triaged)}  |  n={report.n}")


if __name__ == "__main__":
    main()
