# syntax=docker/dockerfile:1

# ---- stage 1: build the web UI -------------------------------------------------
FROM node:26-alpine AS web
WORKDIR /web
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci
COPY apps/web/ ./
RUN npm run build

# ---- stage 2: Python API + bundled UI -------------------------------------------
FROM python:3.12-slim AS runtime

LABEL org.opencontainers.image.source="https://github.com/gaurav09x/TraceCarbon" \
      org.opencontainers.image.title="TraceCarbon" \
      org.opencontainers.image.description="OpenTelemetry traces to transparent energy evidence and SCI drafts" \
      org.opencontainers.image.licenses="Apache-2.0"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TRACECARBON_DB=/data/tracecarbon.db

WORKDIR /app

# Install the package (API extra only) from the repository sources.
COPY pyproject.toml README.md LICENSE ./
COPY packages ./packages
RUN pip install --no-cache-dir ".[api]"

# The bundled UI is served by FastAPI at /.
COPY --from=web /web/dist ./apps/web/dist

RUN useradd --create-home --uid 10001 tracecarbon \
    && mkdir -p /data \
    && chown tracecarbon:tracecarbon /data
USER tracecarbon

VOLUME ["/data"]
EXPOSE 8420

HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=6 \
    CMD ["python", "-c", "import os, urllib.request; token=os.environ.get('TRACECARBON_API_TOKEN',''); req=urllib.request.Request('http://127.0.0.1:8420/api/v1/health', headers={'Authorization': 'Bearer '+token} if token else {}); urllib.request.urlopen(req, timeout=4)"]

CMD ["tracecarbon", "serve", "--db", "/data/tracecarbon.db", "--host", "0.0.0.0", "--port", "8420", "--web-dir", "apps/web/dist"]
