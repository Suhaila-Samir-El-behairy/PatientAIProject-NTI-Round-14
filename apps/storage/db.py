"""Persistent storage: Postgres in production, SQLite in tests (SQLAlchemy Core).

What is stored, and how:

| Table            | Clear columns (for queries)               | Encrypted (AES-256-GCM)          |
| ---------------- | ----------------------------------------- | -------------------------------- |
| patients         | patient_id, phone HMAC, erased_at          | the whole record (identity, clinical, consent log, episodes) |
| sessions         | session_id, patient_id, end_session, times | the whole session state (messages, triage, booking) |
| appointments     | appointment_id, slot_id, patient_id, status | appointment details (doctor, specialty, time)    |
| session_aliases  | HMAC of the channel key ("sms:010...")     | -                                |
| audit_log        | everything (it holds only hashes and ids)  | -                                |

The application keeps a working copy in memory and writes through on every change,
so a restart loses nothing that was saved. One API process per database (the pilot
runs a single VM); several workers would need row-level reads instead of the cache.
Schema changes: tables are created if missing; use Alembic once the schema evolves.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    select,
)
from sqlalchemy.engine import Engine

from apps.storage.crypto import FieldCipher

metadata = MetaData()

patients = Table(
    "patients", metadata,
    Column("patient_id", String(16), primary_key=True),
    Column("phone_index", String(64), index=True),
    Column("erased_at", DateTime(timezone=True)),
    Column("data", Text, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
sessions = Table(
    "sessions", metadata,
    Column("session_id", String(64), primary_key=True),
    Column("patient_id", String(16), index=True),
    Column("end_session", Boolean, nullable=False, default=False),
    Column("data", Text, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
appointments = Table(
    "appointments", metadata,
    Column("appointment_id", String(16), primary_key=True),
    Column("slot_id", String(64), nullable=False, index=True),
    Column("patient_id", String(16), index=True),
    Column("status", String(16), nullable=False),
    Column("data", Text, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
session_aliases = Table(
    "session_aliases", metadata,
    Column("alias_index", String(64), primary_key=True),
    Column("session_id", String(64), nullable=False, index=True),
)
audit_log = Table(
    "audit_log", metadata,
    Column("seq", Integer, primary_key=True, autoincrement=True),
    Column("ts", String(40), nullable=False),
    Column("actor", String(80), nullable=False),
    Column("action", String(60), nullable=False),
    Column("agent", String(40)),
    Column("tool", String(40)),
    Column("input_hash", String(64), nullable=False),
    Column("output_hash", String(64), nullable=False),
    Column("prev_hash", String(64), nullable=False),
    Column("entry_hash", String(64), nullable=False, unique=True),
)
AUDIT_FIELDS = ("ts", "actor", "action", "agent", "tool", "input_hash", "output_hash", "prev_hash", "entry_hash")


def _now() -> datetime:
    return datetime.now(UTC)


class Database:
    def __init__(self, url: str, cipher: FieldCipher, engine: Engine | None = None):
        self.cipher = cipher
        self.engine = engine or create_engine(url, pool_pre_ping=True)
        metadata.create_all(self.engine)

    @classmethod
    def from_settings(cls) -> Database:
        from apps.agents.shared.config import get_settings
        return cls(get_settings().database_url, FieldCipher.from_settings())

    def _upsert(self, conn, table: Table, key: str, values: dict) -> None:
        dialect = self.engine.dialect.name
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        elif dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert
        else:
            raise RuntimeError(f"unsupported database {dialect!r}")
        stmt = insert(table).values(**values)
        conn.execute(stmt.on_conflict_do_update(index_elements=[key],
                                                set_={k: v for k, v in values.items() if k != key}))

    def phone_index(self, phone: str) -> str:
        return self.cipher.blind_index(phone, "phone")

    # -- patients ----------------------------------------------------------- #
    def load_patients(self) -> list[dict]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(patients.c.patient_id, patients.c.data)).all()
        return [self.cipher.decrypt_json(r.data, f"patients:{r.patient_id}") for r in rows]

    def save_patient(self, record: dict) -> None:
        pid = record["patient_id"]
        erased = record.get("erased_at")
        with self.engine.begin() as conn:
            self._upsert(conn, patients, "patient_id", {
                "patient_id": pid,
                "phone_index": self.phone_index(record["phone"]) if record.get("phone") else None,
                "erased_at": datetime.fromisoformat(erased) if erased else None,
                "data": self.cipher.encrypt_json(record, f"patients:{pid}"),
                "updated_at": _now(),
            })

    def save_patients(self, records: list[dict]) -> None:
        for r in records:
            self.save_patient(r)

    # -- sessions ----------------------------------------------------------- #
    def load_sessions(self) -> list[str]:
        """Session states as JSON text (validated by the session store)."""
        with self.engine.connect() as conn:
            rows = conn.execute(select(sessions.c.session_id, sessions.c.data)).all()
        return [self.cipher.decrypt(r.data, f"sessions:{r.session_id}").decode() for r in rows]

    def save_session(self, session_id: str, patient_id: str | None, end_session: bool, state_json: str) -> None:
        with self.engine.begin() as conn:
            self._upsert(conn, sessions, "session_id", {
                "session_id": session_id, "patient_id": patient_id, "end_session": end_session,
                "data": self.cipher.encrypt(state_json.encode(), f"sessions:{session_id}"),
                "updated_at": _now(),
            })

    def delete_session(self, session_id: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(delete(session_aliases).where(session_aliases.c.session_id == session_id))
            conn.execute(delete(sessions).where(sessions.c.session_id == session_id))

    def alias_index(self, key: str) -> str:
        return self.cipher.blind_index(key, "alias")

    def load_aliases(self) -> dict[str, str]:
        with self.engine.connect() as conn:
            return {r.alias_index: r.session_id for r in conn.execute(select(session_aliases)).all()}

    def save_alias(self, alias_index: str, session_id: str) -> None:
        with self.engine.begin() as conn:
            self._upsert(conn, session_aliases, "alias_index",
                         {"alias_index": alias_index, "session_id": session_id})

    # -- appointments ------------------------------------------------------- #
    def load_appointments(self) -> list[dict]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(appointments.c.appointment_id, appointments.c.data)).all()
        return [self.cipher.decrypt_json(r.data, f"appointments:{r.appointment_id}") for r in rows]

    def save_appointment(self, appt) -> None:
        d = appt.as_dict()
        with self.engine.begin() as conn:
            self._upsert(conn, appointments, "appointment_id", {
                "appointment_id": d["appointment_id"], "slot_id": d["slot"]["slot_id"],
                "patient_id": d["patient_id"], "status": d["status"],
                "data": self.cipher.encrypt_json(d, f"appointments:{d['appointment_id']}"),
                "updated_at": _now(),
            })

    # -- audit log ---------------------------------------------------------- #
    def load_audit(self) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(*[audit_log.c[f] for f in AUDIT_FIELDS]).order_by(audit_log.c.seq)).all()
        return [dict(r._mapping) for r in rows]

    def append_audit(self, entry: dict[str, Any]) -> None:
        with self.engine.begin() as conn:
            conn.execute(audit_log.insert().values(**{f: entry[f] for f in AUDIT_FIELDS}))

    # -- key rotation -------------------------------------------------------- #
    def rotate(self) -> dict[str, int]:
        """Re-encrypt every row (and recompute blind indexes) with the current key."""
        counts = {"patients": 0, "sessions": 0, "appointments": 0}
        for record in self.load_patients():
            self.save_patient(record)
            counts["patients"] += 1
        from apps.agents.shared.calendar import Appointment
        for d in self.load_appointments():
            self.save_appointment(Appointment.from_dict(d))
            counts["appointments"] += 1
        with self.engine.connect() as conn:
            rows = conn.execute(select(sessions)).all()
        for r in rows:
            data = self.cipher.decrypt(r.data, f"sessions:{r.session_id}").decode()
            self.save_session(r.session_id, r.patient_id, r.end_session, data)
            counts["sessions"] += 1
        with self.engine.begin() as conn:     # alias indexes cannot be recomputed (keys are hashed)
            counts["aliases_dropped"] = conn.execute(delete(session_aliases)).rowcount
        return counts

    def key_usage(self) -> dict[str, int]:
        usage: dict[str, int] = {}
        with self.engine.connect() as conn:
            for table in (patients, sessions, appointments):
                for (data,) in conn.execute(select(table.c.data)).all():
                    kid = self.cipher.key_id(data)
                    usage[kid] = usage.get(kid, 0) + 1
        return usage
