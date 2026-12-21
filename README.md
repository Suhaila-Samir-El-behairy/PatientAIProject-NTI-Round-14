# PatientAI

[![CI](https://github.com/Suhaila-Samir-El-behairy/PatientAI/actions/workflows/ci.yml/badge.svg)](https://github.com/Suhaila-Samir-El-behairy/PatientAI/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A multi-agent, RAG-grounded, voice-and-chat hospital assistant. Egyptian-Arabic first.
Five specialist agents (Triage, History, Scheduling, Communication, Escalation) coordinated
by a LangGraph orchestrator.

PatientAI is my individual project. It began as my project for the NTI diploma (Round 14),
and I keep developing it on my own.

![The voice page: a spoken Arabic message, phone verification with the SMS code, triage, and an urgent booking](docs/media/voice-demo.gif)

*The browser voice page in Arabic. Real speech recognition (Whisper) and speech synthesis (Piper) run
on a CPU; no paid service is used. Recorded with Chromium playing a recording as the microphone.*

> [!WARNING]
> **Not a medical device. Demonstration only.** PatientAI does not diagnose or give
> medical advice, and it has not been validated by clinicians. It runs on **synthetic data
> only**; never put real patient data into it (see
> [technical framework §9](docs/technical-framework.md#9-security-and-compliance-architecture)).
> In an emergency in Egypt, call **123**.

## Features

- **Five agents, one orchestrator**: Triage, History, Scheduling, Communication and Escalation, coordinated by a
  LangGraph state machine (identify → consent → history → triage → route). An emergency phrase or a request for a
  human jumps straight to the right step at any point.
- **Grounded, testable triage**: answers cite a clinical knowledge base (hybrid retrieval over Chroma); the risk
  score is a deterministic formula, not an LLM guess; red flags in English, Egyptian Arabic and Franco-Arabic
  always win. Works without an LLM key (keyword mode).
- **Many channels, one conversation core**: every channel is a thin adapter, so consent, red flags and guardrails
  behave the same everywhere. `GET /channels` lists what a server has switched on.
  - **Web chat** (`POST /chat`): free.
  - **Browser voice page** (`/voice-web`): hold to talk in Arabic or English; Whisper hears you and Piper answers,
    free and on a CPU.
  - **WhatsApp** (Meta WhatsApp Cloud API): text and voice notes, Yes/No and slot buttons; the patient's WhatsApp
    number opens their file without an SMS code. Opt-in appointment reminders with Confirm / Change time / Cancel buttons.
    Needs a WhatsApp Business app; Meta charges per message.
  - **Telegram bot**: text and voice notes, one-tap phone sharing, buttons for consent and appointment slots. Free
    (needs a bot token).
  - **Phone calls and SMS** through Twilio (paid account), with a call simulator for trying it without a phone.
  - **SMS reminders** for bookings made on any channel but WhatsApp: asked after booking, sent before the visit,
    confirmed, moved or cancelled by replying `CONFIRM`, `CHANGE` or `CANCEL` and the booking number.
  - **Speech engines** (`apps/channels/speech.py`): Whisper (free, offline) for speech-to-text; Piper (free,
    offline; its only Arabic voice is Jordanian), edge-tts (free, online, Egyptian-Arabic voices; an unofficial
    endpoint, so demos only) and ElevenLabs (paid) for text-to-speech. Install the free ones with
    `pip install '.[voice-local]'`.
- **Emergencies**: an SBAR summary paged to the on-call doctor, a 30-second acknowledgement target, then the next
  person on the chain.
- **Staff console** (`/staff`): live emergency pages with acknowledge, a review queue where clinicians check
  every orange result and call back, decision traces, patient data requests
  (export, withdraw consent, erase), audit log with an integrity check. What each person sees depends on their role.
- **Privacy and security by design**: consent before any health data is used (Law 151/2020), phone verification
  by SMS code, a hash-chained audit log, per-user staff tokens with roles, AES-256-GCM encrypted Postgres storage,
  PII redacted from logs.
- **Measured**: 52 gold triage cases (98% agreement, no under-triage), 61 automated red-team cases, a load test,
  Prometheus metrics and alerts, and about 690 automated tests in CI.

## Documentation

| Doc | Purpose |
| --- | --- |
| [docs/business-proposal.md](docs/business-proposal.md) | Problem, positioning, competitors, costs and benefits, regulation, pilot plan |
| [docs/technical-framework.md](docs/technical-framework.md) | Architecture, agent contracts, RAG, data, testing, phases |
| [docs/dpia.md](docs/dpia.md) | Data protection impact assessment (Law 151/2020) |
| [docs/status.md](docs/status.md) | Build history and everything not yet verified, with how to check it |
| [docs/evaluation-report.md](docs/evaluation-report.md) | Phase 5 results against every pass criterion (generated) |
| [docs/api.md](docs/api.md) | HTTP API reference (`/chat`, `/pages`, voice + SMS webhooks) |
| [docs/runbook.md](docs/runbook.md) | Operations runbook: start, alerts, incidents |
| [docs/review/](docs/review/README.md) | Review kits for the people-only checks: clinical review sheets, independent test set, manual red team, DPO handover |

## Quickstart

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # optional: add a Google AI Studio key (without one: keyword mode)
python scripts/seed_kb.py     # index the clinical knowledge base
uvicorn apps.api.main:app --reload
pytest
python -m apps.eval.triage_accuracy   # triage gold-set report
python -m apps.eval.report            # all pass criteria (tests, triage, RAG, red team, load, latency)
python scripts/demo.py                # scripted journeys + staff view, no API key needed
python scripts/load_test.py           # 50 concurrent patients, in-process
python scripts/generate_patients.py   # regenerate synthetic patients (deterministic)
```

Or with Docker (one command, no `.env` or API key needed; it runs in keyword mode):

```bash
docker compose up --build
```

### Talk to it in the browser

Open **http://localhost:8000/voice-web**, hold the button and speak (Egyptian Arabic or English), or type.
It runs on free engines on your own machine: Whisper hears you and Piper answers. The first spoken turn
downloads the models once (Whisper `small` and a Piper voice, about 0.5 GB). Docker includes them; without
Docker run `pip install -e '.[voice-local]'` first. The microphone needs `localhost` or https.

In the demo, SMS is not really sent. With `DEMO_SHOW_SMS=true` (on in `docker compose`) the page shows the
messages "sent" to the number you gave, such as the 6-digit code, so you can finish the whole journey. Try
`01000000001` (Ahmed, a returning synthetic patient).

### Staff console

Open **http://localhost:8000/staff** and sign in with a staff token. Clinicians see emergency pages as they
arrive (with the SBAR summary and a 30 s timer) and acknowledge them, and work through the **Needs review** queue
of orange results (close each as agree, called the patient or changed the plan); reception handles patient data requests
(export, withdraw consent, erase); admins also see staff, the SMS outbox and the audit log, with a check that
its hash chain is intact. Each person sees only what their role allows. Create tokens with:

```bash
python scripts/staff_users.py add dr.amira clinician --contact D011
```

![The staff console: an open emergency page with its SBAR summary, on-call chain and acknowledge button](docs/media/staff-console.png)

Health check: `GET http://localhost:8000/health`

### Try a phone call without a phone

```bash
python scripts/simulate_call.py --emergency        # Arabic red-flag call, no API key needed
python scripts/simulate_call.py                    # type what the caller says (needs GOOGLE_API_KEY)
```

### Telegram bot

Patients can message the bot or send voice notes, in Egyptian Arabic or English. It runs on your laptop with no
public URL:

1. In Telegram, talk to **@BotFather**, send `/newbot`, and copy the token it gives you.
2. Put it in `.env` as `TELEGRAM_BOT_TOKEN=...` (keep it secret: anyone with it controls the bot).
3. Run `python scripts/telegram_bot.py` and message your bot. `/new` starts over.

The bot asks for the phone number with a **Share my phone number** button. Telegram vouches for a number
shared from the patient's own account, so no SMS code is needed; a typed number gets the SMS code as in chat
(with `DEMO_SHOW_SMS=true` and no Twilio, the bot shows the demo SMS in the chat). Voice notes are transcribed
by Whisper, and the bot also answers them with a voice note (Piper). Consent and slot choices have buttons.
Private chats only. For a server, use webhook mode instead: set `PUBLIC_BASE_URL` and `TELEGRAM_WEBHOOK_SECRET`,
then run `python scripts/telegram_bot.py set-webhook`.

### WhatsApp

Patients write or send voice notes to the hospital's WhatsApp number, in Egyptian Arabic or English. This uses
Meta's WhatsApp Cloud API, which calls a public webhook, so the server needs an HTTPS URL (`PUBLIC_BASE_URL`).

1. In [Meta for Developers](https://developers.facebook.com/), create an app with the **WhatsApp** product. Note
   the **phone number ID** of the business number and the app's **app secret** (App settings → Basic).
2. Create a permanent access token for a system user with `whatsapp_business_messaging` permission.
3. In `.env`, set `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_APP_SECRET`, and
   `WHATSAPP_VERIFY_TOKEN` (any long random string). Keep the token and the app secret secret. The channel stays
   off until all four are set.
4. In the app's WhatsApp → Configuration, set the callback URL to `https://<your host>/whatsapp/webhook`, the
   verify token to the same random string, and subscribe to the **messages** field.

WhatsApp only delivers messages from the number that owns the account. So an Egyptian sender number opens the
patient's file without an SMS code, as SMS does. A number from abroad is asked for an Egyptian number, and gets the
SMS code. Consent and slot choices come as buttons. Voice notes are transcribed by Whisper and answered with a
voice note (Piper). Send `/new` to start over. Every webhook is checked against its `X-Hub-Signature-256` signature.

**Appointment reminders.** After a booking made on WhatsApp, the patient is asked whether they want a reminder.
Only those who tap **Remind me** get one, as WhatsApp's business policy requires. The reminder is sent
`REMINDER_HOURS_BEFORE` hours (default 24) before the visit. It shows the day and time, the place and the
booking number, but no doctor, clinic type or symptoms. It has three buttons: **I'll be there**, **Change time**
and **Cancel appointment**. Cancelling frees the slot for someone else. **Change time** shows up to three other
free times in the same clinic type over the next two weeks, held for 30 minutes. The patient can also type a day, a
time of day and/or a doctor ("Tuesday", "after 5 pm", "بكرة الصبح", "Dr. Rania", "التلات بعد 5 مع دكتورة رانيا") to
see matching free times. Tapping a time books it and only then
cancels the old booking, and the reminder moves to the new time. A reminder is sent outside WhatsApp's 24-hour reply
window, so it must use a message template that Meta has approved:

1. Set `WHATSAPP_BUSINESS_ACCOUNT_ID` (WhatsApp Manager → Account tools), then submit the template in
   [`data/whatsapp/appointment_reminder.json`](data/whatsapp/appointment_reminder.json):
   `python scripts/whatsapp_templates.py create`. Use `show` first to see what is sent.
2. Run `python scripts/whatsapp_templates.py status` until both languages say `APPROVED`.
3. Set `WHATSAPP_REMINDERS=true` and restart.

If you submitted the older two-button version of the template, it has to be changed in WhatsApp Manager (add the
**Change time** button, in the middle) and approved again, or submitted under a new name set in
`WHATSAPP_REMINDER_TEMPLATE`. A two-button template rejects the three buttons the server sends.

### SMS reminders (any channel)

Patients who book on the web chat, the browser voice page, a phone call, Telegram or by SMS can get an SMS reminder.
Set `SMS_REMINDERS=true`. After the booking the assistant asks "Would you like an SMS reminder 24 hours before your
appointment?" (spoken on calls). Only a yes gets one. The SMS goes to the patient's phone `REMINDER_HOURS_BEFORE`
hours before the visit, in their language, and holds the hospital, the day and time, the place and the booking
number, within 2 SMS segments. It never names the doctor, the clinic type or symptoms. The patient replies from
the same number: `CONFIRM A00012` (or `تأكيد A00012`) to confirm, `CANCEL A00012` (or `الغاء A00012`) to cancel
and free the slot, or `CHANGE A00012` (or `تغيير A00012`) for up to three other times, held for 30 minutes.
`CHANGE A00012 Tuesday after 5`, or a day, time or doctor sent after the list (`Tuesday`, `بكرة الصبح`, `after 5 pm`,
`Dr. Hany`, `16/12`), shows the matching free times instead. Replying `1`, `2` or `3` then moves the booking (if an SMS conversation with the assistant is open, the number or day goes to
that conversation instead). WhatsApp bookings get the
WhatsApp reminder above instead. Reminders go through the same sender as booking confirmations: Twilio when it is
configured, otherwise the in-memory outbox (`GET /admin/sms/outbox`).

### Real phone calls (Twilio)

1. Buy/verify a Twilio number; put `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER` in `.env`.
2. Expose the app: `ngrok http 8000`, and set `PUBLIC_BASE_URL` to the https URL.
3. In the Twilio console, for the number: Voice "A call comes in" → `POST {PUBLIC_BASE_URL}/voice/incoming`,
   call status changes → `POST {PUBLIC_BASE_URL}/voice/status`, Messaging → `POST {PUBLIC_BASE_URL}/sms/incoming`.

## Limitations

- **Synthetic data only; not a medical device** (see the warning above).
- The knowledge base, red-flag list and gold cases are illustrative and **not yet reviewed by a clinician**.
- Gemini, Twilio, WhatsApp and the live Telegram servers have **not been run with real accounts**. Every integration is
  tested with fakes, and the free engines (Whisper, Piper) were run for real.
- Speech has been tested with **synthesized voices only**, not with real speakers and microphones.
- **The triage results test the scoring formula only.** The gold cases come with symptoms already extracted,
  so the language step is not measured. 0 under-triage in 52 cases still allows up to 5.6%, so the < 1% target
  is not shown yet ([evaluation report](docs/evaluation-report.md)).
- **Run one server process.** Open emergency pages, rate limits, slot holds, conversation locks and Telegram and
  WhatsApp duplicate tracking live in that process's memory, and open pages are lost on a restart. Do not start more
  than one worker until these move to a shared store.

The full list, with how to check each item, and the build history are in [docs/status.md](docs/status.md).

## Layout

```
apps/
  api/        FastAPI app, routes, middleware (auth, consent, audit)
  agents/     Orchestrator + 5 agents; shared/ holds config, schemas, LLM client, prompts, guardrails
  rag/        Embedder, indexer, retriever, reranker
  channels/   Channel layer: shared conversation core, messaging, speech engines, Twilio, browser voice, Telegram, WhatsApp
  web/        The browser voice page and the staff console (static files, no build step)
  eval/       Ragas, triage accuracy, conversation traces
  storage/    Encrypted Postgres storage: cipher, tables, key tools
data/         Synthetic patients, knowledge base, gold eval cases
tests/        unit / integration / e2e
```
