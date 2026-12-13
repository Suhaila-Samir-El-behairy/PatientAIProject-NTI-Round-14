"""Centralized settings, loaded from .env.

Use ``get_settings()`` instead of a module-level instance, so that importing
this module (e.g. in tests) never fails when no ``.env`` / API key exists.
"""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    google_api_key: str = ""
    llm_model: str = "gemini-2.5-flash"
    llm_temperature: float = 0.0
    chroma_persist_dir: str = "./.chroma"
    kb_collection: str = "clinical_protocols"
    # "hashing" = offline, no key, good enough for dev/tests; "google" = Gemini embeddings
    embedding_provider: str = "hashing"
    embedding_model: str = "models/gemini-embedding-001"
    protocols_path: str = "data/knowledge/triage_protocols.json"
    red_flags_path: str = "data/knowledge/red_flags.json"
    triage_max_clarify_loops: int = 3
    log_level: str = "INFO"
    app_lang_default: str = "ar-EG"
    pilot_hospital_name: str = "Pilot Hospital"
    emergency_sla_seconds: int = 30
    # Phase 3: scheduling + escalation
    timezone: str = "Africa/Cairo"
    doctors_path: str = "data/synthetic/doctors.json"
    slot_lead_minutes: int = 30          # earliest bookable slot from now
    reception_callback_minutes: int = 15
    # Demo only: the mock pager "acknowledges" after N seconds. Unset = wait for /pages/{id}/ack.
    mock_pager_auto_ack_seconds: float | None = None

    # Phase 4: voice + SMS (Twilio). Without credentials, SMS goes to an in-memory outbox.
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_phone_number: str = ""          # E.164, the hospital's number (SMS "from")
    public_base_url: str = ""              # e.g. https://xyz.ngrok.app (signature checks, audio URLs)
    allow_unsigned_webhooks: bool = False  # dev only: accept webhooks without a Twilio signature
    voice_language: str = "ar-EG"          # Twilio <Gather> speech recognition language
    voice_name_ar: str = "Google.ar-XA-Wavenet-B"   # Twilio <Say> voice; check your console
    voice_name_en: str = "Polly.Joanna-Neural"
    voice_min_confidence: float = 0.4      # below this, ask the caller to repeat (unless red flag)
    voice_asr: str = "twilio"              # "twilio" (<Gather speech>) | "whisper" (<Record> + Whisper)
    voice_tts: str = "twilio_say"          # "twilio_say" | "piper" | "edge" | "elevenlabs"
    whisper_model: str = "small"           # CPU-friendly; "large-v3" is more accurate with a GPU
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = ""
    elevenlabs_model: str = "eleven_multilingual_v2"
    # Free text-to-speech engines (apps/channels/speech.py)
    piper_voices_dir: str = "data/voices"            # <voice>.onnx + <voice>.onnx.json
    piper_voice_ar: str = "ar_JO-kareem-medium"      # Piper has no Egyptian voice yet
    piper_voice_en: str = "en_US-lessac-medium"
    piper_auto_download: bool = True                 # fetch a missing voice on first use
    edge_voice_ar: str = "ar-EG-SalmaNeural"         # Egyptian Arabic (ar-EG-ShakirNeural: male)
    edge_voice_en: str = "en-US-JennyNeural"
    # Browser voice page (GET /voice-web): our own engines, no Twilio
    web_voice_asr: str = "whisper"         # "whisper" | "none" (typing only)
    web_voice_tts: str = "piper"           # "piper" | "edge" | "elevenlabs" | "none" (browser speaks)
    web_voice_max_bytes: int = 2_000_000   # one recording (~60 s of Opus)
    # Demo only: show the page the SMS "sent" to this conversation's number (codes, confirmations).
    # Ignored unless SMS goes to the in-memory outbox, i.e. never with a real SMS provider.
    demo_show_sms: bool = False
    # Telegram bot (apps/channels/telegram.py). Empty token = off. Run scripts/telegram_bot.py.
    telegram_bot_token: str = ""           # from @BotFather; secret (it is part of every Bot API URL)
    telegram_webhook_secret: str = ""      # webhook mode: random string Telegram sends back in a header
    telegram_api_base: str = "https://api.telegram.org"   # or your own Bot API server
    telegram_asr: str = "whisper"          # voice notes: "whisper" | "none" (text only)
    telegram_tts: str = "piper"            # spoken reply to a voice note: "piper" | "edge" | "elevenlabs" | "none"
    telegram_messages_per_minute: int = 20 # per chat
    # WhatsApp (apps/channels/whatsapp.py, Meta WhatsApp Cloud API). On only when all four are set.
    whatsapp_access_token: str = ""        # secret; system-user token of the WhatsApp Business app
    whatsapp_phone_number_id: str = ""     # the business number's id (not the number itself)
    whatsapp_app_secret: str = ""          # secret; checks the X-Hub-Signature-256 of every webhook
    whatsapp_verify_token: str = ""        # any random string, typed again in the Meta webhook settings
    whatsapp_api_base: str = "https://graph.facebook.com"
    whatsapp_api_version: str = "v24.0"
    whatsapp_asr: str = "whisper"          # voice notes: "whisper" | "none" (text only)
    whatsapp_tts: str = "piper"            # spoken reply to a voice note: "piper" | "edge" | "elevenlabs" | "none"
    whatsapp_messages_per_minute: int = 20 # per sender
    # Appointment reminders (apps/channels/reminders.py), opt-in only. SMS: offered after a booking made
    # on any channel but WhatsApp, sent with the same SMS sender as confirmations (Twilio or the outbox).
    sms_reminders: bool = False
    reminder_hours_before: float = 24
    reminder_check_seconds: int = 300
    # Appointment reminders on WhatsApp (apps/channels/reminders.py): a Meta-approved template,
    # only for patients who tap "Remind me" after booking. Create the template first:
    # python scripts/whatsapp_templates.py create (needs the business account id).
    whatsapp_reminders: bool = False
    whatsapp_business_account_id: str = ""  # WABA id; only for creating / checking templates
    whatsapp_reminder_template: str = "appointment_reminder"
    whatsapp_template_language_ar: str = "ar"   # language codes the template was approved under
    whatsapp_template_language_en: str = "en"
    oncall_bridge_number: str = ""         # E.164; if set, emergency calls are bridged to it

    # Phase 5: hardening
    # A phone number typed in chat opens a patient file only after an SMS one-time code.
    chat_phone_verification: bool = True
    otp_ttl_minutes: int = 5
    otp_max_tries: int = 3
    clinical_review_target_minutes: int = 60   # flagged (orange / unclear) triage reviewed within this time
    staff_api_key: str = ""                # break-glass admin X-Staff-Key; leave empty once staff users exist
    staff_users_path: str = "staff_users.json"   # per-user tokens (hashed) + roles; scripts/staff_users.py

    # Persistent, encrypted storage (apps/storage). Empty DATABASE_URL = in memory (dev, tests, demo).
    database_url: str = ""                 # postgresql+psycopg://user:pass@host:5432/patientai
    data_encryption_key: str = ""          # "<id>:<base64 32 bytes>": python -m apps.storage.keys new
    data_encryption_old_keys: str = ""     # comma separated, decrypt-only, during key rotation
    seed_synthetic_patients: bool = True   # first start with an empty patients table: load data/synthetic
    rate_limit_per_minute: int = 30        # /chat requests per client IP; 0 = off
    session_idle_minutes: int = 30         # idle sessions are closed (end_reason=timeout), then purged
    log_format: str = "json"               # "json" | "text"
    # Symptom extraction: "auto" = Gemini when GOOGLE_API_KEY is set, else keyword fallback;
    # "llm" = Gemini only; "keyword" = offline keyword matcher (demo / degraded mode)
    symptom_extractor: str = "auto"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
