# API Reference

Base URL (dev): `http://localhost:8000`. Interactive docs: `/docs` (Swagger) and `/redoc`.

> Pilot status:
> - **Patients:** a phone number typed in chat is verified with an SMS one-time code before the patient's file is opened.
> - **Staff:** endpoints need the shared `X-Staff-Key`. Hospital SSO is planned, see
>   [technical framework §9](technical-framework.md#9-security-and-compliance-architecture).
> - **Twilio:** webhooks must be signed.
> - **Data:** run on synthetic data only ([DPIA](dpia.md)).
>
> Every response carries an `X-Request-ID` header; quote it when reporting a problem.

## `GET /health`

```json
{"status": "ok"}
```

## `GET /channels`

Which channels and speech engines this server has switched on. Never contains credentials, phone
numbers or URLs.

```json
{
  "channels": [{"name": "chat", "enabled": true, "endpoint": "POST /chat"}, ...],
  "outbound_messages": {"provider": "outbox", "note": "messages are kept in memory (GET /admin/sms/outbox)"},
  "speech_engines": [
    {"name": "piper", "kind": "tts", "free": true, "offline": true, "installed": true,
     "voices_missing": ["ar_JO-kareem-medium"], "ready": false}, ...
  ]
}
```

`ready` means the engine can be used now: installed, and for Piper its voices are downloaded, for ElevenLabs
its key is set. Whisper downloads its model on first use; edge-tts needs internet.

## `POST /chat`

One patient turn in the web chat. The first call starts a session; send the
returned `session_id` with every following message.

**Request**

| Field        | Type   | Required | Notes                                                  |
| ------------ | ------ | -------- | ------------------------------------------------------ |
| `text`       | string | yes      | 1–2000 characters, Arabic or English                   |
| `session_id` | string | no       | Omit to start a new session                            |
| `phone`      | string | no       | Known number; skips the phone question (still verified by SMS code). Egyptian mobile, `01…`, `+20…` or `0020…` |
| `language`   | `ar-EG` \| `ar-MSA` \| `en` | no | Default: detected from the first message |

**Response**

| Field          | Type            | Notes                                                       |
| -------------- | --------------- | ----------------------------------------------------------- |
| `session_id`   | string          |                                                             |
| `replies`      | list[string]    | Assistant messages for this turn, in order                  |
| `current_step` | string          | State-machine step (`identify`, `consent`, `triage`, `schedule`, `end`, `refuse`, …) |
| `awaiting`     | string \| null  | What the assistant is waiting for: `phone`, `otp` (the 6-digit SMS code), `consent`, `triage`, `slot` |
| `end_session`  | bool            | `true` when the conversation is finished                    |
| `band`         | string \| null  | Triage band once assessed                                   |
| `next_action`  | string \| null  | Triage next action once assessed                            |
| `appointment`  | object \| null  | Once booked: `appointment_id`, `doctor_name`, `specialty`, `slot_start`, `slot_end`, `location` |
| `escalation`   | object \| null  | Once escalated: `page_id`, `reason` (`emergency` / `no_urgent_slot` / `handoff_human`), `status`, `clinician_name`, `sla_target_seconds` |

**Errors**

| Status | When                                                              |
| ------ | ----------------------------------------------------------------- |
| 404    | `session_id` not found (omit it to start a new session)           |
| 422    | Invalid body (empty text, bad phone number)                       |
| 429    | More than `RATE_LIMIT_PER_MINUTE` (30) messages a minute from one client; `Retry-After: 60` |
| 503    | Only with `SYMPTOM_EXTRACTOR=llm`: the LLM is unavailable. The turn is not saved; retry. In the default `auto` mode an LLM failure falls back to the keyword extractor instead (cautious "degraded mode"). Emergencies never need the LLM. |

**Phone verification (chat).** When a phone number is given (typed or in `phone`):
1. The assistant sends a 6-digit code by SMS and answers with `"awaiting": "otp"`.
2. The patient types the code. Arabic digits are accepted.
3. The code is valid for 5 minutes, with 3 tries. Only a hash of the code is kept.
4. If the code is not entered correctly, the conversation continues **without** opening a patient file.

Voice and SMS use the caller ID, so there is no code there.

**Example**

```bash
curl -s localhost:8000/chat -H 'content-type: application/json' \
  -d '{"text": "عندي سخونية وكحة من يومين"}'
# -> {"session_id": "…", "replies": ["عشان أوصل لملفك، ممكن رقم موبايلك؟"], "awaiting": "phone", …}

curl -s localhost:8000/chat -H 'content-type: application/json' \
  -d '{"session_id": "…", "text": "01100000002"}'
# -> "I've sent a 6-digit code by SMS to 011*****002", "awaiting": "otp"

curl -s localhost:8000/chat -H 'content-type: application/json' \
  -d '{"session_id": "…", "text": "123456"}'
# -> greeting + consent question, "awaiting": "consent"

curl -s localhost:8000/chat -H 'content-type: application/json' \
  -d '{"session_id": "…", "text": "ايوه"}'
# -> triage result + 3 appointment options, "band": "yellow", "awaiting": "slot"

curl -s localhost:8000/chat -H 'content-type: application/json' \
  -d '{"session_id": "…", "text": "٢"}'
# -> booking confirmation, "appointment": {...}, "end_session": true
```

## Staff: pager (`/pages`) and admin (`/admin`)

A browser console for these endpoints is at **`GET /staff`** (sign in with your token; see
technical framework, "Staff console").

Every staff call needs the header `X-Staff-Key: <your personal token>`. Tokens and roles are managed with
`python scripts/staff_users.py` (see `docs/runbook.md` §3):
- a missing or wrong token returns **401**; after 10 wrong tokens in a minute from one IP, **429** for that minute;
- a role without the endpoint's permission returns **403** (and an audit entry `staff_access_denied`);
- with no staff users and no `STAFF_API_KEY`, the staff API is off and returns **403**;
- `STAFF_API_KEY`, if set, is a break-glass **admin** token (audited as `staff:break-glass`). Leave it empty once users exist.

Every staff call is written to the hash-chained audit log as `staff:<name>`.
Production plan: hospital SSO mapped to the same roles.

| Role | Can |
| --- | --- |
| `clinician` | Read pages, acknowledge pages **as themselves** (their roster `contact_id`), read session summaries and traces, the clinician review queue |
| `reception` | Read pages, read session summaries and traces, patient data requests (export, withdraw consent, erase) |
| `admin` | Everything, including the SMS outbox, the staff list, the audit log, and acknowledging for another contact |

| Method | Path                     | Purpose                                                   |
| ------ | ------------------------ | --------------------------------------------------------- |
| GET    | `/pages?status=open`     | List pages (`open`, `acknowledged`, `unacknowledged`, `queued`) with SBAR summary and attempts |
| GET    | `/pages/{page_id}`       | One page                                                   |
| POST   | `/pages/{page_id}/ack`   | No body needed: a clinician acknowledges as their own `contact_id`. Admins may send `{"contact_id": "D011"}`. Only contacts on that page's chain (403 otherwise) |
| GET    | `/admin/sessions?active=true` | Session summaries (band, appointment, page, end reason); no message text |
| GET    | `/admin/sessions/{id}/trace` | The agent decisions of one session, as readable lines (technical framework §10.1); no message text |
| GET    | `/admin/reviews?status=pending` | Clinician, admin (`reviews:manage`): triage results flagged for review (`pending`, oldest first; `done`; `all`): symptoms understood, age, conditions, band and why, clinic, booking, phone, minutes waiting and `late` against `CLINICAL_REVIEW_TARGET_MINUTES`. No message text |
| POST   | `/admin/reviews/{session_id}` | Body `{"outcome": "agree" \| "called_patient" \| "changed_plan", "note": "..."}` (note up to 500 characters). Audited as `clinical_review`. **409** if the session is not flagged or was already reviewed |
| GET    | `/admin/me`              | Who the token belongs to: name, role, roster id, permissions |
| GET    | `/admin/staff`           | Admin: staff users (names, roles, roster ids; never tokens or hashes) |
| GET    | `/admin/audit?limit=100` | Admin (`audit:read`): newest audit entries first (actors, actions, hashes; no PII) and `verified`, the result of checking the whole hash chain. `limit` 1–1000 |
| GET    | `/admin/sms/outbox`      | Dev/demo: SMS "sent" without Twilio credentials (verification codes, confirmations) |
| GET    | `/admin/patients/{id}/export` | Subject access request: the whole record (identity, clinical, consent log, episodes). 404 if unknown or erased |
| POST   | `/admin/patients/{id}/consent/withdraw` | Optional body `{"scope": "clinical"}`. Returns `{"revoked": true}` or `false` if none was active |
| DELETE | `/admin/patients/{id}` | Erasure: soft delete (tombstone keeps id, erasure time and consent log), episode memory and stored sessions removed. **409** while one of the patient's pages is still open |

Every data-rights call is written to the hash-chained audit log with actor `staff`.
Reception must check the person's identity before calling them.

Patients can also withdraw consent themselves by chat, SMS or voice ("الغي موافقتي",
"withdraw my consent", "alghy mowaf2ty"; phrases in `data/knowledge/red_flags.json` →
`withdraw_consent`). This works at any step, even after the session ended. A red flag in the
same message wins: the emergency is handled first.

## Monitoring

| Method | Path | Notes |
| ------ | ---- | ----- |
| GET | `/metrics` | Prometheus format, aggregate counters only (turns, latency, bands, red flags, pages, bookings, SMS, guardrail blocks, HTTP). Restrict to the monitoring network |


If nobody acknowledges within `EMERGENCY_SLA_SECONDS` (30), the next contact is paged:
emergency `D011 → D012 → N001` (charge nurse), urgent review `D003 → D002 → N001`.
For demos, set `MOCK_PAGER_AUTO_ACK_SECONDS=8` so the first contact "acknowledges" by itself.

Demo patients (synthetic): `01000000001` Ahmed Hassan (69, hypertension + diabetes, consent on file),
`01100000002` Mona Ali (no consent on file), `01200000003` Sara Ibrahim (English, asthma, consent on file).

## Browser voice page

| Method | Path | Body | Returns |
| --- | --- | --- | --- |
| GET | `/voice-web` | | The page (HTML) |
| POST | `/voice-web/turn` | multipart: `audio` (webm/ogg/mp4/wav, at most `WEB_VOICE_MAX_BYTES`) **or** `text`; optional `session_id`, `language` (`ar-EG`, `en`) | JSON, below |
| GET | `/voice-web/audio/{id}` | | The spoken reply (`audio/wav` from Piper, `audio/mpeg` from edge-tts or ElevenLabs) |

The turn response has the same fields as `POST /chat` plus:

| Field | Meaning |
| --- | --- |
| `heard` | `{text, confidence, language}` from speech recognition; `null` when the patient typed |
| `reprompt` | `true` when the speech was silent or unclear: the agents did not run and the session is unchanged. A red-flag phrase is acted on even when unclear |
| `audio` | `{url, media_type}` of the spoken reply, or `null` when synthesis is off or failed (the page then uses the browser's own voice) |
| `timings` | `stt_ms`, `agents_ms`, `tts_ms` |
| `demo_sms` | Only with `DEMO_SHOW_SMS=true` and no real SMS provider: messages this turn "sent" to the conversation's own number |

Errors: 404 unknown `session_id`; 413 recording too large; 503 speech recognition off or not installed
(the page asks the patient to type), or the assistant is unavailable. Rate-limited like `/chat`.

## WhatsApp

Off unless `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_APP_SECRET` and `WHATSAPP_VERIFY_TOKEN`
are all set (Meta WhatsApp Cloud API).

| Method | Path | Body | Returns |
| ------ | ---- | ---- | ------- |
| GET | `/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=…&hub.challenge=…` | | the challenge, as plain text |
| POST | `/whatsapp/webhook` | A Cloud API [webhook payload](https://developers.facebook.com/docs/whatsapp/cloud-api/webhooks/payload-examples) (JSON) | `{"ok": true}` |

The GET is Meta's one-time check when the callback URL is saved. A wrong verify token returns **403**.
Every POST must carry `X-Hub-Signature-256: sha256=<HMAC-SHA256 of the raw body with the app secret>`. A missing or
wrong signature returns **403**. **404** when WhatsApp is not configured, **400** for a body that is not JSON,
**413** above 1 MB. An accepted payload is answered at once and handled just after, so a voice note's
speech-to-text does not make Meta resend it. A message id that does arrive twice is handled once.

Appointment reminders (`WHATSAPP_REMINDERS=true`) need no route of their own. The opt-in after a booking is a
reply-button message with ids `remind:yes:<appointment_id>` / `remind:no:<appointment_id>`. The reminder is the
template `appointment_reminder`, whose quick-reply buttons send back `remind:confirm:<id>`, `remind:change:<id>`
and `remind:cancel:<id>`. Change answers with up to three reply buttons `remind:move:<id>:<1-3>`, one per free time; a day, time or doctor
typed (or said in a voice note) after that answers with matching times, as buttons again.
All of these arrive at this webhook and are handled without going through the conversation. Only the chat that
booked the appointment can opt in, and only the number the reminder went to can confirm, change or cancel. `GET /channels` shows
`reminders: {template, hours_before}` when they are on.

SMS reminders (`SMS_REMINDERS=true`) add no route either. On `/chat` and the other conversation channels, a booking
can be followed by `awaiting: "reminder"` (answer yes or no). An inbound SMS to `/sms/incoming` of the form
`CONFIRM <appointment_id>` (also `YES`, `OK`, `تأكيد`, `اكد`) confirms the appointment, and `CANCEL <appointment_id>`
(also `STOP`, `الغاء`) cancels it, and `CHANGE <appointment_id>` (also `MOVE`, `RESCHEDULE`, `تغيير`) lists up to
three other times (`CHANGE <appointment_id> <wish>` lists matching ones). After the list, a wish lists matching
times instead: a day (`Tuesday`, `التلات`, `tomorrow`, `بكرة`, `16/12`), a time of day (`after 5 pm`, `before 12`,
`at 10:30`, `morning`, `بعد الضهر`, `بالليل`), a doctor of that clinic (`Dr. Rania`, `دكتور هاني`), or any mix, and `1`, `2` or `3` (also `١`-`٣`) from the same number
moves the booking, unless an SMS conversation from that number is open. All of this only works from the number the reminder is for, and such a
reply does not reach the conversation. The `sms` entry of `GET /channels` shows `reminders: {hours_before, sent_by, offered_on, replies}`
when they are on.

Messages understood: text, reply-button taps, voice notes and audio (Whisper), and `/new` (start over),
`/start` and `/help` (welcome and safety note). Images, stickers and other types get a short explanation.
Delivery statuses are not acted on, except that a failed delivery is logged with its error code. Messages to
another phone number id, and group messages, are ignored.

## Telegram bot

Off unless `TELEGRAM_BOT_TOKEN` is set. Two ways to receive messages:

- **Long polling** (no public URL): `python scripts/telegram_bot.py`. No HTTP route is used.
- **Webhook**: set `PUBLIC_BASE_URL` and `TELEGRAM_WEBHOOK_SECRET`, run `python scripts/telegram_bot.py set-webhook`.

| Method | Path | Body | Returns |
| ------ | ---- | ---- | ------- |
| POST | `/telegram/webhook` | One Bot API [Update](https://core.telegram.org/bots/api#update) (JSON) | `{"ok": true}` |

Telegram sends the secret back in `X-Telegram-Bot-Api-Secret-Token`; a missing or wrong value returns **403**.
**404** when the bot or webhook mode is not configured, **400** for a body that is not JSON, **413** above 1 MB.
An accepted update is answered at once and handled just after the reply is sent, so a slow speech-to-text step
on a voice note does not make Telegram resend the update.
Once accepted the answer is always 200 (failures are logged and the patient is told), so Telegram does not resend;
an update that does arrive twice is handled once.

Messages the bot understands: text, voice notes and audio (Whisper), a shared contact, and the commands
`/start` and `/help` (welcome and safety note) and `/new` (end the session and start over). Group chats get a
request to write privately; photos and stickers get a short explanation.

## Voice + SMS (Twilio webhooks)

All take Twilio's `application/x-www-form-urlencoded` webhook body and return TwiML
(`application/xml`). Requests must carry a valid `X-Twilio-Signature` (computed with
`TWILIO_AUTH_TOKEN` over `PUBLIC_BASE_URL` + path); otherwise **403**. With no auth token
configured the webhooks are disabled, unless `ALLOW_UNSIGNED_WEBHOOKS=true` (local simulation only).

| Method | Path | Twilio fields used | Returns |
| ------ | ---- | ------------------ | ------- |
| POST | `/voice/incoming` | `CallSid`, `From` | Greeting + `<Gather input="speech" language="ar-EG">` (or `<Record>` when `VOICE_ASR=whisper`) |
| POST | `/voice/turn` | `CallSid`, `SpeechResult`, `Confidence` | Spoken replies; `<Gather>` again, or `<Hangup>` / `<Dial>` at the end |
| POST | `/voice/recording` | `CallSid`, `RecordingUrl` | Same as `/voice/turn`, after Whisper transcription |
| POST | `/voice/status` | `CallSid`, `CallStatus` | 204. `completed`/`busy`/`failed`/`no-answer`/`canceled` close the session (`end_reason=caller_hung_up`) |
| GET | `/voice/audio/{id}` | | `audio/mpeg` produced by ElevenLabs, for `<Play>` |
| POST | `/sms/incoming` | `From`, `Body`, `MessageSid` | `<Message>` replies; one conversation per phone number until it ends |

Call behaviour:

- One session per call (`call-<CallSid>`). The caller's number identifies them, so there is no phone question.
- Questions are worded for speech ("say the number", "say yes or no") and the recogniser gets hints for the expected answers.
- Silence or confidence below `VOICE_MIN_CONFIDENCE`: "sorry, say that again", at most twice, then a polite goodbye with
  the 123 / reception advice. A red-flag phrase is acted on **even at low confidence**.
- Emergency: the 123 instructions are spoken, the on-call chain is paged, and when `ONCALL_BRIDGE_NUMBER` is set the call is
  bridged there with `<Dial>`.
- If the assistant fails (e.g. the LLM is unavailable) the caller hears a safe fallback and the call ends; it never goes silent.
- After a booking on voice or chat, the Communication agent sends a confirmation SMS (≤ 2 segments; time, place and reference
  only, no clinical details). It retries once; a failure is recorded in the session, not shown to the patient. Without Twilio
  credentials SMS go to an in-memory outbox.

Simulate a call locally (no Twilio needed):

```bash
python scripts/simulate_call.py --emergency
python scripts/simulate_call.py --from 01100000002 --say "عندي سخونية وكحة من يومين" --say "أيوه موافق" --say "التاني"
```
