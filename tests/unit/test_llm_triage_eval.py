"""The Gemini end-to-end triage evaluation, run with a stand-in for Gemini (no key, no network)."""
import json

from apps.agents.shared.schemas import Symptom, SymptomSet
from apps.eval import llm_triage
from apps.eval.triage_accuracy import load_gold


class Scripted:
    """Answers like Gemini would: the gold symptoms, except where told otherwise."""

    def __init__(self, cases, override=None, fail=None):
        self.by_text = {c["text"]: c for c in cases}
        self.override, self.fail, self.calls = override or {}, fail or {}, 0

    async def __call__(self, messages):
        self.calls += 1
        case = self.by_text[messages[-1].content]
        if case["id"] in self.fail:
            exc = self.fail[case["id"]]
            if isinstance(exc, list):
                if exc:
                    raise exc.pop(0)
            else:
                raise exc
        return self.override.get(case["id"]) or SymptomSet(**case["extracted"])


async def no_sleep(_):
    return None


async def test_gold_symptoms_reproduce_the_scorer_results(agent):
    cases = load_gold()
    run = await llm_triage.evaluate(agent, Scripted(cases), cases, "fake", sleep=no_sleep)
    assert run.report.n == len(cases) and not run.errors
    assert run.summary()["same_symptoms"] == 1.0
    assert run.report.agreement > 0.9 and not run.report.under_triaged


async def test_a_missed_symptom_shows_as_under_triage(agent):
    cases = [c for c in load_gold() if c["expected_band"] == "orange"][:2]
    wrong = {cases[0]["id"]: SymptomSet(symptoms=[Symptom(name="runny_nose", severity=2, duration_hours=24)])}
    run = await llm_triage.evaluate(agent, Scripted(cases, override=wrong), cases, "fake", sleep=no_sleep)
    assert [r.case_id for r in run.report.under_triaged] == [cases[0]["id"]]
    assert not run.extractions[0].same_symptoms


async def test_errors_are_counted_not_hidden_and_rate_limits_retried(agent):
    cases = load_gold()[:3]
    fail = {cases[0]["id"]: ValueError("bad output"),
            cases[1]["id"]: [RuntimeError("429 RESOURCE_EXHAUSTED")]}          # once, then fine
    waits = []

    async def sleep(s):
        waits.append(s)

    ex = Scripted(cases, fail=fail)
    run = await llm_triage.evaluate(agent, ex, cases, "fake", rpm=0, sleep=sleep)
    assert run.errors == {cases[0]["id"]: "ValueError"}                     # no keyword fallback
    assert run.report.n == 2 and ex.calls == 4 and waits == [10.0]


async def test_requests_are_spaced_for_the_free_tier(agent):
    cases = load_gold()[:3]
    waits, now = [], [0.0]

    async def sleep(s):
        waits.append(s)
        now[0] += s

    await llm_triage.evaluate(agent, Scripted(cases), cases, "fake", rpm=6, sleep=sleep, clock=lambda: now[0])
    assert waits == [10.0, 10.0]                                             # 6 a minute


async def test_saved_results_feed_the_report(agent, tmp_path, monkeypatch):
    from apps.eval import report
    cases = load_gold()[:4]
    run = await llm_triage.evaluate(agent, Scripted(cases), cases, "gemini-test", sleep=no_sleep)
    path = tmp_path / "llm_triage.json"
    llm_triage.save(run, path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["model"] == "gemini-test" and saved["n"] == 4 and len(saved["cases"]) == 4
    monkeypatch.setattr(llm_triage, "RESULTS_PATH", path)
    monkeypatch.setattr(llm_triage, "load_saved", lambda p=path: json.loads(p.read_text(encoding="utf-8")))
    row = report.gemini_row()
    assert "gemini-test" in row[2] and "n=4" in row[2]
    assert row[3] == (report.FAIL if saved["agreement"] <= 0.9 else report.NOT_SHOWN)   # 4 cases show nothing
    monkeypatch.setattr(llm_triage, "load_saved", lambda p=None: None)
    assert report.gemini_row()[3] == report.NOT_RUN


def test_cli_refuses_without_a_key(monkeypatch, capsys):
    from apps.agents.shared.config import get_settings
    monkeypatch.setattr(get_settings(), "google_api_key", "")
    assert llm_triage.main(["--no-save"]) == 2
    assert "x-goog-api-key" in capsys.readouterr().out
