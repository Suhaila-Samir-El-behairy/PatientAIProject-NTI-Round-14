# Handover to the data protection officer and legal counsel

**For:** the hospital's data protection officer (DPO) and legal counsel. This note lists the
decisions the project team **cannot** make. It does not replace the DPIA ([`docs/dpia.md`](../dpia.md));
read that first.

> The project team are students, not lawyers. Where this note mentions Law 151 of 2020, it states the
> team's understanding, for you to confirm or correct.

## Where things stand

- **What it is:** a pilot assistant for one hospital, covering triage, booking and emergency paging by
  chat, SMS and phone.
- **Data so far:** only synthetic patients have been processed. Nothing real has been processed.
- **Built-in controls:**
  - explicit consent, with withdrawal by voice or chat;
  - export, withdrawal and erasure endpoints;
  - phone verification before a file is opened;
  - per-user staff accounts with roles and an audit trail;
  - encryption of records at rest with key rotation;
  - masked logs and aggregate-only metrics;
  - a tamper-evident audit log.
- **Not real-patient ready.** The project team's conclusion is that it **must not** process real
  patient data until items 1 and 2 below are settled.

## Decisions needed

| # | Decision | Why it matters | Options the system supports today |
| --- | --- | --- | --- |
| 1 | **Licence for processing sensitive (health) data** | Health data is sensitive data under Law 151 | none technical: a legal step |
| 2 | **Cross-border transfer** | Patient words go to Google (Gemini), and voice and SMS go through Twilio; ElevenLabs is optional. All are outside Egypt (DPIA R3) | (a) Obtain a transfer permit plus processor agreements. (b) Avoid the transfer: local speech recognition (`VOICE_ASR=whisper`) and a self-hosted or in-country language model (the model is configurable; `SYMPTOM_EXTRACTOR=keyword` works with no LLM, but is cautious and less accurate). (c) Pilot on synthetic data only, as now |
| 3 | **Processor agreements** | With Google, Twilio, ElevenLabs and the hosting provider | n/a |
| 4 | **Hosting location** | The database and its backups should be in Egypt | Any Postgres; Docker Compose on one VM |
| 5 | **Encryption key custody** | Who holds the second copy of `DATA_ENCRYPTION_KEY`, and the rotation schedule. Losing the key loses the data (DPIA R14) | Runbook §5 "Storage and keys": rotation tooling exists |
| 6 | **Retention** | How long to keep: audit log (5 years proposed), closed sessions (24 h now), appointments, erased-patient tombstones, call recordings (only with Whisper), backups | Session purge is configurable (`SESSION_IDLE_MINUTES`; purge after 24 h) |
| 7 | **Erasure vs. medical-record retention** | Erasure here is a soft delete that keeps the consent log. Medical-record rules may require keeping some data, so decide what erasure means and whether a hard delete is scheduled | Soft delete built; hard delete not built |
| 8 | **Breach procedure** | Who notifies the Personal Data Protection Center, and how, within the legal deadline | Runbook §6 has the technical steps |
| 9 | **Patient-facing notices** | Wording of the consent question, the automated-assistant disclosure, and a privacy notice on the website and the phone line | The texts are in `apps/agents/shared/prompts.py`: please review them |
| 10 | **Staff access** | Who gets which role, how leavers are removed, and how often access is reviewed. SSO is planned | `scripts/staff_users.py`; every access is audited by name |

## Evidence available

| Evidence | Where |
| --- | --- |
| DPIA with risk register and action plan | `docs/dpia.md` |
| Operations: start, incidents, keys, backups | `docs/runbook.md` |
| Test results, including what was **not** run | `docs/evaluation-report.md` |
| Clinical review status | `python -m apps.eval.review_kit status` ([instructions](clinical-review.md)) |
| Independent test set results | [instructions](independent-test-set.md) |
| Manual red-team findings | [checklist](red-team-checklist.md) |

## Sign-off

When the decisions are made, please record them in `docs/dpia.md`:

- §4, the action plan: update the status of each action;
- §5, the sign-off table: name, decision and date.

Recommended conditions for a first real-data pilot:

- every Critical and High red-team finding is closed;
- the clinical review is signed off;
- the independent test set shows no under-triage;
- items 1–5 above are decided.
