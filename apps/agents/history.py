"""History Agent (docs section 5.2.1, contract 2).

Loads the patient's clinical profile and similar past episodes. A clinical
read requires consent; without it the agent returns identity fields only.
"""
from __future__ import annotations

from datetime import datetime, timezone

from apps.agents.base import Agent
from apps.agents.shared.patients import ConsentRequiredError, PatientRepository, age_from_dob
from apps.agents.shared.schemas import HistoryOutput, SessionState
from apps.rag.episodes import EpisodeIndex


class HistoryAgent(Agent):
    name = "history"
    description = "Loads and updates the patient profile and searches prior episodes."
    tools = ["lookup_patient", "search_episodes", "update_profile", "add_episode"]
    memory_scopes = ["patient_db:rw", "patient_episodes:rw"]

    def __init__(self, repo: PatientRepository, episodes: EpisodeIndex | None = None, top_k: int = 3):
        self.repo = repo
        self.episodes = episodes
        self.top_k = top_k

    def _trace(self, state: SessionState, decision: str, **extra) -> None:
        state.trace.append({"agent": self.name, "ts": datetime.now(timezone.utc).isoformat(),
                            "decision": decision, **extra})

    async def run(self, state: SessionState) -> SessionState:
        patient = state.patient
        state.current_step = "history"

        if not patient.patient_id:
            state.history = HistoryOutput(found=False, confidence=0.0)
            self._trace(state, "no_patient_id")
            return state

        identity_only = HistoryOutput(found=True, patient_id=patient.patient_id,
                                      name=patient.name, language=patient.language, confidence=0.5)
        if not patient.consent_granted:
            state.history = identity_only
            self._trace(state, "identity_only", reason="no clinical consent")
            return state
        try:
            rec = self.repo.get_clinical(patient.patient_id, agent=self.name)
        except ConsentRequiredError:
            state.history = identity_only
            self._trace(state, "identity_only", reason="consent not on record")
            return state

        query = " ".join(m.content for m in state.messages if m.role == "user")
        similar = (self.episodes.search(rec["patient_id"], query, self.top_k)
                   if self.episodes and rec["episodes"] else [])
        last = max((e["date"] for e in rec["episodes"]), default=None)

        state.history = HistoryOutput(
            found=True,
            patient_id=rec["patient_id"],
            name=rec.get("name"),
            age=age_from_dob(rec.get("dob")),
            sex=rec.get("sex"),
            language=rec.get("language") or patient.language,
            conditions=rec["conditions"],
            allergies=rec["allergies"],
            medications=rec["medications"],
            prior_visits=len(rec["episodes"]),
            last_visit_date=datetime.fromisoformat(last) if last else None,
            similar_episodes=similar,
            is_returning=bool(rec["episodes"]),
            sources=[e["episode_id"] for e in similar],
        )
        self._trace(state, "profile_loaded", patient_id=rec["patient_id"],
                    prior_visits=len(rec["episodes"]), sources=state.history.sources)
        return state
