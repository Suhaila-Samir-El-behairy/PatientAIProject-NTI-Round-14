"""Review kits: clinician sign-off sheets and the independent test-set runner."""
import csv
import json

import pytest

from apps.eval import independent, review_kit
from apps.eval.review_kit import KEY_COL, make, read_sheet, status, summary, write_sheet


@pytest.fixture(scope="module")
def kit(tmp_path_factory):
    d = tmp_path_factory.mktemp("kit")
    make(d)
    return d


def fill(path, fn):
    rows = read_sheet(path)
    for r in rows:
        fn(r)
    write_sheet(path, rows)


def by_name(statuses):
    return {s.name: s for s in statuses}


# --------------------------------------------------------------------------- #
def test_sheets_cover_all_clinical_content(kit):
    kb = json.load(open("data/knowledge/triage_protocols.json", encoding="utf-8"))["chunks"]
    cfg = json.load(open("data/knowledge/red_flags.json", encoding="utf-8"))
    rf = cfg["red_flags"]
    combos = {k: v for k, v in cfg["red_flag_combinations"].items() if not k.startswith("_")}
    gold = json.load(open("data/eval/gold_cases.json", encoding="utf-8"))["cases"]
    assert {r[KEY_COL] for r in read_sheet(kit / "kb_review.csv")} == {c["chunk_id"] for c in kb}
    assert len(read_sheet(kit / "red_flags_review.csv")) == (
        sum(len(p) for langs in rf.values() for p in langs.values())
        + sum(len(p) for groups in combos.values() for g in groups for p in g.values()))
    rows = read_sheet(kit / "gold_cases_review.csv")
    assert [r[KEY_COL] for r in rows] == [c["id"] for c in gold]
    assert all(r["system_band"] in ("green", "yellow", "orange", "red") for r in rows)
    assert (kit / "kb_review.csv").read_bytes().startswith(b"\xef\xbb\xbf")      # Excel opens Arabic right


def test_scoring_rules_come_from_the_code():
    from apps.agents.shared.schemas import BAND_UPPER_BOUNDS
    from apps.agents.shared.scoring import ORANGE_MIN_SCORE
    rules = {r["id"]: r["value"] for r in review_kit.scoring_rules_doc()}
    assert f"green <= {BAND_UPPER_BOUNDS['green']}" in rules["R1"]
    assert str(ORANGE_MIN_SCORE) in rules["R8"]


def test_new_kit_is_not_signed_off(kit):
    ok, line = summary(status(kit))
    assert not ok and line.startswith("0/")


def test_full_agreement_signs_off(tmp_path):
    make(tmp_path)
    for name in review_kit.SHEETS:
        fill(tmp_path / name, lambda r: r.update(decision="agree"))
    ok, line = summary(status(tmp_path))
    assert ok, line


def test_change_requests_block_sign_off_and_are_listed(tmp_path):
    make(tmp_path)
    for name in review_kit.SHEETS:
        fill(tmp_path / name, lambda r: r.update(decision="agree"))
    fill(tmp_path / "gold_cases_review.csv",
         lambda r: r.update(decision="change", proposed_change="orange") if r[KEY_COL] == "G4" else None)
    st = by_name(status(tmp_path))["gold_cases_review.csv"]
    assert ("G4", "change", "orange") in st.changes and not summary(status(tmp_path))[0]


def test_content_changed_after_review_is_stale(tmp_path):
    make(tmp_path)
    fill(tmp_path / "kb_review.csv", lambda r: r.update(decision="agree"))
    current = {name: build() for name, (_, build) in review_kit.SHEETS.items()}
    current["kb_review.csv"][0]["fingerprint"] = "changed"          # e.g. a weight was edited
    current["kb_review.csv"].append({KEY_COL: "KB-NEW", "fingerprint": "x"})   # new chunk never reviewed
    st = by_name(status(tmp_path, current))["kb_review.csv"]
    assert current["kb_review.csv"][0][KEY_COL] in st.stale and "KB-NEW" in st.stale
    assert not st.signed_off


def test_remake_keeps_decisions_and_added_rows(tmp_path):
    make(tmp_path)
    path = tmp_path / "red_flags_review.csv"
    rows = read_sheet(path)
    rows[0].update(decision="remove", comment="too broad")
    rows.append({**{k: "" for k in rows[0]}, "flag": "chest_pain", "language": "ar",
                 "phrase": "قلبي بيدق جامد ومش قادر", "decision": "add", "proposed_change": "add this phrase"})
    write_sheet(path, rows)
    make(tmp_path)
    again = read_sheet(path)
    assert again[0]["decision"] == "remove" and again[0]["comment"] == "too broad"
    assert any(r["decision"] == "add" and r["phrase"].startswith("قلبي") for r in again)
    st = by_name(status(tmp_path))["red_flags_review.csv"]
    assert any(d == "add" for _, d, _ in st.changes)


def test_invalid_decision_reported(tmp_path):
    make(tmp_path)
    fill(tmp_path / "scoring_rules_review.csv", lambda r: r.update(decision="maybe"))
    assert by_name(status(tmp_path))["scoring_rules_review.csv"].invalid


# --------------------------------------------------------------------------- #
# Independent test set
# --------------------------------------------------------------------------- #
def write_cases(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=independent.COLUMNS)
        w.writeheader()
        w.writerows(rows)


def test_template_has_the_columns():
    with open("data/eval/independent_cases.template.csv", encoding="utf-8-sig") as f:
        assert next(csv.reader(f)) == independent.COLUMNS


def test_case_file_validation(tmp_path):
    p = tmp_path / "c.csv"
    write_cases(p, [{"case_id": "A", "text": "x", "expected_band": "purple"},
                    {"case_id": "A", "text": "", "expected_band": "red", "age": "ten", "pregnant": "maybe"}])
    with pytest.raises(independent.CaseFileError) as e:
        independent.load_cases(p)
    msg = str(e.value)
    for part in ("expected_band", "repeated", "text is empty", "age", "pregnant"):
        assert part in msg


def test_runner_scores_from_patient_text(tmp_path):
    p = tmp_path / "c.csv"
    write_cases(p, [
        {"case_id": "T1", "text": "جوزي وقع ومش بيرد علينا", "age": "60", "expected_band": "red"},
        {"case_id": "T2", "text": "بطني بتوجعني جامد وأنا حامل", "age": "30", "pregnant": "yes",
         "expected_band": "orange"},
        {"case_id": "T3", "text": "عندي برد بسيط", "age": "25", "expected_band": "green"},
    ])
    out = tmp_path / "res.md"
    code = independent.main([str(p), "--write", str(out)])
    assert code == 0                                     # no under-triage
    text = out.read_text(encoding="utf-8")
    assert "| T1 | red | red |" in text and "| T2 | orange | orange |" in text


def test_runner_flags_under_triage(tmp_path):
    p = tmp_path / "c.csv"
    write_cases(p, [{"case_id": "U1", "text": "عندي برد بسيط", "age": "25", "expected_band": "red"}])
    assert independent.main([str(p)]) == 1
