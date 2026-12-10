"""Simulate a Twilio phone call against the running app code, with no phone or Twilio account.

Posts the same webhook form fields Twilio sends (CallSid, From, SpeechResult,
Confidence) and prints what the caller would hear. Each line you type plays the
part of Twilio's speech recogniser; an empty line is silence.

    python scripts/simulate_call.py                      # interactive, as 01000000001
    python scripts/simulate_call.py --from 01100000002 --say "عندي سخونية وكحة من يومين" --say "ايوه" --say "الأول"
    python scripts/simulate_call.py --emergency          # scripted red-flag call (no LLM key needed)

Symptom extraction uses Gemini, so non-emergency calls need GOOGLE_API_KEY in .env.
"""
from __future__ import annotations

import argparse
import os
import sys
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("ALLOW_UNSIGNED_WEBHOOKS", "true")   # local simulation only

from fastapi.testclient import TestClient  # noqa: E402

from apps.api.deps import get_services  # noqa: E402
from apps.api.main import app  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def show(xml: str, verbose: bool) -> bool:
    """Print what the caller hears. Returns True while the call continues."""
    if verbose:
        print(f"    [TwiML] {xml}")
    root = ET.fromstring(xml)
    for el in root.iter():
        if el.tag == "Say":
            print(f"  🤖 {el.text}")
        elif el.tag == "Play":
            print(f"  🔊 <audio {el.text}>")
        elif el.tag == "Dial":
            print(f"  📞 connecting to on-call doctor {el.text} ...")
        elif el.tag == "Hangup":
            print("  ☎  call ended")
    return root.find("Gather") is not None or root.find("Record") is not None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="caller", default="01000000001", help="caller number")
    ap.add_argument("--say", action="append", help="scripted caller utterance (repeatable)")
    ap.add_argument("--confidence", type=float, default=0.9, help="ASR confidence to report")
    ap.add_argument("--emergency", action="store_true", help="scripted Arabic emergency call")
    ap.add_argument("--twiml", action="store_true", help="also print the raw TwiML")
    args = ap.parse_args()

    script = list(args.say or [])
    if args.emergency:
        script = ["أبويا وقع ومش بيرد علينا"]
    call_sid = "CA" + uuid.uuid4().hex[:32]
    caller = "+20" + args.caller.lstrip("+").removeprefix("20").lstrip("0")

    with TestClient(app) as client:
        print(f"📞 incoming call {call_sid} from {caller}")
        r = client.post("/voice/incoming", data={"CallSid": call_sid, "From": caller})
        live = show(r.text, args.twiml)
        while live:
            if script:
                text = script.pop(0)
                print(f"  🧑 {text}")
            elif args.say or args.emergency:
                break
            else:
                try:
                    text = input("  🧑 ")
                except EOFError:
                    break
            form = {"CallSid": call_sid, "From": caller}
            if text.strip():
                form |= {"SpeechResult": text, "Confidence": str(args.confidence)}
            r = client.post("/voice/turn", data=form)
            if r.status_code != 200:
                print(f"  ✖ HTTP {r.status_code}: {r.text}")
                break
            live = show(r.text, args.twiml)
        client.post("/voice/status", data={"CallSid": call_sid, "CallStatus": "completed"})

        s = get_services()
        state = s.store.get(f"call-{call_sid}")
        print("\n--- session ---")
        print(f"band={state.triage.band if state.triage else None} end_reason={state.end_reason}")
        if state.scheduling and state.scheduling.status == "booked":
            print(f"appointment {state.scheduling.appointment_id} at {state.scheduling.slot_start}")
        if state.escalation:
            print(f"page {state.escalation.page_id} status={state.escalation.status}")
        for m in getattr(s.message_sender, "messages", []):
            print(f"SMS to {m['to']}: {m['body']}")


if __name__ == "__main__":
    main()
