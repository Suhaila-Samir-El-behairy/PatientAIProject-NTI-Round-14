# API Reference

Base URL (dev): `http://localhost:8000`. Interactive docs: `/docs` (Swagger) and `/redoc`.

> Pilot status: no authentication yet (phone OTP and staff SSO are planned, see
> [technical framework §9](technical-framework.md#9-security-and-compliance-architecture)).
> Run on synthetic data only.

## `GET /health`

```json
{"status": "ok"}
```

## `POST /chat`

One patient turn in the web chat. The first call starts a session; send the
returned `session_id` with every following message.

**Request**

| Field        | Type   | Required | Notes                                                  |
| ------------ | ------ | -------- | ------------------------------------------------------ |
| `text`       | string | yes      | 1–2000 characters, Arabic or English                   |
| `session_id` | string | no       | Omit to start a new session                            |
| `phone`      | string | no       | Known number (e.g. logged-in user); skips the phone question. Egyptian mobile, `01…`, `+20…` or `0020…` |
| `language`   | `ar-EG` \| `ar-MSA` \| `en` | no | Default: detected from the first message |

**Response**

| Field          | Type            | Notes                                                       |
| -------------- | --------------- | ----------------------------------------------------------- |
| `session_id`   | string          |                                                             |
| `replies`      | list[string]    | Assistant messages for this turn, in order                  |
| `current_step` | string          | State-machine step (`identify`, `consent`, `triage`, `schedule`, `end`, `refuse`, …) |
| `awaiting`     | string \| null  | What the assistant is waiting for: `phone`, `consent`, `triage`, `slot` |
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
| 503    | The LLM is unavailable (e.g. `GOOGLE_API_KEY` not set). The turn is not saved; retry the same message. Emergencies never need the LLM and still work. |

**Example**

```bash
curl -s localhost:8000/chat -H 'content-type: application/json' \
  -d '{"text": "عندي سخونية وكحة من يومين"}'
# -> {"session_id": "…", "replies": ["عشان أوصل لملفك، ممكن رقم موبايلك؟"], "awaiting": "phone", …}

curl -s localhost:8000/chat -H 'content-type: application/json' \
  -d '{"session_id": "…", "text": "01100000002"}'
# -> greeting + consent question, "awaiting": "consent"

curl -s localhost:8000/chat -H 'content-type: application/json' \
  -d '{"session_id": "…", "text": "ايوه"}'
# -> triage result + 3 appointment options, "band": "yellow", "awaiting": "slot"

curl -s localhost:8000/chat -H 'content-type: application/json' \
  -d '{"session_id": "…", "text": "٢"}'
# -> booking confirmation, "appointment": {...}, "end_session": true
```

## Staff: pager (`/pages`)

Pilot only, **no authentication yet**.

| Method | Path                     | Purpose                                                   |
| ------ | ------------------------ | --------------------------------------------------------- |
| GET    | `/pages?status=open`     | List pages (`open`, `acknowledged`, `unacknowledged`, `queued`) with SBAR summary and attempts |
| GET    | `/pages/{page_id}`       | One page                                                   |
| POST   | `/pages/{page_id}/ack`   | Body `{"contact_id": "D011"}`. Only contacts on that page's chain (403 otherwise) |

If nobody acknowledges within `EMERGENCY_SLA_SECONDS` (30), the next contact is paged:
emergency `D011 → D012 → N001` (charge nurse), urgent review `D003 → D002 → N001`.
For demos, set `MOCK_PAGER_AUTO_ACK_SECONDS=8` so the first contact "acknowledges" by itself.

Demo patients (synthetic): `01000000001` Ahmed Hassan (69, hypertension + diabetes, consent on file),
`01100000002` Mona Ali (no consent on file), `01200000003` Sara Ibrahim (English, asthma, consent on file).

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
