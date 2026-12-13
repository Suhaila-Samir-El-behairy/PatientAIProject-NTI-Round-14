"""The evaluation report must not claim a rate it cannot show with so few cases."""
import pytest

from apps.eval.report import FAIL, NOT_SHOWN, PASS, under_triage_status
from apps.eval.triage_accuracy import CaseResult, Report, upper_bound_95


@pytest.mark.parametrize(("k", "n", "expected"), [
    (0, 52, 0.0560),      # 1 - 0.05^(1/52); "rule of three" gives 3/52 = 0.058
    (0, 300, 0.0099),     # about 300 clean cases are needed to show < 1%
    (1, 52, 0.0880),      # exact Clopper-Pearson, one-sided 95%
    (0, 20, 0.1391),
])
def test_upper_bound(k, n, expected):
    assert upper_bound_95(k, n) == pytest.approx(expected, abs=5e-4)


def test_upper_bound_edges():
    assert upper_bound_95(0, 0) == 1.0 and upper_bound_95(5, 5) == 1.0


def _report(n: int, misses: int) -> Report:
    ok = [CaseResult(f"C{i}", "red", "red", 1.0, "escalate_emergency", "") for i in range(n - misses)]
    bad = [CaseResult(f"M{i}", "red", "orange", 0.6, "schedule_urgent", "") for i in range(misses)]
    return Report(ok + bad)


def test_status_needs_enough_cases():
    assert under_triage_status(_report(52, 0)) == NOT_SHOWN     # the gold set today
    assert under_triage_status(_report(400, 0)) == PASS
    assert under_triage_status(_report(400, 1)) == FAIL
