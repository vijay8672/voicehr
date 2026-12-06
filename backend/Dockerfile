# Ziantrix VoiceHR backend: FastAPI + Gemini Live gateway
FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY app ./app
RUN useradd --uid 10001 --create-home voicehr && chown -R voicehr /srv
USER voicehr
ENV PORT=8080
EXPOSE 8080
# One worker: voice sessions and pending actions are in-process state (see docs/ARCHITECTURE.md#scaling)
CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*' --ws websockets-sansio --ws-per-message-deflate false --ws-max-size 1048576 --timeout-graceful-shutdown 8 --timeout-keep-alive 75 --no-access-log
