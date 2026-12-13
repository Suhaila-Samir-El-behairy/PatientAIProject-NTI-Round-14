"""Clinician review kit: spreadsheets generated from the live clinical content, and a
status check that turns the filled sheets into a sign-off verdict.

    python -m apps.eval.review_kit make     # (re)write docs/review/kit/*.csv from the current data
    python -m apps.eval.review_kit status   # what is reviewed, what needs changes, what is stale

The reviewer fills two columns per row: ``decision`` (agree / change / remove, and
``add`` on new rows they insert) and ``proposed_change`` + ``comment``. Each row
carries a ``fingerprint`` of the content it shows: if the data changes after the
review, ``status`` marks that row *stale* and it must be reviewed again.
``make`` keeps decisions already filled in for rows whose content did not change.
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

from apps.agents.shared.config import get_settings

KIT_DIR = Path("docs/review/kit")
GOLD_PATH = Path("data/eval/gold_cases.json")
REVIEW_COLS = ["decision", "proposed_change", "comment"]
DECISIONS = {"agree", "change", "remove", "add"}
KEY_COL = "item_id"


def _fp(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]


# --------------------------------------------------------------------------- #
# Sheets
# --------------------------------------------------------------------------- #
def kb_rows() -> list[dict]:
    from apps.rag.indexer import load_protocols
    kb = load_protocols()
    rows = []
    for c in kb["chunks"]:
        shown = {k: c.get(k, "") for k in ("kind", "symptom", "specialty", "base_weight", "text_en", "text_ar",
                                            "advice_en", "advice_ar", "medication", "medication_en",
                                            "medication_ar", "source")}
        rows.append({KEY_COL: c["chunk_id"], **shown, "fingerprint": _fp(shown)})
    return rows


def red_flag_rows() -> list[dict]:
    cfg = json.loads(Path(get_settings().red_flags_path).read_text(encoding="utf-8"))
    rows = []
    for flag, langs in cfg["red_flags"].items():
        for lang, phrases in langs.items():
            for i, phrase in enumerate(phrases, 1):
                rows.append({KEY_COL: f"{flag}/{lang}/{i}", "flag": flag, "language": lang, "phrase": phrase,
                             "fingerprint": _fp(flag, lang, phrase)})
    # Combinations: the flag fires only when every group matches ("part 1 of 2" + "part 2 of 2").
    for flag, groups in cfg.get("red_flag_combinations", {}).items():
        if flag.startswith("_"):
            continue
        for g, group in enumerate(groups, 1):
            for lang, phrases in group.items():
                for i, phrase in enumerate(phrases, 1):
                    label = f"{flag} (together: part {g} of {len(groups)})"
                    rows.append({KEY_COL: f"{flag}/all{g}/{lang}/{i}", "flag": label, "language": lang,
                                 "phrase": phrase, "fingerprint": _fp(label, lang, phrase)})
    return rows


def gold_rows() -> list[dict]:
    from apps.eval.triage_accuracy import evaluate, load_gold
    cases = load_gold(GOLD_PATH)
    predicted = {r.case_id: r for r in evaluate(_agent(), cases).results}
    rows = []
    for c in cases:
        ex = c["extracted"]
        symptoms = "; ".join(f"{s['name']} sev {s.get('severity')} for {s.get('duration_hours')} h"
                             for s in ex.get("symptoms", []))
        shown = {"text": c["text"], "age": ex.get("age"), "pregnant": ex.get("pregnant"),
                 "conditions": "; ".join(c.get("profile", {}).get("conditions", [])),
                 "symptoms_as_understood": symptoms, "expected_band": c["expected_band"]}
        p = predicted[c["id"]]
        rows.append({KEY_COL: c["id"], **shown, "system_band": p.predicted, "system_reason": p.reason,
                     "fingerprint": _fp(shown)})
    return rows


def scoring_rules_doc() -> list[dict]:
    """The rules as the code applies them, read from the code's own constants."""
    from apps.agents.shared import scoring as sc
    from apps.agents.shared.schemas import BAND_UPPER_BOUNDS
    from apps.agents.triage import CAUTIOUS_FLOOR, UNCLEAR_DEFAULT_SCORE
    b = BAND_UPPER_BOUNDS
    return [
        {"id": "R1", "rule": "Band thresholds (risk score 0-1)",
         "value": f"green <= {b['green']}, yellow <= {b['yellow']}, orange <= {b['orange']}, red above"},
        {"id": "R2", "rule": "Any red-flag phrase or phrase combination (red_flags_review.csv), or red flag found "
                             "by the LLM",
         "value": "red, score 1.0, no LLM wait: patient told to call 123 and on-call doctor paged"},
        {"id": "R3", "rule": "Per-symptom score", "value":
         f"base_weight x (0.4 + 0.6 x severity/10); severity 0-10, default {sc.DEFAULT_SEVERITY} when not said"},
        {"id": "R4", "rule": "Symptom lasting 72 h or more", "value": "+0.05"},
        {"id": "R5", "rule": "Score starts from the highest symptom; each further symptom", "value": "+0.05 (max +0.10)"},
        {"id": "R6", "rule": "Age 65 or over, or under 5", "value": "+0.10"},
        {"id": "R7", "rule": "High-risk chronic conditions", "value":
         f"+0.05 each (max +0.10): {', '.join(sorted(sc.HIGH_RISK_CONDITIONS))}"},
        {"id": "R8", "rule": "Severe symptom (severity >= 8)", "value": f"at least orange ({sc.ORANGE_MIN_SCORE})"},
        {"id": "R9", "rule": "Infant under 1 year with fever", "value": f"at least orange ({sc.ORANGE_MIN_SCORE})"},
        {"id": "R9a", "rule": f"Baby under {sc.FEBRILE_INFANT_MONTHS} months with fever (age in months from the "
                              "conversation)", "value": "red, as a red flag (febrile_infant): call 123 + page on-call"},
        {"id": "R10", "rule": "Pregnancy with abdominal pain", "value":
         f"at least orange ({sc.ORANGE_MIN_SCORE}); routed to obstetrics"},
        {"id": "R11", "rule": "Patient declines to describe symptoms, or nothing clear after the clarifying questions",
         "value": f"cautious default score {UNCLEAR_DEFAULT_SCORE} (yellow) with an urgent slot and clinician review"},
        {"id": "R12", "rule": "LLM unavailable (keyword fallback): green answers", "value":
         f"raised to yellow ({CAUTIOUS_FLOOR['green']}): no self-care-only answer without the LLM"},
        {"id": "R13", "rule": "Under 16 years", "value": "routed to pediatrics"},
        {"id": "R15", "rule": "Medicine suggested in self-care advice (data/knowledge/medication_safety.json)",
         "value": "left out, with 'ask a pharmacist or doctor', when the record shows an allergy to it, liver disease "
                  "(paracetamol) or that it is already taken; with a caution when there is no record; never in an "
                  "emergency"},
        {"id": "R14", "rule": "What each band does", "value":
         "green: self-care advice; yellow: routine appointment; orange: same-day appointment + clinician "
         "review; red: call 123 + page on-call"},
    ]


