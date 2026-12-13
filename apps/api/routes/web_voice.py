"""Browser voice page: GET /voice-web (the page) and POST /voice-web/turn (one spoken turn)."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response

from apps.agents.shared.config import get_settings
from apps.agents.shared.schemas import Language
from apps.api.deps import get_audio_cache, get_web_voice
from apps.api.middleware.rate_limit import limit_chat
from apps.channels.conversations import UnknownSession
from apps.channels.speech import AudioCache
from apps.channels.web_voice import SpeechUnavailable, WebVoiceChannel

router = APIRouter(tags=["browser voice"])
WEB = Path(__file__).resolve().parents[2] / "web"
ASSETS = {"voice.js": "text/javascript", "voice.css": "text/css"}

# Same rules as the staff page: script and styles only from this server, no inline code, no
# framing. media-src covers the spoken replies (/voice-web/audio/...). The microphone is
# allowed for this origin only.
HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                "media-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
                                "frame-ancestors 'none'"),
    "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


@router.get("/voice-web", include_in_schema=False)
def voice_page() -> FileResponse:
    return FileResponse(WEB / "voice.html", media_type="text/html", headers=HEADERS)


@router.get("/voice-web/{name}", include_in_schema=False)
def voice_asset(name: str) -> FileResponse:
    if name not in ASSETS:
        raise HTTPException(404)
    return FileResponse(WEB / name, media_type=ASSETS[name], headers=HEADERS)


@router.post("/voice-web/turn", dependencies=[Depends(limit_chat)])
async def voice_turn(audio: UploadFile | None = File(default=None, description="Recording (webm/ogg/wav)"),
                     text: str | None = Form(default=None, max_length=2000, description="Typed instead"),
                     session_id: str | None = Form(default=None),
                     language: Language | None = Form(default=None),
                     channel: WebVoiceChannel = Depends(get_web_voice)) -> dict:
    data = None
    if audio is not None:
        limit = get_settings().web_voice_max_bytes
        data = await audio.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(413, f"Recording too long; keep it under {limit // 1_000_000} MB.")
    try:
        return await channel.turn(session_id or None, audio=data, text=text, language=language)
    except UnknownSession:
        raise HTTPException(404, "Unknown session_id; start a new conversation.") from None
    except SpeechUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except RuntimeError as exc:          # e.g. the LLM is unavailable
        raise HTTPException(503, f"Assistant temporarily unavailable: {exc}") from exc


@router.get("/voice-web/audio/{audio_id}")
def voice_audio(audio_id: str, cache: AudioCache = Depends(get_audio_cache)) -> Response:
    audio = cache.get(audio_id)
    if audio is None:
        raise HTTPException(404, "Audio expired.")
    return Response(content=audio.data, media_type=audio.media_type)
