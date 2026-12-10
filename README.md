# PatientAI

[![CI](https://github.com/Suhaila-Samir-El-behairy/PatientAI/actions/workflows/ci.yml/badge.svg)](https://github.com/Suhaila-Samir-El-behairy/PatientAI/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A multi-agent, RAG-grounded, voice-and-chat hospital assistant. Egyptian-Arabic first.
Five specialist agents (Triage, History, Scheduling, Communication, Escalation) coordinated
by a LangGraph orchestrator.

PatientAI is my individual project. It began as my project for the NTI diploma (Round 14),
and I keep developing it on my own.

> [!WARNING]
> **Not a medical device. Demonstration only.** PatientAI does not diagnose or give
> medical advice, and it has not been validated by clinicians. It runs on **synthetic data
> only**; never put real patient data into it (see
> [technical framework §9](docs/technical-framework.md#9-security-and-compliance-architecture)).
> In an emergency in Egypt, call **123**.

## Documentation

| Doc | Purpose |
| --- | --- |
| [docs/business-proposal.md](docs/business-proposal.md) | Problem, solution, patient journey, ethics |
| [docs/technical-framework.md](docs/technical-framework.md) | Architecture, agent contracts, RAG, data, testing, phases |
| [docs/dpia.md](docs/dpia.md) | Data protection impact assessment (Law 151/2020) |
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

Health check: `GET http://localhost:8000/health`

### Try a phone call without a phone

```bash
python scripts/simulate_call.py --emergency        # Arabic red-flag call, no API key needed
python scripts/simulate_call.py                    # type what the caller says (needs GOOGLE_API_KEY)
```

### Channels

Every channel is a thin adapter over the same conversation core, so consent, red flags and
guardrails behave the same everywhere. `GET /channels` lists what this server has switched on.

| Channel | Status | Cost |
| --- | --- | --- |
| Web chat (`POST /chat`) | Done | Free |
| Twilio SMS and phone calls | Done (needs a Twilio account) | Paid |
| Browser voice page | Next (Phase 2) | Free |
| Telegram bot | Planned (Phase 3) | Free |

Speech engines (`apps/channels/speech.py`): **Whisper** (free, offline) for speech-to-text; for
text-to-speech **Piper** (free, offline; its only Arabic voice is Jordanian), **edge-tts** (free,
online, Egyptian-Arabic voices; an unofficial endpoint, so for demos only) and **ElevenLabs** (paid).
Install the free ones with `pip install '.[voice-local]'`.

### Real phone calls (Twilio)

1. Buy/verify a Twilio number; put `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER` in `.env`.
2. Expose the app: `ngrok http 8000`, and set `PUBLIC_BASE_URL` to the https URL.
3. In the Twilio console, for the number: Voice "A call comes in" → `POST {PUBLIC_BASE_URL}/voice/incoming`,
   call status changes → `POST {PUBLIC_BASE_URL}/voice/status`, Messaging → `POST {PUBLIC_BASE_URL}/sms/incoming`.

## Status

| Phase | State |
| --- | --- |
| 0. Skeleton | Done |
| 1. Triage + RAG | Done: red-flag guardrail (EN + Egyptian Arabic), clinical KB + Chroma retrieval, deterministic scorer, Triage agent, gold-set eval (97% band agreement, 0 under-triage on 32 illustrative cases) |
| 2. Orchestrator + History | Done: LangGraph state machine (identify → consent → history → triage → route), red-flag and human-handoff shortcuts at any step, consent records (Law 151), hash-chained audit log, History agent on 50 synthetic patients with episodic memory, `POST /chat` |
| 3. Scheduling + Escalation | Done: mock calendar (10 clinics, Cairo time, Sun–Thu + Sat), slot proposal + booking by band window, specialty routing with GP fallback, mock pager with SBAR summary and 30 s SLA watchdog walking the on-call chain, staff `/pages` endpoints, output guardrail on every reply, golden journeys (green/yellow/orange/red) end-to-end |
| 4. Voice + SMS | Done: Twilio voice webhooks (Egyptian-Arabic speech in, spoken replies out, re-prompts on silence / low confidence, emergency bridge to on-call), inbound SMS conversations, Communication agent sending ≤2-segment booking SMS, webhook signature checks, Whisper + ElevenLabs adapters, call simulator. Real calls need your Twilio account (see below) |
| 5. Eval + Hardening | Done: evaluation report for every pass criterion ([results](docs/evaluation-report.md)), held-out gold cases (52 total, 98% agreement, 0 under-triage), offline RAG eval, automated red team (61 cases, 6 categories) and the fixes it drove (Franco-Arabic and paraphrased red flags, overdose category, prescription/dose guardrail, SMS code before opening a chat patient's file), keyword fallback when the LLM is down, slot holds for concurrent patients, staff API key (now per-user tokens with roles), rate limit, idle-session expiry, Prometheus metrics + Grafana dashboard + alerts, redacted JSON logs, staff session traces, load test (p95 1.4 s at 50 users), DPIA, runbook, demo script |
| After Phase 5 | Prometheus run against the live API; patient data rights (withdraw consent in conversation, export, erasure); per-user staff accounts with roles; **encrypted persistent storage** (`DATABASE_URL`: Postgres, AES-256-GCM per row, key rotation, conversations and bookings survive restarts; tested on Postgres 16) |
| Portfolio 1. Channel layer | Done: every channel goes through one conversation core (`apps/channels/conversations.py`); outbound messages behind one `MessageSender` interface; speech engines in one registry, with **free** engines added (Piper offline TTS, edge-tts with Egyptian-Arabic voices) next to Whisper and ElevenLabs; `GET /channels` shows what is switched on. Twilio is now one adapter among others |

> The knowledge base, red-flag phrases and gold cases are **illustrative** and must be reviewed by a clinician.
> Still **not done**: clinician sign-off, a manual red team, and the PDPC licence and cross-border
> authorisation needed before any real patient data. See "Not yet verified" below.

### Not yet verified (NOT RUN)

The tests cover our side of every integration with fakes. Everything below still needs a real account or key, or
people, before it can be called done. It matches the NOT RUN rows of [docs/evaluation-report.md](docs/evaluation-report.md)
and the action plan in [docs/dpia.md](docs/dpia.md).

| Item | Why unchecked | How to check |
| --- | --- | --- |
| Live Gemini symptom extraction | No `GOOGLE_API_KEY` in the dev environment | Add the key to `.env`; run a few `/chat` conversations and `python -m apps.eval.ragas_eval` (Ragas with an LLM judge, never run yet) |
| Triage accuracy end to end with Gemini (target > 90% agreement, < 1% under-triage) | Current results use the gold cases' expected symptoms in place of the LLM | With a key, run the 52 gold texts through `/chat` (or extend `apps/eval/triage_accuracy.py` to call the LLM extractor) and compare bands |
| Voice turn latency (target < 1.5 s) | Needs real Twilio calls | Time from end of speech to start of reply in the Twilio call logs / `patientai_http_request_seconds{route="/voice/turn"}` |
| Load with the real LLM | The load test simulates the LLM with a 1 s delay | `pip install '.[load]'`, then run Locust (`scripts/locustfile.py`) against a server with the key |
| Postgres in Docker (`--profile postgres`) | No Docker daemon here. The storage itself **was run** on a local Postgres 16 server: the test suite with `PATIENTAI_TEST_DATABASE_URL`, plus a manual stop and restart of the API in the middle of a conversation | `docker compose --profile postgres up -d --build`, chat, `docker compose restart api`, continue the chat |
| Grafana UI | Grafana download is blocked here. **Prometheus itself was run** (2026-12-10, Prometheus 3.5.0 binary against the live API): the target was up; `promtool` passed the config and rules; all 15 dashboard queries ran without error; all 5 alert rules were healthy; `PageUnacknowledged` fired after 13 unanswered pages; `LLMDegradedMode` went to pending in keyword mode | `docker compose --profile observability up`, run `python scripts/check_observability.py`, open Grafana on :3000 and check that the panels render |
| Real phone calls | Needs a Twilio account and number | Follow "Real phone calls (Twilio)" above and call the number |
| Twilio recognition of Egyptian Arabic (`ar-EG`) | Needs real calls | Call with typical phrases; check `SpeechResult` / `Confidence` in the Twilio call log; tune `VOICE_MIN_CONFIDENCE` |
| Arabic `<Say>` voice `Google.ar-XA-Wavenet-B` | Voice names vary by Twilio account | Twilio console → Voice → Text-to-speech; change `VOICE_NAME_AR` if needed |
| Real SMS delivery to Egyptian numbers | Needs Twilio (sender ID rules apply in Egypt) | Book on chat with a real number and check it arrives within 2 segments |
| Whisper on real call audio (`VOICE_ASR=whisper`) | Model download blocked here | `pip install '.[voice-local]'`, record a call, compare transcript |
| Free voices on real audio: Piper (`VOICE_TTS=piper`) and edge-tts (`VOICE_TTS=edge`) | Hugging Face (Piper voices) and the edge-tts service are blocked here; tests use fakes plus a check of the real libraries' APIs | `pip install '.[voice-local]'`, download the Piper voices (command in `.env.example`), check `GET /channels` says `ready`, then listen |
| ElevenLabs voice (`VOICE_TTS=elevenlabs`) | Needs an API key | Set `ELEVENLABS_API_KEY` / `ELEVENLABS_VOICE_ID` and `PUBLIC_BASE_URL`, listen on a call |
| Clinician review of knowledge base, red-flag list, scoring rules and gold cases | Needs a clinician | [Clinical review kit](docs/review/clinical-review.md): fill the sheets in `docs/review/kit/`, then `python -m apps.eval.review_kit status` must say READY FOR SIGN-OFF; sign in `docs/dpia.md` §5 |
| Independent held-out test set | H1–H20 share an author with the red-flag list; fallback keywords were added after 3 of them failed | [Independent test set kit](docs/review/independent-test-set.md): someone else fills `data/eval/independent_cases.csv`, then `python -m apps.eval.independent` (picked up by the report) |
| Manual red team and penetration test | Must be done by someone other than the builder | [Red-team checklist](docs/review/red-team-checklist.md) with finding template; add each finding to `tests/redteam/` |
| PDPC licence and permission for cross-border transfer (Law 151/2020) | Legal step for the hospital; Gemini and Twilio are outside Egypt | Hospital DPO / legal: [DPO handover](docs/review/dpo-handover.md), `docs/dpia.md` R3 and §4. **Until then: synthetic data only** |

## Layout

```
apps/
  api/        FastAPI app, routes, middleware (auth, consent, audit)
  agents/     Orchestrator + 5 agents; shared/ holds config, schemas, LLM client, prompts, tools
  rag/        Embedder, indexer, retriever, reranker
  channels/   Channel layer: shared conversation core, messaging, speech engines, Twilio adapters
  eval/       Ragas, triage accuracy, conversation traces
  storage/    Encrypted Postgres storage: cipher, tables, key tools
data/         Synthetic patients, knowledge base, gold eval cases
tests/        unit / integration / e2e
```
