"""Twilio webhooks: voice calls and inbound SMS. Every response is TwiML (application/xml)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from twilio.request_validator import RequestValidator

from apps.agents.shared.config import get_settings
from apps.api.deps import get_audio_cache, get_sms_channel, get_voice_channel
from apps.channels.speech import AudioCache
from apps.channels.twilio_sms import SmsChannel
from apps.channels.twilio_voice import VoiceChannel

router = APIRouter(tags=["voice & sms"])


async def twilio_form(request: Request) -> dict[str, str]:
    """Parse the webhook form and check X-Twilio-Signature.

    The signature covers the public URL Twilio called, so behind a tunnel or proxy
    set PUBLIC_BASE_URL. ALLOW_UNSIGNED_WEBHOOKS=true is for local simulation only.
    """
    form = {k: str(v) for k, v in (await request.form()).items()}
    s = get_settings()
    if s.allow_unsigned_webhooks:
        return form
    if not s.twilio_auth_token:
        raise HTTPException(403, "Twilio webhooks are disabled: TWILIO_AUTH_TOKEN is not set.")
    url = str(request.url)
    if s.public_base_url:
        url = s.public_base_url.rstrip("/") + request.url.path + (f"?{request.url.query}" if request.url.query else "")
    signature = request.headers.get("X-Twilio-Signature", "")
    if not RequestValidator(s.twilio_auth_token).validate(url, form, signature):
        raise HTTPException(403, "Invalid Twilio signature.")
    return form


def _xml(twiml: str) -> Response:
    return Response(content=twiml, media_type="application/xml")


def _confidence(form: dict[str, str]) -> float | None:
    try:
        return float(form["Confidence"])
    except (KeyError, ValueError):
        return None


@router.post("/voice/incoming")
async def voice_incoming(form: dict = Depends(twilio_form),
                         voice: VoiceChannel = Depends(get_voice_channel)) -> Response:
    return _xml(await voice.incoming(form.get("CallSid", ""), form.get("From", "")))


@router.post("/voice/turn")
async def voice_turn(form: dict = Depends(twilio_form),
                     voice: VoiceChannel = Depends(get_voice_channel)) -> Response:
    return _xml(await voice.turn(form.get("CallSid", ""), form.get("SpeechResult"), _confidence(form)))


@router.post("/voice/recording")
async def voice_recording(form: dict = Depends(twilio_form),
                          voice: VoiceChannel = Depends(get_voice_channel)) -> Response:
    return _xml(await voice.recording(form.get("CallSid", ""), form.get("RecordingUrl")))


@router.post("/voice/status", status_code=204)
async def voice_status(form: dict = Depends(twilio_form),
                       voice: VoiceChannel = Depends(get_voice_channel)) -> Response:
    await voice.status(form.get("CallSid", ""), form.get("CallStatus", ""))
    return Response(status_code=204)


@router.get("/voice/audio/{audio_id}")
def voice_audio(audio_id: str, cache: AudioCache = Depends(get_audio_cache)) -> Response:
    audio = cache.get(audio_id)
    if audio is None:
        raise HTTPException(404, "Audio expired.")
    return Response(content=audio.data, media_type=audio.media_type)


@router.post("/sms/incoming")
async def sms_incoming(form: dict = Depends(twilio_form),
                       sms: SmsChannel = Depends(get_sms_channel)) -> Response:
    return _xml(await sms.handle_inbound(form.get("From", ""), form.get("Body", ""),
                                         form.get("MessageSid", "")))
