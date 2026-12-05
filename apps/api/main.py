"""FastAPI entry point."""
from fastapi import FastAPI

app = FastAPI(
    title="Patient AI Assistant",
    version="0.1.0",
    description="Multi-agent hospital assistant (diploma MVP).",
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
