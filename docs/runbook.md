# Runbook: PatientAI pilot

Operational guide for running and supporting the pilot: a single VM running Docker Compose, with synthetic data.
Alert names below match `infra/prometheus/alerts.yml`.

## 1. Start, stop, check

```bash
cp .env.example .env            # fill GOOGLE_API_KEY, Twilio settings
python scripts/staff_users.py add it.admin admin   # first staff user; token is printed once
docker compose up -d --build    # API on :8000 (data in memory)
# or, keeping data across restarts (encrypted Postgres; set DATABASE_URL, POSTGRES_PASSWORD,
# DATA_ENCRYPTION_KEY in .env first, see §5 "Storage and keys"):
docker compose --profile postgres up -d --build
docker compose --profile observability up -d   # + Prometheus :9090, Grafana :3000
curl -s localhost:8000/health   # {"status":"ok"}
docker compose logs -f api      # JSON logs, phone numbers masked
docker compose down
```

Without Docker:

```bash
pip install -e ".[dev,postgres]" && uvicorn apps.api.main:app --host 0.0.0.0 --port 8000
```

> **One process only.** Never add `--workers N`, and never run two API containers behind a load balancer.
> Several things live in the process's memory: open pages and their 30-second watchdog, rate limits,
> slot holds, per-session locks and Telegram and WhatsApp duplicate tracking. A second worker would not see the first
> worker's pages, and a patient could be booked into a slot another worker is holding. A restart drops
> open pages, even with Postgres (conversations and bookings survive). After a restart during the pilot,
> check the on-call phone. Scaling out needs a shared store (Redis or Postgres) for these first.

### Before a demo or a go-live

If WhatsApp reminders are on, first check that `python scripts/whatsapp_templates.py status` shows `APPROVED` for
both languages, and that the approved version has the three buttons (I'll be there, Change time, Cancel
appointment). A rejected or paused template, or one with only two buttons, makes every reminder fail, which shows in
`patientai_reminders_total{channel="whatsapp",result="failed"}`. SMS reminders (`SMS_REMINDERS=true`) fail the
same way when Twilio rejects a message: watch `patientai_reminders_total{channel="sms",result="failed"}`.

1. `pytest` is green.
2. `python -m apps.eval.report` shows no FAIL.
3. Every staff member has their own user (`python scripts/staff_users.py list`). Leavers are disabled. `STAFF_API_KEY` (break-glass admin) is empty, or long, random and kept sealed.
4. `ALLOW_UNSIGNED_WEBHOOKS=false`.
5. `/metrics` and the staff endpoints are reachable only from the hospital network. Restrict them at the reverse proxy.
6. Twilio console webhooks point to `PUBLIC_BASE_URL` (see README).
7. Check the Grafana dashboard **PatientAI - pilot overview**. The login comes from `GRAFANA_ADMIN_PASSWORD`; change it from the default.
8. **The pilot uses synthetic data only** (see `docs/dpia.md`).

## 2. Configuration reference (most used)

| Variable | Default | Notes |
| --- | --- | --- |
| `GOOGLE_API_KEY` | | Without it, triage runs on the keyword fallback (degraded mode) |
| `SYMPTOM_EXTRACTOR` | `auto` | `auto` = Gemini with keyword fallback; `llm`; `keyword` |
| `STAFF_USERS_PATH` | `staff_users.json` | Per-user tokens (hashed) and roles; manage with `scripts/staff_users.py` |
| `STAFF_API_KEY` | | Break-glass admin token. Empty plus no users = staff API off |
| `CHAT_PHONE_VERIFICATION` | `true` | SMS code before a chat user's file is opened. Never `false` with real data |
| `RATE_LIMIT_PER_MINUTE` | `30` | Per client IP, `/chat` only; `0` = off |
| `SESSION_IDLE_MINUTES` | `30` | Idle sessions are closed, then deleted after 24 h |
| `EMERGENCY_SLA_SECONDS` | `30` | Page acknowledgment SLA per contact |
| `LOG_FORMAT` / `LOG_LEVEL` | `json` / `INFO` | |
| Twilio, voice, ElevenLabs | | See `.env.example` and `docs/api.md` |

