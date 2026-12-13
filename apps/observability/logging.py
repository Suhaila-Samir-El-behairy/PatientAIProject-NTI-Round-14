"""Structured logging with PII redaction (docs section 9: "PII in logs: redacted").

Phone numbers, e-mail addresses, Telegram bot tokens and WhatsApp access tokens are masked in every log line, whatever the
logger. Message bodies are never logged by the app; this is the safety net.
"""
from __future__ import annotations

import contextvars
import json
import logging
import re
from datetime import UTC, datetime

request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")

_PHONE = re.compile(r"(?<!\d)(?:\+?20|0020)?0?1[0125]\d{8}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_BOT_TOKEN = re.compile(r"\d{5,}:[A-Za-z0-9_-]{30,}")   # Telegram puts it in every Bot API URL
_META_TOKEN = re.compile(r"EAA[A-Za-z0-9]{20,}")         # WhatsApp Cloud API access token


def redact(text: str) -> str:
    text = _BOT_TOKEN.sub("<telegram-token>", text)
    text = _META_TOKEN.sub("<whatsapp-token>", text)
    text = _PHONE.sub(lambda m: m.group(0)[:-8] + "*****" + m.group(0)[-3:], text)
    return _EMAIL.sub("<email>", text)


class RedactingFormatter(logging.Formatter):
    def __init__(self, json_output: bool = True):
        super().__init__("%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s")
        self.json_output = json_output

    def format(self, record: logging.LogRecord) -> str:
        record.request_id = request_id.get()
        if not self.json_output:
            return redact(super().format(record))
        entry = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname, "logger": record.name, "request_id": record.request_id,
            "msg": record.getMessage(),
        }
        for key in ("method", "path", "status", "duration_ms", "client"):
            if hasattr(record, key):
                entry[key] = getattr(record, key)
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return redact(json.dumps(entry, ensure_ascii=False))


def configure_logging(level: str = "INFO", fmt: str = "json") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter(json_output=(fmt == "json")))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers[:] = []
        lg.propagate = True
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)   # replaced by our access log
