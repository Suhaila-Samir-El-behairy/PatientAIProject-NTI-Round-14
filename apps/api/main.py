"""FastAPI entry point."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from apps.agents.shared.config import get_settings
from apps.api.middleware.audit import AccessLogMiddleware
from apps.api.routes import admin, chat, staff_page, telegram, voice, web_voice, whatsapp
from apps.channels import registry
from apps.observability.logging import configure_logging
from apps.observability.metrics import REGISTRY

log = logging.getLogger("patientai")
PURGE_AFTER_SECONDS = 24 * 3600     # closed sessions are deleted after a day (data minimisation)


async def _session_sweeper(interval: float = 60.0) -> None:
    from apps.api.deps import get_services

    while True:
        await asyncio.sleep(interval)
        try:
            idle = get_settings().session_idle_minutes * 60
            result = get_services().store.expire_idle(idle, PURGE_AFTER_SECONDS)
            if result["closed"] or result["purged"]:
                log.info("session sweep: closed=%d purged=%d", len(result["closed"]), len(result["purged"]))
        except Exception:
            log.exception("session sweep failed")


@asynccontextmanager
async def lifespan(_: FastAPI):
    s = get_settings()
    configure_logging(s.log_level, s.log_format)
    if not s.staff_api_key:
        log.warning("STAFF_API_KEY is not set: staff endpoints (/pages, /admin) are disabled")
    log.info("storage: %s", "encrypted database" if s.database_url else
             "in memory (set DATABASE_URL to keep data across restarts)")
    tasks = [asyncio.create_task(_session_sweeper())]
    if s.sms_reminders or s.whatsapp_reminders:
        from apps.api.deps import get_services, get_whatsapp_channel
        reminders = get_services().reminders
        if s.whatsapp_reminders and get_whatsapp_channel() is None:    # also attaches the WhatsApp sender
            log.warning("WHATSAPP_REMINDERS is on but WhatsApp is not configured: no WhatsApp reminders")
        if reminders is not None and reminders.channels:
            tasks.append(asyncio.create_task(reminders.run(s.reminder_check_seconds)))
            log.info("reminders: on (%s), %g h before", ", ".join(sorted(reminders.channels)),
                     s.reminder_hours_before)
    yield
    for task in tasks:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


app = FastAPI(
    title="Patient AI Assistant",
    version="0.5.0",
    description="Multi-agent, Egyptian-Arabic-first hospital assistant (demo, synthetic data only).",
    lifespan=lifespan,
)
app.add_middleware(AccessLogMiddleware)
app.include_router(chat.router)
app.include_router(admin.router)
app.include_router(admin.admin_router)
app.include_router(voice.router)
app.include_router(web_voice.router)
app.include_router(staff_page.router)
app.include_router(telegram.router)
app.include_router(whatsapp.router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/channels", tags=["channels"])
def channels() -> dict:
    """Which channels and speech engines are switched on, and their providers. No secrets."""
    return registry.describe()


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    """Prometheus scrape endpoint. Aggregate counters only, no patient data.
    Restrict it to the monitoring network at the reverse proxy."""
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)
