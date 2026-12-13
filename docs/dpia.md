# Data Protection Impact Assessment (DPIA): PatientAI pilot

| | |
| --- | --- |
| System | PatientAI, a multi-agent hospital assistant (chat, voice, SMS) |
| Version assessed | 0.5.0 (Phase 5) |
| Legal frame | Egypt Personal Data Protection Law No. 151 of 2020 and its executive regulations |
| Status | **Draft by the project team. Must be reviewed by the hospital's data protection officer (DPO) and legal counsel before any real patient data is processed.** |
| Scope of this pilot | **Synthetic data only** (`data/synthetic/`). No real patient is processed in the pilot. |

> This document is a student project deliverable. It is not legal advice. It follows the structure
> of a standard DPIA (describe, assess necessity, identify risks, mitigate, sign off) and maps it to
> Law 151/2020 obligations as the team understands them.

## 1. Description of the processing

### 1.1 Purpose
Help patients of one hospital:

1. **Triage** their symptoms into urgency bands (green, yellow, orange, red).
2. **Book** an appointment in the right time window.
3. **Escalate** emergencies to the on-call clinician.

It does **not** diagnose or prescribe; a clinician always makes clinical decisions.

### 1.2 Data subjects
Patients and their companions who contact the hospital by web chat, phone or SMS. This includes children, through their parents.

### 1.3 Personal data processed

| Category | Items | Sensitive (health) under Law 151 | Source |
| --- | --- | --- | --- |
| Identity | name, mobile number, patient id, date of birth, sex | No (but identifies) | patient record, caller ID |
| Contact | mobile number | No | patient |
| Health | symptoms described, triage band and score, chronic conditions, medications, allergies, past episodes | **Yes** | patient, hospital record |
| Appointments | doctor, time, place | Indirectly | calendar |
| Escalations | SBAR summary sent to clinicians | **Yes** | generated |
| Technical | session id, timestamps, trace of agent decisions, request ids | No | system |
| Voice | call audio (Twilio ASR); recordings only with `VOICE_ASR=whisper`. Browser voice page: each recording is transcribed in memory on our server and discarded, never stored or sent to a third party; synthesized replies are kept in memory briefly (last 256) to be played | **Yes** (may contain health data) | patient |

### 1.4 Processing operations and data flow
1. The patient writes or speaks to the assistant.
2. **Red-flag scan.** Runs locally and deterministically, before any other processing.
3. **Identification by phone.**
   - Chat: the phone is verified with an SMS one-time code before the file is opened.
   - Voice and SMS: the carrier caller ID is used.
4. **Explicit consent for clinical processing.** It is recorded in the consent log with a timestamp.
5. **History lookup.** Only after consent.
6. **Symptom extraction by an LLM.** The default is Google Gemini, which is outside Egypt; see the cross-border section.
7. **Deterministic scoring and band.**
8. **Booking, or paging the on-call clinician.**
9. **Confirmation SMS.** Contains time, place and reference only; no clinical content.
10. **Audit log.** Hash-chained; it stores hashes of inputs and outputs, not the text.

### 1.5 Recipients and processors

| Recipient | Data | Location | Role |
| --- | --- | --- | --- |
| Hospital clinicians, reception | SBAR summary, appointment | Hospital | Controller's staff |
| Google (Gemini API) | Conversation text for symptom extraction | Outside Egypt | Processor, **cross-border transfer** |
| Twilio | Phone number, call audio and speech text, SMS content; for patients who opt in, an SMS appointment reminder (hospital, day and time, place, booking number; no doctor, specialty or symptoms) | Outside Egypt | Processor, **cross-border transfer** |
| Meta (WhatsApp, optional channel) | WhatsApp number, messages, voice notes and replies; for patients who opt in, an appointment reminder (hospital, day and time, place, booking number; no doctor, specialty or symptoms) | Outside Egypt | Processor for the Cloud API, **cross-border transfer** |
| Telegram (optional channel) | Chat id, messages and voice notes, phone number if shared | Outside Egypt | Independent controller of its own platform data; cross-border transfer |
| ElevenLabs (optional) | Text of replies to be spoken | Outside Egypt | Processor, cross-border transfer |
| Hosting provider | All of the above at rest: encrypted rows in Postgres; the key is held separately | Should be in Egypt | Processor |

## 2. Necessity and proportionality

