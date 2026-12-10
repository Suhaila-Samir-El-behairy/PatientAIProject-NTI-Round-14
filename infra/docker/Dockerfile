FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# postgres: encrypted storage. voice-local: Whisper + Piper for the browser voice page (~600 MB).
# Smaller image without the voice page: docker build --build-arg EXTRAS=postgres .
ARG EXTRAS=postgres,voice-local

COPY pyproject.toml README.md ./
COPY apps ./apps
RUN pip install --no-cache-dir ".[${EXTRAS}]"

EXPOSE 8000
CMD ["uvicorn", "apps.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
