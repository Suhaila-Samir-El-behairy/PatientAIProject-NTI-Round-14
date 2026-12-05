# Patient AI Assistant

A multi-agent, RAG-grounded, voice-and-chat hospital assistant (NTI diploma project, Round 14).
Egyptian-Arabic first. Five specialist agents (Triage, History, Scheduling, Communication,
Escalation) coordinated by a LangGraph orchestrator.

> **Pilot uses synthetic data only.** No real patient data is processed (see
> [technical framework §9](docs/technical-framework.md#9-security-and-compliance-architecture)).

## Documentation

| Doc | Purpose |
| --- | --- |
| [docs/business-proposal.md](docs/business-proposal.md) | Problem, solution, patient journey, ethics |
| [docs/technical-framework.md](docs/technical-framework.md) | Architecture, agent contracts, RAG, data, testing, phases |
| [docs/dpia.md](docs/dpia.md) | Data protection impact assessment (to do) |
| [docs/api.md](docs/api.md) | HTTP API reference (to do) |
| [docs/runbook.md](docs/runbook.md) | Operations runbook (to do) |

## Quickstart

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # then add your Google AI Studio key
uvicorn apps.api.main:app --reload
pytest
```

Or with Docker:

```bash
docker compose up --build
```

Health check: `GET http://localhost:8000/health`

## Layout

```
apps/
  api/        FastAPI app, routes, middleware (auth, consent, audit)
  agents/     Orchestrator + 5 agents; shared/ holds config, schemas, LLM client, prompts, tools
  rag/        Embedder, indexer, retriever, reranker
  channels/   Twilio voice/SMS, ASR/TTS
  eval/       Ragas, triage accuracy, conversation traces
data/         Synthetic patients, knowledge base, gold eval cases
tests/        unit / integration / e2e
```
