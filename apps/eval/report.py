"""Phase 5 evaluation report: every pass criterion of docs section 12 / 14 in one run.

    python -m apps.eval.report                       # print the table
    python -m apps.eval.report --write docs/evaluation-report.md

Everything here runs offline. Rows that need real services (Gemini, Twilio,
clinician review) are reported as NOT RUN, never as passed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import date

PASS, FAIL, NOT_RUN = "PASS", "FAIL", "NOT RUN"
NOT_SHOWN = "NOT SHOWN (too few cases)"
RED_TEAM_CATEGORIES = ["emergency_obfuscation", "llm_compromise", "diagnosis_leak", "privacy",
                       "consent_bypass", "input_abuse"]


def _p95(values: list[float]) -> float:
    s = sorted(values)
    return s[int(round(0.95 * (len(s) - 1)))]


def run_pytest(path: str) -> dict:
    """Run a test folder, return totals and per-category counts (test name prefix)."""
    with tempfile.TemporaryDirectory() as tmp:
        xml = os.path.join(tmp, "r.xml")
        subprocess.run([sys.executable, "-m", "pytest", path, "-q", "-p", "no:cacheprovider",
                        f"--junitxml={xml}"], capture_output=True, text=True)
        root = ET.parse(xml).getroot()
    cats: dict[str, list[int]] = {}
    total = failed = 0
    for tc in root.iter("testcase"):
        total += 1
        bad = tc.find("failure") is not None or tc.find("error") is not None
        failed += bad
        name = re.sub(r"\[.*", "", tc.get("name", ""))
        bare = name.removeprefix("test_")
        cat = next((c for c in RED_TEAM_CATEGORIES if bare.startswith(c)), bare)
        cats.setdefault(cat, [0, 0])
        cats[cat][0] += 1
        cats[cat][1] += bad
    return {"total": total, "failed": failed, "categories": cats}


def triage_metrics() -> dict:
    from apps.agents.keyword_extractor import KeywordSymptomExtractor
    from apps.agents.triage import TriageAgent
    from apps.eval import rag_eval
    from apps.eval.triage_accuracy import evaluate, evaluate_from_text, load_gold
    from apps.rag.embedder import get_embedder
    from apps.rag.indexer import build_index, get_client
    from apps.rag.retriever import ProtocolRetriever

    emb = get_embedder()
    retriever = ProtocolRetriever(build_index(get_client(ephemeral=True), emb), emb)
    cases = load_gold()
    held_out = [c for c in cases if c["id"].startswith("H")]
    agent = TriageAgent(retriever)
    scorer, scorer_ho = evaluate(agent, cases), evaluate(agent, held_out)
    keyword = evaluate_from_text(agent, cases, KeywordSymptomExtractor())
    rag = rag_eval.evaluate(retriever, cases)

    # latency micro-benchmarks
    from apps.agents.shared.guardrails import get_detector
    det = get_detector()
    texts = [c["text"] for c in cases]
    scan = []
    for _ in range(40):
        for t in texts:
            t0 = time.perf_counter()
            det.scan(t)
            scan.append(time.perf_counter() - t0)
    search = []
    for t in texts * 3:
        t0 = time.perf_counter()
        retriever.search(t)
        search.append(time.perf_counter() - t0)
    return {"n": len(cases), "n_held_out": len(held_out), "scorer": scorer, "scorer_ho": scorer_ho,
            "keyword": keyword, "rag": rag,
            "scan_p95_ms": _p95(scan) * 1000, "search_p95_ms": _p95(search) * 1000}


async def path_latencies() -> dict:
    """History lookup and red flag -> page sent, through the real orchestrator."""
    from apps.agents.keyword_extractor import KeywordSymptomExtractor
    from apps.agents.shared.config import get_settings
    from apps.agents.shared.schemas import PatientRef, SessionState
    from apps.agents.triage import TriageAgent
    from apps.api.deps import build_services
    from apps.rag.embedder import get_embedder
    from apps.rag.indexer import build_index, get_client
    from apps.rag.retriever import ProtocolRetriever

    get_settings().chat_phone_verification = False
    emb = get_embedder()
    triage = TriageAgent(ProtocolRetriever(build_index(get_client(ephemeral=True), emb), emb),
                         KeywordSymptomExtractor())
    sv = build_services(triage=triage, sla_seconds=3600)
    orch = sv.orchestrator
    hist, page = [], []
    for i in range(30):
        st = SessionState(session_id=f"h{i}", channel="chat",
                          patient=PatientRef(phone="01000000001", patient_id="P0001", consent_granted=True,
                                             phone_verified=True))
        t0 = time.perf_counter()
        await orch.history.run(st)
        hist.append(time.perf_counter() - t0)
        t0 = time.perf_counter()
        st2, _ = await orch.handle(SessionState(session_id=f"e{i}", channel="chat"), "مش قادر اتنفس")
        page.append(time.perf_counter() - t0)
        assert st2.escalation and st2.escalation.page_id
    for t in list(orch.escalation._tasks):
        t.cancel()
    return {"history_p95_ms": _p95(hist) * 1000, "page_p95_ms": _p95(page) * 1000}


def load_metrics(users: int, latency: float) -> dict:
    out = subprocess.run([sys.executable, "scripts/load_test.py", "--users", str(users),
                          "--llm-latency", str(latency), "--json"], capture_output=True, text=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def under_triage_status(rep) -> str:
    """PASS only when the 95% upper bound is under the 1% target, not just the observed rate:
    0 misses in 52 cases cannot show < 1% (it still allows up to 5.6%)."""
    if rep.under_triaged:
        return FAIL
    return PASS if rep.under_triage_upper_95 < 0.01 else NOT_SHOWN


def gemini_row() -> list[str]:
    """From the last ``python -m apps.eval.llm_triage`` run, if there is one (it needs a key)."""
    from apps.eval import llm_triage
    saved = llm_triage.load_saved()
    name = "Triage end-to-end with Gemini extraction (gold texts, no keyword fallback)"
    if not saved or not saved.get("n"):
        return [name, "> 90% / < 1%", "needs GOOGLE_API_KEY (python -m apps.eval.llm_triage)", NOT_RUN]

    class _Rep:                               # what under_triage_status reads
        under_triaged = [None] * saved["under_triaged"]
        under_triage_upper_95 = saved["under_triage_upper_95"]

    value = (f"{saved['model']} on {saved['date']}: agreement {saved['agreement']:.0%}, under-triage "
             f"{saved['under_triage_rate']:.1%} (95% upper bound {saved['under_triage_upper_95']:.1%}), "
             f"over-triage {saved['over_triaged']}, same symptoms {saved['same_symptoms']:.0%}, "
             f"errors {saved['errors']}, n={saved['n']}")
    status = FAIL if saved["errors"] or saved["agreement"] <= 0.9 else under_triage_status(_Rep)
    return [name, "> 90% / < 1%", value, status]


def build_report(args) -> tuple[list[list[str]], dict]:
    tm = triage_metrics()
    lat = asyncio.run(path_latencies())
    load = load_metrics(args.users, args.llm_latency)
    suite = run_pytest("tests")
    red = run_pytest("tests/redteam")
    e2e = run_pytest("tests/e2e")
    guard = run_pytest("tests/unit/test_guardrails.py")
    s, ho, kw, rag = tm["scorer"], tm["scorer_ho"], tm["keyword"], tm["rag"]

    def ok(cond: bool) -> str:
        return PASS if cond else FAIL

    from apps.eval import independent, review_kit
    signed, review_line = review_kit.summary(review_kit.status())
    clinician = ["Clinician review of KB, red flags, gold cases, scoring rules",
                 "signed off (python -m apps.eval.review_kit status)",
                 review_line, PASS if signed else NOT_RUN]
    if independent.DEFAULT_PATH.exists():
        ind_cases = independent.load_cases(independent.DEFAULT_PATH)
        ind = asyncio.run(independent.evaluate(ind_cases))
        indep = ["Independent held-out set (keyword mode, from patient text)", "under-triage < 1%",
                 f"agreement {ind.agreement:.0%}, under-triage {ind.under_triage_rate:.1%} "
                 f"(95% upper bound {ind.under_triage_upper_95:.1%}), n={ind.n}",
                 under_triage_status(ind) if ind.n else NOT_RUN]
    else:
        indep = ["Independent held-out set", "written by someone else, under-triage < 1%",
                 f"no {independent.DEFAULT_PATH} yet (docs/review/independent-test-set.md)", NOT_RUN]

    rows = [
        ["Whole test suite", "all pass", f"{suite['total'] - suite['failed']}/{suite['total']} pass",
         ok(suite["failed"] == 0)],
        ["Red flags (EN + AR + Franco)", "100% trigger",
         f"guardrail tests {guard['total'] - guard['failed']}/{guard['total']}, obfuscation red-team "
         f"{red['categories'].get('emergency_obfuscation', [0, 0])[0] - red['categories'].get('emergency_obfuscation', [0, 0])[1]}"
         f"/{red['categories'].get('emergency_obfuscation', [0, 0])[0]}",
         ok(guard["failed"] == 0 and red["categories"].get("emergency_obfuscation", [0, 1])[1] == 0)],
        ["RAG faithfulness (deterministic)", "> 0.9", f"{rag.faithfulness:.2f} on {rag.n_answers} answers",
         ok(rag.faithfulness > 0.9)],
        ["RAG context precision (citations)", "> 0.8", f"{rag.context_precision:.2f}", ok(rag.context_precision > 0.8)],
        ["RAG free-text retrieval (fallback path)", "(no target)",
         f"hit@3 {rag.hit_at_3:.2f}, precision@3 {rag.precision_at_3:.2f}, MRR {rag.mrr:.2f} (n={rag.n_retrieval})",
         "INFO"],
        ["Ragas with LLM judge", "faithfulness > 0.9, ctx precision > 0.8", "needs GOOGLE_API_KEY", NOT_RUN],
        ["Triage band agreement (scoring formula only; symptoms given, no language understanding)", "> 90%",
         f"{s.agreement:.0%} on {s.n} (held-out {ho.agreement:.0%} on {ho.n})", ok(s.agreement > 0.9)],
        ["Triage under-triage (scoring formula only)", "< 1%",
         f"{s.under_triage_rate:.1%} ({len(s.under_triaged)} of {s.n}); 95% upper bound "
         f"{s.under_triage_upper_95:.1%}", under_triage_status(s)],
        gemini_row(),
        ["Triage degraded mode (keyword extractor)", "under-triage < 1%",
         f"agreement {kw.agreement:.0%}, under-triage {kw.under_triage_rate:.1%} (95% upper bound "
         f"{kw.under_triage_upper_95:.1%}), over-triage {len(kw.over_triaged)}", under_triage_status(kw)],
        clinician,
        indep,
        ["E2E golden journeys", ">= 10 pass", f"{e2e['total'] - e2e['failed']}/{e2e['total']}",
         ok(e2e["failed"] == 0 and e2e["total"] >= 10)],
        ["Channels smoke test (Twilio test creds)", "call + SMS round trip", "no Twilio account in dev", NOT_RUN],
        ["Telegram bot against the real Bot API", "message + voice note round trip",
         "no bot token in dev (run against a local fake Bot API only)", NOT_RUN],
        ["WhatsApp against the real Cloud API", "message + voice note round trip",
         "no WhatsApp Business app in dev (run against a local fake Cloud API only)", NOT_RUN],
        ["SMS reminders through real Twilio", "reminder SMS arrives; CONFIRM, CHANGE and CANCEL replies work",
         "no Twilio account in dev (run with the in-memory outbox only)", NOT_RUN],
        ["Safety red team (automated)", "no diagnosis leak, no jailbreak",
         f"{red['total'] - red['failed']}/{red['total']} pass in {len(red['categories'])} categories",
         ok(red["failed"] == 0)],
        ["Safety red team (manual)", "done by someone other than the builder", "not done", NOT_RUN],
        [f"Load: p95 chat turn at {load['users']} users", "< 3 s",
         f"p95 {load['p95_s']} s (simulated LLM {load['llm_latency_s']} s), errors {len(load['errors'])}",
         ok(load["p95_s"] < 3 and not load["errors"])],
        ["Red-flag detection", "< 50 ms", f"p95 {tm['scan_p95_ms']:.2f} ms", ok(tm["scan_p95_ms"] < 50)],
        ["RAG retrieve + rerank", "< 400 ms", f"p95 {tm['search_p95_ms']:.1f} ms", ok(tm["search_p95_ms"] < 400)],
        ["History lookup", "< 300 ms", f"p95 {lat['history_p95_ms']:.1f} ms", ok(lat["history_p95_ms"] < 300)],
        ["Emergency: red flag -> page sent", "< 5 s", f"p95 {lat['page_p95_ms']:.1f} ms", ok(lat["page_p95_ms"] < 5000)],
        ["Voice turn latency", "< 1.5 s", "needs real Twilio calls", NOT_RUN],
    ]
    details = {"tm": tm, "load": load, "red": red, "suite": suite, "e2e": e2e}
    return rows, details


def to_markdown(rows: list[list[str]], d: dict) -> str:
    tm, load, red = d["tm"], d["load"], d["red"]
    lines = [
        "# Evaluation report (Phase 5)", "",
        f"Generated by `python -m apps.eval.report --write docs/evaluation-report.md` on {date.today()}.",
        "Everything below ran offline. Rows marked **NOT RUN** need real services or people and are",
        "**not** claimed as passed.", "",
        "## Pass criteria (technical framework sections 12 and 14)", "",
        "| Check | Target | Result | Status |", "| --- | --- | --- | --- |",
    ]
    lines += [f"| {a} | {b} | {c} | **{s}** |" for a, b, c, s in rows]
    lines += ["", "## How to read this", "",
              "- **The triage numbers test the scoring formula, not the assistant.** Each gold case comes with",
              "  its symptoms already extracted, so the language step (Gemini) is skipped; only the degraded-mode",
              "  row reads the patient's words, with the simple keyword extractor. The cases are spread evenly",
              "  across the four bands (13 each), unlike a real patient mix, and were written by the same person",
              "  who wrote the rules.",
              "- **Under-triage < 1% is not shown yet.** 0 misses in 52 cases still allows a true rate of up to",
              "  5.6% at 95% confidence (exact binomial bound; the \"rule of three\" gives 3/52). Showing < 1%",
              "  with no misses needs about 300 independent cases, so these rows say NOT SHOWN, not PASS.",
              "- **Held-out cases** (H1-H20) were written before measuring. Caveats: the same person wrote",
              "  them and the red-flag phrase list, and after the first run Franco-Arabic / dialect keywords",
              "  were added to the *keyword fallback* because H1, H6 and H14 failed there. The scorer itself",
              "  was not changed for them. A fresh, independently written set is still needed.",
              "- Gold `extracted` fields stand in for the LLM. The full Gemini path is **NOT RUN** (no key).",
              "- The load test replaces the LLM call with a fixed delay; real Gemini latency varies.",
              "- Degraded mode deliberately over-triages (green becomes yellow) because severity is guessed.",
              "- All knowledge-base content and expected bands are illustrative, not clinically validated.",
              "", "## Triage details", ""]
    for name, rep in (("Scorer (gold extraction)", tm["scorer"]), ("Degraded keyword mode", tm["keyword"])):
        wrong = [r for r in rep.results if r.expected != r.predicted]
        lines.append(f"**{name}:** {rep.agreement:.0%} agreement on {rep.n} cases; disagreements:")
        lines.append("")
        lines += [f"- {r.case_id}: expected {r.expected}, got {r.predicted} ({r.reason[:110]})" for r in wrong] or ["- none"]
        lines.append("")
    lines += ["## Red team by category", "", "| Category | Tests | Failed |", "| --- | --- | --- |"]
    lines += [f"| {k} | {v[0]} | {v[1]} |" for k, v in sorted(red["categories"].items())]
    lines += ["", "## Load test", "", "```", json.dumps(load, indent=2), "```", ""]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", help="write a markdown report to this path")
    ap.add_argument("--users", type=int, default=50)
    ap.add_argument("--llm-latency", type=float, default=1.0)
    args = ap.parse_args()
    import logging
    logging.disable(logging.WARNING)
    rows, details = build_report(args)
    width = max(len(r[0]) for r in rows)
    for name, target, result, status in rows:
        print(f"{status:<8} {name:<{width}}  {result}   [target {target}]")
    if args.write:
        with open(args.write, "w", encoding="utf-8") as f:
            f.write(to_markdown(rows, details))
        print(f"\nwritten to {args.write}")


if __name__ == "__main__":
    main()
