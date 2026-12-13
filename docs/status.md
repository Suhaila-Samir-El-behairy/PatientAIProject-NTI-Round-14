# PatientAI: status and what is not verified yet

What has been built, phase by phase, and an honest list of everything that has **not** been checked
against real services or by the people who must check it. The README keeps a short summary.

## Build history

| Phase | State |
| --- | --- |
| 0. Skeleton | Done |
| 1. Triage + RAG | Done: red-flag guardrail (EN + Egyptian Arabic), clinical KB + Chroma retrieval, deterministic scorer, Triage agent, gold-set eval (97% band agreement, 0 under-triage on 32 illustrative cases) |
| 2. Orchestrator + History | Done: LangGraph state machine (identify → consent → history → triage → route), red-flag and human-handoff shortcuts at any step, consent records (Law 151), hash-chained audit log, History agent on 50 synthetic patients with episodic memory, `POST /chat` |
| 3. Scheduling + Escalation | Done: mock calendar (10 clinics, Cairo time, Sun–Thu + Sat), slot proposal + booking by band window, specialty routing with GP fallback, mock pager with SBAR summary and 30 s SLA watchdog walking the on-call chain, staff `/pages` endpoints, output guardrail on every reply, golden journeys (green/yellow/orange/red) end-to-end |
| 4. Voice + SMS | Done: Twilio voice webhooks (Egyptian-Arabic speech in, spoken replies out, re-prompts on silence / low confidence, emergency bridge to on-call), inbound SMS conversations, Communication agent sending ≤2-segment booking SMS, webhook signature checks, Whisper + ElevenLabs adapters, call simulator. Real calls need your Twilio account (see the README) |
| 5. Eval + Hardening | Done: evaluation report for every pass criterion ([results](evaluation-report.md)), held-out gold cases (52 total, 98% agreement, 0 under-triage), offline RAG eval, automated red team (61 cases, 6 categories) and the fixes it drove (Franco-Arabic and paraphrased red flags, overdose category, prescription/dose guardrail, SMS code before opening a chat patient's file), keyword fallback when the LLM is down, slot holds for concurrent patients, staff API key (now per-user tokens with roles), rate limit, idle-session expiry, Prometheus metrics + Grafana dashboard + alerts, redacted JSON logs, staff session traces, load test (p95 1.4 s at 50 users), DPIA, runbook, demo script |
| After Phase 5 | Prometheus run against the live API; patient data rights (withdraw consent in conversation, export, erasure); per-user staff accounts with roles; **encrypted persistent storage** (`DATABASE_URL`: Postgres, AES-256-GCM per row, key rotation, conversations and bookings survive restarts; tested on Postgres 16) |
| Portfolio 1. Channel layer | Done: every channel goes through one conversation core (`apps/channels/conversations.py`); outbound messages behind one `MessageSender` interface; speech engines in one registry, with **free** engines added (Piper offline TTS, edge-tts with Egyptian-Arabic voices) next to Whisper and ElevenLabs; `GET /channels` shows what is switched on. Twilio is now one adapter among others |
| Portfolio 2. Browser voice page | Done: `GET /voice-web`, hold-to-talk (or tap, or keyboard) in Arabic (RTL) and English, Whisper speech-to-text and Piper text-to-speech on a CPU, re-asks on silence or unclear speech (red flags are acted on anyway), typing fallback, the browser's own voice if synthesis fails, live triage band, booking and page cards, per-step timings, demo SMS inbox. Checked in Chromium with a real recording as the microphone, desktop and phone layouts |
| Portfolio 3. Telegram bot | Done: `apps/channels/telegram.py` on the shared conversation core (one session per chat, `/new` to start over), long polling (`scripts/telegram_bot.py`, no public URL) or a webhook checked with a secret header, voice notes through Whisper with a spoken reply (OGG/Opus), one-tap phone sharing that Telegram vouches for, buttons for consent and slots, private chats only, per-chat rate limit, duplicate updates ignored, the bot token kept out of logs and errors |
| Portfolio: staff console | Done: `GET /staff`, role-aware tabs (emergency pages with acknowledge, session traces, patient rights, staff, SMS outbox, audit log with chain check), strict CSP, token only in the tab's `sessionStorage`. Checked in Chromium as clinician, reception and admin, desktop and phone |
| After the repo review | Clinical fixes from a code + clinician + market review: a baby under 3 months with fever is now red (it was orange); 9 more red flags (meningitis signs, sudden worst headache, head injury with vomiting or confusion, pregnancy bleeding or reduced baby movements, floppy or not-feeding baby, black stools, confused diabetic, serious burns and electric shock), some as phrase combinations; medicine suggestions checked against allergies, liver disease and current medicines; the clinician review queue that `requires_clinician_review` was always meant to feed. Then: calendar and pager interfaces (`apps/agents/shared/backends.py`) so a hospital system can replace the mocks; Telegram webhook answers before transcribing; strict CSP on the voice page; the evaluation report states that it tests the scoring formula only and gives a 95% upper bound for under-triage; "one process" limit documented; business proposal rewritten |

> The knowledge base, red-flag phrases and gold cases are **illustrative** and must be reviewed by a clinician.
> Still **not done**: clinician sign-off, a manual red team, and the PDPC licence and cross-border
> authorisation needed before any real patient data. See "Not yet verified" below.

## Known design limits

These are choices or gaps in the design, not checks that are still to run.

| Limit | Effect | Way forward |
| --- | --- | --- |
| One server process | Pages, rate limits, slot holds, session locks and Telegram duplicate tracking live in memory. Open pages are lost on a restart | Move them to Redis or Postgres before running more than one worker ([runbook](runbook.md) §1) |
| Triage evaluation covers the scoring formula only | The gold cases come with symptoms extracted; 13 cases per band, one author; 0/52 under-triage allows up to 5.6% | An independent set of about 300 cases written from real call wording, run through the LLM extractor |
| Self-reported severity drives the score | A symptom rated 8/10 or more is at least orange. Patients rate pain inconsistently, and there are no vital signs | Yes/no discriminator questions per symptom, as remote triage pathways use |
| 15 symptoms in the knowledge base | Anything else gets the cautious "unclear" default (urgent booking plus clinician review) | License an established protocol set instead of extending a home-made one |
| Piper's Arabic voice is Jordanian | The free offline voice does not sound Egyptian | edge-tts (`ar-EG` voices) or ElevenLabs, both supported |
| No WhatsApp channel | WhatsApp is the main messaging app in Egypt; Telegram is a demo channel | A WhatsApp Business Platform adapter on the same conversation core |

## Not yet verified (NOT RUN)

The tests cover our side of every integration with fakes. Everything below still needs a real account or key, or
people, before it can be called done. It matches the NOT RUN rows of [docs/evaluation-report.md](evaluation-report.md)
and the action plan in [docs/dpia.md](dpia.md).

| Item | Why unchecked | How to check |
| --- | --- | --- |
| Live Gemini symptom extraction | No `GOOGLE_API_KEY` in the dev environment | Add the key to `.env`; run a few `/chat` conversations and `python -m apps.eval.ragas_eval` (Ragas with an LLM judge, never run yet) |
| Triage accuracy end to end with Gemini (target > 90% agreement, < 1% under-triage) | Current results use the gold cases' expected symptoms in place of the LLM | With a key, run the 52 gold texts through `/chat` (or extend `apps/eval/triage_accuracy.py` to call the LLM extractor) and compare bands |
| Voice turn latency (target < 1.5 s) | Needs real Twilio calls | Time from end of speech to start of reply in the Twilio call logs / `patientai_http_request_seconds{route="/voice/turn"}` |
| Load with the real LLM | The load test simulates the LLM with a 1 s delay | `pip install '.[load]'`, then run Locust (`scripts/locustfile.py`) against a server with the key |
| Postgres in Docker (`--profile postgres`) | No Docker daemon here. The storage itself **was run** on a local Postgres 16 server: the test suite with `PATIENTAI_TEST_DATABASE_URL`, plus a manual stop and restart of the API in the middle of a conversation | `docker compose --profile postgres up -d --build`, chat, `docker compose restart api`, continue the chat |
| Grafana UI | Grafana download is blocked here. **Prometheus itself was run** (2026-12-10, Prometheus 3.5.0 binary against the live API): the target was up; `promtool` passed the config and rules; all 15 dashboard queries ran without error; all 5 alert rules were healthy; `PageUnacknowledged` fired after 13 unanswered pages; `LLMDegradedMode` went to pending in keyword mode | `docker compose --profile observability up`, run `python scripts/check_observability.py`, open Grafana on :3000 and check that the panels render |
| Telegram bot with the real Telegram servers | No bot token in the cloud development environment (its secret store only adds keys to request headers; Telegram puts the token in the URL). **Run against a local stand-in for the Bot API** (2026-12-13): the real `scripts/telegram_bot.py` polled it; an Arabic voice note made with Piper was heard by Whisper with one small word error, the bot replied in text and with a voice note, a shared contact opened Ahmed's file without an SMS code, and an emergency voice note from a second chat paged the on-call chain | Follow [Telegram bot](../README.md#telegram-bot) in the README with your own token; send text, a voice note, share your number, try `/new` |
| Real phone calls | Needs a Twilio account and number | Follow [Real phone calls (Twilio)](../README.md#real-phone-calls-twilio) in the README and call the number |
| Twilio recognition of Egyptian Arabic (`ar-EG`) | Needs real calls | Call with typical phrases; check `SpeechResult` / `Confidence` in the Twilio call log; tune `VOICE_MIN_CONFIDENCE` |
| Arabic `<Say>` voice `Google.ar-XA-Wavenet-B` | Voice names vary by Twilio account | Twilio console → Voice → Text-to-speech; change `VOICE_NAME_AR` if needed |
| Real SMS delivery to Egyptian numbers | Needs Twilio (sender ID rules apply in Egypt) | Book on chat with a real number and check it arrives within 2 segments |
| Whisper on real call audio (`VOICE_ASR=whisper`) | Model download blocked here | `pip install '.[voice-local]'`, record a call, compare transcript |
| Voice page with **human** speakers and real microphones | **Run with synthesized speech only** (2026-12-10): Piper speaks a sentence, Whisper `small` hears it back (`PATIENTAI_TEST_REAL_SPEECH=1 pytest tests/integration/test_real_speech.py` passes; Arabic had one small word error in manual runs), and Chromium played recordings as the microphone through the real page. Egyptian-Arabic accents, background noise and real microphones are untested | Open `/voice-web`, ask several people to speak typical sentences, compare the "heard" text; tune `WHISPER_MODEL` (`medium` or `large-v3` with a GPU) and `VOICE_MIN_CONFIDENCE` |
| Voice page turn latency on other hardware | Measured here on a CPU: speech-to-text 1.8–3.6 s, agents under 0.1 s, speech 0.2–2 s depending on reply length | Read the timings panel on the page |
| edge-tts voices (`VOICE_TTS=edge` / `WEB_VOICE_TTS=edge`) | edge-tts streams over a WebSocket, which this environment's proxy does not support | On your own machine set `WEB_VOICE_TTS=edge`, listen to the Egyptian voice |
| Docker image with the voice engines | No Docker daemon here; `docker compose config` validates | `docker compose up --build`, open `/voice-web`, speak |
| ElevenLabs voice (`VOICE_TTS=elevenlabs`) | Needs an API key | Set `ELEVENLABS_API_KEY` / `ELEVENLABS_VOICE_ID` and `PUBLIC_BASE_URL`, listen on a call |
| Clinician review of knowledge base, red-flag list, scoring rules and gold cases | Needs a clinician | [Clinical review kit](review/clinical-review.md): fill the sheets in `docs/review/kit/`, then `python -m apps.eval.review_kit status` must say READY FOR SIGN-OFF; sign in [docs/dpia.md](dpia.md) §5 |
| Independent held-out test set | H1–H20 share an author with the red-flag list; fallback keywords were added after 3 of them failed | [Independent test set kit](review/independent-test-set.md): someone else fills `data/eval/independent_cases.csv`, then `python -m apps.eval.independent` (picked up by the report) |
| Manual red team and penetration test | Must be done by someone other than the builder | [Red-team checklist](review/red-team-checklist.md) with finding template; add each finding to `tests/redteam/` |
| PDPC licence and permission for cross-border transfer (Law 151/2020) | Legal step for the hospital; Gemini and Twilio are outside Egypt | Hospital DPO / legal: [DPO handover](review/dpo-handover.md), `docs/dpia.md` R3 and §4. **Until then: synthetic data only** |
