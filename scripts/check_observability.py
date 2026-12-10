"""Check the monitoring setup against a running Prometheus.

    docker compose --profile observability up -d     # or a local prometheus binary
    python scripts/check_observability.py [http://localhost:9090]

Checks that the API target is up, runs every Grafana dashboard query, and checks
that every alert rule evaluates without error. Exits 1 on any failure.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

DASHBOARD = Path(__file__).resolve().parents[1] / "infra/grafana/dashboards/patientai.json"


def main(url: str = "http://localhost:9090") -> int:
    prom = httpx.Client(base_url=url, timeout=10)
    failures = 0

    print("Targets:")
    targets = prom.get("/api/v1/targets").json()["data"]["activeTargets"]
    if not targets:
        print("  no targets")
        failures += 1
    for t in targets:
        ok = t["health"] == "up"
        failures += not ok
        print(f"  {'ok   ' if ok else 'ERROR'} {t['scrapeUrl']} {t['lastError']}")

    print("Grafana panels:")
    for panel in json.loads(DASHBOARD.read_text(encoding="utf-8"))["panels"]:
        for target in panel.get("targets", []):
            r = prom.get("/api/v1/query", params={"query": target["expr"]}).json()
            if r["status"] == "success":
                print(f"  ok    {panel['title']}: {len(r['data']['result'])} series")
            else:
                failures += 1
                print(f"  ERROR {panel['title']}: {r.get('error')}")

    print("Alert rules:")
    for group in prom.get("/api/v1/rules").json()["data"]["groups"]:
        for rule in group["rules"]:
            ok = rule["health"] == "ok"
            failures += not ok
            print(f"  {'ok   ' if ok else 'ERROR'} {rule['name']}: {rule['state']} {rule.get('lastError', '')}")

    print(f"failures: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
