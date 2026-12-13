"""WhatsApp Cloud API webhook: GET /whatsapp/webhook (Meta's one-time check) and
POST /whatsapp/webhook (messages and delivery statuses)."""
from __future__ import annotations

import hashlib
import hmac
import json

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from apps.agents.shared.config import get_settings
from apps.api.deps import get_whatsapp_channel
from apps.channels.whatsapp import WhatsAppChannel

router = APIRouter(tags=["whatsapp"])
MAX_PAYLOAD_BYTES = 1_000_000


def signature_ok(body: bytes, header: str | None, app_secret: str) -> bool:
    """Meta signs the raw body with the app secret: ``X-Hub-Signature-256: sha256=<hex>``."""
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header[len("sha256="):].strip().lower().encode(), expected.encode())


@router.get("/whatsapp/webhook", response_class=PlainTextResponse)
def verify(mode: str | None = Query(default=None, alias="hub.mode"),
           token: str | None = Query(default=None, alias="hub.verify_token"),
           challenge: str | None = Query(default=None, alias="hub.challenge", max_length=200),
           channel: WhatsAppChannel | None = Depends(get_whatsapp_channel)) -> str:
    """When the webhook URL is saved in the Meta app, Meta calls this once with the verify token."""
    expected = get_settings().whatsapp_verify_token
    if channel is None or not expected:
        raise HTTPException(404, "WhatsApp webhook is not configured")
    if mode != "subscribe" or not hmac.compare_digest((token or "").encode(), expected.encode()):
        raise HTTPException(403, "Bad verify token")
    return challenge or ""


@router.post("/whatsapp/webhook")
async def receive(request: Request, background: BackgroundTasks,
                  x_hub_signature_256: str | None = Header(default=None),
                  channel: WhatsAppChannel | None = Depends(get_whatsapp_channel)) -> dict:
    """Messages are answered after the 200 is sent: a voice note runs speech-to-text, which can take
    seconds, and Meta resends deliveries that are answered slowly. Repeated message ids are ignored."""
    secret = get_settings().whatsapp_app_secret
    if channel is None or not secret:
        raise HTTPException(404, "WhatsApp webhook is not configured")
    body = await request.body()
    if len(body) > MAX_PAYLOAD_BYTES:
        raise HTTPException(413, "Payload too large")
    if not signature_ok(body, x_hub_signature_256, secret):
        raise HTTPException(403, "Bad signature")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(400, "Not JSON") from None
    background.add_task(channel.handle_payload, payload)
    return {"ok": True}
