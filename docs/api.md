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
| `current_step` | string          | State-machine step (`identify`, `consent`, `triage`, `end`, `refuse`, …) |
| `awaiting`     | string \| null  | What the assistant is waiting for: `phone`, `consent`, `triage` |
| `end_session`  | bool            | `true` when the conversation is finished                    |
| `band`         | string \| null  | Triage band once assessed                                   |
| `next_action`  | string \| null  | Triage next action once assessed                            |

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
# -> triage result, "band": "yellow", "end_session": true
```

Demo patients (synthetic): `01000000001` Ahmed Hassan (69, hypertension + diabetes, consent on file),
`01100000002` Mona Ali (no consent on file), `01200000003` Sara Ibrahim (English, asthma, consent on file).
