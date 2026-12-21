"""Which channels and engines this server runs, chosen from the settings.

``describe()`` backs ``GET /channels``: what is switched on and which provider
it uses. It never includes credentials, phone numbers or URLs.
"""
from __future__ import annotations

from typing import Any

from apps.agents.shared.config import Settings, get_settings
from apps.channels.messaging import MessageSender, OutboxSender
from apps.channels.speech import ENGINES, PiperSynthesizer


def twilio_configured(s: Settings) -> bool:
    return bool(s.twilio_account_sid and s.twilio_auth_token and s.twilio_phone_number)


def whatsapp_configured(s: Settings) -> bool:
    """All four are needed: without the app secret, webhooks could not be checked."""
    return bool(s.whatsapp_access_token and s.whatsapp_phone_number_id and s.whatsapp_app_secret
                and s.whatsapp_verify_token)


def get_message_sender(s: Settings | None = None) -> MessageSender:
    """Real SMS through Twilio when it is configured; otherwise the in-memory outbox."""
    s = s or get_settings()
    if twilio_configured(s):
        from apps.channels.twilio_sms import TwilioSmsSender
        return TwilioSmsSender(s.twilio_account_sid, s.twilio_auth_token, s.twilio_phone_number)
    return OutboxSender()


def _engine_status(name: str, s: Settings) -> dict[str, Any]:
    info = next(e for e in ENGINES if e.name == name)
    out: dict[str, Any] = {"name": name, "kind": info.kind, "free": info.free, "offline": info.offline,
                           "installed": info.installed()}
    if name == "piper":
        missing = PiperSynthesizer(voices_dir=s.piper_voices_dir).missing_voices()
        out["voices_missing"] = missing
        out["ready"] = out["installed"] and not missing
    elif name == "elevenlabs":
        out["ready"] = bool(s.elevenlabs_api_key and s.elevenlabs_voice_id)
    else:
        out["ready"] = out["installed"]    # whisper downloads its model on first use; edge needs internet
    return out


def describe(s: Settings | None = None) -> dict[str, Any]:
    s = s or get_settings()
    twilio = twilio_configured(s)
    webhooks = twilio or s.allow_unsigned_webhooks
    sms_provider = "twilio" if twilio else "outbox"
    return {
        "channels": [
            {"name": "chat", "enabled": True, "endpoint": "POST /chat"},
            {"name": "sms", "enabled": webhooks, "provider": "twilio", "endpoint": "POST /sms/incoming",
             "reminders": ({"hours_before": s.reminder_hours_before, "sent_by": sms_provider,
                            "offered_on": ["chat", "web_voice", "voice", "sms", "telegram"],
                            "replies": ["CONFIRM <ref>", "CHANGE <ref> [day, time or doctor]", "CANCEL <ref>"]} if s.sms_reminders else None)},
            {"name": "voice", "enabled": webhooks, "provider": "twilio", "endpoint": "POST /voice/incoming",
             "speech_to_text": s.voice_asr, "text_to_speech": s.voice_tts},
            {"name": "web_voice", "enabled": True, "endpoint": "GET /voice-web",
             "speech_to_text": s.web_voice_asr, "text_to_speech": s.web_voice_tts},
            {"name": "telegram", "enabled": bool(s.telegram_bot_token), "provider": "telegram",
             "mode": "webhook" if s.telegram_webhook_secret else "polling (scripts/telegram_bot.py)",
             "endpoint": "POST /telegram/webhook" if s.telegram_webhook_secret else None,
             "speech_to_text": s.telegram_asr, "text_to_speech": s.telegram_tts},
            {"name": "whatsapp", "enabled": whatsapp_configured(s), "provider": "meta-cloud-api",
             "endpoint": "POST /whatsapp/webhook" if whatsapp_configured(s) else None,
             "speech_to_text": s.whatsapp_asr, "text_to_speech": s.whatsapp_tts,
             "reminders": ({"template": s.whatsapp_reminder_template, "hours_before": s.reminder_hours_before}
                           if whatsapp_configured(s) and s.whatsapp_reminders else None)},
        ],
        "outbound_messages": {"provider": sms_provider,
                              "note": None if twilio else "messages are kept in memory (GET /admin/sms/outbox)"},
        "speech_engines": [_engine_status(e.name, s) for e in ENGINES],
    }
