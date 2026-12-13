"""Dependency wiring for the API. Tests override these with app.dependency_overrides."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from fastapi import Depends

from apps.agents.communication import CommunicationAgent
from apps.agents.escalation import EscalationAgent
from apps.agents.history import HistoryAgent
from apps.agents.orchestrator import Orchestrator
from apps.agents.scheduling import SchedulingAgent
from apps.agents.session_store import InMemorySessionStore
from apps.agents.shared.backends import CalendarBackend, PagerBackend
from apps.agents.shared.calendar import MockCalendar
from apps.agents.shared.config import get_settings
from apps.agents.shared.pager import MockPager
from apps.agents.shared.patients import DEFAULT_PATH as PATIENTS_SEED
from apps.agents.shared.patients import PatientRepository
from apps.agents.triage import TriageAgent
from apps.channels.conversations import Conversations
from apps.channels.messaging import MessageSender, OutboxSender
from apps.channels.registry import get_message_sender
from apps.channels.reminders import ReminderService
from apps.channels.speech import (
    AudioCache,
    Synthesizer,
    Transcriber,
    get_synthesizer,
    get_transcriber,
    make_synthesizer,
    make_transcriber,
)
from apps.channels.telegram import TelegramApi, TelegramChannel
from apps.channels.twilio_sms import SmsChannel
from apps.channels.twilio_voice import VoiceChannel
from apps.channels.web_voice import WebVoiceChannel
from apps.channels.whatsapp import WhatsAppApi, WhatsAppChannel
from apps.rag.embedder import get_embedder
from apps.rag.episodes import EpisodeIndex
from apps.rag.indexer import build_index, get_client
from apps.rag.retriever import ProtocolRetriever


@dataclass
class Services:
    orchestrator: Orchestrator
    store: InMemorySessionStore
    pager: PagerBackend
    calendar: CalendarBackend
    message_sender: MessageSender
    conversations: Conversations
    voice: VoiceChannel
    sms: SmsChannel
    audio_cache: AudioCache
    reminders: ReminderService | None = None
    web_transcriber: Transcriber | None = None
    web_synthesizer: Synthesizer | None = None


def build_services(calendar: CalendarBackend | None = None, store: InMemorySessionStore | None = None,
                   sla_seconds: float | None = None, triage: TriageAgent | None = None,
                   auto_ack_seconds: float | None = None, message_sender: MessageSender | None = None,
                   pager: PagerBackend | None = None) -> Services:
    """Wire the agents to the hospital systems. ``calendar`` and ``pager`` default to the built-in
    mocks; pass any ``CalendarBackend`` / ``PagerBackend`` (apps/agents/shared/backends.py) instead."""
    import json
    from pathlib import Path

    settings = get_settings()
    embedder = get_embedder()
    client = get_client()
    if settings.database_url:
        # Encrypted Postgres storage: patients, sessions and the audit log survive restarts.
        from apps.agents.shared.audit import AuditLog
        from apps.storage.db import Database
        db = Database.from_settings()
        audit = AuditLog(db.load_audit(), sink=db.append_audit)
        repo = PatientRepository.from_database(
            db, audit, seed_path=PATIENTS_SEED if settings.seed_synthetic_patients else None)
        store = store or InMemorySessionStore(db=db)
        calendar = calendar or MockCalendar.from_file(
            appointments=db.load_appointments(), persist=db.save_appointment)
    else:
        repo = PatientRepository.from_file()
        store = store or InMemorySessionStore()
    # Episode memory is rebuilt at every start from the patient records, in memory only,
    # so visit summaries (health data) never sit unencrypted in the Chroma directory.
    episodes = EpisodeIndex(get_client(ephemeral=True), embedder)
    episodes.add(repo.all_episodes())
    calendar = calendar or MockCalendar.from_file()
    roster = json.loads(Path(settings.doctors_path).read_text(encoding="utf-8"))
    pager = pager or MockPager(roster["contacts"], roster["escalation_chains"], repo.audit, calendar.clock,
                               auto_ack_seconds=auto_ack_seconds if auto_ack_seconds is not None
                               else settings.mock_pager_auto_ack_seconds)
    triage = triage or TriageAgent(ProtocolRetriever(build_index(client, embedder), embedder))
    message_sender = message_sender or get_message_sender()
    reminders = None
    if settings.sms_reminders or settings.whatsapp_reminders:
        reminders = ReminderService(
            calendar, sms_sender=message_sender if settings.sms_reminders else None,
            template=settings.whatsapp_reminder_template,
            languages={"ar": settings.whatsapp_template_language_ar, "en": settings.whatsapp_template_language_en},
            hours_before=settings.reminder_hours_before, hospital_name=settings.pilot_hospital_name,
            audit=repo.audit, slot_lead_minutes=settings.slot_lead_minutes)   # WhatsApp adds its sender later
    orchestrator = Orchestrator(
        repo, HistoryAgent(repo, episodes), triage, SchedulingAgent(calendar),
        EscalationAgent(pager, sla_seconds, on_update=store.update_escalation),
        communication=CommunicationAgent(message_sender, tz=calendar.tz),
        reminders=reminders if settings.sms_reminders else None,
    )
    audio_cache = AudioCache()
    voice = VoiceChannel(orchestrator, store, transcriber=get_transcriber(),
                         synthesizer=get_synthesizer(), audio_cache=audio_cache)
    conversations = Conversations(orchestrator, store)
    return Services(orchestrator, store, pager, calendar, message_sender, conversations, voice,
                    SmsChannel(conversations, reminders=reminders if settings.sms_reminders else None),
                    audio_cache, reminders=reminders,
                    web_transcriber=make_transcriber(settings.web_voice_asr),
                    web_synthesizer=make_synthesizer(settings.web_voice_tts))


@lru_cache(maxsize=1)
def get_services() -> Services:
    return build_services()


def get_orchestrator() -> Orchestrator:
    return get_services().orchestrator


def get_session_store() -> InMemorySessionStore:
    return get_services().store


def get_pager() -> PagerBackend:
    return get_services().pager


def get_conversations(orchestrator: Orchestrator = Depends(get_orchestrator),
                      store: InMemorySessionStore = Depends(get_session_store)) -> Conversations:
    """Built from the two dependencies so a test that overrides either one is honoured."""
    return Conversations(orchestrator, store)


def get_voice_channel() -> VoiceChannel:
    return get_services().voice




def get_sms_channel() -> SmsChannel:
    return get_services().sms


def get_audio_cache() -> AudioCache:
    return get_services().audio_cache


def get_web_voice(conversations: Conversations = Depends(get_conversations)) -> WebVoiceChannel:
    s = get_services()
    settings = get_settings()
    # Demo inbox only when SMS never leaves the server (in-memory outbox), never with real SMS.
    outbox = s.message_sender if settings.demo_show_sms and isinstance(s.message_sender, OutboxSender) else None
    return WebVoiceChannel(conversations, s.web_transcriber, s.web_synthesizer, s.audio_cache,
                           conversations.orchestrator.detector, settings.voice_min_confidence, demo_outbox=outbox)


@lru_cache(maxsize=1)
def get_telegram_channel() -> TelegramChannel | None:
    """The Telegram bot, or None when TELEGRAM_BOT_TOKEN is empty. One instance: it remembers
    which updates it has handled and how fast each chat writes."""
    settings = get_settings()
    if not settings.telegram_bot_token:
        return None
    s = get_services()
    transcriber = (s.web_transcriber if settings.telegram_asr == settings.web_voice_asr
                   else make_transcriber(settings.telegram_asr))     # share one Whisper model
    synthesizer = (s.web_synthesizer if settings.telegram_tts == settings.web_voice_tts
                   else make_synthesizer(settings.telegram_tts))
    outbox = s.message_sender if settings.demo_show_sms and isinstance(s.message_sender, OutboxSender) else None
    return TelegramChannel(s.conversations, TelegramApi(settings.telegram_bot_token, base_url=settings.telegram_api_base),
                           detector=s.orchestrator.detector, transcriber=transcriber, synthesizer=synthesizer,
                           min_confidence=settings.voice_min_confidence, demo_outbox=outbox,
                           max_voice_bytes=settings.web_voice_max_bytes,
                           messages_per_minute=settings.telegram_messages_per_minute)


@lru_cache(maxsize=1)
def get_whatsapp_channel() -> WhatsAppChannel | None:
    """The WhatsApp channel, or None unless token, phone number id, app secret and verify token are
    all set. One instance: it remembers which messages it has handled and how fast each sender writes."""
    from apps.channels.registry import whatsapp_configured

    settings = get_settings()
    if not whatsapp_configured(settings):
        return None
    s = get_services()
    transcriber = (s.web_transcriber if settings.whatsapp_asr == settings.web_voice_asr
                   else make_transcriber(settings.whatsapp_asr))     # share one Whisper model
    synthesizer = (s.web_synthesizer if settings.whatsapp_tts == settings.web_voice_tts
                   else make_synthesizer(settings.whatsapp_tts))
    outbox = s.message_sender if settings.demo_show_sms and isinstance(s.message_sender, OutboxSender) else None
    api = WhatsAppApi(settings.whatsapp_access_token, settings.whatsapp_phone_number_id,
                      base_url=settings.whatsapp_api_base, version=settings.whatsapp_api_version)
    reminders = None
    if settings.whatsapp_reminders and s.reminders is not None:
        reminders = s.reminders
        reminders.send_template = api.send_template        # WhatsApp reminders go through this API
    return WhatsAppChannel(s.conversations, api, phone_number_id=settings.whatsapp_phone_number_id,
                           reminders=reminders,
                           detector=s.orchestrator.detector, transcriber=transcriber, synthesizer=synthesizer,
                           min_confidence=settings.voice_min_confidence, demo_outbox=outbox,
                           max_voice_bytes=settings.web_voice_max_bytes,
                           messages_per_minute=settings.whatsapp_messages_per_minute)
