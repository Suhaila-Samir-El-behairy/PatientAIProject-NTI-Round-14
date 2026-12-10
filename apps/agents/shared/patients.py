"""Mock EHR: patient repository backed by the synthetic JSON file (docs section 8.1).

In-memory for the pilot. The method names match the History Agent tools so a
Postgres / FHIR implementation can replace it later.
"""
from __future__ import annotations

import copy
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Callable

from apps.agents.shared.audit import AuditLog

DEFAULT_PATH = Path("data/synthetic/patients.json")
EGYPT_MOBILE = re.compile(r"^01[0125]\d{8}$")
PROFILE_UPDATE_WHITELIST = {"name", "language", "contact_preferences"}


class ConsentRequiredError(PermissionError):
    pass


def age_from_dob(dob: str | None, today: date | None = None) -> int | None:
    if not dob:
        return None
    born = date.fromisoformat(dob)
    today = today or date.today()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


class PatientRepository:
    def __init__(self, patients: list[dict], audit: AuditLog | None = None,
                 persist: Callable[[dict], None] | None = None):
        """``persist``: called with a patient's full record after every change
        (write-through to the encrypted database, apps/storage)."""
        self._by_id = {p["patient_id"]: copy.deepcopy(p) for p in patients}
        self._lock = Lock()
        self.audit = audit or AuditLog()
        self._persist = persist

    def _save(self, patient_id: str) -> None:
        if self._persist:
            self._persist(copy.deepcopy(self._by_id[patient_id]))

    @classmethod
    def from_file(cls, path: str | Path = DEFAULT_PATH, audit: AuditLog | None = None) -> "PatientRepository":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(data["patients"], audit)

    @classmethod
    def from_database(cls, db, audit: AuditLog, seed_path: str | Path | None = DEFAULT_PATH) -> "PatientRepository":
        """Load from the encrypted ``patients`` table; seed it from the synthetic file on first start."""
        records = db.load_patients()
        if not records and seed_path:
            records = json.loads(Path(seed_path).read_text(encoding="utf-8"))["patients"]
            db.save_patients(records)
            audit.record("system", "seed_patients", input={"source": str(seed_path)},
                         output={"count": len(records)})
        return cls(records, audit, persist=db.save_patient)

    # -- identity (non-clinical, allowed before consent) -------------------- #
    def lookup(self, *, phone: str | None = None, patient_id: str | None = None,
               name: str | None = None) -> list[dict]:
        """Return identity-only records (id, name, phone, language)."""
        live = [p for p in self._by_id.values() if not p.get("erased_at")]
        if patient_id:
            hits = [p for p in live if p["patient_id"] == patient_id]
        elif phone:
            hits = [p for p in live if p["phone"] == phone]
        elif name:
            hits = [p for p in live if (p["name"] or "").lower() == name.strip().lower()]
        else:
            hits = []
        return [{k: p.get(k) for k in ("patient_id", "name", "phone", "language")} for p in hits]

    def register(self, phone: str, name: str | None = None, language: str = "ar-EG") -> dict:
        with self._lock:
            pid = f"P{len(self._by_id) + 1:04d}"
            while pid in self._by_id:
                pid = f"P{int(pid[1:]) + 1:04d}"
            self._by_id[pid] = {
                "patient_id": pid, "name": name, "phone": phone, "dob": None, "sex": None,
                "language": language, "conditions": [], "allergies": [], "medications": [],
                "consent": [], "episodes": [],
            }
            self._save(pid)
        self.audit.record("system", "register_patient", tool="register", input={"phone": phone},
                          output={"patient_id": pid})
        return self.lookup(patient_id=pid)[0]

    # -- consent (Law 151/2020) ------------------------------------------- #
    def has_consent(self, patient_id: str, scope: str = "clinical") -> bool:
        p = self._by_id.get(patient_id)
        return bool(p) and any(c["scope"] == scope and not c.get("revoked_at") for c in p["consent"])

    def record_consent(self, patient_id: str, scope: str = "clinical", granted: bool = True) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            p = self._by_id[patient_id]
            if granted:
                p["consent"].append({"scope": scope, "granted_at": now, "revoked_at": None})
            else:
                for c in p["consent"]:
                    if c["scope"] == scope and not c.get("revoked_at"):
                        c["revoked_at"] = now
            self._save(patient_id)
        self.audit.record(f"patient:{patient_id}", "consent_granted" if granted else "consent_denied",
                          input={"scope": scope})

    def withdraw_consent(self, patient_id: str, scope: str = "clinical", *, by: str = "patient") -> bool:
        """Revoke active consent for ``scope``. Returns False if there was none to revoke."""
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            p = self._by_id.get(patient_id)
            active = [c for c in (p["consent"] if p else []) if c["scope"] == scope and not c.get("revoked_at")]
            for c in active:
                c["revoked_at"] = now
            if active:
                self._save(patient_id)
        self.audit.record(f"{by}:{patient_id}" if by == "patient" else by, "consent_withdrawn",
                          input={"patient_id": patient_id, "scope": scope}, output={"revoked": len(active)})
        return bool(active)

    # -- data subject rights (Law 151/2020: access, erasure) --------------- #
    def exists(self, patient_id: str) -> bool:
        p = self._by_id.get(patient_id)
        return bool(p) and not p.get("erased_at")

    def export(self, patient_id: str, *, by: str) -> dict:
        """Everything held about the patient, for a subject access request (no consent needed)."""
        if not self.exists(patient_id):
            raise KeyError(patient_id)
        record = copy.deepcopy(self._by_id[patient_id])
        self.audit.record(by, "export_patient", tool="export", input={"patient_id": patient_id})
        return record

    def erase(self, patient_id: str, *, by: str) -> dict:
        """Soft delete: keep only a tombstone (id, erasure time, consent log) and drop everything else.

        The record can no longer be found by phone or name, so a new contact from the same
        number starts a fresh file. The consent log stays as proof of what was agreed and when.
        """
        if not self.exists(patient_id):
            raise KeyError(patient_id)
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            p = self._by_id[patient_id]
            for c in p["consent"]:
                c["revoked_at"] = c.get("revoked_at") or now
            self._by_id[patient_id] = {"patient_id": patient_id, "erased_at": now, "consent": p["consent"]}
            self._save(patient_id)
        self.audit.record(by, "erase_patient", tool="erase", input={"patient_id": patient_id})
        return {"patient_id": patient_id, "erased_at": now}

    # -- clinical (consent required) -------------------------------------- #
    def get_clinical(self, patient_id: str, *, agent: str = "history") -> dict:
        if not self.has_consent(patient_id):
            self.audit.record(f"agent:{agent}", "read_clinical_denied", agent=agent,
                              tool="get_patient", input={"patient_id": patient_id})
            raise ConsentRequiredError(f"no clinical consent for {patient_id}")
        record = copy.deepcopy(self._by_id[patient_id])
        self.audit.record(f"agent:{agent}", "read_clinical", agent=agent, tool="get_patient",
                          input={"patient_id": patient_id}, output=record)
        return record

    def update_profile(self, patient_id: str, fields: dict, *, agent: str = "history") -> dict:
        bad = set(fields) - PROFILE_UPDATE_WHITELIST
        if bad:
            self.audit.record(f"agent:{agent}", "update_profile_rejected", agent=agent,
                              tool="update_profile", input={"patient_id": patient_id, "fields": sorted(bad)})
            raise ValueError(f"fields not allowed in update_profile: {sorted(bad)}")
        with self._lock:
            self._by_id[patient_id].update(fields)
            self._save(patient_id)
        self.audit.record(f"agent:{agent}", "update_profile", agent=agent, tool="update_profile",
                          input={"patient_id": patient_id, "fields": sorted(fields)})
        return self.lookup(patient_id=patient_id)[0]

    def add_episode(self, patient_id: str, summary: str, *, agent: str = "history") -> dict:
        if not self.has_consent(patient_id):
            raise ConsentRequiredError(f"no clinical consent for {patient_id}")
        with self._lock:
            eps = self._by_id[patient_id]["episodes"]
            ep = {"episode_id": f"E{patient_id[1:]}-{len(eps) + 1}",
                  "date": date.today().isoformat(), "summary": summary}
            eps.append(ep)
            self._save(patient_id)
        self.audit.record(f"agent:{agent}", "add_episode", agent=agent, tool="add_episode",
                          input={"patient_id": patient_id}, output=ep)
        return ep

    def all_episodes(self) -> list[dict]:
        """For indexing only (internal, not exposed to agents)."""
        return [{**e, "patient_id": p["patient_id"]} for p in self._by_id.values() for e in p.get("episodes", [])]
