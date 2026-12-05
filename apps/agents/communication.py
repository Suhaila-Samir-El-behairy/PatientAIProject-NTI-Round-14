"""Communication Agent (docs section 5.2.1, contract 5).

Phase 4 scope: outbound SMS confirmations. Voice output is produced by the
voice channel (apps/channels/twilio_voice.py) from the same assistant messages.

SMS rules (docs): at most 2 segments, and no clinical details beyond the
appointment time and place.
"""
from __future__ import annotations

from datetime import datetime, timezone

from apps.agents.base import Agent
from apps.agents.shared import prompts
from apps.agents.shared.config import get_settings
from apps.agents.shared.schemas import CommunicationOutput, SessionState
from apps.channels.twilio_sms import SmsSender, sms_segments, to_e164

MAX_SEGMENTS = 2

SMS_TEMPLATES = {
    "booking_confirmation": {
        "en": "{hospital}: appointment {when}, {location}. Ref {ref}. Arrive 15 min early.",
        "ar": "{hospital}: ميعادك {when}، {location}. رقم الحجز {ref}.",
    },
    "otp": {
        "en": "{hospital} code: {code}. Valid {minutes} min. Never share it.",
        "ar": "كود {hospital}: {code}. صالح {minutes} دقايق. متديهوش لحد.",
    },
}


class CommunicationAgent(Agent):
    name = "communication"
    description = "Sends SMS confirmations (and, with the voice channel, speaks to the patient)."
    tools = ["send_sms", "make_call", "tts_speak"]
    memory_scopes = ["session:rw"]

    def __init__(self, sender: SmsSender, hospital_name: str | None = None, tz=None):
        self.sender = sender
        self.hospital_name = hospital_name or get_settings().pilot_hospital_name
        self.tz = tz

    def booking_sms(self, state: SessionState) -> str:
        s, lang = state.scheduling, ("en" if state.patient.language == "en" else "ar")
        start = s.slot_start.astimezone(self.tz) if self.tz else s.slot_start
        body = SMS_TEMPLATES["booking_confirmation"][lang].format(
            hospital=self.hospital_name, when=prompts.format_when(start, lang),
            location=s.location, ref=s.appointment_id)
        if sms_segments(body) > MAX_SEGMENTS:     # drop the location before breaking the rule
            body = SMS_TEMPLATES["booking_confirmation"][lang].format(
                hospital=self.hospital_name, when=prompts.format_when(start, lang),
                location="", ref=s.appointment_id).replace(", ,", ",").replace("، ،", "،")
        return body

    async def send_otp(self, state: SessionState, code: str, ttl_minutes: int) -> bool:
        """One-time code for phone verification (chat). The code itself is never logged."""
        lang = "en" if state.patient.language == "en" else "ar"
        body = SMS_TEMPLATES["otp"][lang].format(hospital=self.hospital_name, code=code, minutes=ttl_minutes)
        try:
            sid = await self.sender.send(to_e164(state.patient.phone), body)
            ok, err = True, None
        except Exception as exc:
            sid, ok, err = None, False, f"{type(exc).__name__}: {exc}"
        state.trace.append({"agent": self.name, "ts": datetime.now(timezone.utc).isoformat(),
                            "decision": "otp_sent" if ok else "otp_failed", "message_id": sid, "error": err})
        return ok

    async def run(self, state: SessionState) -> SessionState:
        """Send whatever the session needs: today, the booking confirmation."""
        if state.scheduling is not None and state.scheduling.status == "booked" and state.patient.phone:
            return await self.send_booking_confirmation(state)
        return state

    async def send_booking_confirmation(self, state: SessionState) -> SessionState:
        body = self.booking_sms(state)
        out = CommunicationOutput(delivered=False, channel="sms", transcript=body)
        for attempt in (1, 2):                        # retry once, then give up quietly
            try:
                out.message_id = await self.sender.send(to_e164(state.patient.phone), body)
                out.delivered, out.delivered_at, out.error = True, datetime.now(timezone.utc), None
                break
            except Exception as exc:                  # provider / network error
                out.error = f"attempt {attempt}: {type(exc).__name__}: {exc}"
        state.communication = out
        state.trace.append({"agent": self.name, "ts": datetime.now(timezone.utc).isoformat(),
                            "decision": "sms_sent" if out.delivered else "sms_failed",
                            "segments": sms_segments(body), "message_id": out.message_id,
                            "error": out.error})
        return state
