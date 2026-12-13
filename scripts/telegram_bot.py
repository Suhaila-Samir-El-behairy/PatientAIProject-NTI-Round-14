"""Run the PatientAI Telegram bot.

    python scripts/telegram_bot.py              # long polling: works on a laptop, no public URL
    python scripts/telegram_bot.py set-webhook  # webhook mode: PUBLIC_BASE_URL + TELEGRAM_WEBHOOK_SECRET
    python scripts/telegram_bot.py info         # which bot, and its webhook status

Needs TELEGRAM_BOT_TOKEN in .env (from @BotFather). The token is never printed.
Polling and a webhook cannot run at the same time: polling removes the webhook first.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from apps.agents.shared.config import get_settings  # noqa: E402
from apps.channels.telegram import TelegramError  # noqa: E402
from apps.observability.logging import configure_logging  # noqa: E402

log = logging.getLogger("patientai.telegram")
ALLOWED_UPDATES = ["message"]


async def poll(channel, stop: asyncio.Event | None = None) -> None:
    """getUpdates in a loop; each update is handled in order (one chat's messages stay in order)."""
    api = channel.api
    await api.call("deleteWebhook", drop_pending_updates=False)
    offset = None
    while not (stop and stop.is_set()):
        try:
            updates = await api.call("getUpdates", timeout=30, allowed_updates=ALLOWED_UPDATES,
                                     **({"offset": offset} if offset is not None else {}))
        except TelegramError as exc:
            log.warning("getUpdates failed (%s); retrying in 5 s", exc)
            await asyncio.sleep(5)
            continue
        for update in updates or []:
            offset = update["update_id"] + 1
            await channel.handle_update(update)


async def main_async(command: str) -> int:
    from apps.api.deps import get_telegram_channel

    s = get_settings()
    channel = get_telegram_channel()
    if channel is None:
        print("TELEGRAM_BOT_TOKEN is empty. Create a bot with @BotFather and put its token in .env.")
        return 1
    try:
        me = await channel.api.call("getMe")
        print(f"Bot: @{me.get('username')} ({me.get('first_name')})")
        if command == "info":
            info = await channel.api.call("getWebhookInfo")
            print(f"Webhook: {info.get('url') or 'none (polling mode)'}; pending updates: "
                  f"{info.get('pending_update_count', 0)}; last error: {info.get('last_error_message') or '-'}")
            return 0
        if command == "set-webhook":
            if not (s.public_base_url and s.telegram_webhook_secret):
                print("Set PUBLIC_BASE_URL (https) and TELEGRAM_WEBHOOK_SECRET in .env first.")
                return 1
            url = s.public_base_url.rstrip("/") + "/telegram/webhook"
            await channel.api.call("setWebhook", url=url, secret_token=s.telegram_webhook_secret,
                                   allowed_updates=ALLOWED_UPDATES)
            print(f"Webhook set to {url}")
            return 0
        if command == "delete-webhook":
            await channel.api.call("deleteWebhook")
            print("Webhook removed")
            return 0
        print("Polling for messages. Press Ctrl+C to stop.")
        await poll(channel)
        return 0
    except TelegramError as exc:
        print(f"Telegram error: {exc}")
        return 1
    finally:
        await channel.api.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="poll", choices=["poll", "set-webhook", "delete-webhook", "info"])
    args = parser.parse_args(argv)
    s = get_settings()
    configure_logging(s.log_level, s.log_format)
    logging.getLogger("httpx").setLevel(logging.WARNING)   # its INFO lines carry the Bot API URL
    try:
        return asyncio.run(main_async(args.command))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