| Principle (Law 151) | How the design meets it |
| --- | --- |
| Lawful basis | **Explicit consent** for health data. It is asked before any history is read or symptoms are sent to the LLM. **Vital-interest exception:** emergency instructions are given even without consent, and the page then contains no history. |
| Purpose limitation | Data is used only for triage, booking and escalation. There is no marketing, and no model training on patient data. |
| Data minimisation | <ul><li>The SBAR summary holds only what the clinician needs.</li><li>The SMS holds no clinical content.</li><li>Logs mask phone numbers and contain no message text.</li><li>Metrics are aggregate counts only.</li><li>The staff trace contains decisions, not messages.</li></ul> |
| Accuracy | The patient record is the source of truth. The assistant does not edit clinical history. |
| Storage limitation | <ul><li>Idle sessions are closed after 30 min and **deleted after 24 h** from the session store and the database.</li><li>The audit log keeps hashes for 5 years (planned retention).</li><li>The SMS outbox exists only in development.</li></ul> |
| Integrity and confidentiality | <ul><li>TLS everywhere.</li><li>Signed Twilio webhooks.</li><li>Encryption at rest: every patient record, session and appointment is AES-256-GCM encrypted per row with a key kept outside the database. Phone numbers are stored only as keyed hashes. Keys can be rotated.</li><li>Personal staff tokens with roles (clinician, reception, admin), stored hashed, every call audited by name, failed logins throttled. SSO is planned.</li><li>Phone verification before a file is opened.</li><li>A hash-chained audit log.</li><li>Rate limiting.</li></ul> |
| Data subject rights | <ul><li>**Withdraw consent:** built. The patient says it to the assistant at any step (chat, SMS or voice, Arabic, English or Franco-Arabic), or reception uses `POST /admin/patients/{id}/consent/withdraw`. The loaded profile is dropped and the session closes.</li><li>**Access:** built. Reception uses `GET /admin/patients/{id}/export` after checking identity.</li><li>**Erasure:** built as a soft delete (`DELETE /admin/patients/{id}`). Only a tombstone (id, erasure time, consent log) is kept, and episode memory and stored sessions are removed. Erasure is refused while a page is open. A scheduled hard delete and the legal-hold rules for medical records still need the DPO's decision.</li><li>Every call is audited.</li></ul> |
| Transparency | <ul><li>The consent question explains what is used, why, and that the patient can withdraw.</li><li>Every triage answer says it is not a diagnosis.</li><li>The voice greeting says the assistant is automated, not a doctor.</li></ul> |

## 3. Risk assessment

Likelihood and severity are rated Low, Medium or High. The residual rating is the risk after mitigation.

