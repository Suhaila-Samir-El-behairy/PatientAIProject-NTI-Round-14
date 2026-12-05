"""In-process load test (docs section 12 "Performance": p95 < 3 s at 50 concurrent users).

N simulated patients chat at the same time, each a 3-turn journey on POST /chat:
symptoms -> consent -> pick a slot. The LLM is replaced by the keyword
extractor plus a fixed delay (``--llm-latency``, default 1.0 s, about a Gemini
Flash structured-output call), because the dev environment has no API key and a
load test should not spend quota. Everything else is the real app over ASGI.

    python scripts/load_test.py                      # 50 users, 1.0 s simulated LLM
    python scripts/load_test.py --users 100 --llm-latency 1.5
    python scripts/load_test.py --json               # machine-readable (used by apps.eval.report)

Against a running server with the real LLM use Locust: scripts/locustfile.py.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))] if s else 0.0


async def run(users: int, llm_latency: float) -> dict:
    os.environ.setdefault("LOG_LEVEL", "WARNING")
    import httpx

    from apps.agents.keyword_extractor import KeywordSymptomExtractor
    from apps.agents.shared.config import get_settings
    from apps.api import deps
    from apps.api.main import app

    s = get_settings()
    s.rate_limit_per_minute = 0              # one client IP for all simulated users
    s.chat_phone_verification = False        # the SMS code step needs a phone; measured separately

    class SlowLLM:                            # simulated LLM round-trip
        def __init__(self):
            self.inner = KeywordSymptomExtractor()

        async def __call__(self, messages):
            await asyncio.sleep(llm_latency)
            return await self.inner(messages)

    from apps.agents.triage import TriageAgent
    from apps.rag.embedder import get_embedder
    from apps.rag.indexer import build_index, get_client
    from apps.rag.retriever import ProtocolRetriever
    emb = get_embedder()
    triage = TriageAgent(ProtocolRetriever(build_index(get_client(ephemeral=True), emb), emb), SlowLLM())
    services = deps.build_services(triage=triage)
    app.dependency_overrides[deps.get_orchestrator] = lambda: services.orchestrator
    app.dependency_overrides[deps.get_session_store] = lambda: services.store

    complaints = ["عندي سخونية وكحة من يومين", "I have had a sore throat for 3 days",
                  "ضهري بيوجعني من أسبوع", "burning when I pee since yesterday", "مغص جامد من الصبح"]
    latencies: dict[str, list[float]] = {"symptoms": [], "consent": [], "slot": []}
    errors: list[str] = []
    outcomes: dict[str, int] = {}

    async def patient(i: int, client: httpx.AsyncClient) -> None:
        sid = None
        for step, text in (("symptoms", complaints[i % len(complaints)]), ("consent", "ايوه"), ("slot", "1")):
            body = {"text": text} | ({"session_id": sid} if sid else {"phone": f"0150{i:07d}"})
            t0 = time.perf_counter()
            r = await client.post("/chat", json=body)
            latencies[step].append(time.perf_counter() - t0)
            if r.status_code != 200:
                errors.append(f"user {i} {step}: HTTP {r.status_code}")
                return
            data = r.json()
            sid = data["session_id"]
            if data["end_session"]:
                key = "booked" if data["appointment"] else (data["next_action"] or "ended")
                outcomes[key] = outcomes.get(key, 0) + 1
                return
        outcomes["still_open"] = outcomes.get("still_open", 0) + 1

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://load", timeout=60) as client:
        t0 = time.perf_counter()
        await asyncio.gather(*(patient(i, client) for i in range(users)))
        wall = time.perf_counter() - t0
    app.dependency_overrides.clear()

    all_turns = [x for v in latencies.values() for x in v]
    return {
        "users": users, "llm_latency_s": llm_latency, "turns": len(all_turns), "errors": errors,
        "wall_s": round(wall, 2), "outcomes": outcomes,
        "p50_s": round(statistics.median(all_turns), 3) if all_turns else None,
        "p95_s": round(pct(all_turns, 95), 3), "max_s": round(max(all_turns), 3) if all_turns else None,
        "p95_by_step_s": {k: round(pct(v, 95), 3) for k, v in latencies.items()},
        "p95_overhead_s": round(pct(all_turns, 95) - llm_latency, 3),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--users", type=int, default=50)
    ap.add_argument("--llm-latency", type=float, default=1.0)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    result = asyncio.run(run(args.users, args.llm_latency))
    if args.json:
        print(json.dumps(result))
        return
    print(f"{result['users']} concurrent users, simulated LLM {result['llm_latency_s']} s/call")
    print(f"turns={result['turns']} errors={len(result['errors'])} wall={result['wall_s']} s "
          f"outcomes={result['outcomes']}")
    print(f"p50={result['p50_s']} s  p95={result['p95_s']} s  max={result['max_s']} s  "
          f"(p95 by step: {result['p95_by_step_s']})")
    verdict = "PASS" if result["p95_s"] < 3 and not result["errors"] else "FAIL"
    print(f"budget p95 < 3 s: {verdict}")


if __name__ == "__main__":
    main()