## 3. Staff tools

Every request needs the header `X-Staff-Key: <your personal token>`.

**Staff users.** Each person gets their own token, and actions are audited under their name.

```bash
python scripts/staff_users.py add dr.amira clinician --contact D011   # roster id from data/synthetic/doctors.json
python scripts/staff_users.py add sara reception
python scripts/staff_users.py list
python scripts/staff_users.py rotate sara      # lost or leaked token
python scripts/staff_users.py disable sara     # leaver (name kept for the audit trail)
```

The token is printed once; give it to the person privately. Changes apply without a restart.
Clinicians acknowledge pages as themselves, reception handles patient data requests, and admins can do everything.

| What | Call |
| --- | --- |
| Open pages | `GET /pages?status=open` |
| Acknowledge a page | `POST /pages/{id}/ack` with your own token (no body) |
| Check who a token is | `GET /admin/me` |
| Active sessions | `GET /admin/sessions?active=true` |
| What happened in a session (decisions only, no message text) | `GET /admin/sessions/{id}/trace` |
| SMS sent without Twilio (development: codes, confirmations) | `GET /admin/sms/outbox` |
| Patient asks for a copy of their data (check identity first) | `GET /admin/patients/{id}/export` |
| Patient withdraws consent through reception | `POST /admin/patients/{id}/consent/withdraw` |
| Patient asks to be deleted (check identity first) | `DELETE /admin/patients/{id}`. Returns 409 while their emergency page is open; retry after it closes |

## 4. Alerts and what to do

### Page unacknowledged
**`PageUnacknowledged`**: nobody on the on-call chain (D011 → D012 → N001) acknowledged within the SLA.

1. Call the on-call doctor and the charge nurse **by phone now**. Get the patient's number from `GET /pages?status=unacknowledged`.
2. The patient was told to call 123. Still call them back.
3. Afterwards:
   - check the on-call roster in `data/synthetic/doctors.json`;
   - check whether pager delivery is working;
   - record the incident.

### Latency above budget
**`ChatLatencyHigh`**: p95 turn time is above 3 s.

1. On the Grafana panel "HTTP p95 by route", find whether it is `/chat` or the voice routes.
2. Usually the cause is LLM latency or quota. Check the Gemini status and quota in AI Studio.
3. For CPU or memory problems, check `docker stats` and scale the VM.
4. If the LLM stays slow, set `SYMPTOM_EXTRACTOR=keyword` temporarily. This is the cautious mode and is noticeably faster. Restart the API.

### LLM unavailable
**`LLMDegradedMode`**: triage is running on the keyword fallback.

- **Patient impact:** safe but cautious. There are no self-care-only answers (green becomes yellow), and red flags work as normal.
- **Find the cause:** in the logs, look for `LLM extraction failed`. Typical causes are a wrong or expired key, quota exhaustion, or a network outage.
- **Fix:** correct the key or quota, then restart. The alert clears after 10 min of LLM traffic.

### Errors
**`TurnErrors`**: patient turns are raising exceptions.

1. Run `docker compose logs api | grep '"level": "ERROR"'`. Each line carries a `request_id`, which also comes back in the `X-Request-ID` header.
2. Chat patients get HTTP 503 with "try again". Voice callers hear the safe fallback (call reception or 123).
3. Roll back to the last good image or commit if a deploy caused it.

### SMS failing
**`SmsFailing`**: confirmation or verification SMS are failing.

1. Check the Twilio console (Monitor → Logs → Messaging) for the balance, sender-ID rules for Egypt, and blocked numbers.
2. **Impact on verification codes:** chat users cannot verify, so they continue without a file. Triage, emergencies and booking still work, but there is no history.
3. **Impact on confirmations:** the patient still saw the booking on screen or heard it on the call. Reception can resend.

## 5. Routine operations

