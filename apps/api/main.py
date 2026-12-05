"""FastAPI entry point."""
from fastapi import FastAPI

from apps.api.routes import admin, chat, voice

app = FastAPI(
    title="Patient AI Assistant",
    version="0.4.0",
    description="Multi-agent hospital assistant (diploma MVP).",
)
app.include_router(chat.router)
app.include_router(admin.router)
app.include_router(voice.router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
