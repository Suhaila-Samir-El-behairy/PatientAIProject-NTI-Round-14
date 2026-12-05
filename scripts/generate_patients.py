#!/usr/bin/env python3
"""Generate the synthetic patient file used as the mock EHR (docs section 8.1).

All data is FAKE. Deterministic (fixed seed) so tests and demos are stable.
Usage:  python scripts/generate_patients.py
"""
import json
import random
from datetime import date, timedelta
from pathlib import Path

OUT = Path("data/synthetic/patients.json")
SEED = 14
N_PATIENTS = 50

FIRST_M = ["Ahmed", "Mohamed", "Mahmoud", "Omar", "Youssef", "Mostafa", "Karim", "Hassan", "Tarek", "Khaled", "Amr", "Sherif"]
FIRST_F = ["Mona", "Sara", "Nour", "Mariam", "Fatma", "Heba", "Aya", "Yasmin", "Salma", "Dina", "Rana", "Laila"]
LAST = ["Hassan", "Ali", "Mahmoud", "Ibrahim", "Abdelrahman", "Farouk", "Saad", "Mansour", "Fathy", "Nasser", "Kamel", "Soliman"]
CONDITIONS = {
    "hypertension": ["amlodipine 5mg"],
    "type-2 diabetes": ["metformin 500mg"],
    "asthma": ["salbutamol inhaler"],
    "hypothyroidism": ["levothyroxine 50mcg"],
    "high cholesterol": ["atorvastatin 20mg"],
    "copd": ["tiotropium inhaler"],
    "heart disease": ["aspirin 75mg", "bisoprolol 5mg"],
}
ALLERGIES = ["penicillin", "sulfa drugs", "nuts", "ibuprofen"]
EPISODES = [
    "Seen for seasonal flu, fever and cough; self-care advised, recovered in a week.",
    "Routine blood pressure follow-up; medication unchanged.",
    "Urinary burning for 3 days; urine test done, treated as outpatient.",
    "Lower back pain after lifting; physiotherapy advice.",
    "Gastroenteritis with vomiting and diarrhoea; oral rehydration, resolved.",
    "Asthma flare after dust exposure; inhaler technique reviewed.",
    "Annual diabetes review; HbA1c checked, diet advice given.",
    "Migraine-type headaches; trigger diary recommended.",
    "Sprained ankle while walking; rest and cold packs.",
    "Ear pain and mild fever in winter; settled within days.",
]

# Fixed demo patients referenced by tests and the demo script.
FIXED = [
    {"patient_id": "P0001", "name": "Ahmed Hassan", "phone": "01000000001", "dob": "1957-03-12",
     "sex": "M", "language": "ar-EG", "conditions": ["hypertension", "type-2 diabetes"],
     "allergies": ["penicillin"], "medications": ["amlodipine 5mg", "metformin 500mg"],
     "consent": [{"scope": "clinical", "granted_at": "2026-01-10T09:00:00+00:00", "revoked_at": None}],
     "episodes": [
         {"episode_id": "E0001-1", "date": "2026-02-03", "summary": "Routine blood pressure follow-up; medication unchanged."},
         {"episode_id": "E0001-2", "date": "2026-05-20", "summary": "Seen for chest discomfort on exertion; ECG normal, cardiology referral advised."},
     ]},
    {"patient_id": "P0002", "name": "Mona Ali", "phone": "01100000002", "dob": "1995-08-01",
     "sex": "F", "language": "ar-EG", "conditions": [], "allergies": [], "medications": [],
     "consent": [], "episodes": [
         {"episode_id": "E0002-1", "date": "2025-11-14", "summary": "Seen for seasonal flu, fever and cough; self-care advised, recovered in a week."},
     ]},
    {"patient_id": "P0003", "name": "Sara Ibrahim", "phone": "01200000003", "dob": "1988-12-24",
     "sex": "F", "language": "en", "conditions": ["asthma"], "allergies": ["nuts"],
     "medications": ["salbutamol inhaler"],
     "consent": [{"scope": "clinical", "granted_at": "2026-03-01T10:00:00+00:00", "revoked_at": None}],
     "episodes": []},
]


def random_patient(i: int, rng: random.Random) -> dict:
    sex = rng.choice("MF")
    first = rng.choice(FIRST_M if sex == "M" else FIRST_F)
    dob = date(1940, 1, 1) + timedelta(days=rng.randint(0, 365 * 80))
    conds = rng.sample(list(CONDITIONS), k=rng.choice([0, 0, 1, 1, 2]))
    meds = [m for c in conds for m in CONDITIONS[c]]
    n_ep = rng.randint(0, 3)
    episodes = []
    for j in range(n_ep):
        d = date(2025, 1, 1) + timedelta(days=rng.randint(0, 500))
        episodes.append({"episode_id": f"E{i:04d}-{j + 1}", "date": d.isoformat(),
                         "summary": rng.choice(EPISODES)})
    consented = rng.random() < 0.6
    return {
        "patient_id": f"P{i:04d}",
        "name": f"{first} {rng.choice(LAST)}",
        "phone": rng.choice(["010", "011", "012", "015"]) + f"{rng.randint(0, 99_999_999):08d}",
        "dob": dob.isoformat(),
        "sex": sex,
        "language": "en" if rng.random() < 0.1 else "ar-EG",
        "conditions": conds,
        "allergies": rng.sample(ALLERGIES, k=rng.choice([0, 0, 0, 1])),
        "medications": meds,
        "consent": ([{"scope": "clinical", "granted_at": "2026-01-01T08:00:00+00:00", "revoked_at": None}]
                    if consented else []),
        "episodes": sorted(episodes, key=lambda e: e["date"]),
    }


def main() -> None:
    rng = random.Random(SEED)
    patients = list(FIXED)
    used = {p["phone"] for p in patients}
    for i in range(len(FIXED) + 1, N_PATIENTS + 1):
        p = random_patient(i, rng)
        while p["phone"] in used:
            p["phone"] = p["phone"][:3] + f"{rng.randint(0, 99_999_999):08d}"
        used.add(p["phone"])
        patients.append(p)
    data = {"_note": "SYNTHETIC DATA ONLY. Generated by scripts/generate_patients.py; no real people.",
            "patients": patients}
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(patients)} synthetic patients to {OUT}")


if __name__ == "__main__":
    main()