| Task | How |
| --- | --- |
| New staff member, leaver, lost token | `scripts/staff_users.py add` / `disable` / `rotate` (no restart) |
| Use the break-glass key | Only when no admin can log in. Set `STAFF_API_KEY`, restart, do the fix, then clear it and restart. Every use shows as `staff:break-glass` in the audit log |
| Rotate `TWILIO_AUTH_TOKEN` | Rotate it in the Twilio console, update `.env` and restart. Old webhook signatures fail until the restart |
| Update the knowledge base or red flags | Edit `data/knowledge/*.json`, then run `pytest` and `python -m apps.eval.report` (no FAIL allowed). Get clinician sign-off, then restart |
| Update the doctor roster or on-call chain | Edit `data/synthetic/doctors.json` and restart |
| Change the LLM model | Set `LLM_MODEL` in `.env`, run the triage eval with a key (`python -m apps.eval.ragas_eval`), then restart |
| Load test | `python scripts/load_test.py`, which runs in-process, or Locust against a server (`scripts/locustfile.py`) |

### Storage and keys

With `DATABASE_URL` set, patients, sessions, appointments and the audit log are stored in Postgres.
At startup the API logs `storage: encrypted database`.

- **What is encrypted:** each patient record, session (including the conversation text) and appointment
  is one AES-256-GCM ciphertext per row.
- **Phone numbers:** never stored in clear. Lookups use a keyed hash.
- **Audit log:** stored as is, because it holds only hashes and ids.
- **Episode memory:** rebuilt in memory at every start from the encrypted patient rows, so the `.chroma`
  folder only holds the knowledge base.

| Task | How |
| --- | --- |
| First key | `python -m apps.storage.keys new` and put the result in `DATA_ENCRYPTION_KEY`. **Keep a second copy outside the server** (secrets manager or sealed envelope with the DPO). Without the key the data cannot be read by anyone, including us |
| Check which keys the rows use | `python -m apps.storage.keys status` |
| Rotate the key (yearly, or at once if it may have leaked) | 1. Generate a new key. 2. Put it in `DATA_ENCRYPTION_KEY` and the old one in `DATA_ENCRYPTION_OLD_KEYS`. 3. Restart. 4. Run `python -m apps.storage.keys rotate`. 5. Run `status`, which must show only the new id. 6. Remove the old key and restart. Open SMS/voice conversations restart after a rotation because their channel links are dropped |
| Backup | `docker compose exec db pg_dump -U patientai patientai > backup.sql`. The dump is encrypted data plus the audit log; it is useless without the key, so store the key **separately** |
| Restore | `psql` the dump into an empty database, then start the API with the same key |
| First start with an empty database | The synthetic patients are loaded once (`SEED_SYNTHETIC_PATIENTS=true`). Set it to `false` for a database that must start empty |

## 6. Data and incidents

- **Sessions:**
  - with a database, they survive a restart and the conversation continues; without one they are lost
    and patients start again;
  - idle sessions close after 30 min;
  - closed sessions are deleted after 24 h, from the database too.
- **Bookings:** with a database, they survive restarts, so a booked slot stays taken. Slot holds (5 min) are not kept.
- **Pages are not persisted.** The pager and its 30 s watchdog live in memory. If the API restarts while
  a page is open, the startup log says `emergency page(s) were open at restart and are no longer tracked`.
  Then:
  1. Find those sessions in `GET /admin/sessions` (escalation status `open`).
  2. Call the patients and the on-call doctor by phone.
  3. Avoid restarts while pages are open.
- **Audit log:** hash-chained and, with a database, stored in `audit_log`. Every start continues the
  same chain. Check it with `AuditLog.verify()` (for example in `python -c` after `build_services()`).
  A broken chain means rows were changed or deleted in the database, so treat it as an incident.
- **Lost encryption key:** the encrypted rows cannot be recovered. Restore the key from its second copy.
- **Suspected data breach:**
  1. Stop the API.
  2. Keep the logs.
  3. Inform the DPO immediately. Law 151 requires notifying the Personal Data Protection Center within 72 hours of becoming aware of a breach.
  4. Follow `docs/dpia.md` §4.
- **Clinical safety incident** (wrong band, missed emergency):
  1. Record the session id.
  2. Pull `GET /admin/sessions/{id}/trace`.
  3. Add the case to `data/eval/gold_cases.json` or the red-flag list once reviewed.
  4. Re-run the evaluation.
