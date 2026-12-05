# anki-mcp without the Anki desktop app (Phase 6): the headless AnkiWeb backend behind `anki-mcp http`.
# Guide: docs/hosting.md. Everything the server keeps (collection copy, sync key, passphrase hash, profiles,
# Piper voices) lives under /data, its HOME: mount a volume there.
FROM python:3.12-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends espeak-ng ffmpeg \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.11.7 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

# Piper voices (e.g. the Latin one) go in /data/.local/share/piper-voices.
RUN UV_TOOL_DIR=/opt/uv-tools UV_TOOL_BIN_DIR=/usr/local/bin uv tool install piper-tts==1.8.0

WORKDIR /app
COPY pyproject.toml uv.lock LICENSE ./
RUN uv sync --frozen --no-dev --extra headless --extra rag --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --extra headless --extra rag

RUN useradd --uid 1000 --home-dir /data --create-home anki
USER anki
# The embedding model (semantic index, if ANKI_MCP_REDIS_URL is set) is cached in the volume, not re-downloaded.
ENV HOME=/data PATH=/app/.venv/bin:$PATH ANKI_BACKEND=ankiweb FASTEMBED_CACHE_PATH=/data/.cache/fastembed
VOLUME /data
CMD ["anki-mcp", "http"]
