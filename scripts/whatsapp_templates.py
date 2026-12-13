"""Create and check the WhatsApp message template used for appointment reminders.

    python scripts/whatsapp_templates.py show     # what would be submitted (no credentials needed)
    python scripts/whatsapp_templates.py create   # submit it to Meta for approval
    python scripts/whatsapp_templates.py status   # approval status per language

The template is data/whatsapp/appointment_reminder.json. `create` and `status` need
WHATSAPP_ACCESS_TOKEN, WHATSAPP_PHONE_NUMBER_ID and WHATSAPP_BUSINESS_ACCOUNT_ID in .env.
Reminders are sent only once Meta has approved the template and WHATSAPP_REMINDERS=true.
The access token is never printed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from apps.agents.shared.config import get_settings  # noqa: E402
from apps.channels.reminders import load_template, meta_definitions  # noqa: E402
from apps.channels.whatsapp import WhatsAppApi, WhatsAppError  # noqa: E402


def _definitions() -> list[dict]:
    s = get_settings()
    return meta_definitions(load_template(), {"ar": s.whatsapp_template_language_ar,
                                              "en": s.whatsapp_template_language_en})


async def main_async(command: str) -> int:
    s = get_settings()
    if not (s.whatsapp_access_token and s.whatsapp_phone_number_id and s.whatsapp_business_account_id):
        print("Set WHATSAPP_ACCESS_TOKEN, WHATSAPP_PHONE_NUMBER_ID and WHATSAPP_BUSINESS_ACCOUNT_ID in .env first.")
        return 1
    api = WhatsAppApi(s.whatsapp_access_token, s.whatsapp_phone_number_id,
                      base_url=s.whatsapp_api_base, version=s.whatsapp_api_version)
    try:
        if command == "create":
            for d in _definitions():
                try:
                    r = await api.create_template(s.whatsapp_business_account_id, d)
                    print(f"{d['name']} [{d['language']}]: submitted, status {r.get('status', '?')}")
                except WhatsAppError as exc:
                    print(f"{d['name']} [{d['language']}]: {exc}")
            print("Meta reviews templates, usually within minutes to a day. Check with: status")
            return 0
        rows = await api.templates(s.whatsapp_business_account_id, s.whatsapp_reminder_template)
        if not rows:
            print(f"No template named {s.whatsapp_reminder_template!r} yet. Run: create")
            return 1
        for r in rows:
            reason = r.get("rejected_reason")
            print(f"{r.get('name')} [{r.get('language')}]: {r.get('status')}"
                  + (f" ({reason})" if reason and reason != "NONE" else ""))
        return 0 if all(r.get("status") == "APPROVED" for r in rows) else 2
    except WhatsAppError as exc:
        print(f"WhatsApp API error: {exc}")
        return 1
    finally:
        await api.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["show", "create", "status"])
    args = parser.parse_args(argv)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.command == "show":
        print(json.dumps(_definitions(), ensure_ascii=False, indent=2))
        return 0
    return asyncio.run(main_async(args.command))


if __name__ == "__main__":
    raise SystemExit(main())
