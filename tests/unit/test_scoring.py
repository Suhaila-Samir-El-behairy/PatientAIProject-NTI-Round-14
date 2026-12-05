from apps.agents.shared.schemas import Chunk, Symptom
from apps.agents.shared.scoring import score_risk


def _c(weight: float, cid: str = "KB-X") -> Chunk:
    return Chunk(chunk_id=cid, text="", base_weight=weight)


def test_no_symptoms_is_green():
    assert score_risk([]).band == "green"


def test_deterministic():
    args = ([(Symptom(name="fever", severity=6, duration_hours=48), _c(0.45))],)
    assert score_risk(*args) == score_risk(*args)


def test_severity_increases_score():
    low = score_risk([(Symptom(name="cough", severity=2), _c(0.3))]).score
    high = score_risk([(Symptom(name="cough", severity=7), _c(0.3))]).score
    assert high > low


def test_age_and_conditions_bump():
    base = score_risk([(Symptom(name="cough", severity=5), _c(0.3))], age=30).score
    old = score_risk([(Symptom(name="cough", severity=5), _c(0.3))], age=70).score
    sick = score_risk([(Symptom(name="cough", severity=5), _c(0.3))], age=30,
                      conditions=["Diabetes", "COPD", "asthma"]).score
    assert old == round(base + 0.10, 2)
    assert sick == round(base + 0.10, 2)   # conditions bump capped at +0.10


def test_severe_symptom_is_at_least_orange():
    r = score_risk([(Symptom(name="back_pain", severity=9), _c(0.3))], age=30)
    assert r.band == "orange"


def test_infant_fever_and_pregnancy_rules():
    infant = score_risk([(Symptom(name="fever", severity=3), _c(0.45))], age=0)
    preg = score_risk([(Symptom(name="abdominal_pain", severity=3), _c(0.55))], age=28, pregnant=True)
    assert infant.band == "orange"
    assert preg.band == "orange"
