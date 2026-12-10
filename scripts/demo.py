"""Scripted demo of the four golden journeys + staff view, with no API key or phone.

    python scripts/demo.py              # all journeys
    python scripts/demo.py red          # one of: green yellow orange red sms

Runs the real FastAPI app in-process. Without GOOGLE_API_KEY, symptom extraction
uses the offline keyword fallback (degraded mode, shown in the trace); with a key,
Gemini is used. SMS go to the in-memory outbox; the pager auto-acknowledges after
3 s so the emergency journey completes on stage.
"""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("STAFF_API_KEY", "demo-staff-key")
os.environ.setdefault("MOCK_PAGER_AUTO_ACK_SECONDS", "3")
os.environ.setdefault("LOG_LEVEL", "WARNING")
os.environ.setdefault("PILOT_HOSPITAL_NAME", "PatientAI Demo Hospital")

from fastapi.testclient import TestClient  # noqa: E402

from apps.api.main import app  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
STAFF = {"X-Staff-Key": os.environ["STAFF_API_KEY"]}

JOURNEYS = {
    "green": ("Green: new patient, Arabic, self-care (becomes yellow in keyword fallback mode, by design)",
              [{"text": "عندي رشح وعطس من امبارح", "phone": "01099990001"}, "CODE", "ايوه موافق"]),
    "yellow": ("Yellow: fever and cough, routine booking within 72 h",
               [{"text": "عندي سخونية وكحة من يومين", "phone": "01100000002"}, "CODE", "ايوه", "التاني"]),
    "orange": ("Orange: returning patient (Ahmed, 69), severe stomach pain, same-day slot",
               [{"text": "I have very bad stomach pain since this morning", "phone": "01000000001",
                 "language": "en"}, "CODE", "the first one"]),
    "red": ("Red: emergency in Franco-Arabic, page + SLA",
            [{"text": "abouya oghma 3aleh w msh beyrod"}]),
}


def say(client, sid, msg):
    body = {"text": msg} if isinstance(msg, str) else dict(msg)
    if sid:
        body["session_id"] = sid
    r = client.post("/chat", json=body)
    r.raise_for_status()
    return r.json()


def run(client, key):
    title, script = JOURNEYS[key]
    print(f"\n=== {title} ===")
    sid, data = None, None
    for msg in script:
        if msg == "CODE":
            if not data or data["awaiting"] != "otp":
                continue
            outbox = client.get("/admin/sms/outbox", headers=STAFF).json()
            msg = re.search(r"\b(\d{6})\b", outbox[-1]["body"]).group(1)
            print(f"  📱 SMS to {outbox[-1]['to']}: {outbox[-1]['body']}")
        print(f"  🧑 {msg['text'] if isinstance(msg, dict) else msg}")
        data = say(client, sid, msg)
        sid = data["session_id"]
        for line in data["replies"]:
            print("  🤖 " + line.replace("\n", "\n     "))
    print(f"  -> band={data['band']} action={data['next_action']} end={data['end_session']}")
    if data["appointment"]:
        a = data["appointment"]
        print(f"  -> booked {a['appointment_id']} {a['slot_start']} ({a['specialty']})")
        sms = client.get("/admin/sms/outbox", headers=STAFF).json()
        if sms and a["appointment_id"] in sms[-1]["body"]:
            print(f"  📱 confirmation SMS: {sms[-1]['body']}")
    if data["escalation"]:
        page_id = data["escalation"]["page_id"]
        print(f"  📟 page {page_id} sent; waiting for acknowledgment ...")
        for _ in range(60):
            page = client.get(f"/pages/{page_id}", headers=STAFF).json()
            if page["status"] != "open":
                break
            time.sleep(0.1)
        print(f"  📟 status={page['status']} by {page.get('acknowledged_by')}")
        print(f"  📋 SBAR: {page['summary'][:220]}...")
    print("  --- staff trace (no message text) ---")
    for line in client.get(f"/admin/sessions/{sid}/trace", headers=STAFF).json()["trace"]:
        print("  " + line[:150])


def main() -> None:
    keys = sys.argv[1:] or list(JOURNEYS)
    from apps.agents.shared.config import get_settings
    mode = "Gemini" if get_settings().google_api_key and get_settings().symptom_extractor != "keyword" \
        else "keyword fallback (no GOOGLE_API_KEY): cautious, no self-care-only answers"
    print(f"Symptom extraction: {mode}")
    with TestClient(app) as client:
        for k in keys:
            run(client, k)
        print("\nMetrics sample:")
        for line in client.get("/metrics").text.splitlines():
            if line.startswith(("patientai_triage_total{", "patientai_bookings_total{", "patientai_escalations_total{")):
                print("  " + line)


if __name__ == "__main__":
    main()