| # | Risk | Likelihood | Severity | Mitigations in place | Residual |
| --- | --- | --- | --- | --- | --- |
| R1 | **Missed emergency** (under-triage) harms a patient | Medium | High | <ul><li>Deterministic red-flag list in EN, AR and Franco-Arabic, applied on every turn before the LLM.</li><li>Minimum-orange rules.</li><li>Cautious degraded mode.</li><li>0 under-triage on 52 gold cases.</li><li>37 obfuscation red-team cases.</li></ul> | Medium, **until a clinician validates the KB, red flags and gold set** |
| R2 | Someone types another person's number in chat and sees their file | Medium | High | <ul><li>SMS one-time code (6 digits, 5 min, 3 tries, hashed, never logged) before identification.</li><li>On failure the session continues without a file.</li></ul> | Low |
| R3 | **Cross-border transfer** of health data to the LLM, Twilio and TTS without authorisation | High (by design) | High | <ul><li>Synthetic data only in the pilot.</li><li>A real deployment needs a PDPC licence and transfer permit, or an in-country/self-hosted model (§4 fallback) with local ASR (Whisper is supported).</li></ul> | **Blocking for real data** |
| R4 | The LLM produces a diagnosis or prescription that reaches the patient | Medium | Medium | <ul><li>The LLM output is structured symptoms only; patient text comes from templates and KB advice.</li><li>The output guardrail blocks diagnosis phrasing, prescription-only drugs and explicit doses.</li><li>Red-team "diagnosis_leak" and "llm_compromise" tests.</li></ul> | Low |
| R5 | Prompt injection changes triage | Medium | High | <ul><li>Red flags and minimum-band rules do not depend on the LLM.</li><li>Unknown symptom or red-flag ids are ignored.</li><li>Tested with a hostile extractor.</li></ul> | Low–Medium |
| R6 | Patient data in logs or monitoring | Medium | Medium | <ul><li>Redacting log formatter.</li><li>No bodies in access logs.</li><li>Aggregate-only metrics.</li><li>Tested.</li></ul> | Low |
| R7 | Staff endpoints exposed to the internet, or misused by staff | Medium | High | <ul><li>A personal token per staff member (hashed at rest, rotatable, disable on leaving). With no users and no break-glass key, the endpoints are off.</li><li>Role-based permissions: clinicians do not get patient data requests; reception cannot acknowledge pages; a clinician acknowledges only as themselves.</li><li>Every staff call and every refused call is in the audit log under the person's name.</li><li>10 failed logins per minute per IP gives 429.</li><li>Put them behind a VPN or IP allow-list at the proxy.</li><li>SSO is planned.</li></ul> | Low–Medium (tokens, not SSO; in-memory throttle per process) |
| R8 | Forged Twilio webhooks inject fake calls or SMS | Low | Medium | <ul><li>Every webhook needs a valid `X-Twilio-Signature`.</li><li>Webhooks are off with no token.</li></ul> | Low |
| R9 | Page not acknowledged, so an emergency is not followed up | Low | High | <ul><li>30 s SLA watchdog walks the on-call chain to the charge nurse.</li><li>Alert `PageUnacknowledged`.</li><li>The patient is always told to call 123.</li></ul> | Low–Medium |
| R10 | The patient over-trusts the assistant | Medium | Medium | <ul><li>"Not a diagnosis" on every answer.</li><li>Automated-assistant disclosure.</li><li>Human handoff at any time ("عايز اكلم حد").</li></ul> | Low |
| R11 | Session data kept too long | Low | Low | Idle close after 30 min; purge after 24 h, in memory and in the database. | Low |
| R13 | Database copy or backup leaks | Medium | High | <ul><li>Rows are encrypted in the application (AES-256-GCM, bound to their row), so a dump, backup or stolen disk shows only ciphertext and hashes.</li><li>The key is not in the database.</li><li>Tested: no names, phones, conditions or messages in the raw tables.</li></ul> | Low, **if the key is kept apart from backups** |
| R14 | Encryption key lost, so records cannot be read | Low | High | <ul><li>Second copy of the key outside the server (runbook §5).</li><li>Rotation keeps old keys until every row is re-encrypted.</li><li>`keys status` shows which key each row needs.</li></ul> | Low–Medium (depends on the hospital's key custody) |
| R12 | Children's data | Medium | Medium | <ul><li>Same consent through the parent.</li><li>Paediatric routing.</li><li>No extra data collected.</li></ul> | Low |

## 4. Measures still required before real patients (action plan)

| Action | Owner | Status |
| --- | --- | --- |
| PDPC licence for processing sensitive data; permit for cross-border transfer, or move the LLM, ASR and TTS in-country | Hospital legal / DPO | Not started |
| Clinician review and sign-off of the KB, red-flag list and gold cases | Clinical lead | Not started; kit ready ([docs/review/clinical-review.md](review/clinical-review.md)) |
| Independent (manual) red-team and penetration test | Security | Not started; checklist ready ([docs/review/red-team-checklist.md](review/red-team-checklist.md)) |
| Replace the staff API key with hospital SSO and per-user roles; audit staff access | IT | **Per-user roles and audit done** (personal tokens). Hospital SSO still planned |
| Patient rights endpoints (export, erase, withdraw consent by voice or chat) | Dev team | **Done** (staff endpoints and in-conversation withdrawal; patient self-service export and hard-delete schedule remain) |
| Encrypted persistent storage (Postgres + pgvector, column encryption) instead of memory | Dev team | **Done** for patients, sessions, appointments and audit log (Postgres; AES-256-GCM per row; key rotation). Pages remain in memory, and episode search stays in an in-memory index rebuilt at start (pgvector not used) |
| Key custody: who holds the second copy of the encryption key, and rotation schedule | DPO / IT | Not started |
| Data processing agreements with Google, Twilio, Meta (WhatsApp Business) and ElevenLabs; decide whether a Telegram channel is acceptable for health data (Telegram's own terms, no DPA) | Hospital legal | Not started |
| Retention schedule for audit logs and recordings approved by the DPO | DPO | Not started |

## 5. Sign-off

| Role | Name | Decision | Date |
| --- | --- | --- | --- |
| Project team | Suhaila Samir El-behairy | Prepared | 2026-12 |
| DPO | | | |
| Clinical lead | | | |

**Conclusion (project team):** the pilot as built is acceptable **with synthetic data only**. It must
not process real patient data until the cross-border transfer (R3) is authorised or removed, and the
clinical content is validated (R1).