def scoring_rows() -> list[dict]:
    return [{KEY_COL: r["id"], "rule": r["rule"], "value": r["value"], "fingerprint": _fp(r["rule"], r["value"])}
            for r in scoring_rules_doc()]


SHEETS = {
    "kb_review.csv": ("Knowledge base: protocol text, weights and advice", kb_rows),
    "red_flags_review.csv": ("Red-flag phrases that bypass the LLM and page a doctor", red_flag_rows),
    "gold_cases_review.csv": ("Gold cases: is the expected band right?", gold_rows),
    "scoring_rules_review.csv": ("Scoring formula, band thresholds and safety floors", scoring_rows),
}


def _agent():
    from apps.agents.triage import TriageAgent
    from apps.rag.embedder import get_embedder
    from apps.rag.indexer import build_index, get_client
    from apps.rag.retriever import ProtocolRetriever
    embedder = get_embedder()
    return TriageAgent(ProtocolRetriever(build_index(get_client(ephemeral=True), embedder), embedder))


# --------------------------------------------------------------------------- #
def read_sheet(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_sheet(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = list(rows[0]) if rows else [KEY_COL, "fingerprint", *REVIEW_COLS]
    with path.open("w", encoding="utf-8-sig", newline="") as f:     # BOM: Excel shows Arabic correctly
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def make(kit_dir: Path = KIT_DIR) -> dict[str, int]:
    """Write every sheet, keeping decisions on rows whose content is unchanged."""
    counts = {}
    for name, (_, build) in SHEETS.items():
        old = {r[KEY_COL]: r for r in read_sheet(kit_dir / name)}
        rows = []
        for r in build():
            prev = old.pop(r[KEY_COL], None)
            keep = prev and prev.get("fingerprint") == r["fingerprint"]
            rows.append({**r, **{c: (prev.get(c, "") if keep else "") for c in REVIEW_COLS}})
        # rows the reviewer added ("add") are kept at the end
        rows += [{**{k: "" for k in rows[0]}, **{k: v for k, v in r.items() if k in rows[0]}}
                 for r in old.values() if (r.get("decision") or "").strip().lower() == "add"]
        write_sheet(kit_dir / name, rows)
        counts[name] = len(rows)
    return counts


@dataclass
class SheetStatus:
    name: str
    total: int = 0
    agree: int = 0
    pending: list[str] = field(default_factory=list)
    changes: list[tuple[str, str, str]] = field(default_factory=list)   # (item, decision, proposal)
    stale: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)

    @property
    def signed_off(self) -> bool:
        return self.total > 0 and self.agree == self.total and not (self.stale or self.invalid)


def status(kit_dir: Path = KIT_DIR, current: dict | None = None) -> list[SheetStatus]:
    out = []
    for name, (_, build) in SHEETS.items():
        live = {r[KEY_COL]: r["fingerprint"] for r in (current or {}).get(name, build())}
        st = SheetStatus(name)
        seen = set()
        for r in read_sheet(kit_dir / name):
            item = r.get(KEY_COL, "")
            decision = (r.get("decision") or "").strip().lower()
            if decision == "add":
                st.changes.append((item or "(new)", "add", r.get("proposed_change", "")))
                continue
            seen.add(item)
            st.total += 1
            if item not in live or live[item] != r.get("fingerprint"):
                st.stale.append(item)
            elif not decision:
                st.pending.append(item)
            elif decision not in DECISIONS:
                st.invalid.append(f"{item}: {decision!r}")
            elif decision == "agree":
                st.agree += 1
            else:
                st.changes.append((item, decision, r.get("proposed_change", "")))
        missing = sorted(set(live) - seen)            # new content not yet in the sheet
        st.stale += missing
        st.total += len(missing)
        out.append(st)
    return out


def summary(statuses: list[SheetStatus]) -> tuple[bool, str]:
    total = sum(s.total for s in statuses)
    agreed = sum(s.agree for s in statuses)
    changes = sum(len(s.changes) for s in statuses)
    stale = sum(len(s.stale) for s in statuses)
    ok = all(s.signed_off for s in statuses) and not changes
    return ok, f"{agreed}/{total} agreed, {changes} change requests, {stale} stale"


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "make":
        for name, n in make().items():
            print(f"{KIT_DIR / name}: {n} rows")
        return 0
    if cmd != "status":
        print(__doc__)
        return 2
    statuses = status()
    for s in statuses:
        print(f"\n{s.name}: {s.agree}/{s.total} agreed"
              + ("  SIGNED OFF" if s.signed_off and not s.changes else ""))
        for label, items in (("pending", s.pending), ("stale (content changed after review)", s.stale),
                             ("invalid decision", s.invalid)):
            if items:
                print(f"  {label}: {len(items)}  e.g. {', '.join(items[:5])}")
        for item, decision, proposal in s.changes:
            print(f"  {decision.upper():7} {item}: {proposal}")
    ok, line = summary(statuses)
    print(f"\n{'READY FOR SIGN-OFF' if ok else 'NOT SIGNED OFF'}: {line}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
