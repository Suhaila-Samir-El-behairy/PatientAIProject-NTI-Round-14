"""Telegram webhook: POST /telegram/webhook (webhook mode; long polling needs no route)."""
from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from apps.agents.shared.config import get_settings
from apps.api.deps import get_telegram_channel
from apps.channels.telegram import TelegramChannel

router = APIRouter(tags=["telegram"])
MAX_UPDATE_BYTES = 1_000_000


@router.post("/telegram/webhook")
async def telegram_webhook(request: Request,
                           x_telegram_bot_api_secret_token: str | None = Header(default=None),
                           channel: TelegramChannel | None = Depends(get_telegram_channel)) -> dict:
    """One Bot API update. Telegram sends back the secret given to setWebhook in a header;
    anything without it is refused. Always 200 once accepted, so Telegram does not resend."""
    secret = get_settings().telegram_webhook_secret
    if channel is None or not secret:
        raise HTTPException(404, "Telegram webhook is not configured")
    if not hmac.compare_digest((x_telegram_bot_api_secret_token or "").encode(), secret.encode()):
        raise HTTPException(403, "Bad secret token")
    body = await request.body()
    if len(body) > MAX_UPDATE_BYTES:
        raise HTTPException(413, "Update too large")
    try:
        update = await request.json()
    except ValueError:
        raise HTTPException(400, "Not JSON") from None
    await channel.handle_update(update)
    return {"ok": True}
